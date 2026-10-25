from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import render
from django.utils import timezone

from .aggregates import ZERO_MONEY


def _month_start(today):
    return today.replace(day=1)


@login_required
def home(request):
    from billing.models import Invoice
    from catalog.models import Product
    from inventory.models import Batch
    from ledger.models import LedgerEntry

    today = timezone.localdate()
    month_start = _month_start(today)

    finalised = Invoice.objects.filter(status=Invoice.Status.FINAL)
    today_sales = finalised.filter(issued_at__date=today).aggregate(
        total=Coalesce(Sum("total"), ZERO_MONEY), count=Count("id")
    )
    month_sales = finalised.filter(issued_at__date__gte=month_start).aggregate(
        total=Coalesce(Sum("total"), ZERO_MONEY), count=Count("id")
    )

    in_stock = Q(batches__expiry_date__gte=month_start)
    low_stock = (
        Product.objects.filter(is_active=True)
        .annotate(
            available=Coalesce(
                Sum("batches__movements__qty_delta", filter=in_stock), 0
            )
        )
        .filter(available__lte=F("reorder_level"))
        .order_by("available", "name")[:8]
    )

    warn_until = today + timedelta(days=settings.EXPIRY_WARNING_DAYS)
    expiring = (
        Batch.objects.filter(expiry_date__lte=warn_until)
        .annotate(stock=Coalesce(Sum("movements__qty_delta"), 0))
        .filter(stock__gt=0)
        .select_related("product")
        .order_by("expiry_date")[:8]
    )

    recent = (
        finalised.select_related("created_by")
        .order_by("-issued_at", "-id")[:6]
    )

    ledger_totals = LedgerEntry.objects.aggregate(
        debit=Coalesce(Sum("debit"), ZERO_MONEY),
        credit=Coalesce(Sum("credit"), ZERO_MONEY),
    )

    return render(
        request,
        "core/home.html",
        {
            "today": today,
            "today_total": today_sales["total"],
            "today_count": today_sales["count"],
            "month_total": month_sales["total"],
            "month_count": month_sales["count"],
            "outstanding": ledger_totals["debit"] - ledger_totals["credit"],
            "low_stock": low_stock,
            "expiring": expiring,
            "recent": recent,
        },
    )
