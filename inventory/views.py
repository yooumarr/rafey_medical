"""Stock screens."""

from __future__ import annotations

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from catalog.models import Product
from catalog.views import product_list_context

from .forms import StockEntryForm
from .models import Batch, month_start
from .services import StockError, add_stock


@login_required
def stock_list(request):
    query = request.GET.get("q", "").strip()
    tab = request.GET.get("tab", "in_stock")

    batches = (
        Batch.objects.select_related("product", "product__manufacturer")
        .with_stock()
        .filter(stock__gt=0)
    )
    if query:
        batches = batches.filter(
            Q(product__name__icontains=query)
            | Q(product__code__icontains=query)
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

    batches = batches.order_by("expiry_date", "product__name")[:200]
    total_pieces = sum(batch.stock for batch in batches)

    return render(
        request,
        "inventory/stock_list.html",
        {
            "batches": batches,
            "query": query,
            "tab": tab,
            "total_pieces": total_pieces,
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
    query = request.GET.get("q", request.POST.get("q", "")).strip()
    form = StockEntryForm(request.POST or None, product=product)
    if request.method == "POST" and form.is_valid():
        try:
            batch = add_stock(
                product=form.cleaned_data["product"],
                batch_no=form.cleaned_data["batch_no"],
                expiry_date=form.cleaned_data["expiry"],
                qty_pieces=form.pieces(),
                mrp=form.cleaned_data["mrp"],
                purchase_rate=form.cleaned_data.get("purchase_rate"),
                distributor=form.cleaned_data.get("distributor", ""),
                user=request.user,
            )
        except StockError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                f"Added {batch.product.stock_label(form.pieces())} to "
                f"{batch.product.display_name} "
                f"(batch {batch.batch_no}, exp {batch.expiry_label}).",
            )
            if modal:
                return redirect("catalog:product_list")
            if "save_and_new" in request.POST:
                return redirect("inventory:stock_entry")
            return redirect("inventory:stock_list")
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
