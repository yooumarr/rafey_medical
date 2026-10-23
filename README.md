# Rafey Medical

Shop management system for a retail pharmacy in India: customer billing, a
barcode-ready item master, batch/expiry stock, and (next) a party debt ledger.

Design decisions and the full data model live in
[`docs/architecture.md`](docs/architecture.md). Read §5 before changing models —
the "ledger, not balance" and "stock is a movement log" rules explain most of the code.

## What works today

Billing module (phase 1):

* **Counter screen** — search by name/code, barcode-scanner friendly (scanner types
  into the search box), sells by **pack / strip / piece**, live totals, optional
  customer name and phone, per-line discount and price override.
* **Stock deduction on completion** — completing a sale deducts stock FEFO
  (first-expiry-first-out), splitting a line across batches when needed. Printing is
  separate: "Complete & print" and "Complete without print" both deduct stock;
  reprinting never deducts twice.
* **Every sale is recorded**, printed or not. Invoice numbers are sequential per
  financial year (`INV-2026-27-0001`).
* **Bill page** — A5 print layout with shop header, batch/expiry per line, amount in
  words, paid/balance. Voiding restores the stock and keeps the invoice number.
* **Item master** — company, form, strength, pack size, MRP, reorder level.
* **Stock** — batch entry with expiry `MM/YYYY`, MRP and distributor; in-stock,
  expiring-soon and expired views.
* Dashboard with today/month sales, reorder list and expiry warnings.

Not built yet: debt ledger, purchase orders, barcode stickers, tax/GST breakup,
reports. The GST decision is delegated to the lawyer — invoice has no tax columns yet.

## Quick start (Windows)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py seed_demo          # demo items + batches
.\.venv\Scripts\python.exe manage.py createsuperuser    # your login

.\.venv\Scripts\python.exe manage.py runserver
```

Open http://127.0.0.1:8000 and sign in.

Demo data is realistic but disposable: delete `db.sqlite3` and re-run `migrate`
to start clean.

## Tests

```powershell
.\.venv\Scripts\python.exe manage.py test
```

17 tests cover the rules that must never break: stock deduction, FEFO splitting,
insufficient stock rollback, sequential numbering, no double-deduction on reprint,
void restoring stock, expired batches being unsellable, and immutable stock rows.

## Layout

```
config/        settings, URLs
core/          shop settings, number series, dashboard, template filters
catalog/       Manufacturer, Product (the item master)
inventory/     Batch, StockMovement, stock services
billing/       Customer, Invoice, InvoiceLine, billing services
templates/     base layout (left nav + centred brand), pages
static/        hand-written CSS, Alpine.js (vendored), counter JS
docs/          architecture and data-model decisions
```

Business rules live in each app's `services.py`; views stay thin.

## Database

Development uses SQLite (`db.sqlite3`) so it runs with no setup. The shop server
should use PostgreSQL — set one environment variable and nothing else changes:

```
DATABASE_URL=postgres://rafey:password@localhost:5432/rafey_medical
```

Copy `.env.example` for the full list. Production also needs:

```powershell
$env:DJANGO_DEBUG="False"
$env:DJANGO_SECRET_KEY="<long random string>"   # refused to start without it
.\.venv\Scripts\python.exe manage.py collectstatic --noinput
```

`manage.py check --deploy` reports four warnings (HSTS, SSL redirect, secure
cookies). Those are expected for an HTTP-only LAN server; ignore them until the app
is exposed over HTTPS through a reverse proxy, then enable the matching settings.

Note: SQLite ignores `SELECT ... FOR UPDATE`. Two cashiers billing the exact same
batch at the same instant is safe on PostgreSQL but not on SQLite — move to Postgres
before running two counters at once.

## Code quality

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m ruff check .
```

## Conventions

* Money is `Decimal` (`NUMERIC(12,2)`); quantities are integer **pieces**.
* Stock rows and ledger rows are append-only. Corrections are reversing entries.
* Never delete an invoice; void it.
* Product names/batch numbers/MRP are snapshotted onto invoice lines so old bills
  never change when the catalogue does.
