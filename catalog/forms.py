"""Forms for the item master."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from django import forms

from .models import (
    DEFAULT_FORM_KEYWORDS,
    FormKeywordRule,
    Manufacturer,
    Product,
    normalize_form_keywords,
)

STRIP_FORMS = {Product.Form.TABLET, Product.Form.CAPSULE}
#: size input's unit of measure per form (bottle sizes, tube weights...).
SIZE_UNITS: dict[str, str] = {
    Product.Form.SYRUP: "Ml",
    Product.Form.SUSPENSION: "Ml",
    Product.Form.DROPS: "Ml",
    Product.Form.INJECTION: "Ml",
    Product.Form.INHALER: "Mdi",
    Product.Form.CREAM: "Gm",
    Product.Form.OINTMENT: "Gm",
    Product.Form.POWDER: "Gm",
}


class ProductForm(forms.ModelForm):
    # "Company" is a free-text field in the shop's language, resolved to a
    # Manufacturer row on save.
    company = forms.CharField(
        max_length=120,
        label="Company",
        help_text="Manufacturer name, e.g. Cipla, Mankind.",
    )
    size_value = forms.DecimalField(
        label="Size",
        min_value=0,
        max_digits=10,
        decimal_places=2,
        required=False,
        widget=forms.NumberInput(attrs={"step": "1", "min": "0", "inputmode": "decimal"}),
        help_text=(
            "Pack size as printed. The unit follows the form — Ml for "
            "liquids, Gm for creams and powders, Mdi for inhalers."
        ),
    )

    class Meta:
        model = Product
        fields = [
            "name",
            "form",
            "strength",
            "pieces_per_strip",
            "size_value",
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
            "form": forms.Select(
                attrs={"x-ref": "itemForm", "@change": "chosenForm = $event.target.value"}
            ),
        }
        help_texts = {
            "mrp": "Price printed on the strip (or on the bottle for liquids).",
            "pieces_per_strip": "Tablets in one strip.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["mrp"].label = "MRP"
        self.fields["pieces_per_strip"].label = "Pieces per strip"
        if self.instance.pk:
            self.fields["company"].initial = self.instance.manufacturer.name
            self.fields["size_value"].initial = _size_number(self.instance.size)
        for field in self.fields.values():
            css = "field-input"
            if isinstance(field.widget, forms.CheckboxInput):
                css = "field-checkbox"
            field.widget.attrs.setdefault("class", css)

    def clean_pieces_per_strip(self):
        value = self.cleaned_data["pieces_per_strip"]
        if value and value < 1:
            raise forms.ValidationError("Must be at least 1.")
        return value or 1

    def clean(self):
        data = super().clean()
        form = data.get("form") or Product.Form.TABLET
        data["size"] = ""
        if form in STRIP_FORMS:
            data["size"] = ""
            return data

        unit = SIZE_UNITS.get(form)
        if unit is None:
            # Other forms: one whole unit, no size input.
            data["size"] = ""
            data["pieces_per_strip"] = 1
            return data

        size_value = data.get("size_value")
        if size_value is None:
            self.add_error(
                "size_value",
                f"Enter the pack size in {unit} as printed on the pack.",
            )
            return data
        data["size"] = f"{_format_number(size_value)}{unit}" if size_value else ""
        data["pieces_per_strip"] = 1
        return data

    def save(self, commit: bool = True) -> Product:
        product = super().save(commit=False)
        product.size = self.cleaned_data.get("size", "")
        name = self.cleaned_data["company"].strip()
        manufacturer, _ = Manufacturer.objects.get_or_create(name=name)
        product.manufacturer = manufacturer
        if commit:
            product.save()
            self.save_m2m()
        return product


class FormKeywordSettingsForm(forms.Form):
    """Edit the configurable product-description keywords for every form."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        saved = dict(FormKeywordRule.objects.values_list("form", "keywords"))
        for form_value, form_label in Product.Form.choices:
            self.fields[f"keywords_{form_value}"] = forms.CharField(
                label=form_label,
                required=False,
                initial=saved.get(form_value, DEFAULT_FORM_KEYWORDS.get(form_value, "")),
                widget=forms.Textarea(
                    attrs={
                        "class": "field-input form-keyword-textarea",
                        "rows": 3,
                        "placeholder": "One keyword or phrase per line",
                        "spellcheck": "false",
                    }
                ),
                help_text="Enter one word or phrase per line. Matching is case-insensitive.",
            )

    def clean(self):
        cleaned = super().clean()
        owners: dict[str, str] = {}
        conflicts = []
        for form_value, form_label in Product.Form.choices:
            field_name = f"keywords_{form_value}"
            normalized = normalize_form_keywords(cleaned.get(field_name, ""))
            cleaned[field_name] = normalized
            for keyword in normalized.splitlines():
                key = keyword.casefold()
                if key in owners:
                    conflicts.append(
                        f'“{keyword}” is listed under both {owners[key]} and {form_label}.'
                    )
                else:
                    owners[key] = form_label
        if conflicts:
            raise forms.ValidationError(conflicts)
        return cleaned

    def save(self):
        if not self.is_valid():
            raise ValueError("Cannot save invalid form keyword settings.")
        for form_value, _label in Product.Form.choices:
            FormKeywordRule.objects.update_or_create(
                form=form_value,
                defaults={"keywords": self.cleaned_data[f"keywords_{form_value}"]},
            )


def _format_number(value: Decimal) -> str:
    """``100.00`` → ``100``, ``7.50`` → ``7.5`` (no trailing zeros)."""
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _size_number(size: str) -> str:
    """``100Ml`` → ``100``, for pre-filling the size input on edit."""
    match = re.match(r"^\s*([\d.]+)", size or "")
    if not match:
        return ""
    try:
        return _format_number(Decimal(match.group(1)))
    except (InvalidOperation, ValueError):
        return ""
