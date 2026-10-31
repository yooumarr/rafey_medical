"""Billing operations.

Everything that touches money or stock lives here so the views stay thin and
the rules can be tested directly. All functions that write are wrapped in a
transaction.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Case, IntegerField, Q, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from catalog.models import Product
from core.models import fiscal_year, next_number
from inventory.models import Batch, StockMovement, month_start

from .models import ZERO, Customer, Invoice, InvoiceLine

TWO_PLACES = Decimal("0.01")


class BillingError(Exception):
    """A rule the counter cannot break (no stock, bad quantity, ...)."""

    def __init__(self, message: str, field: str = ""):
        super().__init__(message)
        self.message = message
        self.field = field


def q2(value) -> Decimal:
    return Decimal(value or 0).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------
def search_products(query: str, limit: int = 15) -> list[dict]:
    """Products for the counter dropdown, best match first."""
    query = (query or "").strip()
    if query:
        scanned_batch = (
            Batch.objects.filter(internal_code__iexact=query)
            .sellable()
            .with_stock()
            .select_related("product", "product__manufacturer")
            .first()
        )
        if (
            scanned_batch
            and scanned_batch.stock > 0
            and scanned_batch.product.is_active
        ):
            return [_serialize_batch(scanned_batch)]

    products = Product.objects.filter(is_active=True).select_related("manufacturer")
    if query:
        products = products.filter(
            Q(name__icontains=query)
            | Q(strength__icontains=query)
            | Q(manufacturer__name__icontains=query)
        ).annotate(
            match_rank=Case(
                When(name__iexact=query, then=Value(1)),
                default=Value(2),
                output_field=IntegerField(),
            )
        )
    else:
        products = products.annotate(match_rank=Value(2, output_field=IntegerField()))

    products = (
        products.with_available()
        .order_by("match_rank", "name", "strength")[:limit]
    )
    return [serialize_product(product) for product in products]


def _serialize_batch(batch: Batch) -> dict:
    product = (
        Product.objects.with_available()
        .select_related("manufacturer")
        .get(pk=batch.product_id)
    )
    result = serialize_product(product)
    result.update(
        {
            "batch_id": batch.pk,
            "batch_no": batch.batch_no,
            "expiry": batch.expiry_label,
            "mrp": str(batch.mrp),
            "available": batch.stock,
        }
    )
    prices = {
        "unit": batch.mrp,
        "strip": batch.mrp,
        "piece": batch.mrp / Decimal(max(1, product.pieces_per_strip)),
    }
    result["units"] = [
        {**unit, "price": str(q2(prices[unit["value"]]))}
        for unit in product.unit_options()
    ]
    return result


def serialize_product(product: Product) -> dict:
    return {
        "id": product.pk,
        "name": product.name,
        "display_name": product.display_name,
        "strength": product.strength,
        "form": product.get_form_display(),
        "company": product.manufacturer.name,
        "mrp": str(product.mrp),
        "available": product.available,
        "pieces_per_strip": product.pieces_per_strip,
        "schedule": product.schedule,
        "units": product.unit_options(),
    }


# ---------------------------------------------------------------------------
# Stock allocation
# ---------------------------------------------------------------------------
def _take_stock(
    product: Product, qty_pieces: int, today, batch_id=None
) -> list[tuple[Batch, int]]:
    """Reserve ``qty_pieces`` across batches, earliest expiry first (FEFO)."""
    if batch_id not in (None, ""):
        try:
            batch = Batch.objects.select_for_update().get(
                pk=batch_id,
                product=product,
                expiry_date__gte=month_start(today),
            )
        except (Batch.DoesNotExist, ValueError, TypeError) as exc:
            raise BillingError(
                "The scanned batch is expired or no longer available."
            ) from exc
        available = batch.on_hand
        if available < qty_pieces:
            raise BillingError(
                f"Not enough stock in scanned batch {batch.batch_no}: "
                f"only {available} pieces available."
            )
        return [(batch, qty_pieces)]

    candidate_ids = list(
        Batch.objects.filter(product=product, expiry_date__gte=month_start(today))
        .annotate(stock=Coalesce(Sum("movements__qty_delta"), 0))
        .filter(stock__gt=0)
        .order_by("expiry_date", "id")
        .values_list("id", flat=True)
    )

    allocations: list[tuple[Batch, int]] = []
    remaining = qty_pieces
    if candidate_ids:
        # Lock only the rows we are about to consume, then re-check each one:
        # the annotated candidate list is a snapshot, the lock is the truth.
        locked = {
            batch.pk: batch
            for batch in Batch.objects.select_for_update().filter(pk__in=candidate_ids)
        }
        for pk in candidate_ids:
            batch = locked.get(pk)
            if batch is None:
                continue
            available = batch.on_hand
            if available <= 0:
                continue
            take = min(available, remaining)
            allocations.append((batch, take))
            remaining -= take
            if remaining <= 0:
                break

    if remaining > 0:
        raise BillingError(
            f"Not enough stock for {product.display_name}: "
            f"only {qty_pieces - remaining} pieces available."
        )
    return allocations


def _split(total: Decimal, weights: list[int]) -> list[Decimal]:
    """Split ``total`` into parts proportional to ``weights``, exact to 2dp."""
    total = q2(total)
    if not weights:
        return []
    if len(weights) == 1 or sum(weights) <= 0:
        return [total] + [ZERO] * (len(weights) - 1)
    denominator = Decimal(sum(weights))
    parts: list[Decimal] = []
    running = ZERO
    for weight in weights[:-1]:
        part = q2(total * Decimal(weight) / denominator)
        parts.append(part)
        running += part
    parts.append(total - running)
    return parts


# ---------------------------------------------------------------------------
# Creating a bill
# ---------------------------------------------------------------------------
@transaction.atomic
def create_invoice(
    *,
    items: list[dict],
    user,
    customer_name: str = "",
    customer_phone: str = "",
    customer_address: str = "",
    prescriber_name: str = "",
    customer_id: int | None = None,
    notes: str = "",
    amount_paid=None,
    printed: bool = False,
) -> Invoice:
    """Create and finalise a bill, deducting stock.

    ``items`` is a list of ``{product_id, sold_unit, units_sold, unit_price,
    discount}``. Prices are recomputed server-side from the product unless an
    explicit ``unit_price`` is supplied.
    """
    if not items:
        raise BillingError("Add at least one item to the bill.")

    customer_name = (customer_name or "").strip()
    if not customer_name:
        raise BillingError(
            "Enter the patient name before completing the bill.",
            field="patient_name",
        )

    today = timezone.localdate()
    invoice = Invoice.objects.create(
        fy=fiscal_year(today),
        notes=(notes or "").strip(),
        created_by=user,
        status=Invoice.Status.DRAFT,
    )

    customer = _resolve_customer(
        customer_id=customer_id,
        name=customer_name,
        phone=customer_phone,
        address=customer_address,
    )
    invoice.customer = customer
    invoice.customer_name = customer.name if customer else customer_name
    invoice.customer_phone = (customer.phone if customer else customer_phone).strip()
    invoice.customer_address = (
        (customer.address if customer and customer.address else customer_address) or ""
    ).strip()
    invoice.prescriber_name = (prescriber_name or "").strip()[:120]

    subtotal = ZERO
    discount_total = ZERO
    position = 0

    for raw in items:
        product = _get_product(raw.get("product_id"))
        contained_unit = (raw.get("sold_unit") or "").strip()
        units = _positive_int(raw.get("units_sold"), "Quantity")
        pieces_per_unit = _pieces_per_unit(product, contained_unit)
        qty_pieces = pieces_per_unit * units

        if "unit_price" in raw and raw["unit_price"] not in (None, ""):
            unit_price = q2(raw["unit_price"])
        else:
            unit_price = product.price_for_unit(contained_unit)
        if unit_price < 0:
            raise BillingError("Price cannot be negative.", field="unit_price")

        discount = q2(raw.get("discount") or 0)
        if discount < 0:
            raise BillingError("Discount cannot be negative.", field="discount")
        gross = q2(unit_price * units)
        if discount > gross:
            raise BillingError(
                f"Discount is more than the line amount for {product.display_name}.",
                field="discount",
            )
        amount = gross - discount

        allocations = _take_stock(
            product,
            qty_pieces,
            today,
            batch_id=raw.get("batch_id"),
        )
        weights = [pieces for _, pieces in allocations]
        amounts = _split(amount, weights)
        discounts = _split(discount, weights)

        subtotal += gross
        discount_total += discount

        for index, (batch, pieces) in enumerate(allocations):
            is_whole_line = len(allocations) == 1
            InvoiceLine.objects.create(
                invoice=invoice,
                batch=batch,
                product_name=product.display_name,
                batch_no=batch.batch_no,
                expiry_label=batch.expiry_label,
                sold_unit=contained_unit if is_whole_line else InvoiceLine.Unit.PIECE,
                units_sold=units if is_whole_line else pieces,
                pieces_per_unit=pieces_per_unit if is_whole_line else 1,
                qty_pieces=pieces,
                unit_price=unit_price if is_whole_line else q2(amounts[index] / pieces),
                discount=discounts[index],
                amount=amounts[index],
                position=position,
            )
            position += 1

    invoice.subtotal = q2(subtotal)
    invoice.discount_total = q2(discount_total)
    invoice.total = q2(subtotal - discount_total)

    paid = invoice.total if amount_paid in (None, "") else q2(amount_paid)
    if paid < 0:
        raise BillingError("Amount paid cannot be negative.", field="amount_paid")
    if paid > invoice.total:
        raise BillingError("Amount paid cannot exceed the bill total.", field="amount_paid")
    invoice.amount_paid = paid
    invoice.save(
        update_fields=[
            "customer",
            "customer_name",
            "customer_phone",
            "customer_address",
            "prescriber_name",
            "subtotal",
            "discount_total",
            "total",
            "amount_paid",
        ]
    )

    return finalize(invoice, user=user, printed=printed)


def _resolve_customer(*, customer_id, name, phone, address) -> Customer | None:
    name = (name or "").strip()
    phone = (phone or "").strip()
    address = (address or "").strip()

    if customer_id:
        try:
            customer = Customer.objects.get(pk=customer_id)
        except Customer.DoesNotExist as exc:
            raise BillingError("Selected customer no longer exists.") from exc
        if address and not customer.address:
            customer.address = address
            customer.save(update_fields=["address", "updated_at"])
        return customer

    if phone:
        customer, _ = Customer.objects.get_or_create(
            phone=phone, defaults={"name": name or "Walk-in", "address": address}
        )
        changed = []
        if name and customer.name in {"", "Walk-in"}:
            customer.name = name
            changed.append("name")
        if address and not customer.address:
            customer.address = address
            changed.append("address")
        if changed:
            customer.save(update_fields=[*changed, "updated_at"])
        return customer

    if name and name.lower() not in {"walk-in", "walk in", "cash"}:
        customer, _ = Customer.objects.get_or_create(
            name=name, phone="", defaults={"address": address}
        )
        return customer

    return None


def _get_product(product_id) -> Product:
    if not product_id:
        raise BillingError("Missing item.")
    try:
        return Product.objects.get(pk=product_id, is_active=True)
    except (Product.DoesNotExist, ValueError, TypeError) as exc:
        raise BillingError("Item not found or no longer active.") from exc


def _positive_int(value, label: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise BillingError(f"{label} must be a whole number.", field="units_sold") from exc
    if number <= 0:
        raise BillingError(f"{label} must be greater than zero.", field="units_sold")
    return number


def _pieces_per_unit(product: Product, unit: str) -> int:
    if not unit:
        raise BillingError("Choose a unit for the item.", field="sold_unit")
    # Historic payloads may still say "pack"; whole-unit items sold one unit.
    if unit == "pack" and product.pieces_per_strip <= 1:
        unit = "unit"
    for option in product.unit_options():
        if option["value"] == unit:
            return option["pieces"]
    raise BillingError(
        f"{product.display_name} cannot be sold by {unit}.", field="sold_unit"
    )


# ---------------------------------------------------------------------------
# Finalising, printing, voiding
# ---------------------------------------------------------------------------
@transaction.atomic
def finalize(invoice: Invoice, *, user, printed: bool = False) -> Invoice:
    """Deduct stock, assign the invoice number and mark the bill final."""
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status != Invoice.Status.DRAFT:
        raise BillingError("This bill is already finalised.")

    number = next_number(
        key=f"INV-{invoice.fy}",
        prefix=f"INV-{invoice.fy}-",
        width=4,
    )

    for line in invoice.lines.select_related("batch"):
        if line.batch.on_hand < line.qty_pieces:
            raise BillingError(
                f"{line.product_name}: only {line.batch.on_hand} pieces left in "
                f"batch {line.batch_no}. Bill not saved."
            )
        StockMovement.objects.create(
            batch=line.batch,
            qty_delta=-line.qty_pieces,
            reason=StockMovement.Reason.SALE,
            reference=number,
            created_by=user,
        )

    now = timezone.now()
    invoice.number = number
    invoice.status = Invoice.Status.FINAL
    invoice.issued_at = now
    if printed:
        invoice.printed_at = now
        invoice.print_count = 1
    invoice.save(
        update_fields=[
            "number",
            "status",
            "issued_at",
            "printed_at",
            "print_count",
            "updated_at",
        ]
    )

    # Put any unpaid balance on the customer's debt book (no-op for walk-ins).
    from ledger.services import post_bill

    post_bill(invoice, user=user)
    return invoice


@transaction.atomic
def record_print(invoice: Invoice) -> Invoice:
    """Count a (re)print. Never touches stock."""
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status != Invoice.Status.FINAL:
        raise BillingError("Only a finalised bill can be printed.")
    invoice.printed_at = timezone.now()
    invoice.print_count += 1
    invoice.save(update_fields=["printed_at", "print_count", "updated_at"])
    return invoice


@transaction.atomic
def void_invoice(invoice: Invoice, *, user, reason: str = "") -> Invoice:
    """Reverse the stock of a finalised bill and mark it void."""
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status != Invoice.Status.FINAL:
        raise BillingError("Only a finalised bill can be voided.")
    if not reason.strip():
        raise BillingError("A reason is required to void a bill.", field="reason")

    for line in invoice.lines.select_related("batch"):
        StockMovement.objects.create(
            batch=line.batch,
            qty_delta=line.qty_pieces,
            reason=StockMovement.Reason.VOID,
            reference=f"VOID {invoice.number}",
            note=reason[:200],
            created_by=user,
        )

    invoice.status = Invoice.Status.VOID
    invoice.voided_at = timezone.now()
    invoice.void_reason = reason[:200]
    invoice.save(update_fields=["status", "voided_at", "void_reason", "updated_at"])

    from ledger.services import reverse_bill

    reverse_bill(invoice, user=user)
    return invoice
