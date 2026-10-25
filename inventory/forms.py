"""Forms for receiving stock."""

from __future__ import annotations

from django import forms

from catalog.models import Product

from .models import parse_expiry


class StockEntryForm(forms.Form):
    """Quick purchase entry: creates or tops up a batch."""

    product = forms.ModelChoiceField(
        queryset=Product.objects.filter(is_active=True).select_related("manufacturer"),
        label="Item",
    )
    batch_no = forms.CharField(max_length=60, label="Batch no.")
    expiry = forms.CharField(
        max_length=7, label="Expiry (MM/YYYY)", help_text="As printed on the pack."
    )
    quantity = forms.IntegerField(min_value=1, label="Quantity")
    unit = forms.ChoiceField(
        choices=[("pack", "Pack"), ("strip", "Strip"), ("piece", "Piece")],
        initial="pack",
        label="Unit",
    )
    mrp = forms.DecimalField(
        min_value=0, max_digits=12, decimal_places=2, label="MRP per strip"
    )
    purchase_rate = forms.DecimalField(
        min_value=0,
        max_digits=12,
        decimal_places=2,
        required=False,
        label="Purchase rate per strip",
    )
    distributor = forms.CharField(max_length=120, required=False, label="Distributor")

    def __init__(self, *args, product=None, **kwargs):
        super().__init__(*args, **kwargs)
        if product is not None:
            self.fields["product"].initial = product
            self.fields["mrp"].initial = product.mrp
            self.fields["unit"].initial = product.unit_options()[0]["value"]
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "field-input")

    def clean_expiry(self):
        raw = self.cleaned_data["expiry"]
        try:
            return parse_expiry(raw)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean(self):
        data = super().clean()
        product = data.get("product")
        unit = data.get("unit")
        quantity = data.get("quantity")
        if product and unit and quantity:
            try:
                product.pieces_for(unit, quantity)
            except ValueError:
                self.add_error("unit", "This item does not come in that unit.")
        return data

    def pieces(self) -> int:
        return self.cleaned_data["product"].pieces_for(
            self.cleaned_data["unit"], self.cleaned_data["quantity"]
        )
