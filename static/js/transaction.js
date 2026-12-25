// The transaction dialog: add or edit an expense, income, savings transfer or advance (money
// paid for someone else that you get back). Expenses and income
// can be split over several budgets; the dialog previews each budget's effect. Income can pay
// advances back: that part of it isn't income.
import { ACCOUNTS, balances } from "./accounts.js";
import { combobox, datePicker } from "./controls.js";
import {
  currencySymbol, currentMonth, example, inputAmount, isoDate, money, monthName, monthOnly, parseAmount, shortDate,
} from "./format.js";
import { html, join, setHtml } from "./html.js";
import { t, th } from "./i18n.js";
import { load, monthData } from "./overview.js";
import { isSimple, isTransfer, lineBody, splitKey, state, uncategorized } from "./state.js";
import { $, api, confirmDialog, once, toast } from "./ui.js";

const form = $("#add-form");
let editing = null; // the transaction being edited, or null when adding
let kind = "expense"; // "expense", "income", "advance", or a transfer: "save" (to savings), "withdraw", "cash" (taken out) or "deposit"
let splitMode = false;
let dialogData = null; // month data for the month of the transaction's date

// Each transfer: from which account to which. The bank account is always one of them.
const FLOWS = { save: ["bank", "savings"], withdraw: ["savings", "bank"], cash: ["bank", "cash"], deposit: ["cash", "bank"] };
const SWAPPED = { save: "withdraw", withdraw: "save", cash: "deposit", deposit: "cash" };
const isTransferKind = () => isTransfer({ kind });

// ---- Paying advances back (income) ----
// The advances this income can pay back: those still open, and those it already pays back
// (with what it pays of them counted as open again). Checked ones are paid back in this order,
// each as far as the amount goes.
let repayChoices = []; // [{ id, date, payee, description, open, checked }]
function setRepayChoices(transaction, preset = []) {
  const own = transaction?.repays || [];
  const open = new Map(state.data.advances.items.map((a) => [a.id, { ...a }]));
  for (const r of own) {
    const a = open.get(r.advance_id) || { id: r.advance_id, date: r.date, payee: r.payee, description: r.description, open: 0 };
    open.set(r.advance_id, { ...a, open: a.open + r.amount });
  }
  const chosen = new Set([...own.map((r) => r.advance_id), ...preset]);
  repayChoices = [...open.values()].sort((a, b) => a.date.localeCompare(b.date)).map((a) => ({ ...a, checked: chosen.has(a.id) }));
  setHtml($("#repays"), html`${repayChoices.map((a) => html`<label class="repay">
    <input type="checkbox" data-advance="${a.id}" ${a.checked ? "checked" : ""}>
    <span>${a.payee} <span class="muted">· ${shortDate(a.date)}${a.description ? ` · ${a.description}` : ""}</span></span>
    <span class="amount">${money(a.open)}</span>
  </label>`)}`);
}
// The parts that pay advances back: [{ advance_id, amount }].
function repayParts() {
  if (kind !== "income") return [];
  let left = parseAmount(form.amount.value) || 0;
  const parts = [];
  for (const a of repayChoices) {
    if (!a.checked || left <= 0) continue;
    const amount = Math.min(a.open, left);
    parts.push({ advance_id: a.id, amount });
    left -= amount;
  }
  return parts;
}
const repaidTotal = () => repayParts().reduce((sum, p) => sum + p.amount, 0);
// The amount that counts: for income, without what pays advances back.
const ownAmount = () => (parseAmount(form.amount.value) || 0) - repaidTotal();
function renderRepays() {
  const show = kind === "income" && repayChoices.length > 0;
  $("#repays-field").hidden = !show;
  if (!show) return;
  const repaid = repaidTotal(), own = Math.max(0, ownAmount());
  $("#repays-hint").textContent = !repaid ? "" : own ? t("transaction.repaidNotIncome", { repaid: money(repaid), income: money(own) })
    : t("transaction.allRepaidNotIncome");
  // Money that only pays back has nothing to add to a budget.
  $("#budget-field").hidden = repaid > 0 && own === 0 && !splitMode;
}
$("#repays").addEventListener("change", (e) => {
  const choice = repayChoices.find((a) => String(a.id) === e.target.dataset.advance);
  if (!choice) return;
  choice.checked = e.target.checked;
  // Paying back only: the amount is what's checked, until the user types one.
  if (!editing && !amountTyped) {
    const total = repayChoices.filter((a) => a.checked).reduce((sum, a) => sum + a.open, 0);
    form.amount.value = total ? inputAmount(total) : "";
  }
  updateSplits();
});
let amountTyped = false;

// What the advance is, and how much of it has been paid back.
function renderAdvanceHint() {
  const parts = [t("transaction.advanceExplained")];
  const repaid = editing?.kind === "advance" ? editing.repaid_by || [] : [];
  for (const r of repaid) parts.push(t("transaction.advanceRepaidBy", { amount: money(r.amount), payee: r.payee, date: shortDate(r.date) }));
  if (repaid.length) parts.push(editing.open > 0 ? t("transaction.advanceStillOpen", { amount: money(editing.open) }) : t("transaction.advanceAllRepaid"));
  $("#advance-hint").textContent = parts.join(" ");
}

// ---- Which expected income it is (income) ----
// "auto": recognized by name; null: none of them (extra income); else a plan's id.
/** @type {"auto" | number | null} */
let planChoice = "auto";
function renderPlanChoice() {
  const list = dialogData?.income_plans || [];
  if (typeof planChoice === "number" && !list.some((p) => p.id === planChoice)) planChoice = "auto";
  $("#income-plan-field").hidden = kind !== "income" || !list.length;
  setHtml($("#income-plan"), html`<option value="auto">${t("transaction.recognizeAutomatically")}</option>
    ${list.map((p) => html`<option value="${p.id}">${p.name}</option>`)}
    <option value="none">${t("transaction.noneExtraIncome")}</option>`);
  $("#income-plan").value = planChoice === null ? "none" : String(planChoice);
}
$("#income-plan").onchange = (e) => {
  const value = e.target.value;
  planChoice = value === "auto" ? "auto" : value === "none" ? null : Number(value);
};

async function loadDialogMonth() {
  dialogData = await monthData(form.date.value.slice(0, 7));
  renderPlanChoice();
  updateSplits();
  renderLeftoverHint();
}

const date = datePicker($("#date-btn"), form.date, { onChange: loadDialogMonth });
// Optional: the day the money actually left the bank, e.g. a bill for next month paid in advance.
const paidDate = datePicker($("#paid-btn"), form.paid_date);
function showPaidDate(value) {
  $("#paid-row").hidden = !value;
  $("#paid-toggle").hidden = !!value;
  if (value) paidDate.set(value);
  else form.paid_date.value = "";
}
$("#paid-toggle").onclick = () => showPaidDate(form.date.value);
$("#paid-clear").onclick = () => showPaidDate(null);

// Choices: the budget lines that apply in the transaction's month.
function budgetOptions() {
  const categories = dialogData?.categories || state.data.categories;
  const standalone = categories.filter((c) => c.single).map((c) => ({ value: `c${c.id}`, label: c.name }));
  const items = categories.flatMap((c) => c.items.filter((i) => i.budget !== null)
    .map((i) => ({ value: `i${i.id}`, label: i.name, group: c.name, display: `${c.name} · ${i.name}` })));
  return [...standalone, ...items];
}

const payee = combobox(form.payee, {
  options: () => state.payees.filter((p) => p.kind === kind).map((p) => ({ value: p.name, label: p.name, line: p.line })),
  // Picking a known payee pre-selects the budget used for them last time.
  onSelect: (o) => {
    const rows = splitRows();
    if (!splitMode && o.line && rows[0].combo.value === null) rows[0].combo.set(o.line);
    clearError("payee");
    updateSplits();
  },
});

const splitRows = () => [...document.querySelectorAll(".split")];
const nonePlaceholder = () => (splitMode ? (kind === "income" ? t("transaction.notOnBudgetPlaceholder") : t("common.noBudget")) : t("transaction.chooseABudget"));
function addSplitRow(line = null, amount = "") {
  /** @type {any} */
  const row = document.createElement("div"); // keeps its combobox as row.combo
  row.className = "split";
  setHtml(row, html`<input class="split-line" placeholder="${nonePlaceholder()}" aria-label="${t("common.budget")}">
    <input class="split-amount" inputmode="decimal" placeholder="${t("common.amount")}" aria-label="${t("transaction.amountForThisBudget")}" value="${amount}">
    <button type="button" class="delete remove-split" aria-label="${t("transaction.removePart")}">×</button>`);
  $("#splits").append(row);
  row.combo = combobox(row.querySelector(".split-line"), { options: budgetOptions, strict: true, empty: t("common.noBudgetWithThatName"), onSelect: updateSplits });
  if (line) row.combo.set(line);
  return row;
}

// The parts as [{ line (null = uncategorized), amount (cents; NaN = not filled in) }].
function currentParts() {
  const total = parseAmount(form.amount.value) - repaidTotal();
  if (!splitMode) return [{ line: splitRows()[0].combo.value, amount: total }];
  const parts = splitRows().map((r) => ({ line: r.combo.value, amount: r.querySelector(".split-amount").value.trim() }));
  const filled = parts.reduce((sum, p) => sum + (parseAmount(p.amount) || 0), 0);
  const empty = parts.filter((p) => p.amount === "");
  // One empty amount gets the rest of the total.
  return parts.map((p) => ({ line: p.line, amount: p.amount === "" ? (empty.length === 1 ? total - filled : NaN) : parseAmount(p.amount) }));
}

// Show amounts only when splitting, hint at what's left, and preview each budget afterwards.
function updateSplits() {
  $("#splits").classList.toggle("single", !splitMode);
  // Only when it changes: this also runs when a field loses focus, which happens during
  // a mouse press, and Safari cancels a click on a button whose text was just replaced.
  const label = splitMode ? t("transaction.addAnotherPart") : kind === "income" ? t("transaction.divideOverBudgets") : t("transaction.splitAcrossBudgets");
  if ($("#add-split").textContent !== label) $("#add-split").textContent = label;
  // Splitting is one of the features beyond the basics; a transaction that's split already stays editable.
  $("#add-split").hidden = isSimple() && !splitMode;
  const total = ownAmount();
  // The first part whose amount the user hasn't typed follows the rest of the total, so
  // typing the other parts keeps everything adding up.
  const auto = splitMode && splitRows().find((r) => !r.typed);
  if (auto) {
    const others = splitRows().reduce((sum, r) => sum + (r === auto ? 0 : parseAmount(r.querySelector(".split-amount").value) || 0), 0);
    const value = total - others > 0 ? inputAmount(total - others) : "";
    const input = auto.querySelector(".split-amount");
    if (input.value !== value) input.value = value;
  }
  const rest = total - splitRows().reduce((sum, r) => sum + (parseAmount(r.querySelector(".split-amount").value) || 0), 0);
  splitRows().forEach((r) => (r.querySelector(".split-amount").placeholder = rest > 0 ? t("transaction.rest", { amount: inputAmount(rest) }) : t("common.amount")));
  renderRepays();
  renderImpact();
  renderFlow();
}

function renderImpact() {
  if (!dialogData) return;
  const ym = dialogData.month;
  // The transaction being edited is already in the month's numbers: take it out.
  const own = { spent: {}, extra: {} };
  if (editing && editing.date.slice(0, 7) === ym) {
    const target = editing.kind === "income" ? own.extra : editing.kind === "expense" ? own.spent : null;
    if (target) for (const s of editing.splits) target[splitKey(s)] = (target[splitKey(s)] || 0) + s.amount;
  }
  const lines = dialogData.groups.flatMap((g) => g.lines.map((l) => ({ ...l, label: g.has_items ? `${g.name} · ${l.name}` : g.name })));
  const rows = [];
  let unassigned = 0;
  for (const p of currentParts()) {
    if (!(p.amount > 0)) continue;
    if (!p.line) { unassigned += p.amount; continue; }
    const line = lines.find((l) => l.key === p.line);
    if (!line || line.budget === null) continue;
    const base = line.available - (own.extra[p.line] || 0);
    const used = line.spent - (own.spent[p.line] || 0);
    // An expense uses up budget; income adds to it.
    const [availAfter, after] = kind === "income" ? [base + p.amount, used] : [base, used + p.amount];
    const leftText = (s, a) => (s > a ? t("common.over", { amount: money(s - a) }) : t("common.left", { amount: money(a - s) }));
    rows.push(html`<div class="impact-row ${after > availAfter ? "over" : ""}">
      <span class="name">${line.label}${ym !== state.month ? html` <span class="muted">· ${monthOnly(ym)}</span>` : ""}</span>
      <span>${leftText(used, base)} → <b>${leftText(after, availAfter)}</b></span>
      <div class="bar"><span style="width:${availAfter ? Math.min(100, (after / availAfter) * 100) : 100}%"></span></div>
    </div>`);
  }
  if (unassigned > 0) rows.push(html`<div class="impact-row muted"><span>${kind === "income" ? t("transaction.amountNotOnBudget", { amount: money(unassigned) }) : t("transaction.withoutABudget", { amount: money(unassigned) })}</span></div>`);
  // Always show something here, so the form doesn't jump while typing.
  if (!rows.length) {
    rows.push(html`<div class="impact-row muted"><span>${kind === "income"
      ? t("transaction.previewIncomeHint") : t("transaction.previewExpenseHint")}</span></div>`);
  }
  setHtml($("#impact"), html`${rows}`);
}

// What part of the month's unspent budget can go to savings: next month is covered first.
// Taking money out, it's what next month still needs from savings, as in "Ready for next month?".
async function renderLeftoverHint() {
  if (!dialogData || (kind !== "save" && kind !== "withdraw")) return setHtml($("#leftover-hint"), html``);
  const ym = form.date.value.slice(0, 7);
  const o = (await monthData(ym, editing?.id)).outlook;
  if (kind === "withdraw") return renderNeededHint(o);
  const saveable = o.balance === null ? o.rest : o.saveable;
  const parts = [th("transaction.unspentBudgetInThatIsnt", { month: monthName(ym), amount: money(o.unspent) })];
  if (o.saved) parts.push(t("transaction.alreadySaved", { amount: money(o.saved) }));
  if (o.keep_for_next) parts.push(t("transaction.isNeededFor", { amount: money(o.keep_for_next), month: monthOnly(o.next, "long") }));
  setHtml($("#leftover-hint"), html`
    <span>${join(parts, " · ")}</span>
    ${saveable > 0 ? html`<button type="button" class="link-btn use-amount" data-amount="${saveable}">${t("transaction.use", { amount: money(saveable) })}</button>` : ""}`);
}
// Both amounts when this month's budget isn't all spent yet: what's short if the rest stays
// unspent, and what's short if it's spent too.
function renderNeededHint(o) {
  if (o.balance === null || o.too_early || !(o.short_if_spent > 0)) return setHtml($("#leftover-hint"), html``);
  const next = monthOnly(o.next, "long"), thisMonth = monthOnly(o.month, "long");
  const both = o.when === "current" && o.short > 0 && o.short_if_spent > o.short;
  const text = o.short > 0
    ? th("transaction.neededFromSavingsFor", { month: next, amount: money(o.short) })
    : th("transaction.onlyNeededIfYouSpend", { month: thisMonth, amount: money(o.short_if_spent), next });
  const amounts = both ? [o.short, o.short_if_spent] : [o.short || o.short_if_spent];
  setHtml($("#leftover-hint"), html`
    <span>${text}${both ? html` ${th("transaction.orIfYouSpendTheRest", { month: thisMonth, amount: money(o.short_if_spent) })}` : ""}</span>
    <span class="hint-actions">${amounts.map((amount) => html`<button type="button" class="link-btn use-amount" data-amount="${amount}">${t("transaction.use", { amount: money(amount) })}</button>`)}</span>`);
}

$("#leftover-hint").onclick = (e) => {
  const btn = e.target.closest(".use-amount");
  if (!btn) return;
  form.amount.value = inputAmount(Number(btn.dataset.amount));
  clearError("amount");
  renderFlow();
};

$("#add-split").onclick = () => {
  if (!splitMode) {
    splitMode = true;
    // The existing part keeps whatever the other parts don't take (see updateSplits).
    splitRows()[0].typed = false;
  }
  addSplitRow().querySelector(".split-line").focus();
  updateSplits();
};
$("#splits").onclick = (e) => {
  if (!e.target.matches(".remove-split")) return;
  e.target.closest(".split").remove();
  if (splitRows().length === 1) {
    splitMode = false;
    splitRows()[0].querySelector(".split-amount").value = "";
    splitRows()[0].typed = false;
  }
  updateSplits();
};
form.addEventListener("input", (e) => {
  if (e.target.name === "amount") amountTyped = true;
  clearError(e.target.name || (e.target.closest(".split") ? "splits" : ""));
  if (e.target.matches(".split-amount")) e.target.closest(".split").typed = true;
  updateSplits();
});
form.addEventListener("focusout", updateSplits);
form.amount.addEventListener("blur", () => {
  if (form.amount.value.trim() && !(parseAmount(form.amount.value) > 0)) showError("amount", t("transaction.enterTheAmountAsA", { example: example("12.50") }));
});

function showError(name, message) {
  const el = form.querySelector(`[data-error="${name}"]`);
  el.textContent = message;
  el.closest(".field").classList.add("invalid");
}
function clearError(name) {
  const el = name && form.querySelector(`[data-error="${name}"]`);
  if (!el) return;
  el.textContent = "";
  el.closest(".field").classList.remove("invalid");
}

// A transfer's two accounts, with their balance now or, for a new one, what it becomes.
function renderFlow() {
  if (!isTransferKind()) return;
  document.querySelectorAll("#transfer-account button").forEach((b) => b.classList.toggle("active", FLOWS[kind].includes(b.dataset.account)));
  $("#flow-swap").classList.toggle("turned", FLOWS[kind][1] === "bank");
  const amount = parseAmount(form.amount.value);
  FLOWS[kind].forEach((account, i) => {
    const side = $(i ? "#flow-to" : "#flow-from"), out = side.querySelector(".flow-balance");
    side.querySelector(".flow-name").textContent = ACCOUNTS[account];
    const { start_date: since, expected } = balances[account] || {};
    // Cash starts by itself with the first withdrawal, from nothing.
    const now = expected ?? (account === "cash" && !since ? 0 : null);
    // The balance is today's: a transfer already in it, before it began or still to come doesn't change it.
    const counts = !editing && amount > 0 && form.date.value <= isoDate(new Date()) && (!since || form.date.value >= since);
    const after = now === null ? 0 : now + (i ? amount : -amount);
    out.classList.toggle("after", now !== null && counts);
    out.classList.toggle("negative", now !== null && counts && after < 0);
    out.textContent = now === null ? "" : counts ? t("transaction.becomes", { amount: money(after) }) : money(now);
  });
}

// Labels and fields that differ between expenses, income and transfers.
function applyKind() {
  const income = kind === "income", transfer = isTransferKind(), advance = kind === "advance";
  const titles = transfer ? [t("transaction.editTransfer"), t("transaction.newTransfer"), t("transaction.addTransfer")]
    : income ? [t("transaction.editIncome"), t("transaction.newIncome"), t("transaction.addIncome")]
    : advance ? [t("transaction.editAdvance"), t("transaction.newAdvance"), t("transaction.addAdvance")]
    : [t("transaction.editExpense"), t("transaction.newExpense"), t("transaction.addExpense")];
  // An advance is an expense you get back: the same choice above, with "I'll get this back" ticked.
  document.querySelectorAll("#kind-options button").forEach((b) => b.classList.toggle("active", b.dataset.kind === (transfer ? "transfer" : advance ? "expense" : kind)));
  $("#advance-toggle").hidden = kind !== "expense" && !advance;
  form.advance.checked = advance;
  // Paying in cash is offered once there is cash, and always with every feature on.
  $("#cash-toggle").hidden = transfer || (isSimple() && !dialogData?.uses_cash && !form.cash.checked);
  $("#cash-label").textContent = income ? t("transaction.receivedInCash") : t("transaction.paidInCash");
  $("#cash-hint").hidden = kind !== "cash" && kind !== "deposit";
  $("#cash-hint").textContent = kind === "cash" ? t("transaction.takingOutExplained") : t("transaction.depositExplained");
  showCash();
  $("#transfer-field").hidden = !transfer;
  $("#payee-field").hidden = transfer;
  $("#budget-field").hidden = transfer || advance;
  $("#advance-field").hidden = !advance;
  if (advance) renderAdvanceHint();
  renderLeftoverHint();
  $("#expense-title").textContent = editing ? titles[0] : titles[1];
  $("#expense-submit").textContent = editing ? t("transaction.saveChanges") : titles[2];
  $("#payee-label").textContent = income ? t("common.receivedFrom") : t("common.paidTo");
  form.payee.placeholder = income ? t("transaction.eGEmployer") : t("transaction.eGSupermarket");
  $("#budget-label").textContent = income ? t("transaction.addToBudget") : t("common.budget");
  splitRows().forEach((r) => (r.querySelector(".split-line").placeholder = nonePlaceholder()));
  renderPlanChoice();
  clearError("payee");
  updateSplits();
}
// Cash never leaves the bank on another day.
function showCash() {
  $(".paid-field").hidden = !isTransferKind() && form.cash.checked;
}
form.cash.onchange = showCash;
form.advance.onchange = () => {
  kind = form.advance.checked ? "advance" : "expense";
  applyKind();
};
$("#kind-options").onclick = (e) => {
  if (!e.target.dataset.kind) return;
  kind = e.target.dataset.kind === "transfer" ? "save" : e.target.dataset.kind;
  applyKind();
};
$("#transfer-account").onclick = (e) => {
  const account = e.target.dataset.account;
  if (!account) return;
  kind = Object.keys(FLOWS).find((k) => FLOWS[k].includes(account) && (FLOWS[k][0] === "bank") === (FLOWS[kind][0] === "bank"));
  applyKind();
};
$("#flow-swap").onclick = () => {
  kind = SWAPPED[kind];
  applyKind();
};

// Opens the dialog for `transaction`, or for a new one of `newKind` with optional preset
// values: { amount (cents), date, description, repays (ids of advances it pays back) }.
export async function openTransaction(transaction = null, newKind = "expense", preset = {}) {
  editing = transaction;
  kind = transaction?.kind || newKind;
  form.reset();
  amountTyped = false;
  form.querySelectorAll("[data-error]").forEach((el) => clearError(el.dataset.error));
  $("#splits").replaceChildren();
  $("#kind-options").hidden = !!transaction;
  // An expense can become an advance and back, also while editing.
  $("#advance-toggle").classList.toggle("keep", kind === "advance");
  $("#expense-delete").hidden = !transaction;
  $("#expense-dialog .currency").textContent = currencySymbol();

  if (transaction) {
    form.amount.value = inputAmount(transaction.amount);
    form.payee.value = transaction.payee;
    form.description.value = transaction.description;
    form.cash.checked = transaction.account === "cash";
    date.set(transaction.date);
    showPaidDate(transaction.paid_date);
    $(".paid-field").classList.toggle("keep", !!transaction.paid_date); // shown with only the basics too, when it has one
  } else {
    payee.clear();
    showPaidDate(null);
    $(".paid-field").classList.remove("keep");
    // Default to today when viewing this month, else the 1st of the viewed month.
    date.set(preset.date || (state.month === currentMonth() ? isoDate(new Date()) : `${state.month}-01`));
    if (preset.amount) form.amount.value = inputAmount(preset.amount);
    if (preset.description) form.description.value = preset.description;
  }
  planChoice = transaction && "plan" in transaction ? transaction.plan : "auto";
  dialogData = await monthData(form.date.value.slice(0, 7));
  setRepayChoices(transaction, preset.repays || []);

  // One part covering the whole amount is shown simply; anything else as split parts.
  const splits = transaction?.splits || [];
  const rest = transaction ? uncategorized(transaction) : 0;
  splitMode = splits.length > 1 || (splits.length === 1 && rest > 0);
  if (!splitMode) {
    addSplitRow(splits[0] ? splitKey(splits[0]) : null);
  } else {
    for (const s of splits) addSplitRow(splitKey(s), inputAmount(s.amount));
    if (rest > 0) addSplitRow(null, inputAmount(rest));
  }
  applyKind();
  $("#expense-dialog").showModal();
  form.amount.focus();
}

form.onsubmit = once(async (e) => {
  e.preventDefault();
  const total = parseAmount(form.amount.value);
  const parts = currentParts();
  const transfer = isTransferKind();
  const invalid = [];
  const repays = repayParts();
  if (!form.amount.value.trim()) invalid.push(["amount", kind === "income" ? t("transaction.enterTheAmountYouReceived") : transfer ? t("transaction.enterTheAmountToMove") : t("transaction.enterTheAmountYouPaid")]);
  else if (!(total > 0)) invalid.push(["amount", t("common.enterAnAmountAboveZero", { example: example("12.50") })]);
  if (!payee.value && !transfer) invalid.push(["payee", kind === "income" ? t("transaction.enterWhoPaidYou") : t("transaction.enterWhoYouPaid")]);
  if (splitMode && total > 0 && !transfer) {
    const sum = parts.reduce((s, p) => s + (p.amount || 0), 0);
    if (parts.some((p) => Number.isNaN(p.amount))) invalid.push(["splits", t("transaction.enterAnAmountForEach")]);
    else if (parts.some((p) => !(p.amount > 0))) invalid.push(["splits", t("transaction.eachPartNeedsAnAmount")]);
    else if (sum > ownAmount()) invalid.push(["splits", t("transaction.thePartsAddUpTo", { sum: money(sum), total: money(ownAmount()) })]);
  }
  if (invalid.length) {
    invalid.forEach(([name, message]) => showError(name, message));
    form.querySelector(".field.invalid input, .field.invalid .split-line")?.focus();
    return;
  }

  const body = {
    kind, account: !transfer && form.cash.checked ? "cash" : "bank", date: form.date.value, paid_date: form.paid_date.value || null, amount: total, payee: payee.value, description: form.description.value,
    // Parts without a budget stay uncategorized: whatever the splits don't cover.
    splits: transfer || kind === "advance" ? [] : parts.filter((p) => p.line).map((p) => ({ ...lineBody(p.line), amount: p.amount })),
    repays,
    ...(kind === "income" ? { plan: planChoice } : {}),
  };
  if (editing) await api(`/api/transactions/${editing.id}`, { method: "PUT", body });
  else await api("/api/transactions", { method: "POST", body });
  $("#expense-dialog").close();
  const params = { amount: money(total), payee: payee.value };
  toast(editing ? t("transaction.changesSaved")
    : kind === "save" ? t("transaction.movedToSavings", params) : kind === "withdraw" ? t("transaction.movedFromSavings", params)
    : kind === "cash" ? t("transaction.tookOutCash", params) : kind === "deposit" ? t("transaction.depositedCash", params)
    : kind === "income" ? t("transaction.addedFrom", params) : kind === "advance" ? t("transaction.addedAdvance", params) : t("transaction.addedAt", params));
  state.month = form.date.value.slice(0, 7);
  load();
});

$("#expense-delete").onclick = once(async () => {
  const [title, done] = isTransfer(editing) ? [t("transaction.deleteThisTransfer"), t("transaction.deletedTransfer")]
    : editing.kind === "income" ? [t("transaction.deleteThisIncome"), t("transaction.deletedIncome")]
    : editing.kind === "advance" ? [t("transaction.deleteThisAdvance"), t("transaction.deletedAdvance")]
    : [t("transaction.deleteThisExpense"), t("transaction.deletedExpense")];
  // An advance that was paid back: what paid it back counts as income again.
  const repaidBack = editing.kind === "advance" && editing.repaid_by?.length;
  if (!(await confirmDialog({
    title, message: repaidBack ? t("transaction.deleteRepaidAdvance") : t("transaction.itsRemovedForGoodYour"),
    confirm: t("common.delete"), danger: true,
  }))) return;
  await api(`/api/transactions/${editing.id}`, { method: "DELETE" });
  $("#expense-dialog").close();
  toast(done);
  load();
});
