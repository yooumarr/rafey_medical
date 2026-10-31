# Rafey Medical

Shop management system for a retail pharmacy in India: customer billing, a
barcode-ready item master, batch/expiry stock, and a customer debt ledger.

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
* **Item master** — company, form, strength, tablets per strip, MRP per strip, reorder level.
* **Stock** — batch entry with expiry `MM/YYYY`, MRP per strip and distributor; in-stock,
  expiring-soon and expired views.
* **Orders and distributor bills** — track purchase orders, upload the distributor's PDF
  invoice, link it to an order if available, and review its bill lines against the delivered
  products. Readable PDF text is shown for reference; fields are not guessed or imported
  automatically. Stock is added only after the checked lines are explicitly confirmed.
  Invoice numbers are unique per distributor; uploaded PDFs are stored privately.
* **Batch barcode stickers** — print Code 128 labels for checked batches. Scanning a label
  at the counter selects that exact batch and its MRP. The starter print layout is 50 × 25 mm
  labels on A4 sheets and may need adjustment for the shop's printer or label stock.
* Dashboard with today/month sales, outstanding udhaar, reorder list and expiry warnings.

Debt ledger (phase 2):

* **Customers and history** — one page with a customer directory (people you add with
  **Add customer**, each row has an **Open** button) beside the history of accounts that
  still owe money. The search box filters both tables. On an account, **Edit customer**
  changes the name, phone or address.
* **Automatic** — completing a bill with a balance posts one debit (the unpaid amount)
  to that customer's account. Fully paid bills write nothing.
* **Add entry** — records an amount the customer owes outside a bill, with a date,
  a **Type** (**Medicine** or **General**, with Medicine preselected) and optional
  notes. The button sits in the account history table after the last entry; it
  opens an editable row right there with **Add** / **Cancel**, no page change.
  The Entries table shows date, type, balance and notes, with notes last.
* **Advance received** — some customers pay before buying and then keep taking medicines.
  Their account shows the amount held by the shop, with an **Edit** button to set it or
  reduce it as the advance is used. **Total Amount** is the debt on the account, while
  **Amount pending** shows the size of the advance-minus-debt difference: it is the credit
  left with the shop when the advance is larger, and otherwise the amount still to pay.
  The caption under each figure says which side it is on. **View details** breaks the
  total into **Medicine** and **General**, net of payments and voided bills.
* **Receive payment** — the account's main button opens a pop-up showing the cash still
  to collect after the advance is applied, plus the total amount split into Medicine and
  General. **Accept payment and print** records it and opens an A5 receipt with the same
  breakdown; **Accept payment without print** just records it. Ticking **Clear record
  (entries)** settles the account, wipes the history,
  uses up the advance, starts the record again from today and needs the logged-in user's
  password; wiped lines stay in the audit trail. When the advance already covers the
  balance, the pop-up offers **Clear record** without taking cash.
* **Statement** — printable A4 statement, still available from the account history header.
* **Entries and Account History** — the live ledger lines sit in an **Entries** card beside a
  permanent **Account History** list. Every bill for the customer appears there with its
  bill number, date, total and payment status when it was made (Paid, Part paid, On credit
  or Voided); the bill number links to the invoice. Every payment receipt appears too, with
  its receipt number, date and amount, and can be opened again; cleared receipts stay after
  **Clear record**, while a deleted payment's receipt is marked Voided. This list survives
  **Clear record**, so old bills and receipts can still be found after the account is reset.
* **Voiding a bill** adds a reversing credit on the account, so the debt disappears with
  the stock reversal; the original debit stays in history.
* **Corrections** — a manual entry can be edited or deleted if it was typed wrong. Every
  change is kept in an audit trail (who, when, old and new value). Bill lines are locked:
  void the bill instead.
* Balances are never stored: `SUM(debit) - SUM(credit)` per customer.

Not built yet: automatic extraction of bill-line fields, OCR for scanned PDFs, supplier
payments, tax/GST breakup, reports. The GST decision is delegated to the lawyer — sale
invoices have no tax columns yet.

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

Distributor invoice PDFs are kept in the ignored `private_uploads/` directory and served
only through the signed-in app. Include that directory in shop backups; it is separate
from public media files.

### Open it from your phone (same Wi-Fi)

```powershell
.\.venv\Scripts\python.exe manage.py runserver 0.0.0.0:8000
```

Find the laptop's address with `ipconfig` (IPv4 Address, e.g. `192.168.1.6`), then
open `http://192.168.1.6:8000` on the phone. Keep the laptop awake and on the same
Wi-Fi.

With `DJANGO_DEBUG=True` the server automatically allows the laptop's own LAN IP, so
there is nothing to configure. If Windows shows a firewall prompt the first time,
allow it for **Private networks** — without that the phone gets a timeout.

If you later use a fixed hostname or a different port, set it in `.env`:

```
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,shop.local,192.168.1.6
DJANGO_CSRF_TRUSTED_ORIGINS=http://192.168.1.6:8000
```

(Some Wi-Fi routers have "client isolation" enabled, which blocks phone-to-laptop
traffic entirely. If the browser times out but the firewall is open, check that
setting in the router.)

Demo data is realistic but disposable: delete `db.sqlite3` and re-run `migrate`
to start clean.

### Import the Indian pharmaceutical products dataset

The item master is seeded from the
[Kaggle Indian pharmaceutical products dataset](https://www.kaggle.com/datasets/rishgeeky/indian-pharmaceutical-products)
(≈254,000 marketed Indian products with listed MRP, pack size and manufacturer):

```powershell
# Offline copy (recommended). Put the CSV anywhere, e.g. data/:
.\.venv\Scripts\python.exe manage.py import_indian_pharma --file data\indian_pharmaceutical_products_clean.csv

# Or let kagglehub download it for you (needs one extra pip package):
.\.venv\Scripts\python.exe -m pip install kagglehub
.\.venv\Scripts\python.exe manage.py import_indian_pharma
```

Every product is imported as a real, active item with its catalogue ID and listed
pack size; the manufacturer comes from the dataset itself. Discontinued products
are skipped by default — add `--include-discontinued` to import them marked
inactive. Re-running the command is safe: rows already present are skipped, never
duplicated. `--dry-run` reports the counts without writing anything.

## Tests

```powershell
.\.venv\Scripts\python.exe manage.py test
```

Tests cover stock deduction, FEFO splitting, purchase-bill review and posting, exact-batch
barcode sales, insufficient-stock rollback, sequential numbering, void restoration,
immutable stock rows, and the append-only customer ledger.

## Layout

```
config/        settings, URLs
core/          shop settings, number series, dashboard, template filters
catalog/       Manufacturer, Product (the item master)
inventory/     Distributor, orders, purchase bills, batches, StockMovement
billing/       Customer, Invoice, InvoiceLine, billing services
ledger/        LedgerEntry (append-only debt book), advances, statements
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
* Stock rows are append-only. Ledger bill lines are written by billing and never edited;
  manual ledger entries can be added, corrected or deleted, and every change is recorded
  in an audit trail. The advance paid is a single editable figure on the customer.
* Never delete an invoice; void it.
* Product names/batch numbers/MRP are snapshotted onto invoice lines so old bills
  never change when the catalogue does.
