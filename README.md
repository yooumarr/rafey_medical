# Rafey Medical

Shop management system for a retail pharmacy in India: customer billing,
barcode-ready item master, batch/expiry stock, and a customer debt ledger.

Design decisions and the full data model live in
[docs/architecture.md](docs/architecture.md).

## Quick start (Windows)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py seed_demo
.\.venv\Scripts\python.exe manage.py createsuperuser
.\.venv\Scripts\python.exe manage.py runserver
```

Open http://127.0.0.1:8000 and sign in.

For phone access on the same Wi-Fi, run
```powershell
.\.venv\Scripts\python.exe manage.py runserver 0.0.0.0:8000
```
and open http://<laptop-ip>:8000 on the phone.

## Tests

```powershell
.\.venv\Scripts\python.exe manage.py test
```

## Layout

```
config/        settings, URLs
core/          shop settings, number series, dashboard
catalog/       Manufacturer, Product (item master)
inventory/     Distributor, orders, purchase bills, batches
billing/       Customer, Invoice, billing services
ledger/        LedgerEntry (debt book), advances
templates/     base layout, pages
static/        CSS, Alpine.js, counter JS
docs/          architecture decisions
```

## Conventions

* Money is Decimal; quantities are integer pieces.
* Stock rows and ledger entries are append-only.
* Never delete an invoice — void it.
* Production: set DATABASE_URL, DJANGO_DEBUG=False, DJANGO_SECRET_KEY.
