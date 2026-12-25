"""Reading bank exports (CSV files) into transactions to review before they're added.

Each bank has a reader in READERS: `name`, `matches(header)` (does this file come from that
bank?) and `read(rows)`, which turns the rows after the header into transactions:
{date, paid_date, amount (cents), kind, payee, description}. `date` is when you paid (e.g.
at the till), `paid_date` when the money left the bank, if that was another day. To support
another bank, write a reader like IngReader and add it to READERS. A reader may also give
`parts`: [{category, item, amount}], the budgets by name (BudgetReader, for Budget's own
exports); preview() turns them into budget lines.

Any other bank's CSV is read by CsvReader: it recognises the date, amount, name and
description columns by their names and contents (`guess_columns()`), or uses the columns the
user chose once for files like it (saved per header in the `import_columns` setting).

Cash taken out of (or put into) the bank is marked `cash`: it's suggested as that instead of
an expense (or income), unless its payee was booked on a budget before.

`preview()` adds suggestions from what's already in Budget: the known payee name and the
budget it was last booked on, an advance that money coming in probably pays back, and
transactions that look like they were added already.
"""
import csv
import io
import json
import re
from datetime import date, timedelta

from .budgets import categories_for, open_advances
from .money import ApiError


def cents(text):
    """Bank amounts like "1.234,56" or "1234.56" as whole cents."""
    t = text.strip().replace(" ", "").lstrip("+-")
    if "," in t and t.rfind(".") > t.rfind(","):
        t = t.replace(",", "")  # "1,234.56"
    elif "," in t:
        t = t.replace(".", "").replace(",", ".")  # "1.234,56"
    whole, _, part = t.partition(".")
    if not whole.isdigit() or (part and not part.isdigit()):
        raise ValueError(text)
    return int(whole) * 100 + int((part + "00")[:2])


def savings(*texts):
    """Does a name or description say it's a transfer to or from a savings account?"""
    return any(re.search(r"spaarrekening|\bsparen\b|\bsavings\b", t or "", re.I) for t in texts)


def takes_cash(*texts):
    """Does a name or description say it's cash taken from or put into a cash machine?"""
    return any(re.search(r"geldautomaat|geldmaat|geldopname|contante? (opname|storting)|\bATM\b|cash (withdrawal|deposit)", t or "", re.I)
               for t in texts)


def tidy_name(name):
    """Names from card terminals are often in capitals: "CORNER GROCER 0042" -> "Corner Grocer 0042"."""
    name = re.sub(r"\s+", " ", name).strip()
    return name.title() if name.isupper() else name


class IngReader:
    """ING (Netherlands). Columns: Datum, Naam / Omschrijving, Rekening, Tegenrekening, Code,
    Af Bij, Bedrag (EUR), Mutatiesoort, Mededelingen (newer exports add Saldo na mutatie, Tag)."""
    name = "ING"
    columns = ("Datum", "Naam / Omschrijving", "Af Bij", "Bedrag (EUR)", "Mededelingen")

    def matches(self, header):
        return all(c in header for c in self.columns)

    def read(self, rows):
        found = []
        for row in rows:
            booked = self.day(row["Datum"])
            notes = row.get("Mededelingen", "")
            name = row["Naam / Omschrijving"]
            out = row["Af Bij"].strip().lower() == "af"
            card = row.get("Code") == "BA" or row.get("Mutatiesoort") == "Betaalautomaat"
            # GM: cash machine, PK: taken out at an office, ST: cash put in.
            cash = row.get("Code") in ("GM", "PK", "ST") or row.get("Mutatiesoort") == "Geldautomaat"
            # A card payment says when you paid: "Datum: 31-10-2026" (booked the next day).
            paid_on = re.search(r"\bDatum: (\d{2})-(\d{2})-(\d{4})", notes) if card or cash else None
            day = f"{paid_on[3]}-{paid_on[2]}-{paid_on[1]}" if paid_on else booked
            savings = "spaarrekening" in name.lower() or re.match(r"(Naar|Van) .*spaarrekening", notes, re.I)
            if savings:
                kind = "save" if out else "withdraw"
            else:
                kind = "expense" if out else "income"
            if card:
                # "BCK*CORNER GROCER 0042 NLD": drop the payment provider and the country.
                name = re.sub(r"^[A-Z0-9]{2,6}\s?\*\s*", "", name)
                name = re.sub(r"\s+[A-Z]{3}$", "", name)
            described = re.search(r"Omschrijving: (.*?)\s*(?:IBAN:|Kenmerk:|Machtiging ID:|Valutadatum:|$)", notes)
            found.append({
                "date": day,
                "paid_date": booked if booked != day else None,
                "amount": cents(row["Bedrag (EUR)"]),
                "kind": kind,
                "payee": "" if savings else tidy_name(name),
                "description": described[1].strip() if described and not card else "",
                "cash": cash and not savings,
            })
        return found

    @staticmethod
    def day(text):
        t = text.strip()
        return f"{t[:4]}-{t[4:6]}-{t[6:8]}" if re.fullmatch(r"\d{8}", t) else t


class BudgetReader:
    """Budget's own CSV export (app/export.py): a row per part of a transaction, with the
    budget by name. Rows of one transaction follow each other and share everything but
    Category, Item and Amount. `Account` is missing in exports from before cash was tracked."""
    name = "Budget"
    columns = ("Date", "Left bank", "Type", "Payee", "Note", "Category", "Item", "Amount", "Total")
    KINDS = {"Expense": "expense", "Income": "income", "To savings": "save", "From savings": "withdraw", "Advance": "advance",
             "Cash withdrawal": "cash", "Cash deposit": "deposit"}

    def matches(self, header):
        return all(c in header for c in self.columns)

    @staticmethod
    def text(value):
        """Undo the export's guard against spreadsheet formulas: "'=Shop" -> "=Shop"."""
        value = (value or "").strip()
        return value[1:] if value[:1] == "'" and value[1:2] in ("=", "+", "-", "@") else value

    def read(self, rows):
        found, last, rest = [], None, 0
        for row in rows:
            same = ("Date", "Left bank", "Type", "Payee", "Note", "Total", "Account")
            # The part of income that paid an advance back has a row of its own: it comes in as
            # income (which advance it paid back isn't in the file).
            repaid = row["Type"].strip() == "Reimbursement"
            if repaid:
                row = {**row, "Type": "Income"}
            key = tuple(row.get(c) for c in same)
            # A transaction's rows add up to its total: once they do, the next row starts a new
            # one, even if it looks the same (two coffees at the same place on one day).
            if key != last or rest <= 0:
                day, left = row["Date"].strip(), row["Left bank"].strip()
                date.fromisoformat(day)  # a ValueError for anything else
                found.append({"date": day, "paid_date": left if left and left != day else None,
                              "amount": cents(row["Total"]), "kind": self.KINDS[row["Type"].strip()],
                              "payee": self.text(row["Payee"]), "description": self.text(row["Note"]), "parts": [],
                              "account": "cash" if (row.get("Account") or "").strip() == "Cash" else "bank"})
                last, rest = key, found[-1]["amount"]
            amount = cents(row["Amount"]) if (row["Amount"] or "").strip() else rest
            rest -= amount
            category = self.text(row["Category"])
            if category and not repaid:
                found[-1]["parts"].append({"category": category, "item": self.text(row["Item"]), "amount": amount})
        return found


READERS = [IngReader(), BudgetReader()]


# Column names (lower case) that banks use, best first.
NAMES = {
    "date": ("datum", "date", "boekdatum", "transactiedatum", "boekingsdatum", "booking date", "transaction date",
             "datum transactie", "uitvoeringsdatum", "completed date", "started date", "valutadatum", "rentedatum",
             "value date"),
    "amount": ("bedrag", "amount", "bedrag (eur)", "transactiebedrag", "bedrag eur", "amount (eur)", "mutatie",
               "bedrag in eur", "value"),
    "direction": ("af bij", "af/bij", "bij/af", "af-bij", "debet/credit", "credit/debet", "debit/credit", "credit/debit",
                  "d/c", "c/d", "debet / credit", "credit / debet"),
    "payee": ("naam tegenpartij", "naam / omschrijving", "naam", "name", "tegenpartij", "counterparty name",
              "counterparty", "naam tegenrekening", "naam begunstigde", "begunstigde", "payee", "merchant"),
    "description": ("omschrijving", "mededelingen", "description", "omschrijving-1", "omschrijving 1", "memo",
                    "notes", "reference", "betalingskenmerk", "remittance information", "details"),
}
OUT = {"af", "debet", "debit", "d", "dbit", "out", "uit", "-"}
IN = {"bij", "credit", "c", "crdt", "in", "+"}
DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T].*)?|(\d{8})|(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})(?: .*)?")


def day_first(values):
    """Do these dates (like 03-11-2026) put the day first? Yes, unless one only works month first."""
    days = [DATE.fullmatch(v.strip()) for v in values if v.strip()]
    pairs = [(int(m[5]), int(m[6])) for m in days if m and m[5]]
    return not any(b > 12 for a, b in pairs) or any(a > 12 for a, b in pairs)


def iso_day(text, first=True):
    """A bank's date as 2026-11-03: 2026-11-03, 20261103, 03-11-2026, 3/11/26 or 03.11.2026 (with a time after it or not)."""
    m = DATE.fullmatch(text.strip())
    if not m:
        raise ValueError(text)
    if m[1]:
        y, mo, d = m[1], m[2], m[3]
    elif m[4]:
        y, mo, d = m[4][:4], m[4][4:6], m[4][6:]
    else:
        d, mo, y = (m[5], m[6], m[7]) if first else (m[6], m[5], m[7])
        y = "20" + y if len(y) == 2 else y
    return date(int(y), int(mo), int(d)).isoformat()


def is_amount(text):
    try:
        cents(text)
        return True
    except ValueError:
        return False


def guess_columns(header, rows):
    """Which column holds the date, amount, direction (af/bij), payee and description, by name and
    by what's in them: {field: column index or None}. Without a header, by what's in them only."""
    names = [" ".join((h or "").lower().split()) for h in header]
    values = [[(r[i] if i < len(r) else "") or "" for r in rows[:50]] for i in range(len(header))]
    filled = [[v for v in col if v.strip()] for col in values]

    def fits(i, field):
        col = filled[i]
        if not col:
            return False
        if field == "date":
            return all(DATE.fullmatch(v.strip()) for v in col)
        if field == "amount":
            return all(is_amount(v) for v in col) and any(re.search(r"[.,]\d{2}$", v.strip()) for v in col)
        if field == "direction":
            return {v.strip().lower() for v in col} <= OUT | IN
        return any(re.search(r"[^\W\d_]{2}", v) for v in col)  # payee and description: words

    found, used = {}, set()
    for field in ("date", "amount", "direction", "payee", "description"):
        found[field] = None
        ranked = sorted((NAMES[field].index(n), i) for i, n in enumerate(names) if n in NAMES[field])
        for _, i in ranked:
            if i not in used and fits(i, field):
                found[field] = i
                used.add(i)
                break
    if found["date"] is None:  # no header, or names we don't know: the first column with dates
        found["date"] = next((i for i in range(len(header)) if i not in used and fits(i, "date")), None)
        used.add(found["date"])
    if found["amount"] is None:
        found["amount"] = next((i for i in range(len(header)) if i not in used and fits(i, "amount")), None)
        used.add(found["amount"])
    if found["direction"] is None:
        found["direction"] = next((i for i in range(len(header)) if i not in used and fits(i, "direction")), None)
    return found


class CsvReader:
    """Any bank's CSV, with the columns found by guess_columns() or chosen by the user:
    {date, amount, direction (optional: af/bij, debit/credit), payee, description (optional)}."""
    name = None  # the page names the file instead

    def __init__(self, columns):
        self.columns = columns

    def read(self, rows):
        c = self.columns
        cell = lambda row, field: (row[c[field]] if c.get(field) is not None and c[field] < len(row) else "") or ""  # noqa: E731
        rows = [r for r in rows if any((v or "").strip() for v in r)]
        first = day_first([cell(r, "date") for r in rows])
        found = []
        for row in rows:
            amount = cell(row, "amount")
            if c.get("direction") is not None:
                way = cell(row, "direction").strip().lower()
                if way not in OUT | IN:
                    raise ValueError(way)
                out = way in OUT
            else:
                out = amount.strip().startswith("-")
            notes = " ".join(cell(row, "description").split())
            name = " ".join(cell(row, "payee").split()) or notes
            saved = savings(name, notes)
            found.append({
                "date": iso_day(cell(row, "date"), first),
                "paid_date": None,
                "amount": cents(amount),
                "kind": ("save" if out else "withdraw") if saved else ("expense" if out else "income"),
                "payee": "" if saved else tidy_name(name),
                "description": "" if notes == name else notes,
                "cash": not saved and takes_cash(name, notes),
            })
        return [t for t in found if t["amount"]]


def read_file(data):
    """The bank and transactions in an exported file (bytes)."""
    return read_columns(data)[:2]


def read_columns(data, columns=None, saved=None):
    """The bank (None for a CSV read by CsvReader), the transactions in an exported file (bytes),
    and for CsvReader the columns it used, to choose others. A file from a bank without its own
    reader is read with `columns` (the user's choice), the columns saved for files like it
    (`saved`: {header: columns}), or the columns recognised in it. When it's not clear which
    column is which, it raises NeedColumns so the page can ask."""
    if isinstance(data, bytes):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")  # older exports from Windows-era banking
    else:
        text = data
    sample = text[:2000]
    if sample.split("\n", 1)[0].count("\t") >= 2:
        delimiter = "\t"
    else:
        delimiter = ";" if sample.count(";") > sample.count(",") else ","
    rows = list(csv.DictReader(io.StringIO(text), delimiter=delimiter))
    header = rows[0].keys() if rows else next(csv.reader(io.StringIO(text), delimiter=delimiter), [])
    reader = next((r for r in READERS if r.matches(list(header))), None)
    if not reader:
        return read_any(text, delimiter, columns, saved or {})
    try:
        transactions = reader.read(rows)
    except (KeyError, ValueError, TypeError):
        raise ApiError("errors.importUnreadable", bank=reader.name)
    if not transactions:
        raise ApiError("errors.importEmpty")
    return reader.name, transactions, None


class NeedColumns(Exception):
    """The page should ask which column is which: the file's columns, a few rows, and the guess."""
    def __init__(self, key, header, rows, guess, failed=False):
        super().__init__(key)
        self.info = {"key": key, "header": header, "rows": rows[:3], "guess": guess, "failed": failed}


def read_any(text, delimiter, columns, saved):
    table = [r for r in csv.reader(io.StringIO(text), delimiter=delimiter) if any(v.strip() for v in r)]
    if not table or max(len(r) for r in table) < 2:
        raise ApiError("errors.importUnknownFile")
    width = max(len(r) for r in table)
    first = table[0]
    # A header names its columns; a file without one starts with a transaction (a date in it).
    headless = any(DATE.fullmatch(v.strip()) for v in first) and any(is_amount(v) for v in first)
    header = [f"{i + 1}" for i in range(width)] if headless else [h.strip() for h in first] + [""] * (width - len(first))
    rows = table if headless else table[1:]
    if not rows:
        raise ApiError("errors.importEmpty")
    key = f"{width} columns" if headless else "|".join(header)
    guess = guess_columns(header if not headless else [""] * width, rows)
    chosen = columns or saved.get(key)
    if not chosen:
        # Without names, columns can look alike (a balance and an amount): always ask once.
        if headless or guess["date"] is None or guess["amount"] is None or (guess["payee"] is None and guess["description"] is None):
            raise NeedColumns(key, None if headless else header, rows, guess)
        chosen = guess
    try:
        chosen = {f: (int(chosen[f]) if chosen.get(f) not in (None, "") else None) for f in NAMES}
    except (ValueError, TypeError):
        chosen = {f: None for f in NAMES}
    if chosen["date"] is None or chosen["amount"] is None or any(i is not None and not 0 <= i < width for i in chosen.values()):
        raise NeedColumns(key, None if headless else header, rows, guess, failed=True)
    try:
        transactions = CsvReader(chosen).read(rows)
    except (ValueError, TypeError):
        raise NeedColumns(key, None if headless else header, rows, guess, failed=True)
    if not transactions:
        raise ApiError("errors.importEmpty")
    return None, transactions, {"key": key, "header": None if headless else header, "rows": rows[:3], "guess": chosen,
                                "failed": False}

def simple(name):
    """Name without numbers or punctuation, to compare payees: "Corner Grocer 0042" -> "corner grocer"."""
    return " ".join(re.sub(r"[^a-z ]", " ", name.lower()).split())


def preview(conn, data, known_payees, columns=None):
    """The transactions in a bank file, with suggestions, and the budget lines to choose from. For
    a CSV from a bank without its own reader, `columns` are the user's choice of which column is
    which (remembered for files with the same columns), and `choose` the columns used, to choose
    others; when they can't be recognised, only `choose` is returned, for the page to ask."""
    row = conn.execute("SELECT value FROM settings WHERE key = 'import_columns'").fetchone()
    saved = json.loads(row["value"]) if row else {}
    try:
        bank, found, choose = read_columns(data, columns, saved)
    except NeedColumns as e:
        return {"choose": e.info}
    if columns and choose:
        saved[choose["key"]] = choose["guess"]
        conn.execute("INSERT INTO settings (key, value) VALUES ('import_columns', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (json.dumps(saved),))

    # The payee as you named it before, and the budget it was last booked on.
    known = [(simple(p["name"]), p) for p in known_payees if simple(p["name"])]
    for t in found:
        if not t["payee"] or "parts" in t:  # a Budget export already has its own names and budgets
            continue
        mine = simple(t["payee"])
        matches = [p for s, p in known if p["kind"] == t["kind"] and len(min(s, mine, key=len)) >= 4
                   and (mine.startswith(s) or s.startswith(mine))]
        if matches:
            best = max(matches, key=lambda p: len(simple(p["name"])))
            t["payee"], t["line"] = best["name"], best["line"]

    # Money coming in that's exactly what an advance still has open: probably it paid it back.
    advances = open_advances(conn)["items"]
    for t in found:
        if t["kind"] == "income" and "parts" not in t:
            match = next((a for a in advances if a["open"] == t["amount"]), None)
            if match:
                t["line"] = f"a{match['id']}"
                advances = [a for a in advances if a is not match]

    for t in found:
        if t.pop("cash", False) and not t.get("line"):
            t["line"] = "cash" if t["kind"] == "expense" else "deposit"

    # Already in Budget: the same kind and amount, within a few days. Each match is used once.
    # Money going out may have been added as an advance or as cash taken out. What was paid in
    # cash never shows up at the bank.
    used = set()
    for t in found:
        days = [d for d in (t["date"], t["paid_date"]) if d]
        start = (date.fromisoformat(min(days)) - timedelta(days=3)).isoformat()
        end = (date.fromisoformat(max(days)) + timedelta(days=3)).isoformat()
        same = next((k for k in (("expense", "advance", "cash"), ("income", "deposit")) if t["kind"] in k), (t["kind"],))
        account = t.setdefault("account", "bank")
        for r in conn.execute(
            f"SELECT id, date, payee FROM expenses WHERE kind IN ({', '.join('?' * len(same))}) AND account = ? AND amount_cents = ? AND "
            "(date BETWEEN ? AND ? OR paid_date BETWEEN ? AND ?) ORDER BY ABS(julianday(date) - julianday(?))",
            (*same, account, t["amount"], start, end, start, end, t["date"]),
        ):
            if r["id"] not in used:
                used.add(r["id"])
                t["duplicate"] = {"date": r["date"], "payee": r["payee"]}
                break

    # Budget lines of every month in the file, for choosing a budget per transaction.
    lines = {}
    for month in sorted({t["date"][:7] for t in found}):
        for c in categories_for(conn, month):
            for item in c["items"]:
                if item["budget"] is not None:
                    lines[f"i{item['id']}"] = {"value": f"i{item['id']}", "label": item["name"], "group": c["name"]}
            if c["single"]:
                lines[f"c{c['id']}"] = {"value": f"c{c['id']}", "label": c["name"]}
    # Budgets by name (from a Budget export): one covering the whole amount is chosen like a
    # suggestion; a split is kept as it is. A budget that doesn't exist here is left out.
    by_name = {(l.get("group") or l["label"], l["label"] if l.get("group") else ""): l for l in lines.values()}
    for t in found:
        parts = t.pop("parts", None)
        if not parts:
            continue
        known = [(by_name.get((p["category"], p["item"])), p) for p in parts]
        t["missing"] = [f"{p['category']} · {p['item']}" if p["item"] else p["category"] for l, p in known if not l]
        known = [(l, p) for l, p in known if l]
        if len(known) == 1 and known[0][1]["amount"] == t["amount"]:
            t["line"] = known[0][0]["value"]
        elif known:
            t["splits"] = [{"line": l["value"], "label": f"{l['group']} · {l['label']}" if l.get("group") else l["label"],
                            "amount": p["amount"]} for l, p in known]
    advances = open_advances(conn)["items"]
    for t in found:
        if t.get("line") not in lines and t.get("line") not in ("cash", "deposit") and not (t.get("line") or "").startswith("a"):
            t["line"] = None
    ordered = sorted(lines.values(), key=lambda l: (l.get("group") or l["label"], "group" in l, l["label"]))
    # `advances`: the advances still open, for money coming in to pay back ("a<id>").
    return {"bank": bank, "transactions": found, "lines": ordered, "choose": choose, "advances": advances}
