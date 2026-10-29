"""Debt book screens."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.signing import BadSignature, SignatureExpired
from django.db import transaction
from django.db.models import Case, Count, DecimalField, F, OuterRef, Q, Subquery, Sum, When
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from billing.models import Customer, Invoice
from core.aggregates import ZERO_MONEY

from .forms import (
    AdvanceForm,
    CustomerForm,
    EntryCreateForm,
    EntryEditForm,
    ReceivePaymentForm,
)
from .models import LedgerEntry, LedgerEntryChange, PaymentReceipt
from .services import (
    LedgerError,
    balance_for,
    clear_entries,
    delete_entry,
    record_adjustment,
    record_payment,
    statement_rows,
    totals_by_type,
    update_entry,
)

RECEIPT_SALT = "ledger-payment-receipt"


def _receipt_url(
    *,
    customer_id,
    amount,
    advance,
    reference,
    cleared,
    paid_on,
    date_from=None,
    date_to=None,
    total_before=Decimal("0.00"),
    medicine_total=Decimal("0.00"),
    general_total=Decimal("0.00"),
    voided=False,
    received_by="",
):
    token = signing.dumps(
        {
            "customer": customer_id,
            "amount": str(amount),
            "advance": str(advance),
            "total_before": str(total_before),
            "medicine_total": str(medicine_total),
            "general_total": str(general_total),
            "reference": reference,
            "cleared": cleared,
            "voided": voided,
            "received_by": received_by,
            "date": paid_on.isoformat(),
            "date_from": date_from.isoformat() if date_from else None,
            "date_to": date_to.isoformat() if date_to else None,
        },
        salt=RECEIPT_SALT,
    )
    base = reverse("ledger:payment_receipt", args=[customer_id])
    return f"{base}?t={quote(token)}"


def _customers_with_balance():
    latest_entry = LedgerEntry.objects.filter(customer_id=OuterRef("pk")).order_by(
        "-entry_date", "-id"
    )
    return Customer.objects.annotate(
        debit_total=Coalesce(Sum("ledger_entries__debit"), ZERO_MONEY),
        credit_total=Coalesce(Sum("ledger_entries__credit"), ZERO_MONEY),
    ).annotate(
        balance=F("debit_total") - F("credit_total"),
        last_entry=Subquery(latest_entry.values("entry_date")[:1]),
        latest_entry_id=Subquery(latest_entry.values("id")[:1]),
        latest_entry_kind=Subquery(latest_entry.values("kind")[:1]),
        latest_amount=Subquery(
            latest_entry.annotate(
                amount=Case(
                    When(debit__gt=0, then=F("debit")),
                    default=F("credit"),
                    output_field=DecimalField(max_digits=12, decimal_places=2),
                )
            ).values("amount")[:1]
        ),
        entry_count=Count("ledger_entries"),
    )


@login_required
def ledger_list(request):
    query = request.GET.get("q", "").strip()
    base = _customers_with_balance()
    ledger_accounts = base.filter(ledger_account=True)

    # The directory only shows people staff added from this page. Billing
    # creates a Customer for every named sale; those must not clutter it.
    directory_source = ledger_accounts
    if query:
        directory_source = ledger_accounts.filter(
            Q(name__icontains=query) | Q(phone__icontains=query)
        )
    directory = list(directory_source.order_by("name")[:500])

    # History always shows the real money owed, whoever the bill was made for.
    if query:
        history_source = base.filter(
            Q(name__icontains=query) | Q(phone__icontains=query)
        )
    else:
        history_source = base.filter(balance__gt=0)
    history = list(history_source.order_by("-balance", "name")[:500])

    # The headline figure is shop-wide, even while a search is active.
    owing = list(base.filter(balance__gt=0).values_list("balance", flat=True))
    outstanding = sum(owing, Decimal("0.00"))
    debtors = len(owing)

    return render(
        request,
        "ledger/list.html",
        {
            "customers": directory,
            "history": history,
            "customer_count": ledger_accounts.count(),
            "query": query,
            "outstanding": outstanding,
            "debtors": debtors,
        },
    )


@login_required
def customer_create(request):
    form = CustomerForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        name = form.cleaned_data["name"]
        existing = Customer.objects.filter(name__iexact=name).first()
        if existing is not None:
            # Billing already knows this person: give them a ledger account
            # instead of creating a duplicate row.
            existing.ledger_account = True
            existing.ledger_opened_on = timezone.localdate()
            changed = ["ledger_account", "ledger_opened_on", "updated_at"]
            if form.cleaned_data["phone"] and not existing.phone:
                existing.phone = form.cleaned_data["phone"]
                changed.append("phone")
            if form.cleaned_data["address"] and not existing.address:
                existing.address = form.cleaned_data["address"]
                changed.append("address")
            existing.save(update_fields=changed)
            messages.success(request, f"{existing.name} added to the ledger.")
            return redirect("ledger:detail", pk=existing.pk)

        customer = form.save(commit=False)
        customer.ledger_account = True
        customer.ledger_opened_on = timezone.localdate()
        customer.save()
        messages.success(request, f"{customer.name} added to the ledger.")
        return redirect("ledger:detail", pk=customer.pk)
    return render(request, "ledger/customer_form.html", {"form": form})


@login_required
def customer_edit(request, pk: int):
    customer = get_object_or_404(Customer, pk=pk)
    form = CustomerForm(request.POST or None, instance=customer)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"{customer.name} updated.")
        return redirect("ledger:detail", pk=customer.pk)

    return render(
        request,
        "ledger/detail.html",
        _detail_context(
            customer,
            customer_form=form,
            show_customer_form=True,
        ),
    )


@login_required
def ledger_detail(request, pk: int):
    customer = get_object_or_404(Customer, pk=pk)
    return render(request, "ledger/detail.html", _detail_context(customer))


def _detail_context(
    customer,
    *,
    entry_form=None,
    show_entry_form=False,
    edit_entry=None,
    edit_form=None,
    customer_form=None,
    show_customer_form=False,
    advance_form=None,
    show_advance_modal=False,
    payment_form=None,
    show_payment_modal=False,
):
    rows = statement_rows(customer)
    entry_ids = [row["entry"].pk for row in rows]
    changes_by_entry = {}
    for change in LedgerEntryChange.objects.filter(
        customer=customer,
        entry_id__in=entry_ids,
        action=LedgerEntryChange.Action.EDIT,
    ).order_by("created_at", "id"):
        before = Decimal(change.before.get("debit") or change.before.get("credit") or "0")
        after = Decimal(change.after.get("debit") or change.after.get("credit") or "0")
        if before == after:
            continue
        changes_by_entry.setdefault(change.entry_id, []).append(
            {"before": before, "after": after}
        )

    amount_edit_histories = []
    for row in rows:
        entry_id = row["entry"].pk
        row["amount_history"] = changes_by_entry.get(entry_id, [])
        if row["amount_history"]:
            amount_edit_histories.append(
                {"entry_id": entry_id, "changes": row["amount_history"]}
            )

    closing = balance_for(customer)
    type_totals = totals_by_type(customer)
    advance = customer.advance_paid
    pending = advance - closing
    amount_due = max(closing - advance, Decimal("0.00"))
    history = []
    for invoice in customer.invoices.filter(
        status__in=[Invoice.Status.FINAL, Invoice.Status.VOID]
    ):
        when = (
            invoice.issued_at.date()
            if invoice.issued_at
            else invoice.created_at.date()
        )
        history.append(
            {
                "kind": "bill",
                "date": when,
                "id": invoice.pk,
                "invoice": invoice,
            }
        )
    for receipt in customer.payment_receipts.select_related("created_by"):
        receiver = receipt.created_by
        history.append(
            {
                "kind": "receipt",
                "date": receipt.received_on,
                "id": receipt.pk,
                "receipt": receipt,
                "url": _receipt_url(
                    customer_id=customer.pk,
                    amount=receipt.amount,
                    advance=receipt.advance_applied,
                    total_before=receipt.total_before,
                    medicine_total=receipt.medicine_total,
                    general_total=receipt.general_total,
                    reference=receipt.reference,
                    cleared=receipt.cleared,
                    paid_on=receipt.received_on,
                    date_from=receipt.date_from,
                    date_to=receipt.date_to,
                    voided=bool(receipt.voided_at),
                    received_by=(
                        receiver.get_full_name() or receiver.username if receiver else ""
                    ),
                ),
            }
        )
    history.sort(key=lambda row: (row["date"], row["id"]), reverse=True)
    return {
        "customer": customer,
        "rows": rows,
        "amount_edit_histories": amount_edit_histories,
        "history": history,
        "closing": closing,
        # The gross debt on the account, never negative.
        "total_amount": max(closing, Decimal("0.00")),
        # Net amount by entry type, after payments and voided bills.
        "medicine_total": type_totals.get(
            LedgerEntry.Type.MEDICINE, Decimal("0.00")
        ),
        "general_total": type_totals.get(
            LedgerEntry.Type.GENERAL, Decimal("0.00")
        ),
        # Positive means the customer has money left with the shop.
        "pending": pending,
        # Show only the amount still owed after applying the advance.
        "pending_amount": amount_due,
        # Cash still to collect once the advance is applied.
        "amount_due": amount_due,
        "clear_only": amount_due <= 0 and (closing != 0 or advance != 0),
        "entry_form": entry_form
        or EntryCreateForm(initial={"entry_date": timezone.localdate()}),
        "show_entry_form": show_entry_form,
        "edit_entry": edit_entry,
        "edit_form": edit_form,
        "customer_form": customer_form or CustomerForm(instance=customer),
        "show_customer_form": show_customer_form,
        "advance_form": advance_form,
        "show_advance_modal": show_advance_modal,
        "advance_closing": closing,
        "payment_form": payment_form or ReceivePaymentForm(),
        "show_payment_modal": show_payment_modal,
    }


@login_required
def advance_edit(request, pk: int):
    customer = get_object_or_404(Customer, pk=pk)
    modal = request.GET.get("modal") == "1" or request.POST.get("modal") == "1"
    form = AdvanceForm(
        request.POST or None,
        initial={"amount": customer.advance_paid},
    )
    if request.method == "POST" and form.is_valid():
        customer.advance_paid = form.cleaned_data["amount"]
        customer.save(update_fields=["advance_paid", "updated_at"])
        messages.success(request, f"Advance for {customer.name} saved.")
        return redirect("ledger:detail", pk=customer.pk)

    if modal:
        return render(
            request,
            "ledger/detail.html",
            _detail_context(
                customer,
                advance_form=form,
                show_advance_modal=True,
            ),
        )

    return render(
        request,
        "ledger/advance_form.html",
        {
            "customer": customer,
            "form": form,
            "closing": balance_for(customer),
        },
    )


@login_required
def entry_create(request, pk: int):
    customer = get_object_or_404(Customer, pk=pk)
    if request.method != "POST":
        return redirect("ledger:detail", pk=customer.pk)

    form = EntryCreateForm(request.POST)
    if form.is_valid():
        data = form.cleaned_data
        try:
            entry = record_adjustment(
                customer,
                data["amount"],
                user=request.user,
                direction="debit",
                note=data["note"] or "--",
                entry_type=data["entry_type"],
                entry_date=data["entry_date"],
            )
        except LedgerError as exc:
            form.add_error(exc.field or None, exc.message)
        else:
            messages.success(
                request,
                (
                    f"Entry of ₹{entry.debit:.2f} added for {customer.name}. "
                    f"Total now ₹{balance_for(customer):.2f}."
                ),
            )
            return redirect("ledger:detail", pk=customer.pk)

    # Keep the inline row open with what was typed and show the errors.
    return render(
        request,
        "ledger/detail.html",
        _detail_context(customer, entry_form=form, show_entry_form=True),
    )


@login_required
@require_POST
def receive_payment(request, pk: int):
    customer = get_object_or_404(Customer, pk=pk)
    form = ReceivePaymentForm(request.POST, user=request.user)
    if not form.is_valid():
        return render(
            request,
            "ledger/detail.html",
            _detail_context(
                customer,
                payment_form=form,
                show_payment_modal=True,
            ),
        )

    clear_record = form.cleaned_data["clear_record"]
    wants_print = request.POST.get("print") == "1"

    with transaction.atomic():
        customer = Customer.objects.select_for_update().get(pk=customer.pk)
        owed = balance_for(customer)
        advance = customer.advance_paid
        amount = max(owed - advance, Decimal("0.00"))
        payment = None
        receipt_record = None

        if amount > 0:
            payment = record_payment(
                customer,
                amount,
                user=request.user,
                note="Payment received",
            )
            receipt_record = PaymentReceipt.objects.get(entry=payment)
        elif not clear_record:
            messages.error(request, "There is nothing to receive on this account.")
            return redirect("ledger:detail", pk=customer.pk)

        if clear_record:
            if payment is not None:
                PaymentReceipt.objects.filter(entry=payment).update(
                    cleared=True,
                    advance_applied=advance,
                    voided_at=None,
                )
            clear_entries(customer, user=request.user)

    if clear_record:
        if amount > 0:
            messages.success(
                request,
                f"₹{amount:.2f} received from {customer.name}. The account record was cleared.",
            )
        else:
            messages.success(
                request, f"The account record for {customer.name} was cleared."
            )
    else:
        messages.success(request, f"₹{amount:.2f} received from {customer.name}.")

    if not wants_print or payment is None or receipt_record is None:
        return redirect("ledger:detail", pk=customer.pk)

    return redirect(
        _receipt_url(
            customer_id=customer.pk,
            amount=amount,
            advance=advance if clear_record and amount > 0 else Decimal("0.00"),
            total_before=receipt_record.total_before,
            medicine_total=receipt_record.medicine_total,
            general_total=receipt_record.general_total,
            reference=payment.reference,
            cleared=clear_record,
            paid_on=receipt_record.received_on,
            date_from=receipt_record.date_from,
            date_to=receipt_record.date_to,
            voided=bool(receipt_record.voided_at),
            received_by=(
                request.user.get_full_name() or request.user.username
            ),
        )
    )


@login_required
def payment_receipt(request, pk: int):
    customer = get_object_or_404(Customer, pk=pk)
    try:
        receipt = signing.loads(
            request.GET.get("t", ""), salt=RECEIPT_SALT, max_age=86400
        )
    except (BadSignature, SignatureExpired):
        messages.error(
            request,
            "That receipt link has expired. The payment itself is already recorded.",
        )
        return redirect("ledger:detail", pk=customer.pk)

    if int(receipt.get("customer", 0)) != customer.pk:
        messages.error(request, "That receipt does not belong to this account.")
        return redirect("ledger:detail", pk=customer.pk)

    total_before = Decimal(receipt.get("total_before", "0"))
    medicine_total = Decimal(receipt.get("medicine_total", "0"))
    general_total = Decimal(receipt.get("general_total", "0"))
    return render(
        request,
        "ledger/payment_receipt.html",
        {
            "customer": customer,
            "amount": Decimal(receipt["amount"]),
            "advance_applied": Decimal(receipt.get("advance", "0")),
            "total_before": total_before,
            "medicine_total": medicine_total,
            "general_total": general_total,
            "show_breakdown": bool(total_before or medicine_total or general_total),
            "reference": receipt.get("reference", ""),
            "cleared": bool(receipt.get("cleared")),
            "voided": bool(receipt.get("voided")),
            "received_by": receipt.get("received_by", ""),
            "paid_on": date.fromisoformat(receipt["date"]),
            "date_from": date.fromisoformat(receipt["date_from"]) if receipt.get("date_from") else None,
            "date_to": date.fromisoformat(receipt["date_to"]) if receipt.get("date_to") else None,
        },
    )


@login_required
def entry_edit(request, pk: int, entry_pk: int):
    customer = get_object_or_404(Customer, pk=pk)
    entry = get_object_or_404(LedgerEntry, pk=entry_pk, customer=customer)

    if not entry.is_manual:
        messages.error(
            request, "This line comes from a bill. Void the bill instead of editing it."
        )
        return redirect("ledger:detail", pk=customer.pk)

    initial = {
        "entry_date": entry.entry_date,
        "direction": "debit" if entry.debit else "credit",
        "amount": entry.debit or entry.credit,
        "description": entry.description,
    }
    form = EntryEditForm(request.POST or None, entry=entry, initial=initial)

    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            update_entry(
                entry,
                amount=data["amount"],
                user=request.user,
                entry_date=data["entry_date"],
                description=data["description"],
                direction=data.get("direction"),
                entry_type=data.get("entry_type"),
            )
        except LedgerError as exc:
            form.add_error(exc.field or None, exc.message)
        else:
            messages.success(
                request, "Entry updated — the account balance has been recalculated."
            )
            return redirect("ledger:detail", pk=customer.pk)

    return render(
        request,
        "ledger/detail.html",
        _detail_context(customer, edit_entry=entry, edit_form=form),
    )


@login_required
@require_POST
def entry_delete(request, pk: int, entry_pk: int):
    customer = get_object_or_404(Customer, pk=pk)
    entry = get_object_or_404(LedgerEntry, pk=entry_pk, customer=customer)
    try:
        delete_entry(entry, user=request.user)
    except LedgerError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(
            request, "Entry deleted — the account balance has been recalculated."
        )
    return redirect("ledger:detail", pk=customer.pk)


@login_required
def ledger_statement(request, pk: int):
    customer = get_object_or_404(Customer, pk=pk)
    rows = statement_rows(customer)
    return render(
        request,
        "ledger/statement.html",
        {
            "customer": customer,
            "rows": rows,
            "closing": balance_for(customer),
            "auto_print": request.GET.get("print") == "1",
        },
    )
