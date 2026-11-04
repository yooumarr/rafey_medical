"""Stock screens."""

from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from catalog.forms import ProductForm
from catalog.models import Product
from catalog.views import product_list_context

from .bill_import import (
    PASTE_FIELD_LABELS,
    PASTE_FIELDS,
    PASTE_REQUIRED,
    PREVIEW_ROWS,
    guess_paste_columns,
    parse_pasted_rows,
    suggest_lines_from_paste,
)
from .bill_scan import ocr_paste_text, pdf_paste_text
from .forms import (
    DistributorForm,
    PurchaseBillCreateForm,
    PurchaseBillFileForm,
    PurchaseBillLineForm,
    PurchaseOrderForm,
    PurchaseOrderLineForm,
    PurchaseOrderReceiveForm,
    StockEntryForm,
)
from .models import (
    Batch,
    Distributor,
    PurchaseBill,
    PurchaseBillLine,
    PurchaseOrder,
    PurchaseOrderLine,
    month_start,
)
from .ocr import OcrNotAvailable
from .services import (
    PurchaseBillError,
    PurchaseOrderError,
    StockError,
    add_purchase_order_line,
    append_stock_entry_to_bill,
    cancel_purchase_order,
    create_lines_from_suggestions,
    import_purchase_bill_lines,
    import_purchase_bill_pdf_lines,
    place_purchase_order,
    post_purchase_bill,
    receive_purchase_order_line,
    remove_purchase_bill_line,
    remove_purchase_order_line,
    save_purchase_bill_line,
)


@login_required
def stock_list(request):
    context = stock_list_context(request)
    if "active_modal" not in context:
        context["active_modal"] = ""
    if "stock_form" not in context:
        context["stock_form"] = StockEntryForm()
    return render(request, "inventory/stock_list.html", context)


def stock_list_context(request):
    query = request.GET.get("q", request.POST.get("q", "")).strip()
    tab = request.GET.get("tab", request.POST.get("tab", "in_stock"))
    sort = request.GET.get("sort", request.POST.get("sort", "name_asc"))
    if sort not in {"name_asc", "name_desc"}:
        sort = "name_asc"

    batches = (
        Batch.objects.select_related("product", "product__manufacturer")
        .with_stock()
        .filter(stock__gt=0)
    )
    if query:
        batches = batches.filter(
            Q(product__name__icontains=query)
            | Q(product__strength__icontains=query)
            | Q(batch_no__icontains=query)
            | Q(internal_code__icontains=query)
        )
    if tab == "expired":
        batches = batches.filter(expiry_date__lt=month_start())
    elif tab == "expiring":
        soon = timezone.localdate() + timezone.timedelta(
            days=settings.EXPIRY_WARNING_DAYS
        )
        batches = batches.filter(expiry_date__gte=month_start(), expiry_date__lte=soon)

    product_order = "-product__name" if sort == "name_desc" else "product__name"
    batches = batches.order_by(product_order, "expiry_date", "batch_no", "pk")[:200]
    total_pieces = sum(batch.stock for batch in batches)

    return {
        "batches": batches,
        "query": query,
        "tab": tab,
        "sort": sort,
        "total_pieces": total_pieces,
    }


@login_required
def distributor_list(request):
    query = request.GET.get("q", "").strip()
    distributors = Distributor.objects.all()
    if query:
        distributors = distributors.filter(
            Q(name__icontains=query)
            | Q(phone__icontains=query)
            | Q(address__icontains=query)
        )
    context = {"distributors": distributors, "query": query}
    if request.GET.get("modal") == "add":
        context["active_modal"] = "add"
        context["modal_form"] = DistributorForm()
    return render(
        request,
        "inventory/distributors.html",
        context,
    )


def _is_modal_request(request) -> bool:
    return request.GET.get("modal") in ("1", "add") or request.POST.get("modal") in (
        "1",
        "add",
    )


def _distributor_list_modal(request, form, mode, distributor=None, status_code=200):
    """Render the distributors page with a modal, keeping any search query."""
    query = request.POST.get("q", request.GET.get("q", "")).strip()
    context = {
        "active_modal": mode,
        "modal_form": form,
        "modal_distributor": distributor,
    }
    if mode == "edit":
        context["distributors"] = Distributor.objects.all()
    context["query"] = query
    return render(
        request,
        "inventory/distributors.html",
        context,
        status=status_code,
    )


@login_required
@require_http_methods(["GET", "POST"])
def distributor_create(request):
    form = DistributorForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        distributor = form.save()
        messages.success(request, f"Distributor {distributor.name} added.")
        return redirect("inventory:distributor_list")
    if _is_modal_request(request):
        return _distributor_list_modal(request, form, "add")
    return render(
        request,
        "inventory/distributor_form.html",
        {"form": form, "distributor": None},
    )


@login_required
def distributor_detail(request, pk: int):
    distributor = get_object_or_404(Distributor, pk=pk)
    batches = (
        distributor.batches.select_related("product", "product__manufacturer")
        .with_stock()
        .order_by("product__name", "expiry_date", "batch_no", "pk")
    )
    return render(
        request,
        "inventory/distributor_detail.html",
        {
            "distributor": distributor,
            "batches": batches,
            "invoices": distributor.purchase_bills.all(),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def distributor_edit(request, pk: int):
    distributor = get_object_or_404(Distributor, pk=pk)
    form = DistributorForm(request.POST or None, instance=distributor)
    if request.method == "POST" and form.is_valid():
        distributor = form.save()
        messages.success(request, f"Distributor {distributor.name} updated.")
        return redirect("inventory:distributor_list")
    if _is_modal_request(request):
        return _distributor_list_modal(request, form, "edit", distributor)
    return render(
        request,
        "inventory/distributor_form.html",
        {"form": form, "distributor": distributor},
    )


@login_required
def purchase_order_list(request):
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    orders = (
        PurchaseOrder.objects.select_related("distributor")
        .prefetch_related("lines")
        .annotate(purchase_bill_count=Count("purchase_bills", distinct=True))
    )
    if query:
        orders = orders.filter(
            Q(distributor__name__icontains=query) | Q(notes__icontains=query)
        )
    if status in PurchaseOrder.Status.values:
        orders = orders.filter(status=status)
    return render(
        request,
        "inventory/orders.html",
        {
            "orders": orders,
            "query": query,
            "status": status,
            "statuses": PurchaseOrder.Status.choices,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def purchase_order_create(request):
    form = PurchaseOrderForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        order = form.save(commit=False)
        order.created_by = request.user
        order.save()
        messages.success(
            request, f"Draft purchase order {order.order_number} created."
        )
        return redirect("inventory:purchase_order_detail", pk=order.pk)
    return render(
        request,
        "inventory/order_form.html",
        {"form": form},
    )


@login_required
@require_http_methods(["GET", "POST"])
def purchase_order_detail(request, pk: int):
    order = get_object_or_404(
        PurchaseOrder.objects.select_related("distributor").prefetch_related(
            "lines__product"
        ),
        pk=pk,
    )
    line_form = PurchaseOrderLineForm()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add_line":
            line_form = PurchaseOrderLineForm(request.POST)
            if line_form.is_valid():
                try:
                    add_purchase_order_line(
                        order=order,
                        **line_form.cleaned_data,
                    )
                except PurchaseOrderError as exc:
                    line_form.add_error(None, str(exc))
                else:
                    messages.success(request, "Item added to the draft order.")
                    return redirect(
                        "inventory:purchase_order_detail", pk=order.pk
                    )
        elif action == "remove_line":
            try:
                remove_purchase_order_line(
                    order=order,
                    line_id=request.POST.get("line_id"),
                )
            except (PurchaseOrderError, PurchaseOrderLine.DoesNotExist) as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, "Item removed from the draft order.")
            return redirect("inventory:purchase_order_detail", pk=order.pk)
        elif action == "place":
            try:
                place_purchase_order(order)
            except PurchaseOrderError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"Order {order.order_number} placed.")
            return redirect("inventory:purchase_order_detail", pk=order.pk)
        elif action == "receive":
            line = get_object_or_404(
                PurchaseOrderLine, pk=request.POST.get("line_id"), order=order
            )
            form = PurchaseOrderReceiveForm(
                request.POST, remaining_quantity=line.remaining_quantity
            )
            if form.is_valid():
                try:
                    receive_purchase_order_line(
                        line=line,
                        quantity=form.cleaned_data["quantity"],
                    )
                except PurchaseOrderError as exc:
                    messages.error(request, str(exc))
                else:
                    messages.success(
                        request,
                        "Delivery quantity recorded. Add the received batch "
                        "through Bills / receive to update inventory.",
                    )
                return redirect("inventory:purchase_order_detail", pk=order.pk)
            messages.error(
                request,
                "Enter a valid received quantity no greater than the amount "
                "remaining on this line.",
            )
            return redirect("inventory:purchase_order_detail", pk=order.pk)
        elif action == "cancel":
            try:
                cancel_purchase_order(order)
            except PurchaseOrderError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"Order {order.order_number} cancelled.")
            return redirect("inventory:purchase_order_detail", pk=order.pk)
        else:
            messages.error(request, "Unknown purchase-order action.")
            return redirect("inventory:purchase_order_detail", pk=order.pk)

    return render(
        request,
        "inventory/order_detail.html",
        {
            "order": order,
            "line_form": line_form,
        },
    )


@login_required
def purchase_bill_list(request):
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    bills = PurchaseBill.objects.select_related("distributor", "order").prefetch_related(
        "lines"
    )
    if query:
        bills = bills.filter(
            Q(invoice_number__icontains=query)
            | Q(distributor__name__icontains=query)
        )
    if status in PurchaseBill.Status.values:
        bills = bills.filter(status=status)
    return render(
        request,
        "inventory/purchase_bills.html",
        {
            "bills": bills,
            "query": query,
            "status": status,
            "statuses": PurchaseBill.Status.choices,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def purchase_bill_create(request):
    order_id = request.GET.get("order") or request.POST.get("order")
    initial_order = (
        get_object_or_404(PurchaseOrder.objects.select_related("distributor"), pk=order_id)
        if order_id
        else None
    )
    form = PurchaseBillCreateForm(
        request.POST or None,
        request.FILES or None,
        initial_order=initial_order,
    )
    if request.method == "POST" and form.is_valid():
        bill = form.save(commit=False)
        bill.created_by = request.user
        bill.extracted_text = form.extracted_text
        bill.save()
        messages.success(
            request,
            f"Bill {bill.invoice_number} saved for review. Check every line before adding stock.",
        )
        uploaded_file = form.cleaned_data.get("pdf")
        suffix = Path(uploaded_file.name).suffix.casefold() if uploaded_file else ""
        if uploaded_file is not None:
            try:
                if suffix == ".pdf":
                    result = import_purchase_bill_pdf_lines(
                        bill=bill, uploaded_file=uploaded_file
                    )
                elif suffix in {".jpg", ".jpeg", ".png"}:
                    # OCR noise on photos is common: review the read rows on
                    # the match-columns screen instead of creating them blind.
                    result = None
                else:
                    result = import_purchase_bill_lines(
                        bill=bill, uploaded_file=uploaded_file
                    )
            except PurchaseBillError:
                result = None
            if result is not None and result.lines:
                skips = f" {result.skips_text()} skipped." if result.skips_text() else ""
                messages.success(
                    request,
                    f"{result.total} bill line(s) imported from the file "
                    f"({result.items_created} new item(s) added to Items).{skips} "
                    "Verify every line against the delivered goods before confirming.",
                )
        uploaded = form.cleaned_data.get("pdf")
        suffix = Path(uploaded.name).suffix.casefold() if uploaded else ""
        if (
            uploaded is not None
            and suffix in {".pdf", ".jpg", ".jpeg", ".png"}
            and not bill.lines.exists()
        ):
            return redirect(
                f"{reverse('inventory:purchase_bill_detail', args=[bill.pk])}?paste_file=1"
            )
        return redirect("inventory:purchase_bill_detail", pk=bill.pk)
    return render(
        request,
        "inventory/purchase_bill_form.html",
        {"form": form},
    )


@login_required
@require_http_methods(["GET", "POST"])
def purchase_bill_detail(request, pk: int):
    bill = get_object_or_404(
        PurchaseBill.objects.select_related("distributor", "order").prefetch_related(
            "lines__product", "lines__batch"
        ),
        pk=pk,
    )
    line_form = PurchaseBillLineForm()
    editing_line_id = request.GET.get("edit_line")
    line_modal_open = False
    item_modal_open = False
    paste_state = None
    if editing_line_id and bill.status == PurchaseBill.Status.DRAFT:
        line = get_object_or_404(PurchaseBillLine, pk=editing_line_id, bill=bill)
        line_form = PurchaseBillLineForm(instance=line)
        line_modal_open = True
    elif request.GET.get("add") and bill.status == PurchaseBill.Status.DRAFT:
        line_modal_open = True
    item_form = ProductForm(prefix="item")
    file_form = PurchaseBillFileForm(instance=bill)
    if (
        request.GET.get("paste_file") == "1"
        and bill.status == PurchaseBill.Status.DRAFT
        and bill.pdf
        and Path(bill.pdf.name).suffix.casefold() in {".pdf", ".jpg", ".jpeg", ".png"}
    ):
        handle = bill.pdf.open("rb")
        try:
            if Path(bill.pdf.name).suffix.casefold() == ".pdf":
                extraction = pdf_paste_text(handle)
            else:
                try:
                    extraction = ocr_paste_text(handle)
                except OcrNotAvailable as exc:
                    extraction = None
                    messages.info(request, str(exc))
        finally:
            handle.close()
        if extraction:
            file_paste, header = extraction
            paste_state = _build_paste_state(
                file_paste, mapping=guess_paste_columns(header), has_header=True
            )
        else:
            messages.info(
                request,
                "The bill file has no readable item table. Paste its rows or "
                "add the lines manually below.",
            )
    # A product just added from this page stays preselected for the next line.
    selected_product_id = request.GET.get("product") or ""
    if selected_product_id.isdigit() and bill.status == PurchaseBill.Status.DRAFT:
        selected_product = Product.objects.filter(
            pk=selected_product_id, is_active=True
        ).first()
        if selected_product is not None:
            line_form.fields["product"].initial = selected_product.pk
            line_form.fields["mrp"].initial = selected_product.mrp

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "add_item":
            if bill.status != PurchaseBill.Status.DRAFT:
                messages.error(
                    request, "Items can only be added while the bill is a draft."
                )
                return redirect("inventory:purchase_bill_detail", pk=bill.pk)
            item_form = ProductForm(request.POST, prefix="item")
            if item_form.is_valid():
                product = item_form.save()
                messages.success(request, f"Item {product.display_name} added to Items.")
                return redirect(
                    f"{reverse('inventory:purchase_bill_detail', args=[bill.pk])}"
                    f"?product={product.pk}&add=1"
                )
            item_modal_open = True
            line_form = PurchaseBillLineForm()
        elif action == "attach_file":
            if bill.status != PurchaseBill.Status.DRAFT:
                messages.error(
                    request, "The bill file can only be changed while the bill is a draft."
                )
                return redirect("inventory:purchase_bill_detail", pk=bill.pk)
            file_form = PurchaseBillFileForm(
                request.POST, request.FILES, instance=bill
            )
            if file_form.is_valid():
                bill = file_form.save(commit=False)
                bill.extracted_text = file_form.extracted_text
                bill.save()
                if bill.pdf:
                    messages.success(request, "Bill file saved.")
                else:
                    messages.success(request, "Bill file removed.")
                if bill.pdf and not bill.lines.exists():
                    try:
                        if Path(bill.pdf.name).suffix.casefold() == ".pdf":
                            result = import_purchase_bill_pdf_lines(
                                bill=bill, uploaded_file=request.FILES["pdf"]
                            )
                        else:
                            result = import_purchase_bill_lines(
                                bill=bill, uploaded_file=request.FILES["pdf"]
                            )
                    except PurchaseBillError:
                        result = None
                    if result is not None and result.lines:
                        skips = (
                            f" {result.skips_text()} skipped."
                            if result.skips_text()
                            else ""
                        )
                        messages.success(
                            request,
                            f"{result.total} bill line(s) imported from the file "
                            f"({result.items_created} new item(s) added to "
                            f"Items).{skips} Verify every line before confirming.",
                        )
                if (
                    Path(bill.pdf.name).suffix.casefold()
                    in {".pdf", ".jpg", ".jpeg", ".png"}
                    and not bill.lines.exists()
                ):
                    return redirect(
                        f"{reverse('inventory:purchase_bill_detail', args=[bill.pk])}?paste_file=1"
                    )
                return redirect("inventory:purchase_bill_detail", pk=bill.pk)
            line_form = PurchaseBillLineForm()
        elif action == "paste_rows":
            paste_state = _build_paste_state(request.POST.get("paste", ""))
            if paste_state["error"]:
                messages.error(request, paste_state["error"])
        elif action == "paste_import":
            try:
                result, skips_text = _import_pasted_rows(
                    bill, request.POST, request.user
                )
            except PurchaseBillError as exc:
                messages.error(request, str(exc))
                result, skips_text = None, None
            if result is None:
                if skips_text:
                    messages.error(request, skips_text)
                paste_state = _build_paste_state(
                    request.POST.get("paste", ""),
                    mapping=_paste_mapping_from_post(request.POST),
                    has_header=request.POST.get("has_header") == "on",
                )
            else:
                skips = f" {skips_text} skipped." if skips_text else ""
                messages.success(
                    request,
                    f"{result.total} bill line(s) created from the pasted rows "
                    f"({result.items_created} new item(s) added to Items).{skips} "
                    "Verify every line before confirming.",
                )
                return redirect("inventory:purchase_bill_detail", pk=bill.pk)
        elif action in {"add_line", "save_line"}:
            line_id = request.POST.get("line_id")
            line = (
                get_object_or_404(PurchaseBillLine, pk=line_id, bill=bill)
                if action == "save_line"
                else None
            )
            line_form = PurchaseBillLineForm(request.POST, instance=line)
            if line_form.is_valid():
                try:
                    save_purchase_bill_line(
                        bill=bill,
                        data=line_form.cleaned_data,
                        line=line,
                    )
                except PurchaseBillError as exc:
                    line_form.add_error(None, str(exc))
                    line_modal_open = True
                else:
                    messages.success(request, "Bill line saved for review.")
                    return redirect("inventory:purchase_bill_detail", pk=bill.pk)
            line_modal_open = True
        elif action == "remove_line":
            try:
                remove_purchase_bill_line(
                    bill=bill,
                    line_id=request.POST.get("line_id"),
                )
            except (PurchaseBillError, PurchaseBillLine.DoesNotExist) as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, "Bill line removed.")
            return redirect("inventory:purchase_bill_detail", pk=bill.pk)
        elif action == "cancel_bill":
            if bill.status != PurchaseBill.Status.DRAFT:
                messages.error(request, "Only draft bills can be cancelled.")
                return redirect("inventory:purchase_bill_detail", pk=bill.pk)
            invoice_number = bill.invoice_number
            bill.pdf.delete(save=False)
            bill.delete()
            messages.success(
                request,
                f"Bill {invoice_number} cancelled and removed. Nothing was added to stock.",
            )
            return redirect("inventory:purchase_bill_list")
        elif action == "post":
            try:
                post_purchase_bill(
                    bill=bill,
                    user=request.user,
                    confirmed=request.POST.get("confirmed") == "yes",
                )
            except (PurchaseBillError, StockError) as exc:
                messages.error(request, str(exc))
            else:
                messages.success(
                    request,
                    "Checked bill added to stock. Print barcode stickers for the received items.",
                )
            return redirect("inventory:purchase_bill_detail", pk=bill.pk)
        else:
            messages.error(request, "Unknown purchase-bill action.")
            return redirect("inventory:purchase_bill_detail", pk=bill.pk)

    return render(
        request,
        "inventory/purchase_bill_detail.html",
        {
            "bill": bill,
            "line_form": line_form,
            "item_form": item_form,
            "file_form": file_form,
            "editing_line_id": int(editing_line_id) if editing_line_id and editing_line_id.isdigit() else None,
            "line_modal_open": line_modal_open,
            "item_modal_open": item_modal_open,
            "paste_state": paste_state,
            "bill_photo": bool(
                bill.pdf
                and Path(bill.pdf.name).suffix.casefold() in {".jpg", ".jpeg", ".png"}
            ),
            "bill_file_is_scannable": bool(
                bill.pdf
                and Path(bill.pdf.name).suffix.casefold()
                in {".pdf", ".jpg", ".jpeg", ".png"}
            ),
        },
    )


PASTE_COLUMN_PREVIEW_WIDTH = 18


def _shorten(text: str) -> str:
    text = " ".join((text or "").split())
    return (
        text[:PASTE_COLUMN_PREVIEW_WIDTH] + "…"
        if len(text) > PASTE_COLUMN_PREVIEW_WIDTH
        else text
    )


def _build_paste_state(paste: str, mapping=None, has_header=None) -> dict:
    """Parse pasted rows for the two-step paste import (preview + mapping)."""
    rows, detected_header = parse_pasted_rows(paste)
    if mapping is None:
        mapping = guess_paste_columns(rows[0] if rows else [])
    if has_header is None:
        has_header = detected_header

    error = ""
    if not rows:
        error = "Paste at least one row from the bill."
    elif has_header and len(rows) < 2:
        error = "Only the header row was pasted — include the item rows below it."

    columns = max((len(row) for row in rows), default=0)
    column_labels = []
    for index in range(columns):
        header_cell = rows[0][index] if rows and has_header and index < len(rows[0]) else ""
        column_labels.append(
            f"Column {index + 1}" + (f": {_shorten(header_cell)}" if header_cell else "")
        )
    return {
        "paste": paste,
        "rows": [[_shorten(cell) for cell in row] for row in rows[:PREVIEW_ROWS]],
        "row_count": len(rows),
        "data_rows": max(0, len(rows) - (1 if has_header else 0)),
        "columns": columns,
        "column_labels": column_labels,
        "has_header": has_header,
        "mapping": dict(mapping),
        "error": error,
    }


def _paste_mapping_from_post(post) -> dict:
    mapping = {}
    for field_name in PASTE_FIELDS:
        raw = post.get(f"col_{field_name}", "")
        if raw.isdigit():
            mapping[field_name] = int(raw)
    return mapping


def _import_pasted_rows(bill: PurchaseBill, post, user):
    parse_error = "Paste the bill rows first."
    paste = post.get("paste", "")
    rows, _ = parse_pasted_rows(paste)
    mapping = _paste_mapping_from_post(post)
    has_header = post.get("has_header") == "on"
    data_rows = max(0, len(rows) - (1 if has_header else 0))
    if not rows or data_rows < 1:
        return None, parse_error
    file_suffix = Path(bill.pdf.name).suffix.casefold() if bill.pdf else ""
    photo_bill = bool(bill.pdf) and file_suffix in {".jpg", ".jpeg", ".png"}
    required = list(PASTE_REQUIRED)
    if photo_bill:
        # Photographed bills often lose the Quantity digits to OCR: an
        # assumed quantity 1 lands on the line with a visible warning for
        # confirmation, so a missing Quantity column is acceptable.
        required = [f for f in required if f != "qty"]
    missing = [
        PASTE_FIELD_LABELS[field_name]
        for field_name in required
        if field_name not in mapping
    ]
    if missing:
        return None, "Tell the app which column holds: " + ", ".join(missing) + "."
    try:
        default_pieces = max(1, int(post.get("default_pieces") or 10))
    except (TypeError, ValueError):
        default_pieces = 10
    default_qty = 1 if photo_bill else None
    result = suggest_lines_from_paste(
        rows, mapping, has_header, default_pieces, default_qty
    )
    if not result.lines:
        skips = f" ({result.skips_text()})" if result.skips_text() else ""
        return None, (
            "No complete rows were found — every row needs an item, batch, "
            f"expiry, quantity, purchase rate and MRP.{skips}"
        )
    create_lines_from_suggestions(bill=bill, result=result, user=user)
    return result, result.skips_text()


@login_required
def purchase_bill_pdf(request, pk: int):
    bill = get_object_or_404(PurchaseBill, pk=pk)
    suffix = Path(bill.pdf.name).suffix.casefold()
    content_type = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".csv": "text/csv",
        ".xls": "application/vnd.ms-excel",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }.get(suffix, "application/pdf")
    return FileResponse(
        bill.pdf.open("rb"),
        content_type=content_type,
        filename=f"{bill.bill_number}{suffix}",
    )


def _batch_barcode_svg(batch: Batch) -> str:
    import barcode
    from barcode.writer import SVGWriter

    symbol = barcode.get("code128", batch.internal_code, writer=SVGWriter())
    return symbol.render(
        {
            "module_width": 0.2,
            "module_height": 10,
            "quiet_zone": 2,
            "write_text": False,
        }
    ).decode("utf-8")


@login_required
@require_http_methods(["GET", "POST"])
def purchase_bill_labels(request, pk: int):
    bill = get_object_or_404(
        PurchaseBill.objects.prefetch_related("lines__product", "lines__batch"),
        pk=pk,
        status=PurchaseBill.Status.POSTED,
    )
    lines = list(bill.lines.filter(batch__isnull=False))
    label_rows = [
        {
            "line": line,
            "copies": min(max(line.quantity, 1), 500),
            "error": "",
        }
        for line in lines
    ]
    total_error = ""
    labels = []

    if request.method == "POST":
        total_copies = 0
        for row in label_rows:
            line = row["line"]
            raw_copies = request.POST.get(f"copies_{line.pk}", "")
            try:
                copies = int(raw_copies)
            except ValueError:
                row["error"] = "Enter a whole number from 1 to 500."
                continue
            if not 1 <= copies <= 500:
                row["error"] = "Enter a whole number from 1 to 500."
                continue
            row["copies"] = copies
            total_copies += copies
        if total_copies > 1000:
            total_error = "Print no more than 1,000 labels at a time."
        if not total_error and not any(row["error"] for row in label_rows):
            for row in label_rows:
                line = row["line"]
                label = {
                    "line": line,
                    "svg": _batch_barcode_svg(line.batch),
                }
                labels.extend([label] * row["copies"])

    return render(
        request,
        "inventory/purchase_bill_labels.html",
        {
            "bill": bill,
            "label_rows": label_rows,
            "total_error": total_error,
            "labels": labels,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def stock_entry(request):
    product = None
    product_id = request.GET.get("product")
    if product_id:
        product = get_object_or_404(Product, pk=product_id)

    modal = request.GET.get("modal") == "1" or request.POST.get("modal") == "1"
    stock_modal = (
        request.GET.get("source") == "stock"
        or request.POST.get("source") == "stock"
    )
    query = request.GET.get("q", request.POST.get("q", "")).strip()
    form = StockEntryForm(request.POST or None, product=product)
    if request.method == "POST" and form.is_valid():
        try:
            line = append_stock_entry_to_bill(
                bill=form.bill,
                product=form.cleaned_data["product"],
                batch_no=form.cleaned_data["batch_no"],
                expiry_date=form.cleaned_data["expiry"],
                quantity=form.cleaned_data["quantity"],
                unit=form.cleaned_data["unit"],
                purchase_rate=form.cleaned_data.get("purchase_rate"),
                mrp=form.cleaned_data["mrp"],
                user=request.user,
            )
        except (PurchaseBillError, StockError) as exc:
            messages.error(request, str(exc))
        else:
            bill = line.bill
            if bill.status == PurchaseBill.Status.POSTED:
                messages.success(
                    request,
                    f"Late delivery on bill {bill.invoice_number} ({bill.bill_number}): "
                    "stock placed in the store. Print a barcode sticker for the new batch.",
                )
            else:
                messages.success(
                    request,
                    f"Line added to bill {bill.invoice_number} ({bill.bill_number}). "
                    "Open the bill, check it, and confirm to move this stock into store.",
                )
            if stock_modal:
                return redirect("inventory:stock_list")
            if modal:
                return redirect("catalog:product_list")
            if "save_and_new" in request.POST:
                return redirect("inventory:stock_entry")
            return redirect("inventory:stock_list")
    if stock_modal:
        return render(
            request,
            "inventory/stock_list.html",
            {
                **stock_list_context(request),
                "active_modal": "stock",
                "stock_form": form,
            },
        )
    if modal:
        return render(
            request,
            "catalog/product_list.html",
            {
                **product_list_context(query),
                "active_modal": "stock",
                "stock_form": form,
                "stock_product": product,
            },
        )
    return render(
        request,
        "inventory/stock_entry.html",
        {"form": form, "product": product},
    )
