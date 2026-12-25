"""Looking ahead: "ready for next month?" and the savings projection."""
from app import api, outlook
from app.money import ApiError

from .base import AppTest


class ReadyForNextMonth(AppTest):
    """November: a 1,000 budget, fully spent. December needs 1,000 too."""
    TODAY = "2026-11-28"

    def setUp(self):
        super().setUp()
        self.living = self.category("Living", 100000)
        self.add(100000, "2026-11-05", f"c{self.living}")
        self.start_balance("bank", 150000, "2026-11-01")
        self.start_balance("savings", 500000, "2026-11-01")

    def ready(self, month="2026-11"):
        return outlook.month_outlook(self.conn, month, self.month(month))

    def test_short_when_the_bank_holds_less_than_next_month_needs(self):
        o = self.ready()
        self.assertEqual((o["balance"], o["needed"], o["short"], o["spare"]), (50000, 100000, 50000, 0))

    def test_spare_when_it_holds_more(self):
        self.add(80000, "2026-11-20", kind="income", payee="Employer")
        o = self.ready()
        self.assertEqual((o["short"], o["spare"]), (0, 30000))

    def test_income_still_expected_this_month_counts(self):
        self.plan("income", 30000, "2026-11")
        o = self.ready()
        self.assertEqual((o["expected_income"], o["short"]), (30000, 20000))

    def test_income_already_received_lowers_what_is_still_expected(self):
        self.plan("income", 30000, "2026-11")
        self.add(10000, "2026-11-20", kind="income", payee="Employer")
        self.assertEqual(self.ready()["expected_income"], 20000)

    def test_planned_costs_still_to_pay_this_month_count(self):
        self.plan("expense", 30000, "2026-11", "2026-11", name="Tuition")
        o = self.ready()
        self.assertEqual((o["expected_costs"], o["short"]), (30000, 80000))

    def test_spending_outside_the_budgets_pays_planned_costs(self):
        self.plan("expense", 30000, "2026-11", "2026-11", name="Tuition")
        self.add(20000, "2026-11-20", payee="University")  # outside any budget
        o = self.ready()
        self.assertEqual((o["balance"], o["expected_costs"], o["short"]), (30000, 10000, 80000))

    def test_bills_paid_before_the_month_lower_what_it_needs(self):
        self.add(20000, "2026-12-01", f"c{self.living}", paid_date="2026-11-27")
        o = self.ready()
        self.assertEqual((o["prepaid"], o["needed"]), (20000, 80000))

    def test_too_early_until_the_last_week(self):
        self.on("2026-11-23")
        self.assertTrue(self.ready()["too_early"])
        self.on("2026-11-24")
        self.assertFalse(self.ready()["too_early"])

    def test_only_for_the_current_month(self):
        self.assertEqual(self.ready("2026-12")["when"], "future")
        self.on("2026-12-02")
        self.assertEqual(self.ready("2026-11")["when"], "past")


class Projection(AppTest):
    TODAY = "2026-11-15"

    def setUp(self):
        super().setUp()
        self.living = self.category("Living", 100000)
        self.start_balance("bank", 100000, "2026-11-01")
        self.start_balance("savings", 500000, "2026-11-01")
        self.plan("income", 150000, "2026-11")
        self.plan("expense", 400000, "2027-03", "2027-03", name="Holiday")

    def test_the_layers_add_up_and_free_to_spend_looks_ahead(self):
        p = outlook.projection(self.conn)
        rows = p["rows"]
        for i, r in enumerate(rows):
            if r["above"] >= 0:
                self.assertEqual(r["free"] + r["later"] + r["buffer"], r["savings"], r["month"])
            # Free to spend never takes more than any later month can miss.
            self.assertTrue(all(r["free"] <= max(0, later["above"]) for later in rows[i:]), r["month"])
        self.assertEqual(p["low_month"], "2027-03")  # the holiday is the dip

    def test_income_still_expected_this_month_counts_now(self):
        first = outlook.projection(self.conn)["rows"][0]
        self.assertEqual(first["income"], 150000)

    def test_planned_costs_this_month_count_now(self):
        before = outlook.projection(self.conn)["rows"][0]
        api.save_plan(self.conn, None, {"kind": "expense", "name": "Tuition", "amount": 53880,
                                        "start_month": "2026-11", "end_month": "2027-05", "every_months": 2}, None)
        rows = outlook.projection(self.conn)["rows"]
        self.assertEqual((rows[0]["planned"], rows[0]["change"], rows[0]["savings"]),
                         (53880, before["change"] - 53880, before["savings"] - 53880))
        self.add(53880, "2026-11-10", payee="University")  # paid: counted once, not twice
        paid = outlook.projection(self.conn)["rows"]
        self.assertEqual([(r["planned"], r["savings"]) for r in paid], [(r["planned"], r["savings"]) for r in rows])

    def test_each_months_change_is_the_step_in_expected_savings(self):
        self.on("2026-10-20")  # what October expected, to compare November's change with
        self.start_balance("bank", 100000, "2026-10-01")
        self.start_balance("savings", 500000, "2026-10-01")
        repairs = self.item(self.category("Home"), "Repairs", 10000, "2026-10", carry=True)
        self.add(100000, "2026-10-10", f"c{self.living}")
        self.add(100000, "2026-10-20", kind="income", payee="Employer")
        october = outlook.projection(self.conn)["rows"][0]
        self.on("2026-11-15")
        # The leftover carried into November was set aside in October: not a cost again.
        rows = outlook.projection(self.conn)["rows"]
        self.assertEqual(self.line("2026-11", repairs)["carried_in"], 10000)
        steps = [october, *rows]
        for before, row in zip(steps, steps[1:], strict=False):
            self.assertEqual(row["change"], row["savings"] - before["savings"], row["month"])

    def test_moving_money_to_savings_doesnt_alter_the_change(self):
        before = outlook.projection(self.conn)["rows"][0]
        self.add(20000, "2026-11-10", kind="save")
        after = outlook.projection(self.conn)["rows"][0]
        self.assertEqual((after["change"], after["savings"]), (before["change"], before["savings"]))

    def test_hidden_without_starting_balances(self):
        self.conn.execute("DELETE FROM settings WHERE key LIKE 'savings_%'")
        self.assertFalse(outlook.projection(self.conn)["visible"])


class PlansEveryFewMonths(AppTest):
    def test_every_other_month_between_start_and_end(self):
        api.save_plan(self.conn, None, {"kind": "expense", "name": "Tuition", "amount": 53880,
                                        "start_month": "2026-12", "end_month": "2027-06", "every_months": 2}, None)
        all_plans = outlook.plans(self.conn)
        months = ["2026-11", "2026-12", "2027-01", "2027-02", "2027-03", "2027-04", "2027-05", "2027-06", "2027-08"]
        self.assertEqual([m for m in months if outlook.planned_in(all_plans, "expense", m)],
                         ["2026-12", "2027-02", "2027-04", "2027-06"])

    def test_how_often_must_be_sensible(self):
        with self.assertRaises(ApiError):
            api.save_plan(self.conn, None, {"kind": "expense", "name": "X", "amount": 100,
                                            "start_month": "2026-12", "every_months": 0}, None)

    def test_a_custom_plan_has_one_amount(self):
        api.save_plan(self.conn, None, {"kind": "expense", "name": "Tuition", "amount": 100, "start_month": "2026-12"}, None)
        plan_id = outlook.plans(self.conn)[0]["id"]
        api.add_plan_change(self.conn, None, {"plan_id": plan_id, "start_month": "2027-02", "amount": 200}, None)
        api.save_plan(self.conn, plan_id, {"kind": "expense", "name": "Tuition", "amount": 100,
                                           "start_month": "2026-12", "every_months": 2}, None)
        self.assertEqual(outlook.plans(self.conn)[0]["changes"], [])
        with self.assertRaises(ApiError):
            api.add_plan_change(self.conn, None, {"plan_id": plan_id, "start_month": "2027-04", "amount": 300}, None)


class IncomeTotal(AppTest):
    def test_this_months_total_and_its_next_change(self):
        api.save_plan(self.conn, None, {"kind": "income", "name": "Salary", "amount": 210000, "start_month": "2026-11"}, None)
        api.save_plan(self.conn, None, {"kind": "income", "name": "Allowance", "amount": 15000, "start_month": "2026-10"}, None)
        api.save_plan(self.conn, None, {"kind": "expense", "name": "Tuition", "amount": 99999, "start_month": "2026-11"}, None)
        plan_id = next(p["id"] for p in outlook.plans(self.conn) if p["name"] == "Salary")
        api.add_plan_change(self.conn, None, {"plan_id": plan_id, "start_month": "2026-12", "amount": 230000}, None)
        self.assertEqual(outlook.income_total(self.conn),
                         {"month": "2026-11", "amount": 225000, "change": {"month": "2026-12", "amount": 245000}, "to_come": 225000})

    def test_no_change_when_it_stays_the_same(self):
        api.save_plan(self.conn, None, {"kind": "income", "name": "Salary", "amount": 100, "start_month": "2026-11"}, None)
        self.assertIsNone(outlook.income_total(self.conn)["change"])


class IncomePerPlan(AppTest):
    """Three kinds of expected income in November; what came in counts per plan."""
    TODAY = "2026-11-20"

    def setUp(self):
        super().setUp()
        self.plan("income", 180000, "2026-10", name="Salary (Acme)")
        self.plan("income", 40000, "2026-10", name="Rent from lodger")
        self.plan("income", 9000, "2026-10", name="Child benefit")
        self.ids = {p["name"]: p["id"] for p in outlook.plans(self.conn)}

    def to_come(self):
        return outlook.income_to_come(self.conn, "2026-11", self.month("2026-11"))

    def income(self, amount, payee, description="", plan="auto"):
        api.save_transaction(self.conn, None, {"amount": amount, "date": "2026-11-15", "kind": "income", "payee": payee,
                                               "description": description, "plan": plan}, None)

    def test_more_salary_than_planned_doesnt_hide_income_still_to_come(self):
        self.income(195000, "Acme")
        self.income(40000, "J. Doe", "Rent from lodger")
        self.assertEqual(self.to_come(), 9000)

    def test_income_it_cant_tell_lowers_what_is_still_expected(self):
        self.income(195000, "Acme")
        self.income(20000, "Someone")
        self.assertEqual(self.to_come(), 29000)  # 49,000 still expected, minus 20,000 that may be part of it

    def test_chosen_plan_wins_over_the_name(self):
        self.income(9000, "Acme", plan=self.ids["Child benefit"])
        self.assertEqual(self.to_come(), 220000)

    def test_income_chosen_as_none_is_extra(self):
        self.income(5000, "Acme", plan=None)
        self.assertEqual(self.to_come(), 229000)

    def test_a_payer_chosen_before_is_recognized(self):
        api.save_transaction(self.conn, None, {"amount": 9000, "date": "2026-10-15", "kind": "income", "payee": "Agency",
                                               "plan": self.ids["Child benefit"]}, None)
        self.income(9000, "Agency")
        self.assertEqual(self.to_come(), 220000)

    def test_the_plans_list_shows_this_months_amount_and_what_came_in(self):
        api.add_plan_change(self.conn, None, {"plan_id": self.ids["Salary (Acme)"], "start_month": "2026-11", "amount": 190000}, None)
        self.income(195000, "Acme")
        salary = next(p for p in api.list_plans(self.conn, None, None, None) if p["name"] == "Salary (Acme)")
        self.assertEqual((salary["current"], salary["since"], salary["received"], salary["received_date"]),
                         (190000, "2026-11", 195000, "2026-11-15"))
        self.assertEqual(api.income_total(self.conn, None, None, None)["to_come"], 49000)

    def test_the_choice_is_kept_with_the_transaction(self):
        self.income(9000, "Agency", plan=self.ids["Child benefit"])
        self.assertEqual(self.month("2026-11")["transactions"][0]["plan"], self.ids["Child benefit"])
