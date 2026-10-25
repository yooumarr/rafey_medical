"""Debt book screens."""

from __future__ import annotations

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, F, Max, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render

from billing.models import Customer
from core.aggregates import ZERO_MONEY

from .forms import AdjustmentForm, CustomerForm, PaymentForm
from .services import (
    LedgerError,
    balance_for,
    record_adjustment,
    record_payment,
    statement_rows,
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
    customers = _customers_with_balance()

    if query:
        customers = customers.filter(
            Q(name__icontains=query) | Q(phone__icontains=query)
        )
    else:
        # Without a search only show people who actually owe something.
        customers = customers.filter(balance__gt=0)

    rows = list(customers.order_by("-balance", "name")[:500])
    # The headline figure is shop-wide, even while a search is active.
    owing = list(
        _customers_with_balance()
        .filter(balance__gt=0)
        .values_list("balance", flat=True)
    )
    outstanding = sum(owing, Decimal("0.00"))
    debtors = len(owing)

    return render(
        request,
        "ledger/list.html",
        {
            "rows": rows,
            "query": query,
            "outstanding": outstanding,
            "debtors": debtors,
        },
    )


@login_required
def customer_create(request):
    form = CustomerForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        customer = form.save()
        messages.success(
            request,
            f"{customer.name} added. Record their old balance or first payment below.",
        )
        return redirect("ledger:detail", pk=customer.pk)
    return render(request, "ledger/customer_form.html", {"form": form})


@login_required
def ledger_detail(request, pk: int):
    customer = get_object_or_404(Customer, pk=pk)
    # Two forms share field names (amount/note); distinct auto_ids keep labels working.
    payment_form = PaymentForm(auto_id="pay_%s")
    adjustment_form = AdjustmentForm(auto_id="adj_%s")

    if request.method == "POST":
        action = request.POST.get("action", "payment")
        if action == "adjustment":
            adjustment_form = AdjustmentForm(request.POST, auto_id="adj_%s")
            if adjustment_form.is_valid():
                data = adjustment_form.cleaned_data
                try:
                    entry = record_adjustment(
                        customer,
                        data["amount"],
                        user=request.user,
                        direction=data["direction"],
                        note=data["note"],
                        entry_date=data["entry_date"],
                    )
                except LedgerError as exc:
                    adjustment_form.add_error(exc.field or None, exc.message)
                else:
                    messages.success(
                        request,
                        f"Entry of ₹{entry.debit or entry.credit:.2f} recorded for "
                        f"{customer.name}.",
                    )
                    return redirect("ledger:detail", pk=customer.pk)
        else:
            payment_form = PaymentForm(request.POST, auto_id="pay_%s")
            if payment_form.is_valid():
                data = payment_form.cleaned_data
                try:
                    entry = record_payment(
                        customer,
                        data["amount"],
                        user=request.user,
                        paid_on=data["paid_on"],
                        note=data["note"],
                    )
                except LedgerError as exc:
                    payment_form.add_error(exc.field or None, exc.message)
                else:
                    messages.success(
                        request,
                        f"Receipt {entry.reference} recorded — ₹{entry.credit:.2f} received "
                        f"from {customer.name}.",
                    )
                    return redirect("ledger:detail", pk=customer.pk)

    rows = statement_rows(customer)
    closing = balance_for(customer)

    return render(
        request,
        "ledger/detail.html",
        {
            "customer": customer,
            "rows": rows,
            "closing": closing,
            "payment_form": payment_form,
            "adjustment_form": adjustment_form,
            "total_debit": sum((r["entry"].debit for r in rows), Decimal("0.00")),
            "total_credit": sum((r["entry"].credit for r in rows), Decimal("0.00")),
        },
    )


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
            "total_credit": sum((r["entry"].credit for r in rows), Decimal("0.00")),
            "auto_print": request.GET.get("print") == "1",
        },
    )
