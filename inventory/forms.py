"""Forms for receiving stock."""

from __future__ import annotations

from django import forms

from catalog.models import Product

from .bill_import import read_bill_meta
from .bill_scan import pdf_bill_meta
from .models import (
    Distributor,
    PurchaseBill,
    PurchaseBillLine,
    PurchaseOrder,
    parse_expiry,
)
from .pdf import extract_purchase_bill_text

ACCEPTED_FILE_TYPES = ",".join(
    (
        "application/pdf",
        "image/jpeg",
        "image/png",
        "text/csv",
        ".csv",
        ".xls",
        ".xlsx",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
)


class PurchaseOrderChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.order_number} · {obj.distributor.name} · {obj.get_status_display()}"


class DistributorForm(forms.ModelForm):
    class Meta:
        model = Distributor
        fields = ("name", "phone", "address")
        widgets = {
            "name": forms.TextInput(attrs={"class": "field-input"}),
            "phone": forms.TextInput(
                attrs={"class": "field-input", "inputmode": "tel"}
            ),
            "address": forms.Textarea(
                attrs={"class": "field-input", "rows": 3}
            ),
        }


class PurchaseOrderForm(forms.ModelForm):
    class Meta:
        model = PurchaseOrder
        fields = ("distributor", "expected_delivery_date", "notes")
        widgets = {
            "distributor": forms.Select(attrs={"class": "field-input"}),
            "expected_delivery_date": forms.DateInput(
                attrs={"class": "field-input", "type": "date"}
            ),
            "notes": forms.Textarea(
                attrs={"class": "field-input", "rows": 3}
            ),
        }


class PurchaseOrderLineForm(forms.Form):
    product = forms.ModelChoiceField(
        queryset=Product.objects.filter(is_active=True).order_by("name", "strength"),
        label="Item",
    )
    quantity = forms.IntegerField(min_value=1)
    unit = forms.ChoiceField(
        choices=(("unit", "Unit"), ("strip", "Strip"), ("piece", "Piece"))
    )
    unit_cost = forms.DecimalField(
        min_value=0,
        max_digits=12,
        decimal_places=2,
        label="Cost per unit",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "field-input")

    def clean(self):
        data = super().clean()
        product = data.get("product")
        quantity = data.get("quantity")
        unit = data.get("unit")
        if product and quantity and unit:
            try:
                product.pieces_for(unit, quantity)
            except ValueError:
                self.add_error("unit", "This item does not come in that unit.")
        return data


class PurchaseOrderReceiveForm(forms.Form):
    quantity = forms.IntegerField(min_value=1, label="Received now")

    def __init__(self, *args, remaining_quantity: int, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["quantity"].widget.attrs.update(
            {
                "class": "field-input",
                "max": remaining_quantity,
                "placeholder": str(remaining_quantity),
            }
        )


class StockEntryForm(forms.Form):
    """Quick purchase entry: creates or tops up a batch."""

    product = forms.ModelChoiceField(
        queryset=Product.objects.filter(is_active=True).select_related("manufacturer"),
        label="Item",
    )
    bill_invoice = forms.CharField(
        max_length=80,
        required=True,
        label="Bill invoice",
        help_text=(
            "Invoice number printed on the distributor bill. The entry is "
            "added as a line on that bill's list."
        ),
    )
    batch_no = forms.CharField(max_length=60, label="Batch no.")
    expiry = forms.CharField(
        max_length=7, label="Expiry (MM/YYYY)", help_text="As printed on the pack."
    )
    quantity = forms.IntegerField(min_value=1, label="Quantity")
    unit = forms.ChoiceField(
        choices=[("unit", "Unit"), ("strip", "Strip"), ("piece", "Piece")],
        initial="unit",
        label="Unit",
    )
    mrp = forms.DecimalField(
        min_value=0, max_digits=12, decimal_places=2, label="MRP"
    )
    purchase_rate = forms.DecimalField(
        min_value=0,
        max_digits=12,
        decimal_places=2,
        required=False,
        label="Purchase rate",
    )

    def __init__(self, *args, product=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.bill = None
        if product is not None:
            self.fields["product"].initial = product
            self.fields["mrp"].initial = product.mrp
            self.fields["unit"].initial = product.unit_options()[0]["value"]
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "field-input")

    def clean_bill_invoice(self):
        """The invoice must exist as a draft bill on the bills page."""
        raw = " ".join((self.cleaned_data.get("bill_invoice") or "").split())
        if not raw:
            raise forms.ValidationError(
                "Enter the invoice number printed on the distributor bill."
            )
        normalized = raw.upper()
        bills = (
            PurchaseBill.objects.select_related("distributor")
            .filter(invoice_number__iexact=normalized)
            .order_by("-created_at")
        )
        if not bills:
            raise forms.ValidationError(
                "No bill with this invoice number is recorded yet. Add it first "
                "on the Bills / receive page, then enter the stock here."
            )
        bill = bills.first()
        self.bill = bill
        return normalized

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


class PurchaseBillCreateForm(forms.ModelForm):
    order = PurchaseOrderChoiceField(
        queryset=PurchaseOrder.objects.select_related("distributor").order_by(
            "-created_at"
        ),
        required=False,
        label="Related purchase order",
    )

    class Meta:
        model = PurchaseBill
        fields = (
            "distributor",
            "order",
            "invoice_number",
            "invoice_date",
            "pdf",
            "notes",
        )
        widgets = {
            "distributor": forms.Select(attrs={"class": "field-input"}),
            "order": forms.Select(attrs={"class": "field-input"}),
            "invoice_number": forms.TextInput(attrs={"class": "field-input"}),
            "invoice_date": forms.DateInput(
                attrs={"class": "field-input", "type": "date"}
            ),
            "notes": forms.Textarea(attrs={"class": "field-input", "rows": 3}),
        }

    def __init__(self, *args, initial_order=None, **kwargs):
        super().__init__(*args, **kwargs)
        pdf_field = self.fields["pdf"]
        pdf_field.required = False
        pdf_field.label = "Bill file (PDF, photo, CSV or Excel)"
        pdf_field.help_text = (
            "Optional now; you can attach or replace the file from the bill page."
        )
        pdf_field.widget = forms.ClearableFileInput(
            attrs={
                "class": "field-input",
                "accept": ACCEPTED_FILE_TYPES,
            }
        )
        # A CSV/Excel file carries the invoice number and date itself.
        self.fields["invoice_number"].required = False
        self.extracted_text = ""
        if initial_order:
            self.initial["distributor"] = initial_order.distributor_id
            self.initial["order"] = initial_order.pk
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "field-input")

    def clean_invoice_number(self):
        invoice_number = " ".join(self.cleaned_data["invoice_number"].split()).upper()
        return invoice_number

    def clean_pdf(self):
        uploaded_file = self.cleaned_data["pdf"]
        if not uploaded_file:
            self.extracted_text = ""
            return uploaded_file
        try:
            self.extracted_text = extract_purchase_bill_text(uploaded_file)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return uploaded_file

    def clean(self):
        data = super().clean()
        distributor = data.get("distributor")
        order = data.get("order")
        invoice_number = data.get("invoice_number")
        invoice_date = data.get("invoice_date")
        uploaded_file = data.get("pdf")
        if (not invoice_number or not invoice_date) and uploaded_file:
            try:
                name_lower = uploaded_file.name.lower()
                if name_lower.endswith(".pdf"):
                    meta = pdf_bill_meta(uploaded_file)
                elif name_lower.endswith((".jpg", ".jpeg", ".png")):
                    # Photos carry no text layer: OCR reads the bill header.
                    try:
                        from .ocr import OcrNotAvailable, ocr_bill_meta

                        meta = ocr_bill_meta(uploaded_file)
                    except OcrNotAvailable:
                        meta = {}
                else:
                    meta = read_bill_meta(uploaded_file)
            except ValueError:
                meta = {}
            if not invoice_number and meta.get("invoice_number"):
                data["invoice_number"] = invoice_number = meta["invoice_number"]
            if not invoice_date and meta.get("invoice_date"):
                data["invoice_date"] = invoice_date = meta["invoice_date"]
        if not invoice_number:
            self.add_error(
                "invoice_number",
                "Enter the invoice number from the bill, or upload its CSV/Excel file.",
            )
        if distributor and order and order.distributor_id != distributor.pk:
            self.add_error("order", "Choose an order from the selected distributor.")
        if distributor and invoice_number and PurchaseBill.objects.filter(
            distributor=distributor,
            invoice_number=invoice_number,
        ).exists():
            self.add_error(
                "invoice_number",
                "This distributor's invoice number has already been recorded.",
            )
        return data


class PurchaseBillFileForm(forms.ModelForm):
    """Attach or replace the distributor's bill file on a draft bill."""

    class Meta:
        model = PurchaseBill
        fields = ("pdf",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        pdf_field = self.fields["pdf"]
        pdf_field.widget = forms.ClearableFileInput(
            attrs={
                "class": "field-input",
                "accept": ACCEPTED_FILE_TYPES,
            }
        )

    def clean_pdf(self):
        uploaded_file = self.cleaned_data["pdf"]
        if not uploaded_file:
            self.extracted_text = ""
            return uploaded_file
        try:
            self.extracted_text = extract_purchase_bill_text(uploaded_file)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return uploaded_file


class PurchaseBillLineForm(forms.ModelForm):
    quantity = forms.IntegerField(min_value=1, label="Quantity")
    purchase_rate = forms.DecimalField(
        min_value=0,
        max_digits=12,
        decimal_places=2,
        label="Purchase rate per bill unit",
    )
    mrp = forms.DecimalField(
        min_value=0,
        max_digits=12,
        decimal_places=2,
        label="MRP per strip / item",
    )
    expiry = forms.CharField(
        max_length=7,
        label="Expiry (MM/YYYY)",
        help_text="As printed on the pack.",
    )

    class Meta:
        model = PurchaseBillLine
        fields = (
            "product",
            "batch_no",
            "quantity",
            "unit",
            "purchase_rate",
            "mrp",
            "notes",
        )
        widgets = {
            "product": forms.Select(attrs={"class": "field-input"}),
            "batch_no": forms.TextInput(attrs={"class": "field-input"}),
            "quantity": forms.NumberInput(attrs={"class": "field-input", "min": 1}),
            "unit": forms.Select(attrs={"class": "field-input"}),
            "purchase_rate": forms.NumberInput(
                attrs={"class": "field-input", "min": 0, "step": "0.01"}
            ),
            "mrp": forms.NumberInput(
                attrs={"class": "field-input", "min": 0, "step": "0.01"}
            ),
            "notes": forms.TextInput(attrs={"class": "field-input"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(
            is_active=True
        ).select_related("manufacturer")
        if self.instance and self.instance.pk:
            self.initial["expiry"] = self.instance.expiry_date.strftime("%m/%Y")
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "field-input")

    def clean_expiry(self):
        try:
            return parse_expiry(self.cleaned_data["expiry"])
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean(self):
        data = super().clean()
        product = data.get("product")
        quantity = data.get("quantity")
        unit = data.get("unit")
        if product and quantity and unit:
            try:
                product.pieces_for(unit, quantity)
            except ValueError:
                self.add_error("unit", "This item does not come in that unit.")
        return data
