import {markChart} from "./chart.js";

const byId = (id) => document.getElementById(id);
const text = (id, value) => { byId(id).textContent = value; };
const viewport = byId("snapshot");
const notice = byId("notice");
const select = byId("preset");
const date = new Intl.DateTimeFormat("en-GB", {
  day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
  second: "2-digit", timeZone: "UTC",
});
const digits = new Intl.NumberFormat("en-US", {maximumFractionDigits: 2});
const amounts = new Intl.NumberFormat("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const chart = markChart(byId("chart"), byId("chart-empty"));
const states = {
  fresh: {label: "Fresh"},
  stale: {label: "Stale", alert: "Stale mark. Values below use the last received price."},
  awaiting_mark: {label: "Awaiting mark", alert: "Feed gap detected. A new mark is required before values are usable."},
  missing: {label: "No mark", alert: "No mark was received by the snapshot time."},
};
let inFlight;

const params = () => new URLSearchParams(location.search);
const amount = (value, currency) => value == null ? "—" :
  `${value < 0 ? "-" : ""}${currency === "USD" ? "$" : ""}${amounts.format(Math.abs(value))}`;
const seconds = (value) => value == null ? "—" : `${digits.format(value)} s`;

function showNotice(message, tone = "") {
  notice.hidden = !message;
  notice.dataset.tone = tone;
  notice.textContent = message || "";
}

function renderLimits(data, risk) {
  const breaches = data.snapshot.risk_limit_breaches;
  text("limit-summary", breaches.length ? `${breaches.length} active ${breaches.length === 1 ? "breach" : "breaches"}` : "Within limits");
  const leverage = risk?.leverage == null ? "—" : `${digits.format(risk.leverage)}×`;
  text("leverage", `Leverage ${leverage} · Limit ${digits.format(data.max_leverage)}×`);
  const items = breaches.map((breach) => {
    const item = document.createElement("li");
    const code = document.createElement("strong");
    code.textContent = breach.code;
    item.append(code, document.createTextNode(breach.message));
    return item;
  });
  if (!items.length) {
    const item = document.createElement("li");
    item.textContent = "No risk breaches at this snapshot.";
    items.push(item);
  }
  byId("limits").replaceChildren(...items);
}

function render(data, operations) {
  const s = data.snapshot, risk = s.isolated_position_risk;
  const currency = s.units.money;
  const feed = states[s.mark_freshness];
  text("source", {synthetic: "Synthetic replay", "hyperliquid-mainnet": "Hyperliquid mainnet"}[s.source] || "Local recording");
  text("as-of", `${date.format(s.as_of_ms)} UTC`);
  text("service-status", "Local API connected");
  byId("service-dot").dataset.state = "ok";
  text("equity", amount(risk?.equity, currency));
  text("revision", currency ? `${currency} · Position revision ${data.position_revision}` : `Position revision ${data.position_revision}`);
  text("exposure", amount(risk ? Math.abs(risk.signed_exposure) : null, currency));
  text("position", risk ? `${risk.quantity > 0 ? "Long" : "Short"} · ${digits.format(Math.abs(risk.quantity))} ${s.symbol}` : s.symbol);
  const pnl = risk?.unrealized_pnl;
  text("pnl", pnl > 0 ? `+${amount(pnl, currency)}` : amount(pnl, currency));
  byId("pnl").classList.toggle("positive", pnl > 0);
  byId("pnl").classList.toggle("negative", pnl < 0);
  text("margin", amount(risk?.maintenance_required, currency));
  text("feed-status", feed.label);
  byId("feed-status").dataset.state = s.mark_freshness;
  text("mark-symbol", `${s.symbol} mark price`);
  text("mark-price", amount(s.prices.mark?.price, currency));
  text("oracle", amount(s.prices.oracle?.price, currency));
  text("trade", amount(s.prices.trade?.price, currency));
  text("mark-age", seconds(s.mark_age_seconds));
  text("stale-after", seconds(data.max_mark_age_seconds));
  text("chart-subtitle", `${s.symbol} · ${data.marks.length} ${data.marks.length === 1 ? "mark" : "marks"} · UTC`);
  text("applied", digits.format(s.events.applied_prices));
  text("gaps", `${s.events.disconnects} / ${data.recovered_gaps}`);
  text("last-calc", operations?.last_calculation_ms == null ? "—" : `${amounts.format(operations.last_calculation_ms)} ms`);
  text("imported", operations ? digits.format(operations.imported_records) : "—");
  renderLimits(data, risk);
  viewport.hidden = false;
  chart(data.marks);
  showNotice(feed.alert, "warn");
}

async function load() {
  inFlight?.abort();
  const request = new AbortController();
  inFlight = request;
  const timestamp = params().get("as_of_ms");
  const query = timestamp === null ? "" : `?${new URLSearchParams({as_of_ms: timestamp})}`;
  const options = {signal: request.signal, cache: "no-store"};
  byId("refresh").setAttribute("aria-busy", "true");
  try {
    const response = await fetch(`/dashboard/data${query}`, options);
    if (request.signal.aborted) return;
    if (response.status === 404) {
      viewport.hidden = true;
      text("service-status", "Local API connected");
      byId("service-dot").dataset.state = "ok";
      showNotice("No position configured. Add a position and import a market recording through the API.");
      return;
    }
    if (!response.ok) {
      const problem = await response.json().catch(() => null);
      throw new Error(typeof problem?.detail === "string" ? problem.detail : "Risk data is unavailable. Use Refresh to retry.");
    }
    const data = await response.json();
    const operations = await fetch("/metrics", options)
      .then((result) => result.ok ? result.json() : null)
      .catch(() => null);
    if (!request.signal.aborted) render(data, operations);
  } catch (error) {
    if (request.signal.aborted) return;
    viewport.hidden = true;
    text("service-status", "Risk data unavailable");
    byId("service-dot").dataset.state = "error";
    showNotice(error instanceof TypeError ? "Unable to reach the local API. Use Refresh to retry." : error.message, "error");
  } finally {
    if (inFlight === request) {
      inFlight = null;
      byId("refresh").removeAttribute("aria-busy");
    }
  }
}

const presetNames = ["fresh", "gap", "stale"];
if (presetNames.every((name) => /^\d+$/.test(params().get(name) || ""))) {
  byId("preset-label").hidden = false;
  const selected = presetNames.find((name) => params().get(name) === params().get("as_of_ms"));
  select.value = selected || "fresh";
  select.addEventListener("change", () => {
    const url = new URL(location.href);
    url.searchParams.set("as_of_ms", url.searchParams.get(select.value));
    history.replaceState(null, "", url);
    load();
  });
  if (!selected) {
    const url = new URL(location.href);
    url.searchParams.set("as_of_ms", url.searchParams.get("fresh"));
    history.replaceState(null, "", url);
  }
}
document.querySelectorAll(".nav-link").forEach((link) => {
  link.addEventListener("click", () => {
    document.querySelector(".nav-link[aria-current]")?.removeAttribute("aria-current");
    link.setAttribute("aria-current", "location");
  });
});
byId("refresh").addEventListener("click", load);
setInterval(() => {
  if (!inFlight && !document.hidden && !params().has("as_of_ms")) load();
}, 15_000);
load();
