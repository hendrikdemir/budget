"""Cash: taking it out isn't spending, what's paid with it is, and bank files suggest it. Made-up data."""
from app import accounts, api, bank_import, export, outlook

from .base import AppTest
from .test_bank_import import HEADER, RABO_HEADER, rabo

GELDMAAT = ('"20261103","Geldmaat Main Street","NL00INGB0000000000","","GM","Af","70,00","Geldautomaat",'
            '"Pasvolgnr: 001 Datum: 02-11-2026 Tijd: 12:00"')


class CashTest(AppTest):
    def pay(self, amount, day, kind="expense", line=None, **more):
        splits = [{"item_id": int(line[1:]), "amount": amount}] if line else []
        api.save_transaction(self.conn, None, {"amount": amount, "date": day, "kind": kind, "payee": "Market",
                                               "account": "cash", "splits": splits, **more}, None)

    def balance(self, account, day="2026-11-15"):
        return accounts.expected_balance(self.conn, account, day)


class Balances(CashTest):
    def setUp(self):
        super().setUp()
        self.start_balance("bank", 100000, "2026-11-01")

    def test_taking_out_cash_moves_it(self):
        self.add(7000, "2026-11-05", kind="cash", payee="")
        self.assertEqual((self.balance("bank"), self.balance("cash")), (93000, 7000))
        totals = self.month("2026-11")["totals"]
        self.assertEqual((totals["spent"], totals["income"], totals["net"]), (0, 0, 0))
        self.add(2000, "2026-11-06", kind="deposit", payee="")
        self.assertEqual((self.balance("bank"), self.balance("cash")), (95000, 5000))
        self.assertEqual(self.month("2026-11")["totals"]["income"], 0)

    def test_paying_in_cash_is_spending_from_a_budget(self):
        food = self.item(self.category("Groceries"), "Food", 30000)
        self.add(7000, "2026-11-05", kind="cash", payee="")
        self.pay(1250, "2026-11-06", line=food)
        self.pay(500, "2026-11-07", kind="income")
        self.assertEqual((self.balance("bank"), self.balance("cash")), (93000, 6250))
        self.assertEqual(self.line("2026-11", food)["spent"], 1250)
        self.assertEqual(self.month("2026-11")["totals"]["income"], 500)

    def test_an_advance_in_cash_paid_back_in_cash(self):
        self.add(7000, "2026-11-05", kind="cash", payee="")
        self.pay(3000, "2026-11-06", kind="advance")
        advance = self.conn.execute("SELECT id FROM expenses WHERE kind = 'advance'").fetchone()["id"]
        self.assertEqual(self.balance("cash"), 4000)
        self.pay(3000, "2026-11-08", kind="income", repays=[{"advance_id": advance, "amount": 3000}])
        self.assertEqual((self.balance("bank"), self.balance("cash")), (93000, 7000))
        self.assertEqual(self.month("2026-11")["totals"]["income"], 0)

    def test_starts_by_itself_or_from_a_starting_balance(self):
        self.assertEqual(accounts.starting_point(self.conn, "cash"), (None, None))
        self.assertFalse(api.get_month(self.conn, None, None, {})["uses_cash"])
        self.add(7000, "2026-11-05", kind="cash", payee="")
        self.assertEqual(accounts.starting_point(self.conn, "cash"), (0, "2026-11-05"))
        self.assertTrue(api.get_month(self.conn, None, None, {})["uses_cash"])
        self.start_balance("cash", 2500, "2026-11-10")
        self.assertEqual(self.balance("cash"), 2500)  # earlier transactions are in it

    def test_cash_never_left_the_bank_on_another_day(self):
        self.pay(1250, "2026-11-06", paid_date="2026-10-30")
        self.assertIsNone(self.month("2026-11")["transactions"][0]["paid_date"])

    def test_history_keeps_its_first_month(self):
        self.conn.execute("DELETE FROM settings")
        self.add(1000, "2026-08-05")
        self.add(7000, "2026-10-05", kind="cash", payee="")
        months = accounts.year_history(self.conn, 2026)["months"]
        self.assertEqual([(m["month"], m["cash"]) for m in months], [("2026-08", None), ("2026-09", None), ("2026-10", 7000)])

    def outlook(self):
        return outlook.month_outlook(self.conn, "2026-11", self.month("2026-11"))

    def test_taking_out_cash_changes_nothing_ahead(self):
        self.start_balance("savings", 50000, "2026-11-01")
        self.category("Groceries", 30000)
        before, rows = self.outlook(), outlook.projection(self.conn)["rows"]
        self.add(7000, "2026-11-05", kind="cash", payee="")
        after = self.outlook()
        self.assertEqual((before.pop("cash"), after.pop("cash")), (0, 7000))
        self.assertEqual(after, before)
        self.assertEqual(outlook.projection(self.conn)["rows"], rows)
        self.pay(2000, "2026-11-06")  # spent outside the budgets: that does
        self.assertEqual(self.outlook()["balance"], before["balance"] - 2000)

    def test_only_what_is_in_the_bank_can_go_to_savings(self):
        self.add(95000, "2026-11-05", kind="cash", payee="")
        o = self.outlook()
        self.assertEqual((o["spare"], o["movable"]), (100000, 5000))


class FromABankFile(CashTest):
    def preview(self, data):
        return api.bank_import_preview(self.conn, None, data, None)["transactions"]

    def ing(self):
        return self.preview("\n".join([HEADER, GELDMAAT]).encode())

    def test_a_cash_machine_is_suggested_and_added(self):
        t = self.ing()[0]
        self.assertEqual((t["kind"], t["line"], t["date"], t["paid_date"]), ("expense", "cash", "2026-11-02", "2026-11-03"))
        api.bank_import_add(self.conn, None, {"transactions": [t]}, None)
        added = self.month("2026-11")["transactions"][0]
        self.assertEqual((added["kind"], added["payee"], added["description"]), ("cash", "", "Geldmaat Main Street"))
        self.assertEqual(self.balance("cash"), 7000)
        self.assertTrue(self.ing()[0]["duplicate"])

    def test_any_bank(self):
        rows = [RABO_HEADER, rabo("1", "2026-11-01", "-70,00", "", "Geldmaat Main Street", "ga", "Geldopname"),
                rabo("2", "2026-11-02", "+50,00", "", "Geldmaat Main Street", "gb", "Contante storting"),
                rabo("3", "2026-11-03", "-12,50", "", "Corner Grocer", "bc", "")]
        self.assertEqual([t["line"] for t in self.preview("\n".join(rows).encode())], ["cash", "deposit", None])

    def test_someone_who_books_it_on_a_budget_keeps_that(self):
        pocket = self.item(self.category("Fun"), "Pocket money", 30000)
        self.add(5000, "2026-10-01", pocket, payee="Geldmaat Main Street")
        self.assertEqual(self.ing()[0]["line"], pocket)

    def test_what_was_paid_in_cash_is_no_duplicate(self):
        self.pay(7000, "2026-11-02")
        self.assertNotIn("duplicate", self.ing()[0])

    def test_budgets_own_export_keeps_cash(self):
        self.add(7000, "2026-11-05", kind="cash", payee="")
        self.pay(1250, "2026-11-06")
        _, data = export.transactions_csv(self.conn, "2026-11", ",")
        found = bank_import.preview(self.conn, data, [])["transactions"]
        self.assertTrue(all(t.get("duplicate") for t in found))
        self.conn.execute("DELETE FROM expenses")
        api.bank_import_add(self.conn, None, {"transactions": found}, None)
        self.assertEqual(self.balance("cash"), 5750)
