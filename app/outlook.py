"""Looking ahead: is there enough for next month, and how will savings develop?

Next month's budget (minus what's already paid in advance) should be there on the 1st, in the
bank or in cash: taking out cash changes nothing here, as you still have it. Unspent budget that isn't carried over covers next month first; only what next
month doesn't need is savings. A shortfall beyond that has to come from savings. During
a month, the income its plans still expect counts too: it isn't in the bank yet, so a
shortfall is only a forecast until the income is in. Each income plan counts until money came in
for it (chosen in the transaction, or recognized by name; see received_by_plan()). The overview only brings it up in a
month's last week; before that it's too early to say. Likewise, the month's planned costs
that haven't been paid yet (beyond what was spent outside the budgets) still leave the bank.

The projection starts from all money in the bank, cash and savings today plus the income still
expected this month and the advances still to be paid back, minus its planned costs still to
pay (assuming the rest of this month's budget is spent). Each coming month adds expected income (plans) and
subtracts its budgets and planned expenses. Expected savings = the savings once the month is
settled: what's left in the bank after next month's budget is set aside goes to savings (or a
shortfall comes from it). A month's change is how much that adds to the expected savings of the
month before, or takes from it: money already set aside for the month isn't a cost again. Free to spend = what's above the buffer in that month and every later
one; needed later = what's above the buffer now but needed for a dip in a later month. The buffer is a number of months of budget, or a fixed amount.
"""
from datetime import date, timedelta

from .accounts import expected_balance, setting, starting_point
from .budgets import budget_total, month_data, open_advances
from .money import current_month, month_end, next_month, today

HORIZON = 12  # months ahead
READY_DAYS = 7  # the overview asks "ready for next month?" in a month's last week


def prepaid(data):
    """Budgeted spending of a month that already left the bank before the month began."""
    first = f"{data['month']}-01"
    return sum(sum(s["amount"] for s in t["splits"]) for t in data["transactions"]
               if t["kind"] == "expense" and t["paid_date"] and t["paid_date"] < first)


def set_aside(data):
    """What a month's budgets take in all, with the leftover carried into it: the money set
    aside for it before it begins."""
    return sum((l["budget"] or 0) + l["carried_in"] for g in data["groups"] for l in g["lines"])


def next_month_needs(conn, month):
    """What the month after `month` needs in the bank on its 1st."""
    data = month_data(conn, next_month(month))
    budget = set_aside(data)
    paid = prepaid(data)
    return {"budget": budget, "prepaid": paid, "needed": budget - paid}


def words(text):
    """Text as lowercase words, padded with spaces, to find whole words in it."""
    return " " + "".join(c if c.isalnum() else " " for c in text.lower()).strip() + " "


def same_name(text, plan):
    """Whether a payee or description names an income plan: one holds the other as whole words,
    like "Acme" and "Salary (Acme)"."""
    a, b = " ".join(words(text).split()), " ".join(words(plan["name"]).split())
    return len(a) >= 3 and len(b) >= 3 and (f" {a} " in words(plan["name"]) or f" {b} " in words(text))


def income_links(conn):
    """{transaction id: plan id or None} as chosen in the transaction dialog."""
    return {r["expense_id"]: r["plan_id"] for r in conn.execute("SELECT * FROM income_links")}


def received_by_plan(conn, month, data):
    """Which of a month's expected income (income plans) came in, from `data` (month_data).
    Income counts for the plan chosen for it; without a choice, for a plan with its payer's
    or description's name, or the plan earlier income from that payer was chosen for. Each plan:
    {id, name, amount, received, date}. `unmatched` is income Budget can't tell: it may be
    any expected income, so it lowers what's still expected; `extra` is income chosen as
    none of the plans."""
    from .budgets import received
    month_plans = [{"id": p["id"], "name": p["name"], "amount": amount_at(p, month), "received": 0, "date": None}
                   for p in plans(conn) if p["kind"] == "income" and falls_in(p, month)]
    by_id = {p["id"]: p for p in month_plans}
    links = income_links(conn)
    earlier = {}  # payee -> the plan it was last chosen for
    for r in conn.execute("""SELECT e.payee, l.plan_id FROM income_links l JOIN expenses e ON e.id = l.expense_id
                             WHERE l.plan_id IS NOT NULL ORDER BY e.date, e.id"""):
        earlier[words(r["payee"])] = r["plan_id"]
    unmatched = extra = 0
    found = [t for t in data["transactions"] if received(t) > 0]
    found.sort(key=lambda t: (t["id"] not in links, t["date"], t["id"]))  # chosen ones first
    for t in found:
        if t["id"] in links:
            plan = by_id.get(links[t["id"]])
        else:
            plan = by_id.get(earlier.get(words(t["payee"]))) or next(
                (p for p in month_plans if not p["received"] and (same_name(t["payee"], p) or same_name(t["description"], p))), None)
            if plan is None:
                unmatched += received(t)
                continue
        if plan is None:
            extra += received(t)
            continue
        plan["received"] += received(t)
        plan["date"] = max(plan["date"] or t["date"], t["date"])
    return {"plans": month_plans, "unmatched": unmatched, "extra": extra}


def income_to_come(conn, month, data):
    """Income a month's plans still expect, beyond what `data` (from month_data) already has: the
    plans nothing came in for yet, minus income that may be one of them."""
    found = received_by_plan(conn, month, data)
    return max(0, sum(p["amount"] for p in found["plans"] if not p["received"]) - found["unmatched"])


def costs_to_come(conn, month, data):
    """Planned costs of a month not yet paid: its plans' costs beyond what `data` (from
    month_data) already spent outside the budgets, where they're paid from."""
    return max(0, planned_in(plans(conn), "expense", month) - data["totals"]["outside"])


def cash_on(conn, day):
    """The cash you have at the end of `day`; 0 when there's none to keep track of."""
    return expected_balance(conn, "cash", day) or 0


def month_outlook(conn, month, data):
    """Whether the bank and cash will hold next month's budget on the 1st, for `month` with its
    `data` (from month_data)."""
    now = current_month()
    when = "past" if month < now else "current" if month == now else "future"
    rest = data["leftover"]["rest"]
    last_week = date.fromisoformat(month_end(month)) - timedelta(days=READY_DAYS - 1)
    result = {"month": month, "next": next_month(month), "end": month_end(month), "when": when,
              "too_early": when == "current" and today() < last_week.isoformat(),
              **data["leftover"], **next_month_needs(conn, month), "balance": None}
    if when == "future":
        return result
    day = month_end(month) if when == "past" else today()
    bank = expected_balance(conn, "bank", day)
    if bank is None:
        return result
    cash = cash_on(conn, day)
    balance = bank + cash
    expected = income_to_come(conn, month, data) if when == "current" else 0
    costs = costs_to_come(conn, month, data) if when == "current" else 0
    available = balance + expected - costs
    needed, without_rest = result["needed"], available - rest  # the balance includes the unspent budget
    result.update(
        balance=balance,
        cash=cash,                                              # the part of the balance that's cash
        expected_income=expected,
        expected_costs=costs,
        no_income_yet=when == "current" and not expected and not data["totals"]["income"],
        keep_for_next=min(rest, max(0, needed - without_rest)),  # part of the leftover next month needs
        saveable=max(0, min(rest, available - needed, bank)),   # part of the leftover that can be saved (from the bank)
        short=max(0, needed - available),                       # still missing with the leftover kept
        short_if_spent=max(0, needed - without_rest),           # missing if the rest of the budget is spent
        spare=max(0, available - needed),                       # everything beyond what next month needs
        movable=max(0, min(available - needed, bank)),          # as far as it's in the bank, to move to savings
    )
    return result


# ---- Plans ----

def plans(conn):
    changes = {}
    for r in conn.execute("SELECT * FROM plan_changes ORDER BY start_month"):
        changes.setdefault(r["plan_id"], []).append({"id": r["id"], "start_month": r["start_month"], "amount": r["amount_cents"]})
    return [
        {"id": r["id"], "kind": r["kind"], "name": r["name"], "amount": r["amount_cents"],
         "start_month": r["start_month"], "end_month": r["end_month"], "every_months": r["every_months"],
         "changes": changes.get(r["id"], [])}
        for r in conn.execute("SELECT * FROM plans ORDER BY kind, start_month, name")
    ]


def amount_at(plan, month):
    """A plan's amount in a month: the latest change from that month or before, else its starting amount."""
    amount = plan["amount"]
    for change in plan["changes"]:
        if change["start_month"] <= month:
            amount = change["amount"]
    return amount


def months_between(first, second):
    """Whole months from `first` to `second` ("YYYY-MM"), e.g. 2026-12 to 2027-02 is 2."""
    return (int(second[:4]) - int(first[:4])) * 12 + int(second[5:7]) - int(first[5:7])


def falls_in(plan, month):
    """Whether a plan has an amount in `month`: between its start and end, and for a plan that
    repeats every few months, a whole number of those after its start."""
    return (plan["start_month"] <= month and (not plan["end_month"] or plan["end_month"] >= month)
            and months_between(plan["start_month"], month) % plan["every_months"] == 0)


def planned_in(all_plans, kind, month):
    return sum(amount_at(p, month) for p in all_plans if p["kind"] == kind and falls_in(p, month))


def income_total(conn):
    """Expected income this month from all plans, and the first month within the horizon
    in which that total changes (or None)."""
    all_plans = plans(conn)
    month = current_month()
    total = planned_in(all_plans, "income", month)
    change = None
    for _ in range(HORIZON):
        month = next_month(month)
        amount = planned_in(all_plans, "income", month)
        if amount != total:
            change = {"month": month, "amount": amount}
            break
    now = current_month()
    return {"month": now, "amount": total, "change": change, "to_come": income_to_come(conn, now, month_data(conn, now))}


# ---- Projection ----

def buffer_setting(conn):
    return {"mode": setting(conn, "buffer_mode") or "months",
            "months": float(setting(conn, "buffer_months") or 1),
            "amount": int(setting(conn, "buffer_amount") or 0)}


def projection(conn):
    bank, savings = (expected_balance(conn, a, today()) for a in ("bank", "savings"))
    if bank is None or savings is None or None in (starting_point(conn, "bank")[0], starting_point(conn, "savings")[0]):
        return {"visible": False}
    all_plans = plans(conn)
    now = current_month()
    following = next_month(now)
    months = [now]
    for _ in range(HORIZON + 1):
        months.append(next_month(months[-1]))
    budget_of = {m: budget_total(conn, m) for m in months}
    # Next month: its budget plus what's carried into it, minus bills already paid. Carried
    # money is assumed to be spent then; it isn't savings.
    needs = next_month_needs(conn, now)
    still_to_pay = lambda m: needs["needed"] if m == following else budget_of[m]
    buffer = buffer_setting(conn)
    buffer_for = lambda m: buffer["amount"] if buffer["mode"] == "amount" else round(budget_of[m] * buffer["months"])

    current = month_data(conn, now)
    to_come = income_to_come(conn, now, current)
    costs = costs_to_come(conn, now, current)
    owed = open_advances(conn)["total"]  # yours, only not back in the bank yet
    total = bank + cash_on(conn, today()) + savings - current["leftover"]["rest"] + to_come + owed - costs
    rows = []
    for k, month in enumerate(months[:HORIZON + 1]):
        row = {"month": month, "now": k == 0}
        if k == 0:
            # "planned" is what was spent outside the budgets, or the planned costs if more.
            # The change starts from the money set aside for this month; its income then pays
            # what's spent (the rest of the budgets too) and what's set aside for next month.
            totals = current["totals"]
            row.update(income=totals["income"] + to_come, budget=totals["budget"], planned=totals["outside"] + costs,
                       change=set_aside(current) + totals["income"] + to_come - totals["spent"] - costs
                       - current["leftover"]["rest"] - needs["budget"])
        else:
            row.update(income=planned_in(all_plans, "income", month),
                       budget=needs["budget"] if month == following else budget_of[month],
                       planned=planned_in(all_plans, "expense", month))
            total += row["income"] - still_to_pay(month) - row["planned"]
        after = next_month(month)
        row["savings"] = total - still_to_pay(after)
        if k:
            row["change"] = row["savings"] - rows[-1]["savings"]
        row["buffer"] = buffer_for(after)
        row["above"] = row["savings"] - row["buffer"]  # savings above the buffer this month
        rows.append(row)

    # Free to spend in a month is limited by every month after it: money is only free if
    # no later month needs it to stay above the buffer. A later shortfall means nothing is free.
    lowest = None
    for row in reversed(rows):
        lowest = row["above"] if lowest is None else min(lowest, row["above"])
        row["free"] = max(0, lowest)
        row["later"] = max(0, row["above"]) - row["free"]
    low = min(rows, key=lambda r: r["above"])  # the first of the lowest points
    first_below = next((r["month"] for r in rows if r["above"] < 0), None)
    ready = month_outlook(conn, now, current)  # the same answer as on the overview
    return {"visible": True, "savings_today": savings, "rows": rows, "buffer": buffer, "owed": owed,
            "next_month": {"month": following, "short": ready["short"], "short_if_spent": ready["short_if_spent"],
                           "awaiting_income": bool(ready["expected_income"] or ready["no_income_yet"])},
            "low_month": low["month"], "low_above": low["above"], "first_below": first_below}
