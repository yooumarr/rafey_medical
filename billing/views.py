"""Billing screens and the counter JSON endpoints."""

from __future__ import annotations

import json
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Sum
from django.db.models.functions import Coalesce
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from core.aggregates import ZERO_MONEY

from .models import Invoice
from .services import (
    BillingError,
    create_invoice,
    record_print,
    search_products,
    void_invoice,
)

logger = logging.getLogger(__name__)


@login_required
def new_bill(request):
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    active_tab = request.GET.get("tab", "history")
    if active_tab not in {"history", "new"}:
        active_tab = "history"

    today = timezone.localdate()
    invoices = (
        Invoice.objects.select_related("created_by")
        .search(query)
        .annotate(item_count=Count("lines__batch__product", distinct=True))
    )
    if status:
        invoices = invoices.filter(status=status)

    today_totals = Invoice.objects.filter(
        status=Invoice.Status.FINAL, issued_at__date=today
    ).aggregate(total=Coalesce(Sum("total"), ZERO_MONEY))

    return render(
        request,
        "billing/new.html",
        {
            "active_tab": active_tab,
            "invoices": invoices[:100],
            "query": query,
            "status": status,
            "today_total": today_totals["total"],
            "today": today,
        },
    )


@login_required
@require_GET
def search(request):
    query = request.GET.get("q", "").strip()
    if not query:
        return JsonResponse({"results": []})
    results = search_products(query, limit=settings.BILLING_SEARCH_LIMIT)
    return JsonResponse({"results": results})


@login_required
@require_POST
def create_bill(request):
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse(
            {"ok": False, "error": "Could not read the bill data."}, status=400
        )

    printed = bool(payload.get("printed"))
    try:
        invoice = create_invoice(
            items=payload.get("items") or [],
            user=request.user,
            customer_name=payload.get("customer_name", ""),
            customer_phone=payload.get("customer_phone", ""),
            customer_address=payload.get("customer_address", ""),
            prescriber_name=payload.get("prescriber_name", ""),
            notes=payload.get("notes", ""),
            amount_paid=payload.get("amount_paid"),
            printed=printed,
        )
    except BillingError as exc:
        return JsonResponse(
            {"ok": False, "error": exc.message, "field": exc.field}, status=400
        )
    except Exception:  # pragma: no cover - defensive
        logger.exception("Failed to create invoice")
        return JsonResponse(
            {
                "ok": False,
                "error": "Something went wrong and the bill was not saved. "
                "Please try again.",
            },
            status=500,
        )

    url = reverse("billing:invoice_detail", args=[invoice.pk])
    if printed:
        url += "?print=1"
    return JsonResponse(
        {"ok": True, "invoice_id": invoice.pk, "number": invoice.number, "redirect": url}
    )


@login_required
def invoice_detail(request, pk: int):
    invoice = get_object_or_404(
        Invoice.objects.select_related("customer", "created_by").prefetch_related(
            "lines__batch"
        ),
        pk=pk,
    )
    account_balance = None
    if invoice.customer_id:
        from ledger.services import balance_for

        account_balance = balance_for(invoice.customer)

    return render(
        request,
        "billing/detail.html",
        {
            "invoice": invoice,
            "account_balance": account_balance,
            "auto_print": request.GET.get("print") == "1",
        },
    )


@login_required
@require_POST
def reprint(request, pk: int):
    invoice = get_object_or_404(Invoice, pk=pk)
    try:
        record_print(invoice)
    except BillingError as exc:
        messages.error(request, exc.message)
        return redirect("billing:invoice_detail", pk=invoice.pk)
    return redirect(f"{reverse('billing:invoice_detail', args=[invoice.pk])}?print=1")


@login_required
@require_POST
def void(request, pk: int):
    invoice = get_object_or_404(Invoice, pk=pk)
    try:
        void_invoice(invoice, user=request.user, reason=request.POST.get("reason", ""))
    except BillingError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(request, f"Bill {invoice.number} voided and stock restored.")
    return redirect("billing:invoice_detail", pk=invoice.pk)
