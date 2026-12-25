"""The page itself, in WebKit (the engine of the Mac app), with real clicks: every page and
dialog in English and Dutch, in Simple and Extended mode, at desktop and phone width, without
errors, untranslated keys or anything wider than the window; names shown as text whatever they
contain; and a new user's first steps.

Needs Playwright with WebKit (in .venv-build, see packaging/make_screenshots.py); without it
these tests are skipped. Run them with:  .venv-build/bin/python -m unittest tests.test_page
"""
import re
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # the app itself doesn't need Playwright
    sync_playwright = None

from app import api, db, demo
from app.web import make_server

KEY = re.compile(r"\b(?:app|common|overview|budgets|transaction|accounts|outlook|history|settings|backup|import|updates|guide|help|errors)\.[a-z]\w+")
SIZES = {"desktop": (1100, 900), "phone": (390, 844)}
# A name that would run a script if it were ever put into the page as HTML.
HOSTILE = '<img src=x onerror="window.injected=1">'


@unittest.skipIf(sync_playwright is None, "Playwright isn't installed (see the top of this file)")
class PageTest(unittest.TestCase):
    seed = None  # what to put in the data before the browser opens

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        db.use_data_dir(Path(cls.folder.name))
        db.migrate()
        if cls.seed:
            cls.seed()
        cls.server = make_server(0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/"
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.webkit.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.folder.cleanup()

    def settings(self, **values):
        with db.session() as conn:
            api.save_settings(conn, None, values, None)

    def open(self, hash_="", size="desktop", scheme="light"):
        """A fresh page; fails the test on any error in it."""
        width, height = SIZES[size]
        page = self.browser.new_page(viewport={"width": width, "height": height}, color_scheme=scheme, locale="en-GB")
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("console", lambda m: m.type == "error" and self.errors.append(m.text))
        page.goto(self.url + hash_)
        page.wait_for_selector("#month-btn:not(:empty)", state="attached")  # (the page's security policy allows no wait_for_function)
        page.wait_for_timeout(300)
        self.addCleanup(page.close)
        return page

    def check(self, page, where):
        """No errors, no untranslated keys and nothing wider than the window."""
        page.wait_for_timeout(250)
        self.assertEqual(self.errors, [], where)
        text = page.evaluate("document.body.innerText")
        self.assertEqual(KEY.findall(text), [], f"untranslated in {where}")
        overflow = page.evaluate("""() => [...document.querySelectorAll('body *')].filter((el) => {
            const box = el.getBoundingClientRect();
            return box.width && box.right > innerWidth + 1 && !el.closest('.table-wrap, .hist-plot, [hidden]');
          }).map((el) => el.tagName + '.' + el.className).slice(0, 5)""")
        self.assertEqual(overflow, [], f"wider than the window in {where}")


class EveryScreen(PageTest):
    """The made-up household, everywhere."""
    seed = staticmethod(demo.seed)

    def dialogs(self, page, where, extended):
        for opener, dialog in [("#settings-btn", "#settings"), ("#manage-btn", "#manager"), ("#add-btn", "#expense-dialog"),
                               ("#income-btn", "#expense-dialog"), ('.account-row[data-account="bank"]', "#balance-dialog"),
                               ('.account-row[data-account="cash"]', "#balance-dialog")]:
            page.locator(opener).first.click()
            page.wait_for_selector(f"{dialog}[open]")
            self.check(page, f"{where}, {dialog}")
            page.keyboard.press("Escape")
            page.wait_for_selector(f"{dialog}:not([open])", state="attached")
        page.click("#add-btn")
        page.wait_for_selector("#expense-dialog[open]")
        page.click('#kind-options [data-kind="transfer"]')
        page.click('#transfer-account [data-account="cash"]')
        self.check(page, f"{where}, taking out cash")
        page.keyboard.press("Escape")
        page.wait_for_selector("#expense-dialog:not([open])", state="attached")
        self.import_any_bank(page, where)
        if extended:
            page.click("#add-btn")
            page.wait_for_selector("#expense-dialog[open]")
            page.click("#advance-toggle .check-label")
            self.check(page, f"{where}, reimbursable expense")
            page.keyboard.press("Escape")
            page.wait_for_selector("#expense-dialog:not([open])", state="attached")
            if page.locator(".advance-repaid").count():  # the demo's open advance, from the 3rd
                page.locator(".advance-repaid").first.click()
                page.wait_for_selector("#expense-dialog[open]")
                self.check(page, f"{where}, paid back")
                page.keyboard.press("Escape")
                page.wait_for_selector("#expense-dialog:not([open])", state="attached")
            page.goto(self.url + "#outlook")
            page.wait_for_selector("#outlook-chart svg")
            self.check(page, f"{where}, Outlook")
            page.click('[data-add-plan="income"]')
            page.wait_for_selector("#plan-dialog[open]")
            self.check(page, f"{where}, plan")
            page.keyboard.press("Escape")
            page.click("#buffer-edit")
            page.wait_for_selector("#buffer-dialog[open]")
            self.check(page, f"{where}, buffer")
            page.keyboard.press("Escape")

    def import_any_bank(self, page, where):
        """A CSV from a bank Budget doesn't know: choose the columns, review, choose again."""
        with db.session() as conn:
            conn.execute("DELETE FROM settings WHERE key = 'import_columns'")
        rows = "03-11-2026;NL00BANK0000000000;1.000,00;12,50;Debet;Corner Grocer;Card payment\n" * 2
        page.set_input_files("#bank-file", {"name": "statement.csv", "mimeType": "text/csv", "buffer": rows.encode()})
        page.wait_for_selector("#columns-dialog[open]")
        self.check(page, f"{where}, choosing columns")
        for field, column in (("date", "0"), ("amount", "3"), ("payee", "5"), ("direction", "4")):
            page.select_option(f'#columns-form [name="{field}"]', column)
        page.locator('#columns-form [type="submit"]').click()
        page.wait_for_selector("#bank-dialog[open]")
        self.assertEqual(page.locator("#bank-list .bank-payee").first.input_value(), "Corner Grocer")
        self.check(page, f"{where}, review")
        page.locator("#bank-columns").click()
        page.wait_for_selector("#columns-dialog[open]")
        self.assertEqual(page.locator('#columns-form [name="amount"]').input_value(), "3")
        page.keyboard.press("Escape")
        page.wait_for_selector("#columns-dialog:not([open])", state="attached")

    def test_every_page_and_dialog(self):
        for language in ("en", "nl"):
            for mode in ("simple", "full"):
                self.settings(language=language, mode=mode)
                for size in SIZES:
                    where = f"{language}, {mode}, {size}"
                    with self.subTest(where):
                        page = self.open(size=size, scheme="dark" if size == "phone" else "light")
                        self.check(page, f"{where}, overview")
                        self.assertEqual(page.locator('.tabs a[data-view="outlook"]').is_visible(), mode == "full")
                        page.goto(self.url + "#history")
                        page.wait_for_selector("#history-chart svg")
                        self.check(page, f"{where}, History")
                        page.goto(self.url)
                        page.wait_for_timeout(300)
                        self.dialogs(page, where, mode == "full")
        self.settings(language="system", mode="full")

    def test_chart_tooltip_beside_the_month(self):
        page = self.open("#history")
        page.wait_for_selector("#history-chart svg")
        hit = page.locator("#history-chart .hit").first
        hit.hover()
        tip, line = page.locator("#history-chart .hist-tip").bounding_box(), page.locator("#history-chart .crosshair").bounding_box()
        self.assertTrue(tip["x"] > line["x"] or tip["x"] + tip["width"] < line["x"], "the tooltip covers the month it's about")


class NamesStayText(PageTest):
    """Whatever a payee, note, budget or plan is called, it shows as text and never runs."""

    @staticmethod
    def seed():
        month = date.today().isoformat()[:7]
        with db.session() as conn:
            api.create_category(conn, None, {"name": HOSTILE, "budget": 10000, "month": month}, None)
            category = conn.execute("SELECT id FROM categories").fetchone()["id"]
            api.save_transaction(conn, None, {"kind": "expense", "date": f"{month}-01", "amount": 1250, "payee": HOSTILE,
                                              "description": HOSTILE, "splits": [{"category_id": category, "amount": 1250}]}, None)
            api.save_plan(conn, None, {"kind": "income", "name": HOSTILE, "amount": 100000, "start_month": month}, None)
            api.save_settings(conn, None, {"mode": "full"}, None)

    def test_hostile_names_are_shown_as_text(self):
        page = self.open()
        page.click("#manage-btn")
        page.wait_for_selector("#manager[open]")
        page.keyboard.press("Escape")
        page.goto(self.url + "#outlook")
        page.wait_for_selector("#plans-income li")
        page.goto(self.url)
        page.wait_for_selector("#expenses .expense")
        self.assertIsNone(page.evaluate("window.injected"))
        self.assertEqual(page.locator("img[src=x]").count(), 0)
        self.assertIn(HOSTILE, page.locator("#expenses").inner_text())
        self.assertIn(HOSTILE, page.locator("#budgets").inner_text())
        self.assertEqual(self.errors, [])


class FirstSteps(PageTest):
    """A new user: two steps, budgets from the suggestions, then a first expense."""

    def test_start_with_budgets_and_an_expense(self):
        self.settings(language="en")
        page = self.open()
        self.assertEqual(page.locator("#guide .guide-step").count(), 2)
        self.assertFalse(page.locator(".accounts").is_visible())  # the bank balance is offered later
        page.click("#guide [data-run]")
        page.wait_for_selector("#starter:not([hidden]) .starter-row")
        income = page.locator("#fit-income-form [name=amount]")
        income.fill("2500")
        amounts = page.locator("#starter .starter-row .amount")
        amounts.nth(0).click()  # leaving the income field saves it
        page.wait_for_selector("#fit-income-change")
        page.locator("#starter .starter-row .amount").nth(0).fill("950")
        page.locator("#starter .starter-row .amount").nth(4).fill("350")
        page.locator("#starter-add").click()
        page.wait_for_selector("#manager:not([open])", state="attached")
        self.assertIn("Groceries", page.locator("#budgets").inner_text())

        page.click("#add-btn")
        page.wait_for_selector("#expense-dialog[open]")
        page.fill("#add-form [name=amount]", "23.40")
        page.fill("#add-form [name=payee]", "Fresh Market")
        page.locator(".split .split-line").click()
        page.keyboard.type("Groc")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        page.click("#expense-submit")
        page.wait_for_selector("#expense-dialog:not([open])", state="attached")
        self.assertIn("Fresh Market", page.locator("#expenses").inner_text())
        self.assertFalse(page.locator("#guide").is_visible())  # both steps done
        self.check(page, "after the first steps")


class PlansReachTheOverview(PageTest):
    """Changing the expected income in the Outlook updates "Ready for next month?" on the
    overview right away, not only after a restart."""

    @staticmethod
    def seed():
        month = date.today().isoformat()[:7]
        with db.session() as conn:
            api.set_balance_start(conn, None, {"account": "bank", "amount": 50000, "date": f"{month}-01"}, None)
            api.save_plan(conn, None, {"kind": "income", "name": "Salary", "amount": 200000, "start_month": month}, None)
            api.save_settings(conn, None, {"mode": "full", "language": "en", "number_format": "point"}, None)

    def test_new_expected_income_on_the_overview(self):
        page = self.open()
        rows = page.locator("#result-rows")  # filled in, even when it's too early in the month to show it
        expect(rows).to_contain_text("2,000.00")
        page.click('.tabs a[data-view="outlook"]')
        page.click("#plans-income [data-plan]")
        page.wait_for_selector("#plan-dialog[open]")
        page.fill("#plan-form [name=amount]", "2345.00")
        page.click("#plan-form .primary-btn")
        page.wait_for_selector("#plan-dialog:not([open])", state="attached")
        page.click('.tabs a[data-view="overview"]')
        expect(rows).to_contain_text("2,345.00")
        self.assertEqual(self.errors, [])


class Advances(PageTest):
    """Money paid for someone else that you get back: added, paid back with a salary, and from a bank file."""

    @staticmethod
    def seed():
        month = date.today().isoformat()[:7]
        with db.session() as conn:
            api.set_balance_start(conn, None, {"account": "bank", "amount": 50000, "date": f"{month}-01"}, None)
            api.save_settings(conn, None, {"mode": "full", "language": "en", "number_format": "point"}, None)

    def test_advance_paid_back_with_the_salary(self):
        page = self.open()
        self.assertFalse(page.locator("#advances").is_visible())
        page.click("#add-btn")
        page.wait_for_selector("#expense-dialog[open]")
        page.click("#advance-toggle .check-label")
        self.assertFalse(page.locator("#budget-field").is_visible())
        expect(page.locator("#expense-title")).to_have_text("New reimbursable expense")
        page.fill("#add-form [name=amount]", "41.50")
        page.fill("#add-form [name=payee]", "Hotel")
        page.click("#expense-submit")
        page.wait_for_selector("#expense-dialog:not([open])", state="attached")
        expect(page.locator("#advances")).to_contain_text("41.50")
        self.assertIn("0.00", page.locator("#total").inner_text())  # not spending

        page.click(".advance-repaid")
        page.wait_for_selector("#expense-dialog[open]")
        self.assertTrue(page.locator("#repays input").first.is_checked())
        self.assertEqual(page.input_value("#add-form [name=amount]"), "41.50")
        page.fill("#add-form [name=amount]", "3041.50")
        expect(page.locator("#repays-hint")).to_contain_text("3,000.00")
        page.fill("#add-form [name=payee]", "Employer")
        page.click("#expense-submit")
        page.wait_for_selector("#expense-dialog:not([open])", state="attached")
        expect(page.locator("#advances")).to_be_hidden()
        expect(page.locator("#total-income")).to_contain_text("3,000.00")
        self.assertIn("Pays back Hotel", page.locator("#expenses").inner_text())
        self.check(page, "paid back")

    def test_from_a_bank_file(self):
        day = date.today().strftime("%Y%m%d")
        ing = ('"Datum";"Naam / Omschrijving";"Rekening";"Tegenrekening";"Code";"Af Bij";"Bedrag (EUR)";"Mutatiesoort";"Mededelingen"\n'
               f'"{day}";"Hotel";"NL00";"";"GT";"Af";"118,50";"Online bankieren";"Omschrijving: night"\n')
        page = self.open()
        page.set_input_files("#bank-file", {"name": "ing.csv", "mimeType": "text/csv", "buffer": ing.encode()})
        page.wait_for_selector("#bank-dialog[open]")
        page.locator("#bank-list .bank-line").click()
        page.keyboard.type("Reimb")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        self.assertEqual(page.locator("#bank-list .bank-line").input_value(), "Reimbursable (you get it back)")
        page.click("#bank-add")
        page.wait_for_selector("#bank-dialog:not([open])", state="attached")
        expect(page.locator("#advances")).to_contain_text("118.50")
        self.check(page, "imported advance")


class Cash(PageTest):
    """Taking out cash isn't spending; paying with it is. In Simple mode it shows up once it's used."""

    @staticmethod
    def seed():
        month = date.today().isoformat()[:7]
        with db.session() as conn:
            api.set_balance_start(conn, None, {"account": "bank", "amount": 50000, "date": f"{month}-01"}, None)
            api.save_settings(conn, None, {"mode": "simple", "language": "en", "number_format": "point"}, None)

    def test_taken_out_then_spent(self):
        page = self.open()
        bank, cash = (page.locator(f'.account-row[data-account="{a}"]') for a in ("bank", "cash"))
        expect(cash).to_be_hidden()
        page.click("#add-btn")
        page.wait_for_selector("#expense-dialog[open]")
        expect(page.locator("#cash-toggle")).to_be_hidden()
        page.click('#kind-options [data-kind="transfer"]')
        page.click('#transfer-account [data-account="cash"]')
        page.fill("#add-form [name=amount]", "70")
        expect(page.locator("#flow-from")).to_contain_text("becomes €430.00")
        expect(page.locator("#flow-to")).to_contain_text("becomes €70.00")
        page.click("#flow-swap")  # and back
        expect(page.locator("#flow-from")).to_contain_text("Cash")
        page.click("#flow-swap")
        expect(page.locator("#flow-to")).to_contain_text("Cash")
        page.click("#expense-submit")
        page.wait_for_selector("#expense-dialog:not([open])", state="attached")
        expect(cash).to_contain_text("70.00")
        expect(bank).to_contain_text("430.00")
        self.assertIn("0.00", page.locator("#total").inner_text())  # not spending
        self.assertIn("Cash taken out", page.locator("#expenses").inner_text())

        page.click("#add-btn")
        page.wait_for_selector("#expense-dialog[open]")
        page.fill("#add-form [name=amount]", "12.50")
        page.fill("#add-form [name=payee]", "Market")
        page.click("#cash-toggle .check-label")
        page.click("#expense-submit")
        page.wait_for_selector("#expense-dialog:not([open])", state="attached")
        expect(cash).to_contain_text("57.50")
        expect(bank).to_contain_text("430.00")
        expect(page.locator("#total")).to_contain_text("12.50")

        page.locator("#expenses .expense", has_text="Market").click()  # it stays paid in cash when edited
        page.wait_for_selector("#expense-dialog[open]")
        self.assertTrue(page.locator("#add-form [name=cash]").is_checked())
        page.click("#expense-submit")
        page.wait_for_selector("#expense-dialog:not([open])", state="attached")
        expect(cash).to_contain_text("57.50")
        self.check(page, "cash")
