# Rafey Medical — Architecture & Tech Stack

Status: proposal v2 — tax regime, selling units and shop count resolved
Scope: **one shop**, 3–4 users, LAN-first, print-heavy, **India GST**, sold in
pieces / strips / full packs.

**Implementation status:** billing, item/stock screens, customer debt ledger, purchase
orders, distributor bill intake, and batch barcode stickers are implemented — see
`README.md`. Distributor PDFs are retained privately; extracted text is reference-only
and bill lines are entered/checked before posting stock. Automated bill-line extraction
and OCR remain future work. GST is handled by the shop's lawyer, so invoices currently
carry no tax columns; §5.7 stays as the reference when that changes.

---

## 1. Guiding principles

1. **Every sale is recorded, whether or not a bill is printed.** The printed bill is a
   *view* of the sale, not the sale itself. See §7.4 for why this is non-negotiable.
2. **Money and stock are append-only ledgers, never editable balances.** A balance is
   `SUM(entries)`. Corrections are *reversing entries*, never `UPDATE`s. This makes the
   debt history auditable and turns the notebook-plus-calculator workflow into a query.
3. **No internet, no problem.** Billing must work when the connection is down. The
   server lives in the shop on the LAN.
4. **Boring tech, few moving parts.** One deployable, one database, one UI. You are the
   only maintainer.
5. **Optimize for the counter.** Big touch targets, keyboard/scanner-first input, no
   modal mazes. Staff should need zero training.

---

## 2. Recommended stack

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.12 | Your strongest skill; best library ecosystem for barcode/PDF/ESC-POS |
| Framework | **Django 5.x (monolith)** | Auth, permissions, migrations, admin, forms, ORM, transactions — all free. Fewest lines you must maintain alone |
| UI | Django templates + **Alpine.js + hand-written CSS** (design tokens in `static/css/app.css`) | Server-rendered = no API/CORS/token plumbing, instant on LAN, barcode scanner is just an `<input>`. No build step, no node_modules on the shop PC. Tailwind can be added later if the UI grows |
| DB | **PostgreSQL 16** | `NUMERIC` money, real transactions, `SELECT … FOR UPDATE`, partial indexes, reliable dumps |
| Background jobs | **Huey** (SQLite/Postgres-backed) or Django-Q2 | Nightly backups, expiry alerts, label batches |
| Barcode/labels | `python-barcode` (Code128), `treepoem`/`zint` (GS1-128/DataMatrix), `reportlab` for sheet layouts, raw **ZPL** for the thermal printer | Standards-correct output + direct printer control |
| Bill PDF | `WeasyPrint` (HTML/CSS → A5 PDF) | You already know HTML/CSS; templates are editable without touching layout code |
| Receipt printing | `python-escpos` (80 mm thermal) | Works with any ESC/POS printer |
| Tests | `pytest` + `pytest-django` + `factory_boy` | Ledger/stock invariants are exactly what unit tests are for |
| Deploy | **Docker Compose** on an Ubuntu mini PC (Postgres + app + Caddy), or bare systemd if you prefer | Reproducible; survives you being away |
| Admin/back office | Django Admin, lightly themed | Free CRUD for catalog, batches, parties on day one |

### Why Django over FastAPI here
You'd rebuild auth, admin, permissions, migrations and form validation with FastAPI.
Django gives them and you can still expose a DRF API later (`/api/`) if you ever want a
mobile app — the models don't change. Microservices, Kubernetes, and a separate SPA are
all wrong at this scale: they multiply failure modes without buying anything.

### When to switch to SPA (React/DRF)
Only if the counter UI genuinely needs offline PWA mode or you ship a mobile app. Keep
that door open by putting all logic in `services.py`, not in views/templates.

---

## 3. Deployment topology

```
        [ Counter PC / tablet ]   [ Owner's laptop ]   [ Phone ]
                    \                   |                /
                     \                  |               /
                      +------- LAN switch (no internet needed) -------+
                                          |
                              +-----------+-----------+
                              |  Ubuntu mini PC       |
                              |  - Caddy (HTTP)       |
                              |  - Django (gunicorn)  |
                              |  - PostgreSQL 16      |
                              +-----------+-----------+
                                          |
                              USB thermal/label printers,
                              2D scanner (USB HID), UPS
                                          |
                                  nightly pg_dump
                                          |
                          rotating USB drive + encrypted offsite (B2/S3)
```

* **Never expose Postgres.** App and DB on the same host, DB bound to localhost.
* **Remote access**, if ever needed: Tailscale, not port-forwarding.
* **Hardware**: i5/16 GB/512 GB SSD mini PC, a real UPS (power cuts mid-transaction are
  a data-integrity issue, not an inconvenience), 80 mm ESC/POS receipt printer,
  TSC TE244 / Zebra ZD230 203 dpi label printer, USB 2D barcode scanner.
* **One click for staff**: a desktop shortcut to `http://shop.local/`, services on
  `systemd` with `Restart=always`. Staff never see a terminal.

---

## 4. Project layout

```
config/                 settings, urls, wsgi/asgi
core/                   Money, Quantity, NumberSeries, audit base models, permissions
apps/
  catalog/              Manufacturer, Distributor, Product, Category/Form, tax rates
  inventory/            Batch, StockMovement, expiry & reorder logic
  purchasing/           PurchaseOrder, GoodsReceipt (agency orders)
  sales/                Invoice, InvoiceLine, Payment, returns
  ledger/               Party, LedgerEntry, settlements, statements  ← the "Debt DB"
  printing/             label templates, ZPL, bill PDF, ESC/POS, print jobs log
  reporting/            dashboards, aging, expiry, fast-movers, day-close
docs/
```

Rules: dependencies point *downward* only (`sales → inventory → catalog`). Cross-module
writes go through `services.py` inside `transaction.atomic()`. No business logic in
templates or views.

---

## 5. Domain model

### 5.1 Corrections to the sketch in the brief

Your draft had four problems worth fixing before any code exists:

| Draft | Problem | Fix |
|---|---|---|
| `Name (fk)` in Stock | FKs by name; a rename or duplicate name breaks data | Surrogate `id` PK, `name` with a unique constraint |
| `Stock` holds name+company+distributor+batch+expiry+MRP | Mixes *product* (slow-changing) with *batch* (per delivery) | Split `Product` ↔ `Batch` |
| `stock in pieces` only | Loose sales, strips vs boxes, and pack-size conversions are the #1 source of stock errors | Store integer **pieces** as the base unit; keep `pack_size` on `Product`; convert at the edges |
| No tax fields on the bill | An Indian GST invoice needs HSN, rate, CGST/SGST breakup, GSTIN and drug-licence numbers | See §5.7 |

Also: money as `NUMERIC(12,2)` (never `float`); timestamps timezone-aware (`UTC` stored);
**no hard deletes** — `voided_at` + `void_reason` + `django-simple-history` for audit.

### 5.2 Catalog

`Manufacturer(id, name UNIQUE)` · `Distributor(id, name UNIQUE, phone, address, tax_id,
credit_days)` · `ProductType` (tablet, capsule, syrup, injection, ointment, drops, …)

`Product(id, code UNIQUE, name, manufacturer FK, form, strength, gtin UNIQUE NULL,
pieces_per_strip, strips_per_pack, allow_loose, hsn_code, gst_rate,
reorder_level, is_active)`

`code` is your internal short SKU (`AMX500-T10`). `gtin` is the manufacturer's printed
barcode, if you want to scan straight from the pack.

**Three unit levels, one base unit.** Stock is counted only in **pieces** wherever the
product is divisible (tablet, capsule); everything else (syrup, ointment, drops,
injection) is `pieces_per_strip = 1, strips_per_pack = 1` and effectively sells as a
pack. Loose sale is therefore not a special case in the stock model:

```
1 pack = strips_per_pack × pieces_per_strip pieces      (e.g. 10 strips × 10 tabs = 100)
on_hand(product) = SUM(on_hand(batch))  in pieces
```

`allow_loose` is per product: blister-packed tablets yes, a sealed syrup bottle no.
Selling 3 tablets out of a strip is one `SALE` movement of −3 pieces plus, if the strip
was broken, an `ADJUSTMENT` recording the opened strip — never two competing counters.

### 5.3 Inventory

`Batch(id, product FK, batch_no, mfg_date, expiry_date, mrp, purchase_rate,
distributor FK, internal_code UNIQUE, received_at)`
UNIQUE `(product, batch_no, expiry_date)`.

`StockMovement(id, batch FK, qty_delta INT, reason, ref_type, ref_id, note,
created_by, created_at)` — **immutable**.

```
reason ∈ {GRN, SALE, SALE_RETURN, PURCHASE_RETURN, ADJUSTMENT,
          EXPIRED_WRITE_OFF, DAMAGE, OPENING_BALANCE}

on_hand(batch) = SUM(qty_delta)
```

Rules enforced in `inventory/services.py`:
* allocating a sale locks the batch (`select_for_update`) and refuses to go negative;
* `expiry_date` stores **first of month**, treated as **end of month** for FEFO/expiry
  alerts (medicine "exp 08/2027" is usable through 31 Aug 2027);
* dispensing suggestions order by `expiry_date` (FEFO), not by receipt date;
* expired stock is hidden from billing by a query filter, not deletion.

### 5.4 Purchasing (the agency order)

`PurchaseOrder(id, number, distributor FK, status, expected_on, note, totals)`
`PurchaseOrderLine(id, po FK, product FK, qty_packs, qty_pieces, rate, mrp_expected)`
`GoodsReceipt(id, po FK NULL, distributor FK, supplier_invoice_no, received_on)`
`GoodsReceiptLine(id, grn FK, product FK, batch_no, mfg_date, expiry_date, mrp,
purchase_rate, qty_pieces)`

Posting a GRN (one transaction): create `Batch` → `StockMovement(GRN)` →
`LedgerEntry(credit → distributor)` → update `purchase_rate` history. Order suggestions
come from `reorder_level`, 90-day sales velocity, and expiring stock.

The PO prints as a PDF **and** as copy-paste WhatsApp text — that is how the order
actually reaches the agency.

### 5.5 Sales

`Invoice(id, number UNIQUE, fy, customer FK NULL, customer_name, phone, address,
customer_gstin NULL, prescriber_name NULL, issued_at, gross_total, discount,
taxable_total, cgst_total, sgst_total, igst_total, round_off, total, status,
void_reason, created_by)`

`InvoiceLine(id, invoice FK, batch FK, product_snapshot, pack_snapshot,
sold_unit ∈ {piece, strip, pack}, units_sold, qty_pieces, mrp_incl_tax,
unit_price_incl_tax, discount, gst_rate, taxable_value, cgst, sgst, line_total)`

* `status ∈ {draft, final, void}`. Only `final` counts in reports.
* `number` from a fiscal-year `NumberSeries` row locked with `select_for_update`, so two
  counters can never issue the same invoice number.
* `bill_printed`/`copy_count` tracked per print — printing is an event, not a state.
* Snapshot the product name/strength/MRP on the line: prices and names change, old
  invoices must not silently rewrite themselves.
* `sold_unit` + `units_sold` is what the customer sees ("2 strips"); `qty_pieces` is what
  stock moves by. Both live on the line so the receipt and the ledger can never disagree.
* A line always references exactly one `Batch` — a sale that spans two batches is two
  lines, because expiry traceability depends on it.

### 5.6 The Debt module — the important part

Your instinct is right that a "Debt DB" is needed, but it must **not** store a balance
per person. A balance field cannot answer "when did he take this?", cannot be corrected
without destroying history, and drifts out of sync.

Instead: **one party ledger, append-only.** This is the notebook page, made queryable.

`Party(id, name, phone, address, type ∈ {customer, distributor}, credit_days,
is_active)`

`LedgerEntry(id, party FK, entry_date, kind, debit NUMERIC, credit NUMERIC,
invoice FK NULL, payment FK NULL, note, created_by, created_at, reversal_of FK NULL)`

```
kind ∈ {OPENING, SALE, PAYMENT, SALES_RETURN, PURCHASE, SUPPLIER_PAYMENT,
        WRITE_OFF, ADJUSTMENT}

balance(party) = SUM(debit) - SUM(credit)      -- positive = they owe you
```

Everything the notebook does becomes a query:

| Notebook action | System action |
|---|---|
| Write the person's name at the top of a page | `Party` |
| Add a debt line under the name | `LedgerEntry(kind=SALE, debit=amount)` |
| Add up the list on a calculator | `SELECT SUM(…)` — but automatic, always right |
| "You owe 12,450" | Statement PDF / WhatsApp text with every line + date |

**Settlement flow** (`ledger/services.py`):
1. Search party → show running balance and full statement.
2. Enter amount received → allocate oldest-first (or manually) to open invoices.
3. Creates `Payment` (receipt number) + `LedgerEntry(credit)` + `PaymentAllocation`
   rows. Partial payment leaves the invoice partially open.
4. Print/WhatsApp receipt. Invoice becomes `paid` when fully allocated.

Also free from this model:
* **Aging report**: 0–30 / 31–60 / 61–90 / 90+ days, per party.
* **Credit limit** warning at billing time (soft block, owner override with a reason).
* **Reminder list**: parties over their credit days — one WhatsApp message each.
* Customers who pay in advance can be modelled as a negative balance; v1 instead keeps
  the figure in `Customer.advance_paid` so it can be edited on its own.
* Opening balances migrate straight from the notebook as `OPENING` entries.

Corrections: a wrong entry is reversed by a new entry referencing it
(`reversal_of`), both stay visible. No `UPDATE`, no `DELETE`.

**Built in v1** (`ledger/`): `LedgerEntry` hangs off `billing.Customer` rather than a
separate `Party`, and the entry types are `bill`, `payment`, `void` and `adjustment`.
`Customer.ledger_account` marks the people deliberately added from the ledger page;
billing still creates a `Customer` for every named sale, but those do not appear in
the ledger's customer list (they do appear in History if they owe money).
Unpaid bills post their balance automatically when finalised; voiding posts a
reversing credit. Following the owner's workflow, the ledger screen is a one-sided debt
book: unpaid bills add to the account, and **Add entry** records an amount owed outside
a bill inline in the history table (date, amount, type and optional notes). **Receive payment**
takes the balance left after applying the advance; ticking **Clear record** wipes the
entries, uses up the advance and restarts the record date, and requires the current
user's password. A password check protects the wipe, and each deleted line is copied to
`LedgerEntryChange` first.
`LedgerEntry.entry_type` is `medicine` (the default) or `general`; the inline **Add entry**
row preselects Medicine, and a manual adjustment can be changed on its edit page.
`Customer.advance_paid` holds money a customer has paid in advance. The account page
shows **Total Amount** as the outstanding debt, and **Amount pending** as the size of
`advance_paid - balance` with the direction in its caption (credit with the shop or cash
to pay). **View details** under Total Amount splits the net balance by `entry_type`
(Medicine and General), so the two figures add up to the account balance.
`Customer.ledger_opened_on` is the date the current record started;
it is set when the customer joins the ledger and moves to today when the record is cleared.
The live **Entries** table is paired with a permanent **Account History** list of every
finalised or voided invoice and every payment receipt for the customer, linking each bill
or receipt and showing how a bill was paid when it was made. Clearing the ledger does not
remove those bills or receipts. A `PaymentReceipt` row is written for every payment and
survives the payment entry; clearing marks it `cleared`, deleting a wrong payment marks it
voided, and editing a payment updates the receipt amount and date. It also keeps a
snapshot of the account's total and its Medicine/General split (`total_before`,
`medicine_total`, `general_total`) so the receipt can show the same breakdown even after
the ledger is cleared. The receive-payment pop-up shows that breakdown before taking the
money, and the A5 receipt prints it as "Total amount before payment".
Manual entries can be edited or deleted (old values go to `LedgerEntryChange`); bill lines
are locked to their invoice. Older `payment`/`adjustment` rows remain readable. Invoice allocation,
aging and reminders stay on the roadmap; suppliers will attach to the same table when
purchase orders are built.

### 5.7 India GST — the part that bites

**MRP is tax-inclusive.** The price printed on a medicine pack includes GST. So the
invoice must *back out* the tax, not add it on top:

```
taxable_value = line_total_incl_tax / (1 + gst_rate/100)
tax           = line_total_incl_tax - taxable_value
```

Charging "MRP + 12% GST" at the counter is the single most common small-pharmacy error,
and it overcharges the customer. Keep `mrp_incl_tax` on the batch and derive everything;
never store a pre-tax MRP.

**Intra-state split.** One shop means every sale is intra-state:
`CGST = SGST = tax/2`, `IGST = 0`. Keep the `igst` columns anyway so a future
inter-state or B2B case doesn't need a migration.

**Invoice must carry**, for a tax invoice to be valid:

* shop name, address, **GSTIN**, drug licence numbers (form 20/21), phone
* invoice number + date, sequential per financial year
* customer name/address (mandatory for B2B with GSTIN; optional for small B2C)
* per line: description, **HSN**, qty + unit, rate, taxable value, GST rate,
  CGST/SGST amounts
* total, **amount in words**, and "tax payable on reverse charge: No" style declaration
* signature/for-shop line

Practical rules:
* Rates you'll mostly need: **5%** on most formulations, **12%** on a few, **18%** on
  some devices/OTC/cosmetics, **0%** on a handful. Store the rate per `Product`
  (`gst_rate`), default 5%, and let the catalog import set the rest — do not hardcode.
* HSN for medicines is typically **3004** (formulations) or **3002** (vaccines/blood
  products). Store per product; the import can default it.
* **Composition scheme trap**: if the shop is under the composition scheme you may not
  collect GST or issue a tax invoice, and the bill format changes. Confirm which scheme
  the shop is registered under before phase 1 — it is a settings flag
  (`Shop.tax_scheme ∈ {regular, composition}`) that changes the invoice template and
  disables the tax breakup.
* **B2C vs B2B**: `customer_gstin` non-empty ⇒ B2B invoice, which must appear
  invoice-wise in GSTR-1. Keep it optional on the counter but ask for it when a customer
  brings one.
* **GSTR-1 export**: a monthly CSV/Excel with invoice-wise B2C summary + B2B detail.
  Your accountant will ask for it; building it in phase 5 costs a day, rebuilding it
  from PDFs costs a week.
* **Round-off**: Indian bills round the grand total to the nearest rupee. Store
  `round_off` explicitly on the invoice so the tax breakup and the amount paid reconcile.
* **Schedule H / H1 / X**: sales of these need a prescription record. Keep
  `prescriber_name` (and later `prescription_ref`) on the invoice from day one, even if
  the UI only shows it for flagged products — retrofitting a register is painful.
  A `Schedule` flag on `Product` drives both the prompt and the register report.

**Negative-stock discipline matters more with GST**: a wrong stock count becomes a
wrong taxable turnover, which becomes a wrong return. Post GRNs before selling, block
negative stock, and make the day-close report a daily habit.

---

## 6. Barcodes, stickers, printing

### 6.1 Two different barcodes — don't confuse them

1. **The manufacturer's barcode** (GTIN/EAN-13 or GS1 DataMatrix on the pack). You read
   it, you don't invent it. Store as `Product.gtin`, scan it at billing.
2. **Your internal batch code.** You generate it, one per `Batch`. This is what your
   sticker carries, and it is what lets you trace a specific delivery/expiry back to a
   sale — the thing that matters during a recall or an expiry complaint.

Never generate a fake EAN-13: a valid check digit can collide with a real product. Use
an alphanumeric prefix that no GS1 company prefix uses, e.g. `RFY-` plus a zero-padded
sequence and a Mod-10 check digit: `RFY-000123-7`. Encode as **Code 128** (variable
length, alphanumeric, dense, universally supported).

Move to **GS1-128** with application identifiers — `(01) GTIN`, `(10) batch`,
`(17) expiry YYMMDD` — when a scanner/partner needs structured data. `zint`/`treepoem`
emits it correctly; don't hand-roll it.

### 6.2 Sticker content (minimum)

```
  Rafey Medical            [RFY-000123-7 as Code128]
  Amoxicillin 500 mg  Cap
  B.No. AMX2411   EXP 08/2027
  MRP ₹ 120.00 / 10
```

Plus, on the label record (not necessarily printed): product, batch, printer, copies,
printed_by, printed_at, template version. Stickers supplement the manufacturer's label —
**never cover** the printed batch/expiry/MRP. Check your local drug-labelling rules for
what a shop-applied label may and may not contain; the pack's own label stays legally
authoritative.

### 6.3 Implementation notes

* Render labels as PDF/SVG *and* as raw ZPL. ZPL is what the printer actually wants:
  crisp at 203 dpi, no scaling artifacts, no driver surprises.
* **Test on the real printer in week 1.** A barcode that looks fine on screen and won't
  scan at the counter is the classic failure. Verify: ≥0.25 mm narrow bar, ≥2 mm quiet
  zones, no image resampling.
* Direct-thermal labels fade with heat/light. Fine for packs sold quickly; use
  thermal-transfer for shelf/stock labels.
* Reprints must be logged (`LabelJob`) so a duplicate sticker on the wrong pack is
  traceable.

### 6.4 Printing stack

| Output | Tool | Format |
|---|---|---|
| Customer bill | WeasyPrint | A5 PDF, shop header + licence/GSTIN + tax breakup + amount in words |
| Counter receipt | python-escpos | 80 mm thermal, ESC/POS, auto-cut |
| Medicine sticker | ZPL / reportlab | 50×25 mm or 38×25 mm label |
| Agency order | WeasyPrint + plain text | PDF + WhatsApp-ready text |
| Debt statement | WeasyPrint | A4/A5, running balance |

---

## 7. Non-functional requirements

### 7.1 Backup (highest risk in this project)
Losing years of ledger data is worse than any bug.
* Nightly `pg_dump -Fc` → local disk, retained 30 days.
* Copy to a rotating USB drive kept **off the machine**.
* Encrypted offsite via `rclone` (Backblaze B2 / S3), 12 monthly archives.
* **Monthly restore drill** into a scratch database, documented in `README.md`.
  An untested backup is not a backup.
* Postgres data on the SSD inside an encrypted volume (customer + debt data on a shop PC).

### 7.2 Security & accountability
* Four **named** accounts, never a shared login — the ledger has to say *who* recorded
  what.
* Roles: `owner` (everything), `counter` (billing, payments, read catalog), `stock`
  (GRN, batches, labels), `viewer`.
* Audit trail on every money/stock write (`created_by`, `django-simple-history`).
* LAN-only by default; Tailscale for remote; Caddy + HTTPS if ever exposed; DB never.

### 7.3 Correctness
* All money in `NUMERIC(12,2)`; all quantities in integer pieces.
* `transaction.atomic()` around invoice finalization, GRN posting, settlement.
* Invariant tests: ledger sum equals reported balance; no batch goes negative; invoice
  totals equal the sum of lines; numbering is unique and gapless per FY.
* A "paper parity" test: enter one week of real notebook data and reconcile to the paisa.

### 7.4 Compliance flag (read this)
"We only give a bill to whoever asks" is a real operational habit, but in most
jurisdictions a retail pharmacy must keep a record of **every** sale of scheduled drugs,
and tax authorities expect every sale to be invoiced. Design accordingly:

* Record every sale regardless of printing (`Invoice` always created).
* Print on request — the customer-facing copy is optional, the record is not.
* Keep sequential invoice numbers, a daily day-close report, and a purchase trail.

This costs you nothing in the UI (one extra "print?" toggle) and protects the shop.

---

## 8. Delivery plan

| Phase | Content | Why this order |
|---|---|---|
| 0 | Repo, Docker Compose, Postgres, auth, shop settings (GSTIN, drug licences, tax scheme), Product/Distributor import from Excel, opening debt balances | You cannot test anything without real data |
| 1 | **Billing counter + sticker printing** | Biggest daily pain; also generates the data everything else needs |
| 2 | **Party ledger + settlement + statements** | Replaces the notebook; immediately visible value |
| 3 | Purchase orders + GRN | Closes the stock loop; enables expiry-aware ordering |
| 4 | Expiry dashboard, reorder suggestions, aging report | The reports that actually change decisions |
| 5 | Day-close, tax reports, PWA/mobile, WhatsApp integration | Polish once daily use is stable |

Ship phase 1 to your father and brothers early and watch them use it. Their complaints
will rewrite your phase 3 priorities — that is cheaper than guessing.

---

## 9. Decisions — status

**Resolved:** India GST · one shop only · sells pieces, strips and full packs.

**Still blocking (one item):**

1. **Regular or composition GST scheme?** A composition dealer cannot charge GST or
   issue a tax invoice — the bill template and `Shop.tax_scheme` toggle depend on this.
   Check the registration certificate. If it's regular, confirm you have the **GSTIN**
   and both **drug licence numbers** (form 20/21) for the invoice header.
2. Confirm the **GST rate** your accountant wants applied to your main product lines
   (default 5%) — I'll seed the catalog with 5% and let you override per product.

**Useful, not blocking:**
3. Roughly how many products and how many debt customers are active today? Do you have
   any of it in Excel?
4. Do the 4 users all work at the same counter, or does someone need it from home?
5. Budget for printer + scanner + mini PC + UPS (roughly ₹40–60k)?
6. Do you want to charge interest / set credit limits on old debts, or just track them?

---

## 10. Explicitly rejected (and why)

| Tempting | Why not here |
|---|---|
| Microservices / separate debt service | 4 users, one shop. Network calls instead of joins = pure downside |
| Storing a `balance` column on the party | Drifts, cannot be audited, corrections destroy history |
| MongoDB for bills/stock | Money and stock need multi-row transactions and constraints |
| React SPA + DRF on day one | Doubles the surface area; HTMX gets the same speed on a LAN |
| Cloud-hosted-only | Internet outage = you cannot bill. Local server + offsite backup |
| Deleting wrong invoices | Recall and audit require history; void + reverse instead |
| Generating EAN-13 GTINs | Collisions with real products; use a private Code128 namespace |
| Storing a pre-tax MRP and adding GST at billing | Indian MRP is already tax-inclusive — you'd charge the customer twice |
