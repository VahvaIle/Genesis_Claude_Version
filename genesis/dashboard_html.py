"""Standalone sales dashboard: output/projects.json -> one self-contained HTML file.

The page has inline CSS and inline vanilla JS only (no external requests). The
data is embedded as JSON in <script type="application/json" id="data"> and the
JS builds the DOM with textContent, so data never reaches innerHTML.
Output is deterministic: the same input gives byte-identical HTML.
"""
from __future__ import annotations

import json
from pathlib import Path

_CSS = """
:root {
  --bg: #f6f7f9; --surface: #ffffff; --text: #1d2330; --muted: #5d6677;
  --border: #d9dde5; --accent: #1f5fbf; --accent-text: #ffffff;
  --act: #b3261e; --act-bg: #fde8e6; --mon: #8a5a00; --mon-bg: #fdf1d6;
  --ok: #1b6e3c; --ok-bg: #def3e5; --warn: #9a3412;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #12151b; --surface: #1b2029; --text: #e6e9ef; --muted: #9aa3b2;
    --border: #2f3744; --accent: #6ea0f0; --accent-text: #0d1117;
    --act: #ff9a92; --act-bg: #4a1f1c; --mon: #f0c674; --mon-bg: #3d3014;
    --ok: #7fd49c; --ok-bg: #173a26; --warn: #fdba74;
  }
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; background: var(--bg); color: var(--text);
  font: 15px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  overflow-x: hidden;
}
main { max-width: 1280px; margin: 0 auto; padding: 16px; }
h1 { font-size: 1.4rem; margin: 0 0 4px; }
h2 { font-size: 1rem; margin: 16px 0 6px; }
a { color: var(--accent); }
.sub { color: var(--muted); margin: 0 0 14px; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; margin-bottom: 14px; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; }
.card .n { font-size: 1.5rem; font-weight: 600; }
.card .l { color: var(--muted); font-size: .8rem; }
.filters { display: flex; flex-wrap: wrap; gap: 8px 14px; align-items: center; margin-bottom: 12px; }
.filters label { display: flex; gap: 6px; align-items: center; color: var(--muted); font-size: .85rem; }
select, button {
  font: inherit; color: var(--text); background: var(--surface);
  border: 1px solid var(--border); border-radius: 6px; padding: 5px 9px;
}
button { cursor: pointer; }
button:hover { border-color: var(--accent); }
button.on { background: var(--accent); color: var(--accent-text); border-color: var(--accent); }
table { width: 100%; border-collapse: collapse; background: var(--surface); border: 1px solid var(--border); }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }
th { font-size: .78rem; text-transform: uppercase; letter-spacing: .03em; color: var(--muted); cursor: pointer; user-select: none; white-space: nowrap; }
th[aria-sort="ascending"]::after { content: " \\25B2"; }
th[aria-sort="descending"]::after { content: " \\25BC"; }
tr.proj { cursor: pointer; }
tr.proj:hover td { background: var(--bg); }
.score { font-weight: 700; font-variant-numeric: tabular-nums; }
.badge { display: inline-block; border-radius: 999px; padding: 1px 9px; font-size: .78rem; white-space: nowrap; }
.badge.act { background: var(--act-bg); color: var(--act); }
.badge.mon { background: var(--mon-bg); color: var(--mon); }
.badge.ok { background: var(--ok-bg); color: var(--ok); }
.badge.warn { background: var(--mon-bg); color: var(--warn); }
.muted { color: var(--muted); }
.detail { padding: 6px 4px 12px; }
.detail table { font-size: .88rem; }
.detail td, .detail th { cursor: default; }
.quote { font-style: italic; color: var(--muted); margin: 2px 0 0; }
.tl { list-style: none; padding: 0; margin: 0; }
.tl li { padding: 6px 0; border-bottom: 1px dashed var(--border); }
.empty { padding: 20px; text-align: center; color: var(--muted); background: var(--surface); border: 1px solid var(--border); }
@media (max-width: 700px) {
  main { padding: 12px; }
  table, thead, tbody, tr, td, th { display: block; width: 100%; }
  table { border: 0; background: transparent; }
  thead { display: none; }
  tr.proj { background: var(--surface); border: 1px solid var(--border); border-radius: 8px; margin-bottom: 10px; padding: 4px 0; }
  tr.det { margin: -6px 0 10px; }
  td { border-bottom: 0; padding: 3px 12px; overflow-wrap: anywhere; }
  td[data-label]::before { content: attr(data-label); display: block; color: var(--muted); font-size: .72rem; text-transform: uppercase; }
  .detail table tr { border-bottom: 1px solid var(--border); padding: 4px 0; }
}
"""

_JS = r"""
(function () {
  "use strict";
  var DATA = JSON.parse(document.getElementById("data").textContent);
  var STAGES = ["need_identified", "planning", "budgeted", "procurement_coming", "tender_open"];
  var TYPE_LABELS = {new_build: "New build", renovation: "Renovation", infrastructure: "Infrastructure", other: "Other"};
  var state = {sortKey: "score", sortDir: -1, cls: "", type: "", service: "", servicesMode: "core", open: {}};

  // ---- helpers (all data goes through textContent) ----
  function el(tag, props, kids) {
    var e = document.createElement(tag);
    Object.keys(props || {}).forEach(function (k) {
      if (k === "text") e.textContent = props[k];
      else if (k === "cls") e.className = props[k];
      else e.setAttribute(k, props[k]);
    });
    (kids || []).forEach(function (c) { if (c) e.appendChild(c); });
    return e;
  }
  function isHttp(u) { return typeof u === "string" && /^https?:\/\//i.test(u); }
  function link(url, text) {
    if (!isHttp(url)) return el("span", {text: text});
    return el("a", {href: url, target: "_blank", rel: "noopener noreferrer", text: text});
  }
  function fmtEur(n) {
    if (n >= 1e6) return "EUR " + (Math.round(n / 1e5) / 10) + "M";
    if (n >= 1e3) return "EUR " + Math.round(n / 1e3) + "k";
    return "EUR " + Math.round(n);
  }
  function classLabel(p) { return p["class"] === "act_now" ? (p.urgent ? "Act now \u2013 urgent" : "Act now") : "Monitor"; }
  function classRank(p) { return p["class"] === "act_now" ? (p.urgent ? 0 : 1) : 2; }
  function windowText(w) {
    if (!w || (!w.start && !w.end)) return "";
    return (w.start || "?") + " \u2192 " + (w.end || "?");
  }
  function budgetCell(b) {
    var box = el("div");
    if (b.amount_eur === null || b.amount_eur === undefined) { box.textContent = "\u2013"; return box; }
    box.appendChild(el("span", {text: fmtEur(b.amount_eur) + " "}));
    if (b.flagged) {
      var f = el("span", {cls: "badge warn", text: "flagged"});
      if (b.flag_reason) f.setAttribute("title", b.flag_reason);
      box.appendChild(f);
      if (b.flag_reason) box.appendChild(el("div", {cls: "muted", text: b.flag_reason}));
    } else if (b.basis) {
      box.appendChild(el("span", {cls: "badge " + (b.basis === "confirmed" ? "ok" : "mon"), text: b.basis}));
    }
    return box;
  }

  // ---- summary ----
  function renderSummary() {
    var s = DATA.summary, t = s.by_type;
    var items = [
      [s.active, "Active projects"],
      [s.act_now, "Act now (" + s.urgent + " urgent)"],
      [s.monitor, "Monitor"],
      [fmtEur(s.confirmed_budget_eur), "Confirmed budget"]
    ];
    var box = document.getElementById("summary");
    items.forEach(function (it) {
      box.appendChild(el("div", {cls: "card"}, [el("div", {cls: "n", text: String(it[0])}), el("div", {cls: "l", text: it[1]})]));
    });
    var types = Object.keys(TYPE_LABELS).map(function (k) { return TYPE_LABELS[k] + " " + (t[k] || 0); }).join(" \u00b7 ");
    box.appendChild(el("div", {cls: "card"}, [el("div", {cls: "l", text: "By type"}), el("div", {text: types})]));
    document.getElementById("meta").textContent =
      "Run date " + DATA.run_date + " \u00b7 " + DATA.documents_covered + " documents covered";
  }

  // ---- filters ----
  function option(sel, value, text) { sel.appendChild(el("option", {value: value, text: text})); }
  function buildFilters() {
    var f = document.getElementById("filters");
    var services = {};
    DATA.projects.forEach(function (p) { p.services.forEach(function (s) { services[s.service_id] = true; }); });
    function select(label, key, opts) {
      var sel = el("select");
      opts.forEach(function (o) { option(sel, o[0], o[1]); });
      sel.addEventListener("change", function () { state[key] = sel.value; render(); });
      f.appendChild(el("label", {text: label}, [sel]));
    }
    select("Class ", "cls", [["", "All"], ["act_now", "Act now"], ["urgent", "Act now \u2013 urgent"], ["monitor", "Monitor"]]);
    select("Type ", "type", [["", "All"]].concat(Object.keys(TYPE_LABELS).map(function (k) { return [k, TYPE_LABELS[k]]; })));
    select("Service ", "service", [["", "All"]].concat(Object.keys(services).sort().map(function (k) { return [k, k]; })));
    select("Services ", "servicesMode", [["core", "Core services"], ["all", "All services"]]);
  }

  function visible() {
    return DATA.projects.filter(function (p) {
      if (state.servicesMode === "core" && !p.core_services.length) return false;
      if (state.cls === "urgent" ? !(p["class"] === "act_now" && p.urgent) : (state.cls && p["class"] !== state.cls)) return false;
      if (state.type && p.project_type !== state.type) return false;
      if (state.service && !p.services.some(function (s) { return s.service_id === state.service; })) return false;
      return true;
    });
  }

  // ---- sorting ----
  var COLUMNS = [
    ["score", "Score", function (p) { return p.score; }],
    ["name", "Project", function (p) { return p.name.toLowerCase(); }],
    ["org", "Organisation", function (p) { return (p.org + " " + (p.unit || "")).toLowerCase(); }],
    ["stage", "Stage", function (p) { return STAGES.indexOf(p.stage); }],
    ["services", "Core services", function (p) { return p.core_services.length; }],
    ["cls", "Class", classRank],
    ["tender", "Est. tender", function (p) { return p.earliest_tender_date; }],
    ["window", "Contact window", function (p) { return p.contact_window.start; }],
    ["budget", "Budget", function (p) { return p.budget.amount_eur; }]
  ];
  function sortRows(rows) {
    var col = COLUMNS.filter(function (c) { return c[0] === state.sortKey; })[0];
    return rows.slice().sort(function (a, b) {
      var x = col[2](a), y = col[2](b);
      var xn = x === null || x === undefined || x === "", yn = y === null || y === undefined || y === "";
      if (xn || yn) return xn && yn ? 0 : (xn ? 1 : -1);  // empty values always last
      return (x < y ? -1 : x > y ? 1 : 0) * state.sortDir;
    });
  }

  // ---- detail ----
  function detail(p) {
    var d = el("div", {cls: "detail"});
    d.appendChild(el("h2", {text: "Services"}));
    var tb = el("tbody");
    p.services.forEach(function (s) {
      var tender = (s.tender_date || "\u2013") + (s.tender_date_text ? " (\u201c" + s.tender_date_text + "\u201d)" : "") +
        " \u00b7 " + s.basis + (s.precision ? " \u00b7 " + s.precision : "");
      var contacts = s.contacts.map(function (c) { return c.role + ": " + c.name; }).join("; ") || "\u2013";
      var w = windowText({start: s.window_start, end: s.window_end});
      var cells = [
        ["Service", s.service + (s.core ? "" : " (non-core)")],
        ["Est. tender", tender],
        ["Contact window", (w ? w + " \u2013 " : "") + s.action],
        ["Supplier profile", s.supplier_profile],
        ["Contact", contacts],
        ["Confidence", Math.round(s.confidence * 100) + "%"]
      ];
      tb.appendChild(el("tr", {}, cells.map(function (c) { return el("td", {"data-label": c[0], text: c[1]}); })));
    });
    var head = el("tr", {}, ["Service", "Est. tender", "Contact window", "Supplier profile", "Contact", "Confidence"].map(function (h) {
      return el("th", {text: h});
    }));
    d.appendChild(el("table", {}, [el("thead", {}, [head]), tb]));
    if (p.description) { d.appendChild(el("h2", {text: "Description"})); d.appendChild(el("p", {text: p.description})); }
    if (p.timeline.length) {
      d.appendChild(el("h2", {text: "Decision timeline"}));
      var ul = el("ul", {cls: "tl"});
      p.timeline.forEach(function (t) {
        var li = el("li", {}, [el("strong", {text: t.date}), el("span", {text: " \u2013 " + t.label + (t.body ? " (" + t.body + ")" : "") + " "})]);
        if (isHttp(t.url)) li.appendChild(link(t.url, "source"));
        if (t.quote) li.appendChild(el("p", {cls: "quote", text: "\u201c" + t.quote + "\u201d"}));
        ul.appendChild(li);
      });
      d.appendChild(ul);
    }
    if (p.sources.length) {
      d.appendChild(el("h2", {text: "Sources"}));
      var sl = el("ul", {cls: "tl"});
      p.sources.forEach(function (u) { sl.appendChild(el("li", {}, [link(u, u)])); });
      d.appendChild(sl);
    }
    return d;
  }

  // ---- table ----
  function render() {
    var host = document.getElementById("table");
    host.textContent = "";
    var rows = sortRows(visible());
    document.getElementById("count").textContent = rows.length + " of " + DATA.projects.length + " projects shown";
    if (!rows.length) { host.appendChild(el("div", {cls: "empty", text: "No projects match the filters."})); return; }
    var tr = el("tr");
    COLUMNS.forEach(function (c) {
      var th = el("th", {scope: "col", text: c[1], tabindex: "0"});
      if (state.sortKey === c[0]) th.setAttribute("aria-sort", state.sortDir < 0 ? "descending" : "ascending");
      function sort() {
        if (state.sortKey === c[0]) state.sortDir = -state.sortDir;
        else { state.sortKey = c[0]; state.sortDir = c[0] === "score" || c[0] === "budget" ? -1 : 1; }
        render();
      }
      th.addEventListener("click", sort);
      th.addEventListener("keydown", function (e) { if (e.key === "Enter") sort(); });
      tr.appendChild(th);
    });
    var tbody = el("tbody");
    rows.forEach(function (p) {
      var name = el("div", {}, [link(p.main_source_url, p.name)]);
      name.firstChild.addEventListener("click", function (e) { e.stopPropagation(); });
      var tender = p.earliest_tender_date ? p.earliest_tender_date + (p.earliest_tender_text ? " (" + p.earliest_tender_text + ")" : "") : "";
      var cells = [
        ["Score", el("span", {cls: "score", text: String(p.score)})],
        ["Project", name],
        ["Organisation", el("div", {}, [el("div", {text: p.org}), el("div", {cls: "muted", text: p.unit || ""})])],
        ["Stage", el("span", {text: p.stage_label})],
        ["Core services", el("span", {text: p.services_label.join(", ") || "\u2013"})],
        ["Class", el("span", {cls: "badge " + (p["class"] === "act_now" ? "act" : "mon"), text: classLabel(p)})],
        ["Est. tender", el("span", {text: tender || "\u2013"})],
        ["Contact window", el("span", {text: windowText(p.contact_window) || "\u2013"})],
        ["Budget", budgetCell(p.budget)]
      ];
      var row = el("tr", {cls: "proj", tabindex: "0", "aria-expanded": String(!!state.open[p.id])}, cells.map(function (c) {
        return el("td", {"data-label": c[0]}, [c[1]]);
      }));
      function toggle() { state.open[p.id] = !state.open[p.id]; render(); }
      row.addEventListener("click", toggle);
      row.addEventListener("keydown", function (e) { if (e.target === row && e.key === "Enter") toggle(); });
      tbody.appendChild(row);
      if (state.open[p.id]) {
        var td = el("td", {colspan: String(COLUMNS.length)}, [detail(p)]);
        tbody.appendChild(el("tr", {cls: "det"}, [td]));
      }
    });
    host.appendChild(el("table", {}, [el("thead", {}, [tr]), tbody]));
  }

  renderSummary();
  buildFilters();
  render();
})();
"""

_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Genesis sales dashboard</title>
<style>__CSS__</style>
</head>
<body>
<main>
<h1>Genesis: upcoming City of Helsinki construction projects</h1>
<p class="sub" id="meta"></p>
<section class="cards" id="summary" aria-label="Summary"></section>
<section class="filters" id="filters" aria-label="Filters"></section>
<p class="muted" id="count"></p>
<div id="table"></div>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>__JS__</script>
</body>
</html>
"""


def _embed_json(data: dict) -> str:
    """JSON safe to place inside a <script> element."""
    text = json.dumps(data, ensure_ascii=False, indent=1)
    # "<\/" and "\u003c" are valid JSON escapes, so JSON.parse restores the text.
    return text.replace("<!--", "\\u003c!--").replace("</", "<\\/")


def render(data: dict) -> str:
    """Build the complete self-contained dashboard HTML for a projects.json dict."""
    return (
        _TEMPLATE.replace("__CSS__", _CSS)
        .replace("__JS__", _JS)
        .replace("__DATA__", _embed_json(data))
    )


def write(data: dict, out_dir: str | Path = "output") -> Path:
    """Write <out_dir>/dashboard.html (UTF-8) and return its path."""
    path = Path(out_dir) / "dashboard.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(data), encoding="utf-8", newline="\n")
    return path
