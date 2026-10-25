"""Debt book screens."""

from __future__ import annotations

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, F, Max, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from billing.models import Customer
from core.aggregates import ZERO_MONEY

from .forms import AdvanceForm, CustomerForm, EntryCreateForm, EntryEditForm
from .models import LedgerEntry
from .services import (
    LedgerError,
    balance_for,
    delete_entry,
    record_adjustment,
    statement_rows,
    update_entry,
)


def _customers_with_balance():
    return Customer.objects.annotate(
        debit_total=Coalesce(Sum("ledger_entries__debit"), ZERO_MONEY),
        credit_total=Coalesce(Sum("ledger_entries__credit"), ZERO_MONEY),
    ).annotate(
        balance=F("debit_total") - F("credit_total"),
        last_entry=Max("ledger_entries__entry_date"),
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
            changed = ["ledger_account", "updated_at"]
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
        "ledger/customer_form.html",
        {"form": form, "customer": customer},
    )


@login_required
def ledger_detail(request, pk: int):
    customer = get_object_or_404(Customer, pk=pk)
    return render(request, "ledger/detail.html", _detail_context(customer))


def _detail_context(customer, *, entry_form=None, show_entry_form=False):
    rows = statement_rows(customer)
    return {
        "customer": customer,
        "rows": rows,
        "closing": balance_for(customer),
        "total_debit": sum((r["entry"].debit for r in rows), Decimal("0.00")),
        "entry_form": entry_form
        or EntryCreateForm(initial={"entry_date": timezone.localdate()}),
        "show_entry_form": show_entry_form,
    }


@login_required
def advance_edit(request, pk: int):
    customer = get_object_or_404(Customer, pk=pk)
    form = AdvanceForm(
        request.POST or None,
        initial={"amount": customer.advance_paid},
    )
    if request.method == "POST" and form.is_valid():
        customer.advance_paid = form.cleaned_data["amount"]
        customer.save(update_fields=["advance_paid", "updated_at"])
        messages.success(request, f"Advance for {customer.name} saved.")
        return redirect("ledger:detail", pk=customer.pk)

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
                note=data["note"] or "Amount owed",
                entry_date=data["entry_date"],
            )
        except LedgerError as exc:
            form.add_error(exc.field or None, exc.message)
        else:
            messages.success(
                request,
                f"Entry of ₹{entry.debit:.2f} added for {customer.name}.",
            )
            return redirect("ledger:detail", pk=customer.pk)

    # Keep the inline row open with what was typed and show the errors.
    return render(
        request,
        "ledger/detail.html",
        _detail_context(customer, entry_form=form, show_entry_form=True),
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
        "ledger/entry_form.html",
        {
            "customer": customer,
            "entry": entry,
            "form": form,
            "closing": balance_for(customer),
        },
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
            "total_debit": sum((r["entry"].debit for r in rows), Decimal("0.00")),
            "auto_print": request.GET.get("print") == "1",
        },
    )
