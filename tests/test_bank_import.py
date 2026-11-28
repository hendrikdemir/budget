"""Reading bank exports, suggestions, and adding the reviewed transactions. Made-up data only."""
from app import api, bank_import, export
from app.money import ApiError

from .base import AppTest

HEADER = '"Datum","Naam / Omschrijving","Rekening","Tegenrekening","Code","Af Bij","Bedrag (EUR)","Mutatiesoort","Mededelingen"'
ROWS = [
    '"20261102","BCK*CORNER GROCER 0042 NLD","NL00INGB0000000000","","BA","Af","12,50","Betaalautomaat",'
    '"Kaartnr: 1234 56** **** 7890 Datum: 01-11-2026 Tijd: 17:42 Apple Pay Valutadatum: 02-11-2026"',
    '"20261101","Oakwood Rentals","NL00INGB0000000000","NL00BANK0123456789","GT","Af","1.234,56","Online bankieren",'
    '"Naam: Oakwood Rentals Omschrijving: Rent November IBAN: NL00BANK0123456789 Valutadatum: 01-11-2026"',
    '"20261101","Oranje Spaarrekening","NL00INGB0000000000","","GT","Bij","100,00","Online bankieren",'
    '"Van Oranje spaarrekening A12345678 Valutadatum: 01-11-2026"',
    '"20261103","Northwind Ltd","NL00INGB0000000000","NL00BANK0000000001","GT","Bij","2.850,00","Online bankieren",'
    '"Naam: Northwind Ltd Omschrijving: Salary IBAN: NL00BANK0000000001"',
]
ING = "\n".join([HEADER, *ROWS]).encode()


class ReadingIng(AppTest):
    def read(self, data=ING):
        bank, found = bank_import.read_file(data)
        self.assertEqual(bank, "ING")
        return found

    def test_a_card_payment(self):
        t = self.read()[0]
        self.assertEqual((t["date"], t["paid_date"], t["amount"], t["kind"]), ("2026-11-01", "2026-11-02", 1250, "expense"))
        self.assertEqual(t["payee"], "Corner Grocer 0042")  # provider and country dropped, capitals tidied

    def test_a_transfer_with_a_description(self):
        t = self.read()[1]
        self.assertEqual((t["amount"], t["payee"], t["description"], t["paid_date"]), (123456, "Oakwood Rentals", "Rent November", None))

    def test_savings_transfers_and_income(self):
        found = self.read()
        self.assertEqual((found[2]["kind"], found[2]["payee"]), ("withdraw", ""))
        self.assertEqual((found[3]["kind"], found[3]["amount"]), ("income", 285000))

    def test_semicolon_separated_exports(self):
        self.assertEqual(len(self.read(ING.replace(b'","', b'";"'))), 4)

    def test_no_transactions(self):
        with self.assertRaises(ApiError):
            bank_import.read_file(HEADER.encode())


RABO_HEADER = ('"IBAN/BBAN","Munt","BIC","Volgnr","Datum","Rentedatum","Bedrag","Saldo na trn","Tegenrekening IBAN/BBAN",'
               '"Naam tegenpartij","Naam uiteindelijke partij","Naam initiërende partij","BIC tegenpartij","Code","Batch ID",'
               '"Transactiereferentie","Machtigingskenmerk","Incassant ID","Betalingskenmerk","Omschrijving-1","Omschrijving-2",'
               '"Omschrijving-3","Reden retour","Oorspr bedrag","Oorspr munt","Koers"')


def rabo(number, day, amount, account, name, code, notes):
    return (f'"NL00BANK0000000000","EUR","BANKNL2A","{number}","{day}","{day}","{amount}","+1000,00","{account}",'
            f'"{name}","","","","{code}","","","","","","{notes}","","","","","",""')


# Made-up files shaped like a few banks' exports, read without a reader of their own.
RABO = "\n".join([
    RABO_HEADER,
    rabo("000000000000001", "2026-11-01", "-12,50", "", "CORNER GROCER 0042", "bc", ""),
    rabo("000000000000002", "2026-11-01", "-1234,56", "NL00BANK0123456789", "Oakwood Rentals", "tb", "Rent November"),
    rabo("000000000000003", "2026-11-02", "-100,00", "NL00BANK0000000001", "J. Doe", "tb", "Naar Oranje Spaarrekening"),
    rabo("000000000000004", "2026-11-03", "+2850,00", "NL00BANK0000000001", "Northwind Ltd", "cb", "Salary"),
]).encode("cp1252")  # older exports aren't UTF-8
BUNQ = "\n".join([
    '"Date";"Interest Date";"Amount";"Account";"Counterparty";"Name";"Description"',
    '"2026-11-01";"2026-11-01";"-12,50";"NL00BANK0000000000";"";"CORNER GROCER";"CORNER GROCER AMSTERDAM, NL"',
    '"2026-11-01";"2026-11-01";"-1.234,56";"NL00BANK0000000000";"NL00BANK0123456789";"Oakwood Rentals";"Rent November"',
    '"2026-11-03";"2026-11-03";"2.850,00";"NL00BANK0000000000";"NL00BANK0000000001";"Northwind Ltd";"Salary"',
]).encode()
SIGNLESS = "\n".join([
    "Boekdatum,Rekening,Bedrag,Debet/Credit,Naam tegenrekening,Omschrijving",
    "03/11/2026,NL00BANK0000000000,12.50,Debet,Corner Grocer,",
    "13/11/2026,NL00BANK0000000000,2850.00,Credit,Northwind Ltd,Salary",
]).encode()
HEADLESS = "\n".join([
    '"03-11-2026","NL00BANK0000000000","1.000,00","12,50","Debet","Corner Grocer","Card payment"',
    '"04-11-2026","NL00BANK0000000000","987,50","2.850,00","Credit","Northwind Ltd","Salary"',
]).encode()
COLUMNS = {"date": 0, "amount": 3, "direction": 4, "payee": 5, "description": 6}


class ReadingAnyBank(AppTest):
    """A CSV from a bank without its own reader: the columns are recognised, or chosen once."""

    def preview(self, data, columns=None):
        return bank_import.preview(self.conn, data, [], columns)

    def test_recognised_by_their_names(self):
        card, rent, saved, salary = self.preview(RABO)["transactions"]
        self.assertEqual((card["date"], card["amount"], card["kind"], card["payee"], card["description"]),
                         ("2026-11-01", 1250, "expense", "Corner Grocer 0042", ""))
        self.assertEqual((rent["amount"], rent["payee"], rent["description"]), (123456, "Oakwood Rentals", "Rent November"))
        self.assertEqual((saved["kind"], saved["payee"]), ("save", ""))
        self.assertEqual((salary["kind"], salary["amount"]), ("income", 285000))
        p = self.preview(BUNQ)
        self.assertEqual((p["bank"], p["choose"]["guess"]), (None, {"date": 0, "amount": 2, "direction": None, "payee": 5, "description": 6}))
        self.assertEqual([(t["payee"], t["amount"], t["kind"]) for t in p["transactions"]],
                         [("Corner Grocer", 1250, "expense"), ("Oakwood Rentals", 123456, "expense"), ("Northwind Ltd", 285000, "income")])

    def test_a_column_for_in_or_out_and_dates_day_first(self):
        card, salary = self.preview(SIGNLESS)["transactions"]
        self.assertEqual((card["date"], card["kind"], card["amount"]), ("2026-11-03", "expense", 1250))
        self.assertEqual((salary["date"], salary["kind"]), ("2026-11-13", "income"))
        us = SIGNLESS.replace(b"13/11/2026", b"11/23/2026")
        self.assertEqual([t["date"] for t in self.preview(us)["transactions"]], ["2026-03-11", "2026-11-23"])

    def test_without_a_header_it_asks_once(self):
        ask = self.preview(HEADLESS)["choose"]
        self.assertEqual((ask["header"], len(ask["rows"]), ask["guess"]["date"]), (None, 2, 0))
        self.assertNotIn("transactions", self.preview(HEADLESS))
        first = self.preview(HEADLESS, COLUMNS)["transactions"]
        self.assertEqual([(t["payee"], t["amount"], t["kind"], t["description"]) for t in first],
                         [("Corner Grocer", 1250, "expense", "Card payment"), ("Northwind Ltd", 285000, "income", "Salary")])
        self.assertEqual(self.preview(HEADLESS)["transactions"], first)  # remembered for files like it

    def test_unknown_names_ask_and_a_wrong_choice_asks_again(self):
        data = b"When;How much;Who\n2026-11-01;-12,50;Corner Grocer\n"
        self.assertEqual(self.preview(data)["choose"]["header"], ["When", "How much", "Who"])
        self.assertTrue(self.preview(data, {"date": 0, "amount": 2, "payee": 1})["choose"]["failed"])
        self.assertTrue(self.preview(data, {"date": "x"})["choose"]["failed"])
        self.assertEqual(self.preview(data, {"date": 0, "amount": 1, "payee": 2})["transactions"][0]["amount"], 1250)

    def test_other_files_are_refused(self):
        for data in (b"just some text", b"\x00\x01\x02"):
            with self.assertRaises(ApiError):
                self.preview(data)
        with self.assertRaises(ApiError):
            self.preview(RABO_HEADER.encode())  # no transactions

    def test_columns_from_the_page(self):
        api.bank_import_preview(self.conn, None, HEADLESS, {"columns": ['{"date": 0, "amount": 3, "payee": 5}']})
        with self.assertRaises(ApiError):
            api.bank_import_preview(self.conn, None, HEADLESS, {"columns": ["[1, 2]"]})


class Amounts(AppTest):
    def test_bank_amounts(self):
        for text, expected in [("12,50", 1250), ("-1.234,56", 123456), ("+1234,56", 123456), ("1,234.56", 123456),
                               ("1234.5", 123450), ("7", 700)]:
            self.assertEqual(bank_import.cents(text), expected, text)


class Suggestions(AppTest):
    def test_known_payee_and_budget(self):
        food = self.item(self.category("Groceries"), "Food", 30000)
        self.add(2000, "2026-10-01", food, payee="Corner Grocer")
        t = api.bank_import_preview(self.conn, None, ING, None)["transactions"][0]
        self.assertEqual((t["payee"], t["line"]), ("Corner Grocer", food))

    def test_each_existing_transaction_is_a_duplicate_only_once(self):
        two = "\n".join([HEADER, ROWS[1], ROWS[1]]).encode()
        self.add(123456, "2026-10-30", payee="Oakwood Rentals")
        found = api.bank_import_preview(self.conn, None, two, None)["transactions"]
        self.assertEqual([bool(t.get("duplicate")) for t in found], [True, False])


class Adding(AppTest):
    def test_all_or_nothing(self):
        good = {"date": "2026-11-01", "amount": 1250, "kind": "expense", "payee": "Corner Grocer", "description": "", "line": None}
        bad = {**good, "payee": ""}
        with self.assertRaises(ApiError):
            api.bank_import_add(self.conn, None, {"transactions": [good, bad]}, None)
        self.conn.rollback()  # what the server does when a request fails
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM expenses").fetchone()[0], 0)

    def test_a_budget_covers_the_whole_amount(self):
        food = self.item(self.category("Groceries"), "Food", 30000)
        t = {"date": "2026-11-01", "amount": 1250, "kind": "expense", "payee": "Corner Grocer", "description": "", "line": food}
        api.bank_import_add(self.conn, None, {"transactions": [t]}, None)
        self.assertEqual(self.line("2026-11", food)["spent"], 1250)


class BudgetExportImport(AppTest):
    """Reading Budget's own CSV export back in, splits and all."""

    def setUp(self):
        super().setUp()
        cat = self.category("Groceries")
        self.food = self.item(cat, "Food", 30000)
        self.home = self.item(cat, "Household", 5000)
        api.save_transaction(self.conn, None, {"amount": 4831, "date": "2026-11-07", "kind": "expense", "payee": "=Shop",
                                               "splits": [{"item_id": int(self.food[1:]), "amount": 4632},
                                                          {"item_id": int(self.home[1:]), "amount": 199}]}, None)
        self.add(1000, "2026-11-08", self.food, payee="Bakery")
        self.add(250000, "2026-11-01", kind="income", payee="Employer")

    def preview(self, decimal=","):
        _, data = export.transactions_csv(self.conn, "2026-11", decimal)
        return bank_import.preview(self.conn, data, [])

    def test_reads_back_what_was_exported(self):
        p = self.preview()
        self.assertEqual(p["bank"], "Budget")
        shop = next(t for t in p["transactions"] if t["payee"] == "=Shop")
        self.assertEqual((shop["amount"], shop["kind"]), (4831, "expense"))
        self.assertEqual([(s["line"], s["amount"]) for s in shop["splits"]], [(self.food, 4632), (self.home, 199)])
        bakery = next(t for t in p["transactions"] if t["payee"] == "Bakery")
        self.assertEqual((bakery["line"], bakery.get("splits")), (self.food, None))
        self.assertTrue(all(t.get("duplicate") for t in p["transactions"]))  # they're in Budget already

    def test_adds_splits_into_another_budget(self):
        p = self.preview(".")
        self.conn.execute("DELETE FROM splits")
        self.conn.execute("DELETE FROM expenses")
        api.bank_import_add(self.conn, None, {"transactions": p["transactions"]}, None)
        self.assertEqual(self.line("2026-11", self.food)["spent"], 4632 + 1000)
        self.assertEqual(self.line("2026-11", self.home)["spent"], 199)

    def test_identical_transactions_stay_separate(self):
        for _ in range(2):
            self.add(350, "2026-11-09", self.food, payee="Cafe")  # on a budget
            self.add(500, "2026-11-09", payee="Kiosk")            # outside any budget
        found = [t for t in self.preview(".")["transactions"] if t["payee"] in ("Cafe", "Kiosk")]
        self.assertEqual(sorted((t["payee"], t["amount"], t["line"]) for t in found),
                         [("Cafe", 350, self.food)] * 2 + [("Kiosk", 500, None)] * 2)

    def test_unknown_budget_stays_outside(self):
        _, data = export.transactions_csv(self.conn, "2026-11", ",")
        data = data.replace(b"Household", b"Pets")
        shop = next(t for t in bank_import.preview(self.conn, data, [])["transactions"] if t["payee"] == "=Shop")
        self.assertEqual((shop["missing"], [s["line"] for s in shop["splits"]]), (["Groceries · Pets"], [self.food]))
