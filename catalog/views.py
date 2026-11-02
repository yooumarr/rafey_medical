"""Views for the item master."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from inventory.models import Batch

from .forms import FormKeywordSettingsForm, ProductForm
from .models import Product


def product_list_context(query: str, details_product_id: str = "") -> dict:
    products = Product.objects.select_related("manufacturer").with_available()
    if query:
        products = products.filter(
            Q(name__icontains=query)
            | Q(strength__icontains=query)
            | Q(manufacturer__name__icontains=query)
        )
    products = list(products.order_by("name", "strength")[:100])
    price_counts = {}
    if products:
        stocked_prices = (
            Batch.objects.filter(product_id__in=[product.pk for product in products])
            .values("product_id", "mrp")
            .annotate(stock=Coalesce(Sum("movements__qty_delta"), 0))
            .filter(stock__gt=0)
            .values_list("product_id", "mrp")
        )
        for product_id, _ in stocked_prices:
            price_counts[product_id] = price_counts.get(product_id, 0) + 1
    for product in products:
        product.has_multiple_prices = price_counts.get(product.pk, 0) > 1

    context = {"products": products, "query": query, "total": len(products)}
    if details_product_id:
        detail_product = get_object_or_404(
            Product.objects.select_related("manufacturer"), pk=details_product_id
        )
        context["details_product"] = detail_product
        context["detail_batches"] = (
            Batch.objects.filter(product=detail_product)
            .with_stock()
            .filter(stock__gt=0)
            .order_by("expiry_date", "batch_no", "id")
        )
    return context


@login_required
@require_http_methods(["GET", "POST"])
def product_list(request):
    query = request.GET.get("q", "").strip()
    details_product_id = request.GET.get("details", "").strip()
    context = product_list_context(query, details_product_id)
    if request.GET.get("modal") == "add":
        context["active_modal"] = "add"
        context["add_form"] = ProductForm()
    elif request.GET.get("modal") == "form_keywords":
        keyword_form = FormKeywordSettingsForm()
        context["active_modal"] = "form_keywords"
        context["form_keyword_form"] = keyword_form
        context["form_keyword_rows"] = _form_keyword_rows(keyword_form)
    elif request.method == "POST" and request.POST.get("action") == "save_form_keywords":
        keyword_form = FormKeywordSettingsForm(request.POST)
        if keyword_form.is_valid():
            keyword_form.save()
            messages.success(request, "Form keywords saved. New bill imports will use them.")
            return redirect("catalog:product_list")
        context["active_modal"] = "form_keywords"
        context["form_keyword_form"] = keyword_form
        context["form_keyword_rows"] = _form_keyword_rows(keyword_form)
    elif request.method == "POST" and request.POST.get("action") == "add_item":
        add_form = ProductForm(request.POST)
        if add_form.is_valid():
            product = add_form.save()
            messages.success(request, f"Item “{product.display_name}” saved.")
            return redirect(
                f"{reverse('catalog:product_list')}"
                + (f"?details={product.pk}" if request.POST.get("stay") else "")
            )
        context["active_modal"] = "add"
        context["add_form"] = add_form
    return render(
        request,
        "catalog/product_list.html",
        context,
    )


def _form_keyword_rows(form):
    return [
        (form.fields[field_name].label, form[field_name])
        for field_name in form.fields
    ]


@login_required
@require_http_methods(["GET", "POST"])
def product_create(request):
    form = ProductForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        product = form.save()
        messages.success(request, f"Item “{product.display_name}” saved.")
        if "save_and_new" in request.POST:
            return redirect("catalog:product_create")
        return redirect("catalog:product_list")
    return render(request, "catalog/product_form.html", {"form": form, "product": None})


@login_required
@require_http_methods(["GET", "POST"])
def product_edit(request, pk: int):
    product = get_object_or_404(Product, pk=pk)
    form = ProductForm(request.POST or None, instance=product)
    modal = request.GET.get("modal") == "1" or request.POST.get("modal") == "1"
    query = request.GET.get("q", request.POST.get("q", "")).strip()
    if request.method == "POST" and form.is_valid():
        product = form.save()
        messages.success(request, f"Item “{product.display_name}” updated.")
        return redirect("catalog:product_list")
    if modal:
        return render(
            request,
            "catalog/product_list.html",
            {
                **product_list_context(query),
                "active_modal": "edit",
                "edit_product": product,
                "edit_form": form,
            },
        )
    return render(
        request, "catalog/product_form.html", {"form": form, "product": product}
    )
