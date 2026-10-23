"""Views for the item master."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from .forms import ProductForm
from .models import Product


@login_required
def product_list(request):
    query = request.GET.get("q", "").strip()
    products = Product.objects.select_related("manufacturer").with_available()
    if query:
        products = products.filter(
            Q(name__icontains=query)
            | Q(code__icontains=query)
            | Q(strength__icontains=query)
            | Q(manufacturer__name__icontains=query)
        )
    products = products.order_by("name", "strength")[:100]
    return render(
        request,
        "catalog/product_list.html",
        {"products": products, "query": query, "total": len(products)},
    )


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
    if request.method == "POST" and form.is_valid():
        product = form.save()
        messages.success(request, f"Item “{product.display_name}” updated.")
        return redirect("catalog:product_list")
    return render(
        request, "catalog/product_form.html", {"form": form, "product": product}
    )
