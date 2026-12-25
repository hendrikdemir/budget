// Shared state of the page. Modules read and update it; the overview re-renders from it.
const now = new Date();

export const state = {
  settings: { theme: "system", currency: "EUR", number_format: "system", mode: "simple" },
  month: `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`, // the month being viewed
  // Everything about the viewed month, from GET /api/month: categories, transactions,
  // groups (budget lines per category), totals, leftover and outlook.
  data: null,
  payees: [], // [{ name, kind, line }]
  filter: null, // { key, label }: only transactions on a budget line ("i1"/"c1"), category ("k1") or uncategorized ("u")
  search: { query: "", type: "all", allMonths: false },
  allTransactions: null, // every month's transactions, loaded when searching all months
  selecting: false,
  selected: new Set(),
};

// Budget lines are keyed "i<id>" for items and "c<id>" for categories without items.
export const lineBody = (key) => ({ [key[0] === "i" ? "item_id" : "category_id"]: Number(key.slice(1)) });
export const splitKey = (s) => (s.item_id ? `i${s.item_id}` : `c${s.category_id}`);
// The part of a transaction not on any budget line (nor, for income, paying an advance back).
export const repaid = (t) => (t.repays || []).reduce((sum, r) => sum + r.amount, 0);
export const uncategorized = (t) => t.amount - repaid(t) - t.splits.reduce((sum, s) => sum + s.amount, 0);
const TRANSFERS = ["save", "withdraw", "cash", "deposit"];
export const isTransfer = (t) => TRANSFERS.includes(t.kind);
// Simple mode (Settings › Mode): only the basics are shown. Extended mode shows every feature.
export const isSimple = () => state.settings.mode !== "full";
