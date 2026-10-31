/* Billing counter component. Registered before Alpine starts (see base.html). */

document.addEventListener("alpine:init", () => {
  Alpine.data("billingCounter", () => ({
    query: "",
    results: [],
    open: false,
    cursor: 0,
    items: [],
    nextUid: 1,
    customerName: "",
    customerPhone: "",
    customerAddress: "",
    prescriberName: "",
    nameError: "",
    notes: "",
    paid: "",
    paidEdited: false,
    saving: false,
    error: "",
    searchTimer: null,
    searchedQuery: "",
    searchSequence: 0,
    searchingQuery: "",
    searchPromise: null,

    init() {
      this.$nextTick(() => this.$refs.search && this.$refs.search.focus());
    },

    money(value) {
      const number = Number(value || 0);
      return (
        "\u20b9" +
        number.toLocaleString("en-IN", {
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        })
      );
    },

    stockLabel(product, pieces) {
      const perStrip = Number(product.pieces_per_strip) || 1;
      const total = Number(pieces) || 0;
      if (perStrip <= 1) return total + " pcs";
      const strips = Math.floor(total / perStrip);
      const loose = total % perStrip;
      const parts = [];
      if (strips) parts.push(strips + (strips === 1 ? " strip" : " strips"));
      if (loose) parts.push(loose + (loose === 1 ? " pc" : " pcs"));
      return parts.length ? parts.join(" + ") : "0 strips";
    },

    // -- search ---------------------------------------------------------
    async runSearch() {
      const query = this.query.trim();
      if (this.searchPromise && this.searchingQuery === query) {
        return this.searchPromise;
      }
      const sequence = ++this.searchSequence;
      this.searchingQuery = query;
      this.error = "";
      const request = (async () => {
        if (!query) {
          this.results = [];
          this.open = false;
          this.searchedQuery = "";
          return;
        }
        try {
          const response = await fetch(
            `/billing/search/?q=${encodeURIComponent(query)}`,
            { headers: { Accept: "application/json" } }
          );
          if (!response.ok) throw new Error("search failed");
          const data = await response.json();
          if (sequence !== this.searchSequence) return;
          this.results = data.results || [];
          this.open = this.results.length > 0;
          this.cursor = 0;
          this.searchedQuery = query;
        } catch (err) {
          if (sequence !== this.searchSequence) return;
          this.results = [];
          this.open = false;
          this.searchedQuery = query;
        }
      })();
      this.searchPromise = request;
      try {
        await request;
      } finally {
        if (this.searchPromise === request) {
          this.searchPromise = null;
          this.searchingQuery = "";
        }
      }
    },

    move(delta) {
      if (!this.results.length) return;
      this.cursor =
        (this.cursor + delta + this.results.length) % this.results.length;
    },

    async addFirst() {
      if (this.searchedQuery !== this.query.trim()) {
        await this.runSearch();
      }
      if (this.open && this.results[this.cursor]) {
        this.add(this.results[this.cursor]);
      }
    },

    // -- cart -----------------------------------------------------------
    add(product) {
      if (!product.units || !product.units.length) return;
      const unit = product.units[0];
      const existing = this.items.find(
        (line) =>
          line.product.id === product.id &&
          line.unit === unit.value &&
          line.product.batch_id === product.batch_id
      );
      if (existing) {
        existing.qty += 1;
      } else {
        this.items.push({
          uid: this.nextUid++,
          product: product,
          unit: unit.value,
          qty: 1,
          price: Number(unit.price),
          discount: "0",
        });
      }
      this.query = "";
      this.results = [];
      this.open = false;
      this.searchedQuery = "";
      this.searchSequence += 1;
      this.cursor = 0;
      this.error = "";
      this.$nextTick(() => this.$refs.search && this.$refs.search.focus());
    },

    remove(index) {
      this.items.splice(index, 1);
    },

    unitOption(line) {
      return line.product.units.find((option) => option.value === line.unit);
    },

    onUnitChange(line, value) {
      const units = line.product.units || [];
      // Fall back to the label in case a browser reports the text instead of
      // the option value.
      const option =
        units.find((candidate) => candidate.value === value) ||
        units.find((candidate) => candidate.label === value);
      if (!option) return;
      line.unit = option.value;
      line.price = Number(option.price);
    },

    pieces(line) {
      const option = this.unitOption(line);
      return option ? option.pieces * (Number(line.qty) || 0) : 0;
    },

    gross(line) {
      return (Number(line.qty) || 0) * (Number(line.price) || 0);
    },

    lineDiscount(line) {
      return Number(line.discount) || 0;
    },

    lineAmount(line) {
      return Math.max(0, this.gross(line) - this.lineDiscount(line));
    },

    overStock(line) {
      return this.pieces(line) > line.product.available;
    },

    // -- totals ---------------------------------------------------------
    subtotal() {
      return this.items.reduce((sum, line) => sum + this.gross(line), 0);
    },

    discountTotal() {
      return this.items.reduce((sum, line) => sum + this.lineDiscount(line), 0);
    },

    total() {
      return Math.max(0, this.subtotal() - this.discountTotal());
    },

    paidAmount() {
      if (!this.paidEdited || String(this.paid).trim() === "") return this.total();
      return Number(this.paid) || 0;
    },

    balance() {
      return Math.max(0, this.total() - this.paidAmount());
    },

    // -- cancel ---------------------------------------------------------
    hasDraft() {
      return (
        this.items.length > 0 ||
        Boolean(
          this.customerName.trim() ||
            this.customerPhone.trim() ||
            this.customerAddress.trim() ||
            this.prescriberName.trim()
        )
      );
    },

    resetBill() {
      this.items = [];
      this.query = "";
      this.results = [];
      this.open = false;
      this.cursor = 0;
      this.customerName = "";
      this.customerPhone = "";
      this.customerAddress = "";
      this.prescriberName = "";
      this.nameError = "";
      this.notes = "";
      this.paid = "";
      this.paidEdited = false;
      this.error = "";
    },

    cancelBill() {
      if (this.saving) return;
      if (
        this.hasDraft() &&
        !window.confirm(
          "Cancel this bill? The items and customer details will be cleared."
        )
      ) {
        return;
      }
      this.resetBill();
      this.$nextTick(() => this.$refs.search && this.$refs.search.focus());
    },

    // -- submit ---------------------------------------------------------
    async submit(printed) {
      if (this.saving) return;
      this.error = "";
      this.nameError = "";
      if (!this.items.length) {
        this.error = "Add at least one item to the bill.";
        return;
      }
      const over = this.items.find((line) => this.overStock(line));
      if (over) {
        this.error = `Not enough stock for ${over.product.display_name}.`;
        return;
      }
      if (!this.customerName.trim()) {
        this.nameError = "Enter the patient name before completing the bill.";
        this.$nextTick(() => this.$refs.patientName && this.$refs.patientName.focus());
        return;
      }
      if (this.paidEdited && this.paidAmount() > this.total()) {
        this.error = "Amount received is more than the bill total.";
        return;
      }

      this.saving = true;
      const csrfToken = document
        .querySelector('meta[name="csrf-token"]')
        .getAttribute("content");

      const payload = {
        printed: !!printed,
        customer_name: this.customerName,
        customer_phone: this.customerPhone,
        customer_address: this.customerAddress,
        prescriber_name: this.prescriberName,
        notes: this.notes,
        amount_paid:
          this.paidEdited && String(this.paid).trim() !== ""
            ? String(this.paidAmount())
            : null,
        items: this.items.map((line) => ({
          product_id: line.product.id,
          batch_id: line.product.batch_id || null,
          sold_unit: line.unit,
          units_sold: Number(line.qty) || 0,
          unit_price: String(line.price),
          discount: String(this.lineDiscount(line)),
        })),
      };

      try {
        const response = await fetch("/billing/create/", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrfToken,
            Accept: "application/json",
          },
          body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok || !data.ok) {
          if (data.field === "patient_name") {
            this.nameError = data.error;
            this.$nextTick(
              () => this.$refs.patientName && this.$refs.patientName.focus()
            );
          } else {
            this.error = data.error || "Could not save the bill.";
          }
          this.saving = false;
          return;
        }
        window.location.href = data.redirect;
      } catch (err) {
        this.error = "Network problem — the bill was not saved. Please retry.";
        this.saving = false;
      }
    },
  }));
});
