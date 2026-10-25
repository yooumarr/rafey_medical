"""Forms for the item master."""

from __future__ import annotations

from django import forms

from .models import Manufacturer, Product


class ProductForm(forms.ModelForm):
    # "Company" is a free-text field in the shop's language, resolved to a
    # Manufacturer row on save.
    company = forms.CharField(
        max_length=120,
        label="Company",
        help_text="Manufacturer name, e.g. Cipla, Mankind.",
    )

    class Meta:
        model = Product
        fields = [
            "name",
            "form",
            "strength",
            "pieces_per_strip",
            "strips_per_pack",
            "mrp",
            "reorder_level",
            "schedule",
            "is_active",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"autofocus": True}),
            "strength": forms.TextInput(
                attrs={"placeholder": "500 mg"}
            ),
        }
        help_texts = {
            "mrp": "Price printed on one strip (one bottle or tube for liquids).",
            "pieces_per_strip": "Tablets in one strip. Use 1 for syrups, bottles, tubes.",
            "strips_per_pack": "Strips in a full box. Use 1 if you buy only strips.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["company"].initial = self.instance.manufacturer.name
        for field in self.fields.values():
            css = "field-input"
            if isinstance(field.widget, forms.CheckboxInput):
                css = "field-checkbox"
            field.widget.attrs.setdefault("class", css)

    def clean_pieces_per_strip(self):
        value = self.cleaned_data["pieces_per_strip"]
        if not value or value < 1:
            raise forms.ValidationError("Must be at least 1.")
        return value

    def clean_strips_per_pack(self):
        value = self.cleaned_data["strips_per_pack"]
        if not value or value < 1:
            raise forms.ValidationError("Must be at least 1.")
        return value

    def save(self, commit: bool = True) -> Product:
        product = super().save(commit=False)
        name = self.cleaned_data["company"].strip()
        manufacturer, _ = Manufacturer.objects.get_or_create(name=name)
        product.manufacturer = manufacturer
        if commit:
            product.save()
            self.save_m2m()
        return product
