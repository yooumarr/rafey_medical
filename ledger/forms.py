"""Small forms for the debt book."""

from __future__ import annotations

from django import forms
from django.utils import timezone

from billing.models import Customer


class CustomerForm(forms.ModelForm):
    class Meta:
        model = Customer
        fields = ["name", "phone", "address"]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "Full name", "autofocus": True}),
            "phone": forms.TextInput(attrs={"placeholder": "Mobile number (optional)"}),
            "address": forms.Textarea(attrs={"rows": 2, "placeholder": "Address (optional)"}),
        }

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if Customer.objects.filter(name__iexact=name).exists():
            raise forms.ValidationError(
                "A customer with this name already exists — search the ledger for them."
            )
        return name


class PaymentForm(forms.Form):
    amount = forms.DecimalField(
        label="Amount received",
        max_digits=12,
        decimal_places=2,
        min_value=0.01,
        widget=forms.NumberInput(
            attrs={"step": "0.01", "min": "0.01", "placeholder": "0.00", "autofocus": True}
        ),
    )
    paid_on = forms.DateField(
        label="Date",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    note = forms.CharField(
        label="Note",
        required=False,
        max_length=200,
        widget=forms.TextInput(attrs={"placeholder": "Cash, UPI, against which bill…"}),
    )

    def clean_paid_on(self):
        return self.cleaned_data.get("paid_on") or timezone.localdate()


class AdjustmentForm(forms.Form):
    DIRECTION_CHOICES = [
        ("debit", "They owe more (old balance)"),
        ("credit", "They paid earlier / write-off"),
    ]

    direction = forms.ChoiceField(label="Entry", choices=DIRECTION_CHOICES)
    amount = forms.DecimalField(
        label="Amount",
        max_digits=12,
        decimal_places=2,
        min_value=0.01,
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0.01", "placeholder": "0.00"}),
    )
    entry_date = forms.DateField(
        label="Date",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    note = forms.CharField(
        label="Reason",
        max_length=200,
        widget=forms.TextInput(attrs={"placeholder": "Opening balance from old notebook"}),
    )

    def clean_entry_date(self):
        return self.cleaned_data.get("entry_date") or timezone.localdate()
