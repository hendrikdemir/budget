"""Advances: money paid for someone else that you get back (), and the
income that pays them back. They count in the bank balance, never as spending or income."""
from app import accounts, api, bank_import, budgets, export, outlook
from app.money import ApiError

from .base import AppTest


class Advances(AppTest):
    def setUp(self):
        super().setUp()
        self.start_balance("bank", 100000, "2026-11-01")
        self.food = self.item(self.category("Groceries"), "Food", 30000)
        self.add(4150, "2026-11-09", kind="advance", payee="Hotel")
        self.advance = self.last_id()

    def last_id(self):
        return self.conn.execute("SELECT MAX(id) AS id FROM expenses").fetchone()["id"]

    def income(self, amount, repays, day="2026-11-25", transaction_id=None, splits=()):
        api.save_transaction(self.conn, transaction_id, {
            "amount": amount, "date": day, "kind": "income", "payee": "Employer", "splits": list(splits),
            "repays": [{"advance_id": i, "amount": a} for i, a in repays]}, None)
        return transaction_id or self.last_id()

    def bank(self):
        return accounts.expected_balance(self.conn, "bank", "2026-11-30")

    def test_it_leaves_the_bank_but_isnt_spending(self):
        totals = self.month("2026-11")["totals"]
        self.assertEqual((totals["spent"], totals["outside"], totals["income"]), (0, 0, 0))
        self.assertEqual(self.bank(), 100000 - 4150)
        self.assertEqual(budgets.open_advances(self.conn), {"total": 4150, "items": [
            {"id": self.advance, "date": "2026-11-09", "amount": 4150, "payee": "Hotel", "description": "", "open": 4150}]})

    def test_paid_back_on_its_own_it_isnt_income(self):
        self.income(4150, [(self.advance, 4150)])
        self.assertEqual(self.month("2026-11")["totals"]["income"], 0)
        self.assertEqual(self.bank(), 100000)
        self.assertEqual(budgets.open_advances(self.conn)["items"], [])
        advance = next(t for t in self.month("2026-11")["transactions"] if t["id"] == self.advance)
        self.assertEqual((advance["open"], [r["amount"] for r in advance["repaid_by"]]), (0, [4150]))

    def test_paid_back_with_the_salary_only_the_salary_is_income(self):
        salary = self.income(304150, [(self.advance, 4150)], splits=[{"item_id": int(self.food[1:]), "amount": 5000}])
        data = self.month("2026-11")
        self.assertEqual(data["totals"]["income"], 300000)
        self.assertEqual(self.line("2026-11", self.food)["extra"], 5000)
        self.assertEqual(self.bank(), 100000 - 4150 + 304150)
        row = next(t for t in data["transactions"] if t["id"] == salary)
        self.assertEqual(row["repays"], [{"advance_id": self.advance, "amount": 4150, "date": "2026-11-09", "payee": "Hotel",
                                          "description": ""}])
        # In the history and the outlook, too.
        self.assertEqual(api.year_history(self.conn, None, None, {"year": ["2026"]})["months"], [])  # November isn't over yet
        self.on("2026-12-02")
        self.assertEqual(api.year_history(self.conn, None, None, {"year": ["2026"]})["months"][-1]["income"], 300000)

    def test_paid_back_in_parts(self):
        first = self.income(1000, [(self.advance, 1000)])
        self.assertEqual(budgets.open_advances(self.conn)["total"], 3150)
        with self.assertRaises(ApiError) as e:
            self.income(3500, [(self.advance, 3500)])
        self.assertEqual(e.exception.message, "errors.advanceOverpaid")
        # Changing the first payment back counts what it paid itself as still open.
        self.income(4150, [(self.advance, 4150)], transaction_id=first)
        self.assertEqual(budgets.open_advances(self.conn)["total"], 0)

    def test_paying_back_and_budget_parts_cant_exceed_the_amount(self):
        with self.assertRaises(ApiError) as e:
            self.income(3000, [(self.advance, 4150)], splits=[{"item_id": int(self.food[1:]), "amount": 500}])
        self.assertEqual(e.exception.message, "errors.repaysTooHigh")

    def test_a_paid_back_advance_keeps_what_was_paid(self):
        self.income(2000, [(self.advance, 2000)])
        change = {"date": "2026-11-09", "payee": "Hotel"}
        with self.assertRaises(ApiError) as e:
            api.save_transaction(self.conn, self.advance, {**change, "amount": 1500, "kind": "advance"}, None)
        self.assertEqual(e.exception.message, "errors.advanceRepaidAmount")
        with self.assertRaises(ApiError) as e:
            api.save_transaction(self.conn, self.advance, {**change, "amount": 4150, "kind": "expense"}, None)
        self.assertEqual(e.exception.message, "errors.advanceRepaidKind")
        api.save_transaction(self.conn, self.advance, {**change, "amount": 3000, "kind": "advance"}, None)
        self.assertEqual(budgets.open_advances(self.conn)["total"], 1000)

    def test_an_expense_can_become_an_advance(self):
        self.add(4500, "2026-11-10", line=self.food, payee="Hotel")
        hotel = self.last_id()
        api.save_transaction(self.conn, hotel, {"amount": 4500, "date": "2026-11-10", "kind": "advance", "payee": "Hotel",
                                                "splits": [{"item_id": int(self.food[1:]), "amount": 4500}]}, None)
        self.assertEqual(self.line("2026-11", self.food)["spent"], 0)  # its budget is dropped
        self.assertEqual(budgets.open_advances(self.conn)["total"], 4150 + 4500)

    def test_deleting_either_side_undoes_paying_back(self):
        salary = self.income(304150, [(self.advance, 4150)])
        api.delete_transaction(self.conn, self.advance, None, None)
        self.assertEqual(self.month("2026-11")["totals"]["income"], 304150)
        self.add(4150, "2026-11-09", kind="advance", payee="Hotel")
        self.income(304150, [(self.last_id(), 4150)], transaction_id=salary)
        api.delete_transaction(self.conn, salary, None, None)
        self.assertEqual(budgets.open_advances(self.conn)["total"], 4150)

    def test_only_income_pays_back(self):
        api.save_transaction(self.conn, None, {"amount": 4150, "date": "2026-11-20", "kind": "expense", "payee": "Shop",
                                               "repays": [{"advance_id": self.advance, "amount": 4150}]}, None)
        self.assertEqual(budgets.open_advances(self.conn)["total"], 4150)
        with self.assertRaises(ApiError):
            self.income(4150, [(self.last_id(), 4150)])  # not an advance

    def test_the_outlook_counts_it_as_coming_back(self):
        self.start_balance("savings", 0, "2026-11-01")
        before = outlook.projection(self.conn)
        self.assertEqual(before["owed"], 4150)
        self.income(4150, [(self.advance, 4150)], day=self.TODAY)
        after = outlook.projection(self.conn)
        self.assertEqual(after["owed"], 0)
        self.assertEqual(after["rows"][0]["savings"], before["rows"][0]["savings"])  # it's the same money

    def test_export_and_import_again(self):
        self.income(304150, [(self.advance, 4150)])
        _, data = export.transactions_csv(self.conn, "2026-11")
        rows = data.decode("utf-8-sig").splitlines()
        self.assertEqual(rows[1:], [
            "2026-11-09,2026-11-09,Advance,Hotel,,,,-41.50,-41.50,Bank",
            "2026-11-25,2026-11-25,Income,Employer,,,,3000.00,3041.50,Bank",
            "2026-11-25,2026-11-25,Reimbursement,Employer,,,,41.50,3041.50,Bank",
        ])
        _, found = bank_import.read_file(data)
        self.assertEqual([(t["kind"], t["amount"], t["parts"]) for t in found],
                         [("advance", 4150, []), ("income", 304150, [])])


class ImportingAdvances(AppTest):
    ING = ('"Datum";"Naam / Omschrijving";"Rekening";"Tegenrekening";"Code";"Af Bij";"Bedrag (EUR)";"Mutatiesoort";"Mededelingen"\n'
           '"20261109";"Hotel";"NL00";"";"GT";"Af";"41,50";"Online bankieren";"Omschrijving: booking"\n'
           '"20261120";"Employer";"NL00";"";"GT";"Bij";"41,50";"Overschrijving";"Omschrijving: expenses"\n'
           '"20261125";"Employer";"NL00";"";"GT";"Bij";"3041,50";"Overschrijving";"Omschrijving: salary"\n')

    def test_an_expense_as_an_advance_and_income_paying_it_back(self):
        preview = bank_import.preview(self.conn, self.ING.encode(), [])
        paid, back, salary = preview["transactions"]
        api.bank_import_add(self.conn, None, {"transactions": [{**paid, "line": "advance"}]}, None)
        advance = budgets.open_advances(self.conn)["items"][0]
        self.assertEqual((advance["payee"], advance["open"]), ("Hotel", 4150))

        # The same file again: the paid is recognised, and money coming in for exactly what's
        # open is suggested to pay it back.
        preview = bank_import.preview(self.conn, self.ING.encode(), [])
        paid, back, salary = preview["transactions"]
        self.assertEqual(paid["duplicate"]["payee"], "Hotel")
        self.assertEqual(back["line"], f"a{advance['id']}")
        self.assertIsNone(salary["line"])
        self.assertEqual([a["id"] for a in preview["advances"]], [advance["id"]])

        # Paying back from a larger amount takes only what's open; the rest is income.
        api.bank_import_add(self.conn, None, {"transactions": [{**salary, "line": back["line"]}]}, None)
        self.assertEqual(budgets.open_advances(self.conn)["total"], 0)
        self.assertEqual(self.month("2026-11")["totals"]["income"], 300000)
