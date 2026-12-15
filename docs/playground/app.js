// vizier playground — the page. All the judgment lives in the worker, which runs
// the real vizier package with Pyodide (worker.js, py/playground_bridge.py). This
// file only collects input, asks the worker, and lays out what vizier returned.

const $ = (sel, el = document) => el.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
// vizier's prose marks code with backticks; show it as code.
const prose = (s) => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>");
const h = (html) => { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content; };

// ── theme ────────────────────────────────────────────────────────────────────
const themeBtn = $("#theme-toggle");
function syncTheme() {
  const dark = document.documentElement.dataset.theme === "dark";
  themeBtn.textContent = dark ? "Day Watch" : "Night Watch";
  themeBtn.setAttribute("aria-pressed", String(dark));
}
themeBtn.addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme === "dark";
  if (dark) delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = "dark";
  try { localStorage.setItem("adm-theme", dark ? "light" : "dark"); } catch (e) { /* private mode */ }
  syncTheme();
});
syncTheme();

// ── the engine (a module worker running vizier under Pyodide) ────────────────
const timings = (window.__vizierPlayground = { boot_ms: null, runs: [] });
const worker = new Worker(new URL("./worker.js", import.meta.url), { type: "module" });
const pending = new Map();
let seq = 0;
const engineEl = $("#engine");
const engineText = $("#engine-text");
const pageStart = performance.now();

worker.onmessage = (ev) => {
  const d = ev.data || {};
  if (d.type === "status") {
    const secs = ((performance.now() - pageStart) / 1000).toFixed(1);
    engineText.innerHTML = `${esc(d.detail)}… <span class="pg-dim">(${secs} s)</span> First visit downloads about 7&nbsp;MB; after that it is cached.`;
    return;
  }
  const p = pending.get(d.id);
  if (!p) return;
  pending.delete(d.id);
  if (d.ok) p.resolve(d); else p.reject(new Error(d.error));
};
worker.onerror = (ev) => engineFailed(new Error(ev.message || "the worker could not start"));

function call(cmd, args) {
  return new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, { resolve, reject });
    worker.postMessage({ id, cmd, args });
  });
}

let engineInfo = null;
const engineReady = call("boot").then((d) => {
  engineInfo = d.result;
  timings.boot_ms = engineInfo.load_ms;
  timings.page_to_ready_ms = Math.round(performance.now() - pageStart);
  engineEl.dataset.state = "ready";
  engineText.innerHTML = `<strong>vizier ${esc(engineInfo.version)} is running in this tab</strong> — Python ${esc(engineInfo.python)} on Pyodide ${esc(engineInfo.pyodide)}, ready in ${(timings.page_to_ready_ms / 1000).toFixed(1)} s. Nothing you paste leaves your browser.`;
  $("#nav-ver").textContent = "v" + engineInfo.version;
  $("#foot-engine").innerHTML = `vizier ${esc(engineInfo.version)} · Python ${esc(engineInfo.python)} in the browser by <a href="https://pyodide.org/" rel="noopener">Pyodide</a>`;
  return engineInfo;
}, (err) => { engineFailed(err); throw err; });

function engineFailed(err) {
  engineEl.dataset.state = "error";
  engineText.innerHTML = `<strong>Couldn't start Python in this browser.</strong> ${esc(err.message)}. The playground needs WebAssembly and module workers (current Chrome, Edge, Firefox or Safari) and a connection to cdn.jsdelivr.net. The same results are one command away: <code>uvx --from datavizier vizier show table.csv --for "…"</code>`;
}

// ── state ────────────────────────────────────────────────────────────────────
const state = {
  tab: "show",
  sample: null,       // table sample id
  sampleText: "",     // the sample's CSV, to tell an edited table from the sample
  fileName: null,     // an opened file's name
  overrides: {},      // x / y / series handed over from explore
  chartSample: null,
  catalog: null,
};
const outs = { show: null, explore: null, critique: null };
const csvEl = $("#csv");
const claimEl = $("#claim");
const chartEl = $("#chart");
const specClaimEl = $("#spec-claim");
const outEl = $("#out");

function tableName() {
  if (state.fileName) return state.fileName;
  const s = state.catalog && state.catalog.tables.find((t) => t.id === state.sample);
  if (s && csvEl.value.trim() === state.sampleText.trim()) return s.file;
  return "your-table.csv";
}

// ── samples ──────────────────────────────────────────────────────────────────
const catalogReady = fetch(new URL("./samples/samples.json", import.meta.url)).then((r) => r.json()).then((cat) => {
  state.catalog = cat;
  const box = $("#samples");
  for (const t of cat.tables) {
    box.append(h(`<button type="button" class="pg-chip" data-sample="${esc(t.id)}" aria-pressed="false">${esc(t.label)}<small>${esc(t.job)}</small></button>`));
  }
  box.addEventListener("click", (e) => {
    const b = e.target.closest("[data-sample]");
    if (b) loadSample(b.dataset.sample, { run: true });
  });
  const cbox = $("#charts");
  for (const c of cat.charts) {
    cbox.append(h(`<button type="button" class="pg-chip" data-chart="${esc(c.id)}" aria-pressed="false">${esc(c.label)}</button>`));
  }
  cbox.addEventListener("click", (e) => {
    const b = e.target.closest("[data-chart]");
    if (b) loadChartSample(b.dataset.chart, { run: true });
  });
  return cat;
});

async function loadSample(id, { run = false, claim = undefined } = {}) {
  const t = state.catalog.tables.find((x) => x.id === id);
  if (!t) return;
  const text = await (await fetch(new URL("./samples/" + t.file, import.meta.url))).text();
  state.sample = id;
  state.sampleText = text;
  state.fileName = null;
  state.overrides = {};
  csvEl.value = text;
  claimEl.value = claim !== undefined ? claim : t.claim;
  renderAlso(t);
  renderOverrides();
  document.querySelectorAll("[data-sample]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.sample === id)));
  updateCsvMeta();
  if (run) runTable();
}

function renderAlso(t) {
  const box = $("#claim-also");
  box.innerHTML = "";
  const claims = t ? [t.claim, ...(t.also || [])] : [];
  for (const c of claims) box.append(h(`<button type="button" class="pg-chip">${esc(c)}</button>`));
  box.querySelectorAll("button").forEach((b, i) => b.addEventListener("click", () => {
    claimEl.value = claims[i];
    if (state.tab !== "show") selectTab("show");
    runTable();
  }));
}

async function loadChartSample(id, { run = false } = {}) {
  const c = state.catalog.charts.find((x) => x.id === id);
  if (!c) return;
  chartEl.value = await (await fetch(new URL("./samples/" + c.file, import.meta.url))).text();
  state.chartSample = id;
  document.querySelectorAll("[data-chart]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.chart === id)));
  updateChartMeta();
  if (run) runChart();
}

csvEl.addEventListener("input", () => {
  if (csvEl.value.trim() !== state.sampleText.trim()) {
    document.querySelectorAll("[data-sample]").forEach((b) => b.setAttribute("aria-pressed", "false"));
  }
  updateCsvMeta();
});
chartEl.addEventListener("input", () => {
  state.chartSample = null;
  document.querySelectorAll("[data-chart]").forEach((b) => b.setAttribute("aria-pressed", "false"));
  updateChartMeta();
});

function updateCsvMeta() {
  const lines = csvEl.value.split(/\r?\n/).filter((l) => l.trim());
  const cols = lines.length ? lines[0].split(lines[0].includes("\t") && !lines[0].includes(",") ? "\t" : ",").length : 0;
  $("#csv-meta").textContent = lines.length
    ? `${Math.max(0, lines.length - 1).toLocaleString()} rows · ${cols} columns · read as ${tableName()}. It stays in this tab.`
    : "Paste CSV with a header row. It stays in this tab.";
}
function chartKind() {
  const t = chartEl.value.trim();
  return t.startsWith("{") ? "vega-lite" : t ? "svg" : null;
}
function updateChartMeta() {
  const k = chartKind();
  $("#spec-claim-field").hidden = k !== "vega-lite";
  $("#run-chart").textContent = k === "vega-lite" ? "Review the spec" : "Critique it";
}

async function readFile(file) {
  return await file.text();
}
$("#csv-file").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  csvEl.value = await readFile(f);
  state.fileName = f.name.replace(/\.(tsv|txt)$/i, ".csv");
  state.sample = null;
  state.overrides = {};
  renderOverrides();
  renderAlso(null);
  document.querySelectorAll("[data-sample]").forEach((b) => b.setAttribute("aria-pressed", "false"));
  updateCsvMeta();
  e.target.value = "";
});
async function takeChartFile(f) {
  chartEl.value = await readFile(f);
  state.chartSample = null;
  document.querySelectorAll("[data-chart]").forEach((b) => b.setAttribute("aria-pressed", "false"));
  updateChartMeta();
  runChart();
}
$("#chart-file").addEventListener("change", (e) => { if (e.target.files[0]) takeChartFile(e.target.files[0]); e.target.value = ""; });
const drop = $("#drop");
["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("is-over"); }));
["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("is-over")));
drop.addEventListener("drop", (e) => { e.preventDefault(); const f = e.dataTransfer.files[0]; if (f) takeChartFile(f); });

function renderOverrides() {
  const box = $("#overrides");
  const ov = Object.entries(state.overrides).filter(([, v]) => v);
  box.hidden = !ov.length;
  box.innerHTML = ov.length
    ? `<span>from explore:</span> ${ov.map(([k, v]) => `<code>--${esc(k)} ${esc(v)}</code>`).join(" ")} <button type="button" id="clear-ov">clear</button>`
    : "";
  if (ov.length) $("#clear-ov").addEventListener("click", () => { state.overrides = {}; renderOverrides(); });
}

// ── tabs ─────────────────────────────────────────────────────────────────────
const TAB_EMPTY = {
  show: `<p class="pg-empty-title">Results appear here.</p><p>Pick an example or paste your own table, type what you want to show, and press <strong>Show it</strong>. vizier runs here, in this tab: the table is never uploaded.</p>`,
  explore: `<p class="pg-empty-title">No claim yet? Look first.</p><p><strong>Explore it</strong> draws a contact sheet of small, honest views of the table — every field, what moves together and what that rests on, group differences, trends, outliers — and counts the comparisons it made. Each view hands off to <em>Show a finding</em>.</p>`,
  critique: `<p class="pg-empty-title">Is this chart honest and clear?</p><p>Pick an example, paste SVG markup or a Vega-Lite spec, or drop a file. vizier reads the chart back from its geometry and reports what could mislead a reader first — baselines, axes, labels, too many series — and color last.</p>`,
};
function selectTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".pg-tab").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === tab)));
  $("#panel-work").setAttribute("aria-labelledby", "tab-" + tab);
  $("#input-table").hidden = tab === "critique";
  $("#input-chart").hidden = tab !== "critique";
  document.querySelectorAll('[data-for="show"]').forEach((el) => { el.hidden = tab !== "show"; });
  $("#run-table").textContent = tab === "explore" ? "Explore it" : "Show it";
  outEl.replaceChildren();
  if (outs[tab]) outEl.append(...outs[tab]);
  else outEl.append(h(`<div class="pg-empty">${TAB_EMPTY[tab]}</div>`));
  paintBusy();
}
document.querySelectorAll(".pg-tab").forEach((b) => b.addEventListener("click", () => {
  selectTab(b.dataset.tab);
  if (!outs[b.dataset.tab] && !running[b.dataset.tab]) {
    if (b.dataset.tab === "explore" && csvEl.value.trim()) runTable();
    if (b.dataset.tab === "critique" && !chartEl.value.trim()) loadChartSample("truncated-bar", { run: true });
  }
}));

// ── running ──────────────────────────────────────────────────────────────────
// Runs are queued, one at a time, and each result belongs to the tab that asked
// for it: switching tabs mid-run never lands a result in the wrong place.
const running = {};          // tab -> label of its queued or running job
let queue = Promise.resolve();
function paintBusy() {
  const label = running[state.tab];
  outEl.setAttribute("aria-busy", String(Boolean(label)));
  const old = $(".pg-busy", outEl);
  if (old) old.remove();
  if (label) outEl.prepend(h(`<p class="pg-busy">${esc(engineInfo ? label : "Waiting for the engine to finish loading…")}</p>`));
}
// Scroll to a fresh result on narrow screens only once the visitor has acted,
// never for the example that runs on page load.
let visitorActed = false;
["pointerdown", "keydown"].forEach((t) => document.addEventListener(t, () => { visitorActed = true; }, { once: true, capture: true }));
function place(tab, frag) {
  const nodes = [...frag.childNodes];
  outs[tab] = nodes;
  if (state.tab === tab) {
    outEl.replaceChildren(...nodes);
    if (visitorActed && window.matchMedia("(max-width: 960px)").matches) outEl.scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

function runWith(label, cmd, args, render) {
  const tab = state.tab;
  running[tab] = label;
  paintBusy();
  queue = queue.then(async () => {
    try {
      await engineReady;
      paintBusy();
      const t0 = performance.now();
      const d = await call(cmd, args);
      const wall = Math.round(performance.now() - t0);
      timings.runs.push({ cmd, wall_ms: wall, worker_ms: d.ms, vizier_ms: d.result && d.result.elapsed_ms, name: args.name || null });
      const frag = document.createDocumentFragment();
      frag.append(d.result.error ? renderError(cmd, d.result) : render(d.result, wall));
      delete running[tab];
      place(tab, frag);
    } catch (err) {
      delete running[tab];
      const frag = document.createDocumentFragment();
      frag.append(renderError(cmd, { error: err.message }));
      place(tab, frag);
    }
    paintBusy();
  });
  return queue;
}

function runTable() {
  const csv = csvEl.value;
  if (!csv.trim()) { csvEl.focus(); return; }
  if (state.tab === "explore") {
    return runWith("Exploring the table…", "explore", { csv, name: tableName() }, renderExplore);
  }
  if (state.tab !== "show") selectTab("show");
  return runWith("Checking the claim and drawing the options…", "show",
    { csv, name: tableName(), claim: claimEl.value, overrides: state.overrides }, renderShow);
}
function runChart() {
  const text = chartEl.value.trim();
  if (!text) { chartEl.focus(); return; }
  if (state.tab !== "critique") selectTab("critique");
  if (chartKind() === "vega-lite") {
    return runWith("Reviewing the spec…", "review", { spec: text, claim: specClaimEl.value }, (r, ms) => renderReview(r, ms, text));
  }
  return runWith("Reading the chart back from its geometry…", "analyze", { markup: text }, (r, ms) => renderAnalyze(r, ms, text));
}
$("#input-table").addEventListener("submit", (e) => { e.preventDefault(); runTable(); });
$("#input-chart").addEventListener("submit", (e) => { e.preventDefault(); runChart(); });
claimEl.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); runTable(); } });

// ── formatting helpers ───────────────────────────────────────────────────────
const human = (slug) => String(slug || "").replace(/[-_]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());
const VERDICT = {
  "supported": "Supported",
  "not-supported": "Not supported",
  "cant-tell": "Can't tell",
  "question": "Answer",
};
const SEV = { high: "high", medium: "medium", low: "low", info: "note", warn: "warning" };
function fmtValue(v, metric, kind) {
  if (typeof v !== "number") return esc(v);
  if (kind === "peak") return String(Math.round(v));
  if (metric === "percent") return (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(1) + "%";
  if (metric === "share") return v.toFixed(1) + "%";
  if (metric === "percentage points") return (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(1) + " pts";
  const s = Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: Math.abs(v) < 10 ? 2 : 1 });
  return (v < 0 ? "−" : "") + s;
}
function copyButton(text, label = "Copy") {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "pg-ghost";
  b.textContent = label;
  b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(text); } catch (e) { /* clipboard blocked */ }
    b.textContent = "Copied";
    b.dataset.done = "true";
    setTimeout(() => { b.textContent = label; delete b.dataset.done; }, 1500);
  });
  return b;
}
function cliBlock(cmd, ms, extra = "") {
  const frag = h(`<div><p class="pg-sub">Reproduce it</p><div class="pg-cli"><code>${esc(cmd)}</code></div>
    <p class="pg-meta" style="margin-top:6px">vizier ${esc(engineInfo ? engineInfo.version : "")} ran this in your browser in ${ms.toLocaleString()} ms${extra}.</p></div>`);
  $(".pg-cli", frag).append(copyButton(cmd));
  return frag;
}
function renderError(cmd, r) {
  return h(`<div class="pg-error"><p><strong>vizier couldn't ${cmd === "explore" ? "explore" : cmd === "show" ? "show" : "read"} that.</strong></p>
    <p>${esc(r.error)}</p><p class="pg-hint">Tables need a header row and comma-separated values; charts need SVG markup or a Vega-Lite JSON spec.</p></div>`);
}

// ── show ─────────────────────────────────────────────────────────────────────
function renderVerdict(r) {
  const v = r.verification;
  if (!v) {
    return h(`<div class="pg-verdict" data-status="none"><p class="pg-verdict-sum" style="margin:0">No claim to check. Type what you want to show and vizier checks it against the rows before it draws.</p></div>`);
  }
  const claimed = new Set(v.claimed || []);
  const actual = new Set(v.actual || []);
  const entries = Object.entries(v.values || {});
  const sorted = v.kind === "peak" ? entries : entries.sort((a, b) => (b[1] ?? -Infinity) - (a[1] ?? -Infinity));
  const notes = v.callouts || {};
  const ranks = v.rank_callouts || {};
  const rows = sorted.slice(0, 12).map(([k, val]) => {
    const tags = (claimed.has(k) ? `<span class="pg-tag pg-tag-claimed">claimed</span>` : "") +
      (actual.has(k) && !claimed.has(k) ? `<span class="pg-tag pg-tag-actual">${v.kind === "ranking" || v.kind === "growth" || v.kind === "gap" ? "actually leads" : "the rows"}</span>` : "");
    const note = ranks[k] || (notes[k] && !/^[+−-]?[\d.,]+%?$/.test(notes[k]) ? notes[k] : "");
    return `<tr class="${claimed.has(k) ? "is-claimed" : ""}"><td>${esc(k)}${tags}</td><td class="num">${fmtValue(val, v.metric, v.kind)}</td><td class="note">${esc(note)}</td></tr>`;
  }).join("");
  const label = v.label || (v.measure ? human(v.measure) : "");
  const metric = v.kind === "peak" ? "peak year" : v.metric && v.metric !== "level" ? v.metric : "";
  const caption = [label, metric].filter(Boolean).join(" · ") + (v.window ? ` · ${Math.round(v.window[0])}–${Math.round(v.window[1])}` : "");
  const detail = (v.detail || []).map((d) => `<p class="pg-hint" style="margin:0 0 6px">${esc(d)}</p>`).join("");
  return h(`<div class="pg-verdict" data-status="${esc(v.status)}">
    <div class="pg-verdict-top"><span class="pg-badge">${esc(VERDICT[v.status] || v.status)}</span><span class="pg-claim-q">“${esc(r.claim)}”</span></div>
    <p class="pg-verdict-sum">${esc(v.summary)}</p>${detail}
    ${rows ? `<table class="pg-values"><caption>The numbers, from your rows${caption ? " — " + esc(caption) : ""}</caption><tbody>${rows}</tbody></table>` : ""}
    ${entries.length > 12 ? `<p class="pg-hint">… and ${entries.length - 12} more.</p>` : ""}
  </div>`);
}

function noteItems(notes) {
  return (notes || []).filter((n) => n.check !== "claim-support").map((n) => {
    const sev = n.severity || "info";
    const body = n.detail || n.fix || "";
    const misread = n.misread && n.misread !== body ? `<p>${esc(n.misread)}${n.fix && n.fix !== body ? " " + esc(n.fix) : ""}</p>` : "";
    return `<li class="pg-note"><span class="pg-note-sev sev-${esc(sev)}">${esc(SEV[sev] || sev)}</span>
      <div class="pg-note-body"><strong>${esc(human(n.check))}</strong>${n.applied ? `<span class="pg-applied">applied</span>` : ""} — ${esc(body)}${misread}</div></li>`;
  }).join("");
}
function checkedLine(o) {
  const c = o.checks;
  if (!c) return "";
  const f = c.findings || [];
  const bits = [f.length ? `${f.length} honesty/clarity finding${f.length > 1 ? "s" : ""}: ${f.map((x) => `${x.check || x.id}${x.severity ? " (" + x.severity + ")" : ""}`).join(", ")}` : "no honesty or clarity findings"];
  if (c.structure && c.structure.length) bits.push(`${c.structure.length} structural finding${c.structure.length > 1 ? "s" : ""}`);
  if (c.well_formed) bits.push("well-formed SVG");
  return `<p class="pg-checked">vizier's critic ran on the SVG it drew: ${esc(bits.join(" · "))}.</p>`;
}
function optionTitle(o) {
  return esc(o.title) + (o.variant ? ` <span class="pg-tag" style="color:var(--muted);border:1px solid var(--rule)">${esc(o.variant)}</span>` : "");
}
function chartCard(o, big) {
  const frag = h(`<article class="pg-chart">
    <header class="pg-chart-head"><span class="pg-rank">#${o.rank}</span><span class="pg-form">${optionTitle(o)}</span>
      <p class="pg-why">${esc(o.reason)}</p></header>
    <div class="pg-canvas">${o.svg}</div>
    <div class="pg-chart-foot">
      ${big ? "" : "<details><summary>Notes and checks</summary>"}
      ${noteItems(o.notes) ? `<ul class="pg-notes">${noteItems(o.notes)}</ul>` : ""}
      ${checkedLine(o)}
      ${big ? "" : "</details>"}
      <div class="pg-chart-actions"></div>
    </div></article>`);
  const actions = $(".pg-chart-actions", frag);
  const crit = document.createElement("button");
  crit.type = "button";
  crit.className = "pg-ghost";
  crit.textContent = "Critique this chart →";
  crit.addEventListener("click", () => {
    chartEl.value = o.svg;
    state.chartSample = null;
    document.querySelectorAll("[data-chart]").forEach((b) => b.setAttribute("aria-pressed", "false"));
    updateChartMeta();
    selectTab("critique");
    runChart();
  });
  const dl = document.createElement("a");
  dl.className = "pg-ghost";
  dl.textContent = "Download SVG";
  dl.style.textDecoration = "none";
  dl.download = (o.files && o.files.svg) || `vizier-${o.form}.svg`;
  dl.href = URL.createObjectURL(new Blob([o.svg], { type: "image/svg+xml" }));
  actions.append(crit, dl);
  return frag;
}

function renderShow(r, ms) {
  const frag = document.createDocumentFragment();
  const drawn = r.options.filter((o) => o.svg).sort((a, b) => a.rank - b.rank);
  frag.append(h(`<div><h2 class="pg-h">The claim, checked<small>${esc(r.source.name)} · ${Number(r.source.rows).toLocaleString()} rows</small></h2></div>`));
  frag.append(renderVerdict(r));
  if (drawn.length) {
    frag.append(h(`<div><h2 class="pg-h" style="margin-top:6px">Drawn from your rows<small>${drawn.length} of ${r.options.length} ranked options drawn</small></h2></div>`));
    frag.append(chartCard(drawn[0], true));
    if (drawn.length > 1) {
      const more = document.createElement("div");
      more.className = "pg-more";
      drawn.slice(1).forEach((o) => more.append(chartCard(o, false)));
      frag.append(more);
    }
  }
  if (r.sentence) {
    frag.append(h(`<div><p class="pg-sub">Or say it in a sentence</p><p class="pg-sentence">${esc(r.sentence)}</p></div>`));
  }
  const ranked = r.options.map((o) => `<li><span class="n">${o.rank}.</span>
    <span class="t">${optionTitle(o)}${o.svg ? ` <span class="pg-tag drawn">drawn above</span>` : ""}</span>
    <p>${esc(o.reason)}</p>
    ${o.needs ? `<p class="needs">Needs: ${esc(o.needs)}</p>` : ""}
    ${!o.svg && o.text ? `<p>“${esc(o.text)}”</p>` : ""}</li>`).join("");
  frag.append(h(`<div><h2 class="pg-h">Every way vizier ranked</h2><ol class="pg-ranked">${ranked}</ol></div>`));
  const f = r.fields || {};
  const lab = (c) => `<code>${esc(c)}</code>`;
  const fields = [
    f.time ? `<span>time ${lab(f.time)}</span>` : "",
    (f.measures || []).length ? `<span>measures ${f.measures.map(lab).join(" ")}</span>` : "",
    (f.dimensions || []).length ? `<span>categories ${f.dimensions.map(lab).join(" ")}</span>` : "",
    f.label ? `<span>labels ${lab(f.label)}</span>` : "",
  ].join("");
  if (fields) frag.append(h(`<div><p class="pg-sub">How vizier read the table</p><div class="pg-fields">${fields}</div></div>`));
  frag.append(cliBlock(r.cli, ms));
  return frag;
}

// ── explore ──────────────────────────────────────────────────────────────────
function statLine(st) {
  if (!st || st.value === null || st.value === undefined) return st && st.n ? `n = ${st.n}` : "";
  const v = (x) => (typeof x === "number" ? x.toFixed(2) : x);
  if (st.name === "spearman_rho") {
    return `ρ = ${v(st.value)} · n = ${st.n}` + (st.without_top_rows ? ` · ${v(st.without_top_rows.value)} without the ${st.without_top_rows.dropped} rows that pull hardest` : "");
  }
  if (st.name === "partial_spearman_rho") return `ρ = ${v(st.value)} holding ${human(st.given).toLowerCase()} fixed (${v(st.overall)} overall) · n = ${st.n}`;
  if (st.name === "epsilon_squared") return `ε² = ${v(st.value)} across ${st.groups} groups · n = ${st.n}`;
  return `${human(st.name)} ${v(st.value)} · n = ${st.n}`;
}
function fieldSummary(f) {
  const s = f.summary || {};
  const num = (x) => (typeof x === "number" ? x.toLocaleString(undefined, { maximumFractionDigits: 2, useGrouping: f.role !== "time" }) : x);
  if (s.min !== undefined && s.max !== undefined) return `${num(s.min)}–${num(s.max)}${s.median !== undefined ? `, median ${num(s.median)}` : ""}`;
  if (s.top) return (Array.isArray(s.top) ? s.top.slice(0, 3).map((t) => (Array.isArray(t) ? t[0] : t)).join(", ") : "");
  return "";
}
const KIND = { distribution: "a field", relationship: "moves together", conditioned: "what it rests on", breakdown: "by group", trend: "over time", outliers: "outliers", missing: "missing values" };

function renderExplore(r, ms) {
  const frag = document.createDocumentFragment();
  frag.append(h(`<div><h2 class="pg-h">What is in this table<small>${esc(r.source.name)} · ${Number(r.source.rows).toLocaleString()} rows · ${r.views.length} views</small></h2>
    <ul class="pg-notes-plain">${(r.notes || []).map((n) => `<li>${esc(n)}</li>`).join("")}</ul></div>`));
  const rows = (r.fields || []).map((f) => `<tr><td><strong>${esc(f.label || f.name)}</strong><br><code style="font-size:11.5px">${esc(f.name)}</code></td><td>${esc(f.role)}${f.unit ? ` · ${esc(f.unit)}` : ""}</td>
    <td class="num">${f.missing || 0}</td><td class="num">${f.distinct ?? ""}</td><td>${esc(fieldSummary(f))}</td><td>${esc((f.oddities || []).join("; "))}</td></tr>`).join("");
  frag.append(h(`<div><p class="pg-sub">Field sheet</p><div class="pg-scroll"><table class="pg-mini"><thead><tr><th>Field</th><th>Read as</th><th>Missing</th><th>Distinct</th><th>Range</th><th>Oddities</th></tr></thead><tbody>${rows}</tbody></table></div></div>`));
  const sheet = document.createElement("div");
  sheet.className = "pg-sheet";
  for (const v of r.views) {
    let body = "";
    if (v.svg) body = `<div class="pg-canvas">${v.svg}</div>`;
    else if (v.rows && v.rows.length) {
      const cols = Object.keys(v.rows[0]);
      body = `<div class="pg-scroll" style="padding:0 8px"><table class="pg-mini"><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${v.rows.slice(0, 8).map((row) => `<tr>${cols.map((c) => `<td>${esc(row[c])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
    }
    const card = h(`<article class="pg-view" ${v.kind === "outliers" ? 'style="grid-column:1/-1"' : ""}>
      <div class="pg-view-head"><span class="pg-view-kind">${esc(KIND[v.kind] || v.kind)}</span><h3 class="pg-view-title">${esc(v.title)}</h3></div>
      ${body}
      <div class="pg-view-foot"><span>${esc(v.what)}</span>${statLine(v.stat) ? `<span class="pg-stat">${esc(statLine(v.stat))}</span>` : ""}
      ${v.caution ? `<span class="pg-caution">${esc(v.caution)}</span>` : ""}</div></article>`);
    const args = v.show_args || {};
    if (Object.keys(args).length) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = "Show this →";
      b.addEventListener("click", () => {
        state.overrides = { x: args.x, y: args.y, series: args.series };
        claimEl.value = "";
        renderOverrides();
        selectTab("show");
        runTable();
      });
      $(".pg-view-foot", card).append(b);
    }
    sheet.append(card);
  }
  frag.append(sheet);
  frag.append(cliBlock(r.cli, ms));
  return frag;
}

// ── critique ─────────────────────────────────────────────────────────────────
function preview(markup) {
  const url = URL.createObjectURL(new Blob([markup], { type: "image/svg+xml" }));
  return `<div class="pg-chart"><div class="pg-canvas"><img src="${url}" alt="The chart being critiqued"></div></div>`;
}
function findingItem(f) {
  return `<li class="pg-finding"><div class="pg-finding-top"><span class="pg-note-sev sev-${esc(f.severity)}">${esc(SEV[f.severity] || f.severity)}</span>
    <h4>${esc(f.title || human(f.id))}</h4><span class="cat">${esc(f.check || f.id)}${f.category ? " · " + esc(f.category) : ""}</span></div>
    <dl>${f.evidence ? `<dt>Evidence</dt><dd>${prose(f.evidence)}</dd>` : ""}${f.why ? `<dt>Why</dt><dd>${prose(f.why)}</dd>` : ""}${f.fix ? `<dt>Fix</dt><dd>${prose(f.fix)}</dd>` : ""}
    ${f.patch ? `<dt>Patch</dt><dd><pre>${esc(JSON.stringify(f.patch, null, 1))}</pre></dd>` : ""}</dl></li>`;
}
function readAs(c) {
  if (!c) return "";
  const m = c.marks || {};
  const marks = Object.entries(m).filter(([k, v]) => typeof v === "number" && v > 0).map(([k, v]) => `${v} ${k.replace(/_/g, " ")}`).join(", ");
  const axes = (c.axes || []).map((a) => {
    const t = (a.ticks || []).filter((x) => typeof x === "number");
    return t.length ? `${a.side} axis ${Math.min(...t).toLocaleString()}–${Math.max(...t).toLocaleString()}${a.scale && a.scale !== "linear" ? " (" + a.scale + ")" : ""}` : "";
  }).filter(Boolean).join("; ");
  return `<p class="pg-readas">Read back as a <strong>${esc(c.type)} chart</strong> (confidence ${esc(c.confidence)}) — ${esc(marks)}${axes ? "; " + esc(axes) : ""}.</p>`;
}
function renderAnalyze(r, ms, markup) {
  const frag = document.createDocumentFragment();
  const sc = r.severity_counts || {};
  const counts = ["high", "medium", "low"].filter((k) => sc[k]).map((k) => `${sc[k]} ${k}`).join(", ");
  const findings = r.findings || [];
  frag.append(h(`<div><h2 class="pg-h">Honesty and clarity<small>${findings.length ? esc(counts || findings.length + " notes") : "no findings"}</small></h2></div>`));
  const top = h(`<div class="pg-critique-top"><div>${preview(markup)}${readAs(r.chart)}</div><div class="pg-crit-findings"></div></div>`);
  const box = $(".pg-crit-findings", top);
  box.append(findings.length
    ? h(`<ul class="pg-findings">${findings.map(findingItem).join("")}</ul>`)
    : h(`<div class="pg-clean"><p><strong>Nothing flagged</strong> by the checks that could run on this chart.</p></div>`));
  frag.append(top);
  if ((r.checks_skipped || []).length) {
    frag.append(h(`<details class="pg-details"><summary>Checks that did not apply here (${r.checks_skipped.length}) · ran ${(r.checks_run || []).length}</summary>
      <ul class="pg-notes-plain" style="margin-top:8px">${r.checks_skipped.map((s) => `<li><code>${esc(s.check)}</code>: ${esc(s.why)}</li>`).join("")}</ul></details>`));
  }
  // Color comes last, and folded: it is the part vizier handles so nobody has to think about it.
  const val = r.validation || {};
  const sw = (hex) => `<span class="pg-swatch"><i style="background:${esc(hex)}"></i>${esc(hex)}</span>`;
  frag.append(h(`<details class="pg-details pg-color-section"><summary>Color · ${esc((r.color && r.color.summary) || "")}</summary>
    <div class="pg-color" style="margin-top:10px">
      <p class="pg-sub" style="margin:0">Data palette (${(r.palette || []).length})</p><div class="pg-swatches">${(r.palette || []).map(sw).join("")}</div>
      ${(r.achromatic || []).length ? `<p class="pg-sub" style="margin:6px 0 0">Grays and chrome</p><div class="pg-swatches">${r.achromatic.map(sw).join("")}</div>` : ""}
      ${(val.checks || []).length ? `<ul class="pg-checks">${val.checks.map((c) => `<li class="${c.state === "pass" ? "pass" : c.state === "fail" ? "fail" : "warn"}"><b>${esc(c.glyph)}</b> ${esc(c.name)} — ${esc(c.detail)}</li>`).join("")}</ul>` : ""}
      ${r.note ? `<p class="pg-hint">${esc(r.note)}</p>` : ""}
    </div></details>`));
  frag.append(cliBlock(r.cli, ms));
  return frag;
}
function renderReview(r, ms, text) {
  const frag = document.createDocumentFragment();
  const s = r.summary || {};
  const findings = r.findings || [];
  frag.append(h(`<div><h2 class="pg-h">Spec review<small>${s.clean ? "clean" : `${s.high || 0} high, ${s.medium || 0} medium, ${s.low || 0} low`} · ${esc((r.input && r.input.data) || "")}${r.input && r.input.rows ? ` · ${r.input.rows} rows` : ""}</small></h2>
    <p class="pg-hint">vizier reviews the Vega-Lite spec itself (the playground doesn't draw it). Each finding carries an RFC 6902 JSON Patch; the fully patched spec is below.</p></div>`));
  frag.append(findings.length
    ? h(`<ul class="pg-findings">${findings.map(findingItem).join("")}</ul>`)
    : h(`<div class="pg-clean"><p><strong>Nothing flagged</strong> by the spec checks.</p></div>`));
  if ((r.alternatives || []).length) {
    frag.append(h(`<div><p class="pg-sub">The forms vizier's ranker would draw instead</p><ol class="pg-ranked">${r.alternatives.map((a, i) => `<li><span class="n">${i + 1}.</span><span class="t">${esc(a.title)}</span><p>${esc(a.reason)}</p><p><code>vizier show rows.csv ${esc((a.show_args || []).join(" "))}</code></p></li>`).join("")}</ol></div>`));
  }
  (r.notes || []).forEach((n) => frag.append(h(`<p class="pg-hint">${esc(typeof n === "string" ? n : JSON.stringify(n))}</p>`)));
  if (r.fixed_spec) {
    const json = JSON.stringify(r.fixed_spec, null, 2);
    const d = h(`<details class="pg-details"><summary>The patched spec${(r.remaining_after_fixes || []).length ? ` (${r.remaining_after_fixes.length} finding(s) remain)` : ""}</summary><pre class="pg-spec">${esc(json)}</pre><div class="pg-chart-actions" style="margin-top:8px"></div></details>`);
    $(".pg-chart-actions", d).append(copyButton(json, "Copy patched spec"));
    frag.append(d);
  }
  frag.append(cliBlock(r.cli, ms));
  return frag;
}

// ── sharing (#state=) ────────────────────────────────────────────────────────
const b64u = (bytes) => btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const unb64u = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
async function pack(obj) {
  const raw = new TextEncoder().encode(JSON.stringify(obj));
  if (typeof CompressionStream === "undefined") return "j" + b64u(raw);
  const buf = await new Response(new Blob([raw]).stream().pipeThrough(new CompressionStream("deflate-raw"))).arrayBuffer();
  return "z" + b64u(new Uint8Array(buf));
}
async function unpack(s) {
  const bytes = unb64u(s.slice(1));
  if (s[0] === "j") return JSON.parse(new TextDecoder().decode(bytes));
  const text = await new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream("deflate-raw"))).text();
  return JSON.parse(text);
}
function currentState() {
  if (state.tab === "critique") {
    return { v: 1, t: "critique", k: state.chartSample, m: state.chartSample ? undefined : chartEl.value, sc: specClaimEl.value || undefined };
  }
  const edited = !state.sample || csvEl.value.trim() !== state.sampleText.trim();
  return { v: 1, t: state.tab, s: edited ? undefined : state.sample, c: edited ? csvEl.value : undefined, n: edited ? tableName() : undefined,
    q: claimEl.value || undefined, o: Object.keys(state.overrides).length ? state.overrides : undefined };
}
async function share(btn) {
  const enc = await pack(currentState());
  history.replaceState(null, "", "#state=" + enc);
  try { await navigator.clipboard.writeText(location.href); } catch (e) { /* the address bar has it */ }
  btn.textContent = location.href.length > 8000 ? "Copied (long link)" : "Link copied";
  btn.dataset.done = "true";
  setTimeout(() => { btn.textContent = "Copy link"; delete btn.dataset.done; }, 1800);
}
$("#share-table").addEventListener("click", (e) => share(e.currentTarget));
$("#share-chart").addEventListener("click", (e) => share(e.currentTarget));

async function restore() {
  const m = location.hash.match(/^#state=([zj][A-Za-z0-9_-]+)$/);
  if (!m) return false;
  let st;
  try { st = await unpack(m[1]); } catch (e) { return false; }
  if (st.t === "critique") {
    selectTab("critique");
    if (st.k) await loadChartSample(st.k);
    else { chartEl.value = st.m || ""; updateChartMeta(); }
    specClaimEl.value = st.sc || "";
    runChart();
    return true;
  }
  if (st.s) await loadSample(st.s, { claim: st.q || "" });
  else {
    csvEl.value = st.c || "";
    state.fileName = st.n && st.n !== "your-table.csv" ? st.n : null;
    claimEl.value = st.q || "";
    renderAlso(null);
    updateCsvMeta();
  }
  state.overrides = st.o || {};
  renderOverrides();
  selectTab(st.t === "explore" ? "explore" : "show");
  runTable();
  return true;
}

// ── start ────────────────────────────────────────────────────────────────────
$("#run-table").disabled = false;
$("#run-chart").disabled = false;
catalogReady.then(async () => {
  if (!(await restore())) await loadSample("rents", { run: true });
});
