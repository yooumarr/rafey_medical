"""Stock operations. All writes go through here, never from views."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from catalog.models import Manufacturer, Product

from .bill_import import (
    SuggestedLine,
    SuggestionResult,
    guess_paste_columns,
    parse_pasted_rows,
    read_tabular_rows,
    suggest_lines,
    suggest_lines_from_paste,
)
from .models import (
    Batch,
    Distributor,
    PurchaseBill,
    PurchaseBillLine,
    PurchaseOrder,
    PurchaseOrderLine,
    StockMovement,
    month_start,
)


class StockError(Exception):
    """Raised when a stock operation would break an invariant."""


class PurchaseOrderError(Exception):
    """Raised when a purchase-order transition is invalid."""


class PurchaseBillError(Exception):
    """Raised when a purchase-bill transition is invalid."""


def available_pieces(product: Product, on: date | None = None) -> int:
    return (
        StockMovement.objects.filter(
            batch__product=product,
            batch__expiry_date__gte=month_start(on),
        ).aggregate(total=Coalesce(Sum("qty_delta"), 0))["total"]
        or 0
    )


@transaction.atomic
def add_purchase_order_line(
    *,
    order: PurchaseOrder,
    product: Product,
    quantity: int,
    unit: str,
    unit_cost,
) -> PurchaseOrderLine:
    order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
    if order.status != PurchaseOrder.Status.DRAFT:
        raise PurchaseOrderError("Items can only be added to a draft order.")
    try:
        product.pieces_for(unit, quantity)
    except ValueError as exc:
        raise PurchaseOrderError("This item does not come in that unit.") from exc
    if order.lines.filter(product=product).exists():
        raise PurchaseOrderError("This item is already on the order.")
    return PurchaseOrderLine.objects.create(
        order=order,
        product=product,
        quantity=quantity,
        unit=unit,
        unit_cost=unit_cost,
    )


@transaction.atomic
def remove_purchase_order_line(*, order: PurchaseOrder, line_id: int) -> None:
    order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
    if order.status != PurchaseOrder.Status.DRAFT:
        raise PurchaseOrderError("Items can only be removed from a draft order.")
    line = PurchaseOrderLine.objects.select_for_update().get(
        pk=line_id, order=order
    )
    line.delete()


@transaction.atomic
def place_purchase_order(order: PurchaseOrder) -> PurchaseOrder:
    order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
    if order.status != PurchaseOrder.Status.DRAFT:
        raise PurchaseOrderError("Only draft orders can be placed.")
    if not order.lines.exists():
        raise PurchaseOrderError("Add at least one item before placing the order.")
    order.status = PurchaseOrder.Status.ORDERED
    order.save(update_fields=["status", "updated_at"])
    return order


@transaction.atomic
def receive_purchase_order_line(
    *, line: PurchaseOrderLine, quantity: int
) -> PurchaseOrderLine:
    order = PurchaseOrder.objects.select_for_update().get(pk=line.order_id)
    line = PurchaseOrderLine.objects.select_for_update().get(
        pk=line.pk, order=order
    )
    if order.status not in {
        PurchaseOrder.Status.ORDERED,
        PurchaseOrder.Status.PARTIAL,
    }:
        raise PurchaseOrderError("This order is not accepting deliveries.")
    if quantity <= 0 or quantity > line.remaining_quantity:
        raise PurchaseOrderError(
            f"Enter a quantity from 1 to {line.remaining_quantity}."
        )
    line.received_quantity += quantity
    line.save(update_fields=["received_quantity"])
    all_received = not order.lines.filter(received_quantity__lt=F("quantity")).exists()
    order.status = (
        PurchaseOrder.Status.RECEIVED
        if all_received
        else PurchaseOrder.Status.PARTIAL
    )
    order.save(update_fields=["status", "updated_at"])
    return line


@transaction.atomic
def cancel_purchase_order(order: PurchaseOrder) -> PurchaseOrder:
    order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
    if order.status in {
        PurchaseOrder.Status.RECEIVED,
        PurchaseOrder.Status.CANCELLED,
    }:
        raise PurchaseOrderError("This order can no longer be cancelled.")
    order.status = PurchaseOrder.Status.CANCELLED
    order.save(update_fields=["status", "updated_at"])
    return order


@transaction.atomic
def add_stock(
    *,
    product: Product,
    batch_no: str,
    expiry_date: date,
    qty_pieces: int,
    mrp,
    purchase_rate=None,
    distributor: str | Distributor = "",
    distributor_invoice: str = "",
    user=None,
    reference: str = "",
    note: str = "",
    reason: str = StockMovement.Reason.GRN,
) -> Batch:
    """Create (or top up) a batch and record the matching stock movement.

    The batch key includes the distributor's invoice number: the same
    batch number can arrive from several distributors, and each arrival
    stays its own batch row.
    """
    batch_no = (batch_no or "").strip()
    if not batch_no:
        raise StockError("Batch number is required.")
    if qty_pieces <= 0:
        raise StockError("Quantity must be greater than zero.")
    if mrp is None or mrp < 0:
        raise StockError("MRP cannot be negative.")

    expiry_date = expiry_date.replace(day=1)
    if isinstance(distributor, str):
        distributor_name = distributor.strip()
        distributor = (
            Distributor.objects.get_or_create(name=distributor_name)[0]
            if distributor_name
            else None
        )
    distributor_invoice = " ".join(distributor_invoice.split())[:80]

    batch, created = Batch.objects.select_for_update().get_or_create(
        product=product,
        batch_no=batch_no,
        expiry_date=expiry_date,
        distributor_invoice=distributor_invoice,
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
        if distributor and batch.distributor_id != distributor.pk:
            batch.distributor = distributor
            changed.append("distributor")
        if distributor_invoice and batch.distributor_invoice != distributor_invoice:
            batch.distributor_invoice = distributor_invoice
            changed.append("distributor_invoice")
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
def save_purchase_bill_line(
    *,
    bill: PurchaseBill,
    data: dict,
    line: PurchaseBillLine | None = None,
) -> PurchaseBillLine:
    bill = PurchaseBill.objects.select_for_update().get(pk=bill.pk)
    if bill.status != PurchaseBill.Status.DRAFT:
        raise PurchaseBillError("Only draft bills can be changed.")
    if line is not None:
        line = PurchaseBillLine.objects.select_for_update().get(
            pk=line.pk, bill=bill
        )
    else:
        line = PurchaseBillLine(bill=bill)

    line.product = data["product"]
    line.batch_no = data["batch_no"].strip()
    line.expiry_date = data["expiry"]
    line.quantity = data["quantity"]
    line.unit = data["unit"]
    line.purchase_rate = data["purchase_rate"]
    line.mrp = data["mrp"]
    line.notes = data.get("notes", "").strip()
    line.save()
    return line


@transaction.atomic
def remove_purchase_bill_line(
    *, bill: PurchaseBill, line_id: int
) -> None:
    bill = PurchaseBill.objects.select_for_update().get(pk=bill.pk)
    if bill.status != PurchaseBill.Status.DRAFT:
        raise PurchaseBillError("Only draft bills can be changed.")
    line = PurchaseBillLine.objects.select_for_update().get(
        pk=line_id, bill=bill
    )
    line.delete()


def detect_form_for(product_name: str, pieces_per_strip: int, pack_kind: str) -> str:
    """Detect from the name; fall back to the pack letter (``10C`` → capsule)
    and, when nothing hints at a form, assume the common case: a tablet."""
    detected = Product.detect_form(product_name)
    if detected != Product.Form.OTHER:
        return detected
    if pieces_per_strip > 1:
        return (
            Product.Form.CAPSULE if pack_kind == "C" else Product.Form.TABLET
        )
    return Product.Form.TABLET


def get_or_create_product_for_line(
    suggestion: SuggestedLine,
) -> tuple[Product, bool]:
    """An item already in the master is used as-is; a new one is created."""
    product = (
        Product.objects.select_related("manufacturer")
        .filter(name__iexact=suggestion.product_name)
        .first()
    )
    if product is not None:
        return product, False

    manufacturer, _ = Manufacturer.objects.get_or_create(
        name=suggestion.manufacturer_name or "Unknown company"
    )
    # Strip products show their piece count as the size; liquids keep the
    # pack size text (100Ml, 100Gm, 120 Mdi) from the distributor file.
    size = "" if suggestion.pieces_per_strip > 1 else suggestion.size.strip()
    product = Product.objects.create(
        name=suggestion.product_name,
        manufacturer=manufacturer,
        form=detect_form_for(
            suggestion.product_name, suggestion.pieces_per_strip, suggestion.pack_kind
        ),
        pieces_per_strip=suggestion.pieces_per_strip,
        mrp=suggestion.mrp,
        is_active=True,
        size=" ".join(size.split())[:120],
    )
    return product, True


@transaction.atomic
def import_purchase_bill_lines(
    *, bill: PurchaseBill, uploaded_file
) -> SuggestionResult | None:
    """Seed draft lines from a structured bill file. None when not importable."""
    result = suggest_lines(read_tabular_rows(uploaded_file))
    if result is None:
        return None

    return create_lines_from_suggestions(bill=bill, result=result, user=None)


@transaction.atomic
def import_purchase_bill_pdf_lines(*, bill: PurchaseBill, uploaded_file):
    """Read a software-printed PDF and create draft bill lines immediately.

    Returns ``None`` when the PDF is scanned/unsupported, allowing the UI to
    fall back to the paste/manual flow.
    """
    from .bill_scan import pdf_paste_text

    extraction = pdf_paste_text(uploaded_file)
    if extraction is None:
        return None
    pasted, header = extraction
    rows, has_header = parse_pasted_rows(pasted)
    mapping = guess_paste_columns(header)
    result = suggest_lines_from_paste(rows, mapping, has_header)
    if not result.lines:
        return None
    return create_lines_from_suggestions(bill=bill, result=result, user=None)


@transaction.atomic
def import_purchase_bill_photo_lines(*, bill: PurchaseBill, uploaded_file):
    """OCR a photographed paper bill and create draft bill lines immediately.

    Returns ``None`` when OCR is unavailable or no table is found, allowing
    the UI to fall back to the reference text / paste flow.
    """
    from .bill_scan import ocr_paste_text
    from .ocr import OcrNotAvailable

    try:
        extraction = ocr_paste_text(uploaded_file)
    except OcrNotAvailable:
        return None
    if extraction is None:
        return None
    pasted, header = extraction
    rows, has_header = parse_pasted_rows(pasted)
    mapping = guess_paste_columns(header)
    result = suggest_lines_from_paste(rows, mapping, has_header, default_qty=1)
    if not result.lines:
        return None
    return create_lines_from_suggestions(bill=bill, result=result, user=None)


@transaction.atomic
def create_lines_from_suggestions(*, bill: PurchaseBill, result, user):
    bill = PurchaseBill.objects.select_for_update().get(pk=bill.pk)
    if bill.status != PurchaseBill.Status.DRAFT:
        raise PurchaseBillError("Only draft bills can take more lines.")

    for suggestion in result.lines:
        product, was_created = get_or_create_product_for_line(suggestion)
        if was_created:
            result.items_created += 1
        # The shop orders medicines in strips; bottles/tubes/creams as one unit.
        unit = "strip" if product.pieces_per_strip > 1 else "unit"
        PurchaseBillLine.objects.create(
            bill=bill,
            product=product,
            batch_no=suggestion.batch_no,
            expiry_date=suggestion.expiry_date,
            quantity=suggestion.quantity,
            unit=unit,
            purchase_rate=suggestion.rate,
            mrp=suggestion.mrp,
            notes=suggestion.note[:200],
        )
    return result


@transaction.atomic
def append_stock_entry_to_bill(
    *,
    bill: PurchaseBill,
    product: Product,
    batch_no: str,
    expiry_date: date,
    quantity: int,
    unit: str,
    purchase_rate,
    mrp,
    user,
) -> PurchaseBillLine:
    """Quick stock entry: add the line to the given bill.

    On a draft bill the line waits for the usual check-and-confirm. On a bill
    that was already added to stock (a late or split delivery against the same
    invoice) the stock lands in the store immediately.
    """
    bill = PurchaseBill.objects.select_for_update().get(pk=bill.pk)
    try:
        product.pieces_for(unit, quantity)
    except ValueError as exc:
        raise PurchaseBillError("This item does not come in that unit.") from exc
    batch_no = " ".join(batch_no.split())
    line = PurchaseBillLine.objects.create(
        bill=bill,
        product=product,
        batch_no=batch_no,
        expiry_date=expiry_date,
        quantity=quantity,
        unit=unit,
        purchase_rate=purchase_rate,
        mrp=mrp,
        notes="Entered from the stock page",
    )

    if bill.status != PurchaseBill.Status.POSTED:
        return line

    if product.pieces_per_strip > 1:
        purchase_rate_stored = (
            purchase_rate
            * Decimal(product.pieces_per_strip)
            / Decimal(product.pieces_for(unit, 1))
        )
    else:
        purchase_rate_stored = purchase_rate
    batch = add_stock(
        product=product,
        batch_no=batch_no,
        expiry_date=expiry_date,
        qty_pieces=product.pieces_for(unit, quantity),
        mrp=mrp,
        purchase_rate=purchase_rate_stored,
        distributor=bill.distributor,
        distributor_invoice=bill.invoice_number,
        user=user,
        reference=bill.bill_number,
        note=f"Late delivery on posted bill {bill.bill_number}"[:200],
    )
    line.batch = batch
    line.save(update_fields=["batch"])
    return line


@transaction.atomic
def post_purchase_bill(
    *, bill: PurchaseBill, user, confirmed: bool
) -> PurchaseBill:
    bill = PurchaseBill.objects.select_for_update().get(pk=bill.pk)
    if bill.status != PurchaseBill.Status.DRAFT:
        raise PurchaseBillError("This bill has already been added to stock.")
    if not confirmed:
        raise PurchaseBillError("Confirm the bill checks before adding stock.")
    lines = list(
        bill.lines.select_for_update().select_related("product").order_by("pk")
    )
    if not lines:
        raise PurchaseBillError("Add and check at least one bill line first.")

    for line in lines:
        try:
            pieces_per_unit = line.product.pieces_for(line.unit, 1)
        except ValueError as exc:
            unit_label = line.get_unit_display()
            raise PurchaseBillError(
                f"{line.product.display_name}: the unit {unit_label} does not match how "
                "this item is packed. Edit the line and pick the item's strip or unit."
            ) from exc
        # Batch purchase rate is stored per strip (per unit for whole items).
        if line.product.pieces_per_strip > 1:
            purchase_rate_stored = line.purchase_rate * Decimal(
                line.product.pieces_per_strip
            ) / Decimal(pieces_per_unit)
        else:
            purchase_rate_stored = line.purchase_rate
        batch = add_stock(
            product=line.product,
            batch_no=line.batch_no,
            expiry_date=line.expiry_date,
            qty_pieces=line.quantity_pieces,
            mrp=line.mrp,
            purchase_rate=purchase_rate_stored,
            distributor=bill.distributor,
            distributor_invoice=bill.invoice_number,
            user=user,
            reference=bill.bill_number,
            note=f"Invoice {bill.invoice_number}: {line.notes}".strip()[:200],
        )
        line.batch = batch
        line.save(update_fields=["batch"])

    bill.status = PurchaseBill.Status.POSTED
    bill.posted_at = timezone.now()
    bill.save(update_fields=["status", "posted_at"])
    return bill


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
