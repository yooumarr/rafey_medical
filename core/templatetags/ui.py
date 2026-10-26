"""Template filters for money and quantities."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django import template
from django.conf import settings

register = template.Library()


def _indian_group(digits: str) -> str:
    """Group digits the Indian way: 12,34,567."""
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


@register.filter
def money(value, symbol: bool = True) -> str:
    """Format a Decimal as ``₹1,23,456.50``."""
    try:
        amount = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return "—"
    negative = amount < 0
    amount = abs(amount)
    whole, _, frac = f"{amount:.2f}".partition(".")
    text = _indian_group(whole) + "." + frac
    if symbol:
        return f"{'-' if negative else ''}{settings.CURRENCY_SYMBOL}{text}"
    return f"{'-' if negative else ''}{text}"


@register.filter
def qty(value) -> str:
    """Quantities are whole pieces; show them without a decimal point."""
    try:
        number = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return "0"
    if number == number.to_integral_value():
        return f"{int(number):,}"
    return f"{number:,.2f}"


@register.filter
def multiply(value, arg):
    try:
        return Decimal(value) * Decimal(arg)
    except (InvalidOperation, TypeError, ValueError):
        return 0


@register.filter
def stock(pieces, product) -> str:
    """Pieces rendered the way the shop counts stock: strips plus loose pieces."""
    if product is None:
        return f"{pieces} pcs"
    return product.stock_label(pieces)


_ONES = [
    "", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine",
    "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen",
    "Seventeen", "Eighteen", "Nineteen",
]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy",
         "Eighty", "Ninety"]


def _below_hundred(number: int) -> str:
    if number < 20:
        return _ONES[number]
    tens, ones = divmod(number, 10)
    return _TENS[tens] + (f" {_ONES[ones]}" if ones else "")


def _below_thousand(number: int) -> str:
    hundreds, rest = divmod(number, 100)
    parts = []
    if hundreds:
        parts.append(f"{_ONES[hundreds]} Hundred")
    if rest:
        parts.append(_below_hundred(rest))
    return " ".join(parts)


def _indian_words(number: int) -> str:
    if number == 0:
        return "Zero"
    crore, number = divmod(number, 10_000_000)
    lakh, number = divmod(number, 100_000)
    thousand, number = divmod(number, 1000)
    parts = []
    if crore:
        parts.append(f"{_indian_words(crore)} Crore")
    if lakh:
        parts.append(f"{_below_thousand(lakh)} Lakh")
    if thousand:
        parts.append(f"{_below_thousand(thousand)} Thousand")
    if number:
        parts.append(_below_thousand(number))
    return " ".join(parts)


@register.filter
def in_words(value) -> str:
    """Amount in words using the Indian numbering system."""
    try:
        amount = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return ""
    rupees = int(amount)
    paise = int((amount - rupees) * 100 + Decimal("0.5"))
    text = f"{_indian_words(rupees)} Rupees"
    if paise:
        text += f" and {_indian_words(paise)} Paise"
    return f"{text} Only"


@register.filter
def sub(value, arg):
    try:
        return Decimal(value) - Decimal(arg)
    except (InvalidOperation, TypeError, ValueError):
        return 0
