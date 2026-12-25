// Importing transactions from a bank export (CSV). The server reads the file and suggests
// payees, budgets and likely duplicates; here every transaction is reviewed before any is added.
// For a bank Budget doesn't know, the server recognises the columns, or the user chooses them
// once (remembered for files like it).
import { combobox } from "./controls.js";
import { DATE_LOCALE, cap, money, shortDate } from "./format.js";
import { html, setHtml } from "./html.js";
import { t as T } from "./i18n.js";
import { load } from "./overview.js";
import { isTransfer } from "./state.js";
import { $, api, once, toast } from "./ui.js";

const KINDS = { expense: T("common.expense"), income: T("common.income"), save: T("common.toSavings"), withdraw: T("common.fromSavings"), advance: T("common.advance"),
  cash: T("common.takeOutCash"), deposit: T("common.depositCash") };
let rows = []; // [{ t, include, budget (combobox) }]

let file = null; // { name, data }: the chosen file, to read again with other columns
let choose = null; // which column is which, for a CSV from a bank without its own reader

$("#bank-import-btn").onclick = () => $("#bank-file").click();
$("#bank-file").onchange = async (e) => {
  const chosen = e.target.files[0];
  e.target.value = ""; // so the same file can be chosen again
  if (!chosen) return;
  file = { name: chosen.name, data: await chosen.arrayBuffer() };
  read();
};

async function read(columns) {
  const query = columns ? `?columns=${encodeURIComponent(JSON.stringify(columns))}` : "";
  const preview = await api(`/api/bank-import-preview${query}`, { method: "POST", body: file.data });
  choose = preview.choose;
  if (preview.transactions) {
    $("#columns-dialog").close();
    open(preview);
  } else {
    askColumns();
  }
}

// ---- Which column is which ----

const FIELDS = ["date", "amount", "payee", "description", "direction"];
const OPTIONAL = ["description", "direction"];

function askColumns() {
  const { header, rows: examples, guess, failed } = choose;
  const width = Math.max(header?.length || 0, ...examples.map((r) => r.length));
  const columns = Array.from({ length: width }, (_, i) => {
    const name = header?.[i] || T("import.column", { number: i + 1 });
    const example = examples.map((r) => r[i]).find((v) => v?.trim());
    return { value: String(i), label: example ? `${name} · ${example.trim().slice(0, 40)}` : name };
  });
  for (const field of FIELDS) {
    const select = $(`#columns-form [name="${field}"]`);
    const none = OPTIONAL.includes(field) || guess[field] == null ? [{ value: "", label: T("import.none") }] : [];
    setHtml(select, html`${[...none, ...columns].map((c) => html`<option value="${c.value}">${c.label}</option>`)}`);
    select.value = guess[field] == null ? "" : String(guess[field]);
  }
  $("#columns-hint").textContent = failed ? T("import.columnsDontFit") : T("import.chooseTheColumns");
  $("#columns-error").textContent = "";
  if (!$("#columns-dialog").open) $("#columns-dialog").showModal();
}

$("#columns-form").onsubmit = once(async (e) => {
  e.preventDefault();
  const columns = Object.fromEntries(FIELDS.map((f) => {
    const value = $(`#columns-form [name="${f}"]`).value;
    return [f, value === "" ? null : Number(value)];
  }));
  if (["date", "amount", "payee"].some((f) => columns[f] == null)) {
    $("#columns-error").textContent = T("import.chooseEveryRequired");
    return;
  }
  const picked = Object.values(columns).filter((v) => v != null);
  if (new Set(picked).size < picked.length) {
    $("#columns-error").textContent = T("import.chooseDifferentColumns");
    return;
  }
  await read(columns);
});

$("#bank-columns").onclick = () => {
  $("#bank-dialog").close();
  askColumns();
};

const weekday = (iso) => cap(new Date(`${iso}T00:00`).toLocaleDateString(DATE_LOCALE, { weekday: "short" }));

// What a transaction can be booked on: a budget; money going out can be an advance (money you
// get back, line "advance") or cash you took out ("cash"); money coming in can be cash you
// deposited ("deposit") or pay an open advance back (line "a<id>").
function lineOptions(t, lines, advances) {
  if (t.kind === "expense") return [{ value: "advance", label: T("import.advanceOption") },
    { value: "cash", label: T("import.cashOption") }, ...lines];
  const repays = advances.map((a) => ({
    value: `a${a.id}`, label: `${a.payee} · ${shortDate(a.date)} · ${money(a.open)}`, group: T("import.paysBackGroup"),
    display: T("import.paysBack", { payee: a.payee }),
  }));
  return [...repays, { value: "deposit", label: T("import.depositOption") }, ...lines];
}

function open({ bank, transactions, lines, advances }) {
  const duplicates = transactions.filter((t) => t.duplicate).length;
  $("#bank-title").textContent = T("import.title", { count: transactions.length, bank: bank || file.name });
  $("#bank-columns").hidden = !choose;
  $("#bank-hint").textContent = T("import.checkEachOneAndChoose") +
    (duplicates ? ` ${T("import.duplicates", { count: duplicates })}` : "");
  // Everything here comes from the file: html`…` keeps it text, whatever a payee is called.
  setHtml($("#bank-list"), html`${transactions.map((t, i) => {
    const transfer = isTransfer(t);
    const noLine = transfer || t.kind === "advance";
    const sign = ["income", "withdraw", "deposit"].includes(t.kind) ? "+ " : "";
    return html`<li class="bank-row" data-i="${i}">
      <label class="bank-include" aria-label="${T("import.addThisTransaction")}"><input type="checkbox" ${t.duplicate ? "" : "checked"}></label>
      <div class="bank-main">
        <div class="bank-top">
          <span>${weekday(t.date)} ${shortDate(t.date)}${t.paid_date ? html` <span class="muted">· ${T("import.leftYourBank", { date: shortDate(t.paid_date) })}</span>` : ""}</span>
          <span class="bank-kind">${KINDS[t.kind]}</span>
          <span class="bank-amount">${sign}${money(t.amount)}</span>
        </div>
        <div class="bank-fields ${transfer ? "transfer" : ""}">
          ${transfer ? "" : html`<input class="bank-payee" value="${t.payee}" placeholder="${t.kind === "income" ? T("common.receivedFrom") : T("common.paidTo")}" aria-label="${t.kind === "income" ? T("common.receivedFrom") : T("common.paidTo")}">`}
          <input class="bank-note" value="${t.description}" placeholder="${T("import.noteOptional")}" aria-label="${T("common.note")}">
          ${noLine ? "" : t.splits ? html`<span class="bank-split" title="${T("import.splitOverBudgetsYouCan")}">${
            t.splits.map((p, n) => html`${n ? html`<br>` : ""}${p.label} <b>${money(p.amount)}</b>`)}</span>`
            : html`<input class="bank-line" placeholder="${T("import.budgetOptional")}" aria-label="${T("common.budget")}">`}
        </div>
        ${t.missing?.length ? html`<p class="bank-dup">${T("import.missingBudgets", { count: t.missing.length, names: t.missing.map((m) => `“${m}”`).join(", ") })}</p>` : ""}
        ${t.duplicate ? html`<p class="bank-dup">${T("import.looksLikeItsAlreadyIn", { payee: t.duplicate.payee || KINDS[t.kind], date: shortDate(t.duplicate.date) })}</p>` : ""}
      </div>
    </li>`;
  })}`);
  rows = transactions.map((t, i) => {
    const el = $(`#bank-list [data-i="${i}"]`);
    const input = el.querySelector(".bank-line");
    const budget = input && combobox(input, { options: () => lineOptions(t, lines, advances), strict: true, empty: T("common.noBudgetWithThatName") });
    if (t.line) budget.set(t.line);
    return { t, el, budget };
  });
  $("#bank-error").textContent = "";
  update();
  $("#bank-dialog").showModal();
  $("#bank-dialog").scrollTop = 0;
}

const included = () => rows.filter((r) => r.el.querySelector(".bank-include input").checked);

function update() {
  rows.forEach((r) => r.el.classList.toggle("skipped", !r.el.querySelector(".bank-include input").checked));
  const n = included().length;
  $("#bank-add").textContent = n ? T("import.addCount", { count: n }) : T("import.nothingToAdd");
  $("#bank-add").disabled = !n;
}
$("#bank-list").addEventListener("change", (e) => e.target.matches(".bank-include input") && update());
$("#bank-list").addEventListener("input", (e) => e.target.matches(".bank-payee") && e.target.classList.remove("invalid"));

$("#bank-add").onclick = once(async () => {
  const chosen = included();
  const missing = chosen.filter((r) => r.el.querySelector(".bank-payee") && !r.el.querySelector(".bank-payee").value.trim());
  missing.forEach((r) => r.el.querySelector(".bank-payee").classList.add("invalid"));
  if (missing.length) {
    $("#bank-error").textContent = T("import.missingPayees", { count: missing.length });
    missing[0].el.querySelector(".bank-payee").focus();
    return;
  }
  const transactions = chosen.map(({ t, el, budget }) => ({
    date: t.date, paid_date: t.paid_date, amount: t.amount, kind: t.kind, account: t.account,
    payee: el.querySelector(".bank-payee")?.value.trim() || "",
    description: el.querySelector(".bank-note").value.trim(),
    line: budget?.value || null,
    splits: t.splits || null,
  }));
  const { added } = await api("/api/bank-import", { method: "POST", body: { transactions } });
  $("#bank-dialog").close();
  toast(T("import.addedCount", { count: added }));
  load();
});
