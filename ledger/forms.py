"""Small forms for the debt book."""

from __future__ import annotations

from django import forms
from django.utils import timezone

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
        others = Customer.objects.filter(name__iexact=name)
        if self.instance.pk:
            others = others.exclude(pk=self.instance.pk)
        existing = others.first()
        if existing and existing.ledger_account:
            raise forms.ValidationError(
                "This customer is already in the ledger — search for them above."
            )
        if existing and self.instance.pk:
            raise forms.ValidationError("Another customer already has this name.")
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
    entry_type = forms.ChoiceField(
        label="Type",
        choices=LedgerEntry.Type.choices,
        required=False,
    )
    amount = forms.DecimalField(
        label="Amount",
        max_digits=12,
        decimal_places=2,
        min_value=0.01,
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0.01", "placeholder": "0.00"}),
    )
    description = forms.CharField(
        label="Notes",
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
            self.fields["entry_type"].initial = entry.entry_type
            self.fields["entry_type"].disabled = True
        else:
            self.fields["entry_type"].initial = entry.entry_type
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


class EntryCreateForm(forms.Form):
    """An amount the customer owes that did not come from a bill."""

    entry_date = forms.DateField(
        label="Date",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    entry_type = forms.ChoiceField(
        label="Type",
        choices=LedgerEntry.Type.choices,
        required=False,
        initial=LedgerEntry.Type.MEDICINE,
    )
    amount = forms.DecimalField(
        label="Amount they owe",
        max_digits=12,
        decimal_places=2,
        min_value=0.01,
        widget=forms.NumberInput(
            attrs={
                "step": "0.01",
                "min": "0.01",
                "placeholder": "0.00",
                "x-ref": "entryAmount",
            }
        ),
    )
    note = forms.CharField(
        label="Notes",
        max_length=200,
        required=False,
        widget=forms.TextInput(
            attrs={
                "placeholder": "Add Notes",
                "size": 16,
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The inputs sit inside table cells, so they point at a form after the table.
        for field in self.fields.values():
            field.widget.attrs["form"] = "entry-create-form"

    def clean_entry_date(self):
        return self.cleaned_data.get("entry_date") or timezone.localdate()

    def clean_entry_type(self):
        return self.cleaned_data.get("entry_type") or LedgerEntry.Type.MEDICINE

    def clean_note(self):
        return self.cleaned_data["note"].strip()


class ReceivePaymentForm(forms.Form):
    """Take the whole outstanding balance, optionally wiping the account."""

    clear_record = forms.BooleanField(
        label="Clear record (entries)",
        required=False,
        widget=forms.CheckboxInput(attrs={"x-model": "clearRecord"}),
    )
    password = forms.CharField(
        label="Your password",
        required=False,
        widget=forms.PasswordInput(
            attrs={
                "autocomplete": "current-password",
                "placeholder": "Your login password",
                "x-bind:required": "clearRecord",
            }
        ),
    )

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean(self):
        data = super().clean()
        if data.get("clear_record"):
            password = data.get("password") or ""
            if not password:
                self.add_error("password", "Enter your password to clear the record.")
            elif self.user is None or not self.user.check_password(password):
                self.add_error("password", "That password is not correct.")
        return data
