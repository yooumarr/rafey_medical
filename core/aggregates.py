"""Aggregate helpers.

``Coalesce(Sum(money_field), 0)`` fails because the literal is an integer;
these expressions keep the decimal type so totals never turn into ints.
"""

from __future__ import annotations

from decimal import Decimal

from django.db.models import DecimalField, Value

ZERO_MONEY = Value(Decimal("0.00"), output_field=DecimalField(max_digits=12, decimal_places=2))
