"""Small forms for the debt book."""

from __future__ import annotations

from django import forms

from billing.models import Customer

from .models import LedgerEntry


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
        existing = Customer.objects.filter(name__iexact=name).first()
        if existing and existing.ledger_account:
            raise forms.ValidationError(
                "This customer is already in the ledger — search for them above."
            )
        return name


DIRECTION_CHOICES = [
    ("debit", "They owe more"),
    ("credit", "They paid / write-off"),
]


class EntryEditForm(forms.Form):
    """Correct a payment or adjustment that was typed wrong."""

    entry_date = forms.DateField(
        label="Date",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    direction = forms.ChoiceField(label="Entry", choices=DIRECTION_CHOICES)
    amount = forms.DecimalField(
        label="Amount",
        max_digits=12,
        decimal_places=2,
        min_value=0.01,
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0.01", "placeholder": "0.00"}),
    )
    description = forms.CharField(
        label="What is it for?",
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Cash, UPI, old balance…"}),
    )

    def __init__(self, *args, entry=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.entry = entry
        is_adjustment = entry is not None and entry.kind == LedgerEntry.Kind.ADJUSTMENT
        if not is_adjustment:
            # A payment is always money received; the side is not a choice.
            self.fields.pop("direction")
        self.fields["description"].required = is_adjustment


class AdvanceForm(forms.Form):
    amount = forms.DecimalField(
        label="Advance received",
        max_digits=12,
        decimal_places=2,
        min_value=0,
        widget=forms.NumberInput(
            attrs={"step": "0.01", "min": "0", "placeholder": "0.00", "autofocus": True}
        ),
        help_text=(
            "Money the customer has already paid towards future purchases. "
            "Set it to 0 when nothing is left."
        ),
    )
