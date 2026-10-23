"""Stock operations. All writes go through here, never from views."""

from __future__ import annotations

from datetime import date

from django.db import transaction
from django.db.models import Sum
from django.db.models.functions import Coalesce

from catalog.models import Product

from .models import Batch, StockMovement, month_start


class StockError(Exception):
    """Raised when a stock operation would break an invariant."""


def available_pieces(product: Product, on: date | None = None) -> int:
    return (
        StockMovement.objects.filter(
            batch__product=product,
            batch__expiry_date__gte=month_start(on),
        ).aggregate(total=Coalesce(Sum("qty_delta"), 0))["total"]
        or 0
    )


@transaction.atomic
def add_stock(
    *,
    product: Product,
    batch_no: str,
    expiry_date: date,
    qty_pieces: int,
    mrp,
    purchase_rate=None,
    distributor: str = "",
    user=None,
    reference: str = "",
    note: str = "",
    reason: str = StockMovement.Reason.GRN,
) -> Batch:
    """Create (or top up) a batch and record the matching stock movement."""
    batch_no = (batch_no or "").strip()
    if not batch_no:
        raise StockError("Batch number is required.")
    if qty_pieces <= 0:
        raise StockError("Quantity must be greater than zero.")
    if mrp is None or mrp < 0:
        raise StockError("MRP cannot be negative.")

    expiry_date = expiry_date.replace(day=1)

    batch, created = Batch.objects.select_for_update().get_or_create(
        product=product,
        batch_no=batch_no,
        expiry_date=expiry_date,
        defaults={
            "mrp": mrp,
            "purchase_rate": purchase_rate,
            "distributor": distributor,
        },
    )
    if not created:
        changed = []
        if batch.mrp != mrp and mrp:
            batch.mrp = mrp
            changed.append("mrp")
        if purchase_rate is not None:
            batch.purchase_rate = purchase_rate
            changed.append("purchase_rate")
        if distributor and batch.distributor != distributor:
            batch.distributor = distributor
            changed.append("distributor")
        if changed:
            batch.save(update_fields=changed)

    StockMovement.objects.create(
        batch=batch,
        qty_delta=qty_pieces,
        reason=reason,
        reference=reference,
        note=note,
        created_by=user,
    )
    return batch


@transaction.atomic
def adjust_stock(
    *,
    batch: Batch,
    qty_delta: int,
    reason: str,
    user=None,
    note: str = "",
) -> StockMovement:
    """Manual correction (damage, count fixing). Never allows negative stock."""
    if qty_delta == 0:
        raise StockError("Adjustment cannot be zero.")
    if qty_delta < 0 and batch.on_hand + qty_delta < 0:
        raise StockError(
            f"Only {batch.on_hand} pieces of {batch.product} are in stock."
        )
    return StockMovement.objects.create(
        batch=batch,
        qty_delta=qty_delta,
        reason=reason,
        note=note,
        created_by=user,
    )
