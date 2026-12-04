/* JUI project page. Reads the embedded payload, applies the filters, and sums what
   calculation.py emitted: task quantities, and each task's daily planned (pr) and actual (ar)
   rate over its window. Summing the rates reproduces Tables 3 and 4 for any filter; nothing
   here re-derives a rule from calculation.py. */
(function () {
  "use strict";
  var P = JSON.parse(document.getElementById("data").textContent);
  var meta = P.meta || {}, M = P.metrics, LOC = meta.locale || "en-IN";
  /* what the page calls the subtrade grouping (project.json display.subtradeLabel, e.g. "Trade") */
  var STL = (P.data && P.data.subtradeLabel) || "Subtrade", stl = STL.toLowerCase();
  if (STL !== "Subtrade") {
    document.querySelectorAll("#h-prog, #h-sub, #h-sub + .desc, #h-loc, #f-subtrade, #s-join-q, #prog-show").forEach(function (el) {
      var t = el.id === "f-subtrade" ? el.previousElementSibling : el;
      if (t.firstChild && t.firstChild.nodeType === 3) t.firstChild.nodeValue = t.firstChild.nodeValue.replace("Subtrade", STL).replace("subtrade", stl);
      ["placeholder", "aria-label"].forEach(function (a) { if (el.getAttribute(a)) el.setAttribute(a, el.getAttribute(a).replace("subtrade", stl)); });
    });
  }
  var root = document.documentElement;
  var DASH = "—";
  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }

  /* ---------- formatting ---------- */
  var nf0 = new Intl.NumberFormat(LOC, { maximumFractionDigits: 0 });
  var nf2 = new Intl.NumberFormat(LOC, { maximumFractionDigits: 2 });
  function tidy(v) { return Math.abs(v) < 0.005 ? 0 : v; } // float residue from summed daily rates
  function fmtN(v) { return v == null || !isFinite(v) ? DASH : (Math.abs(v) >= 1000 ? nf0 : nf2).format(tidy(v)); }
  function fmtI(v) { return v == null ? DASH : nf0.format(v); }
  function fmtP(v) { return v == null || !isFinite(v) ? DASH : (Math.round(v * 10) / 10).toFixed(1).replace(/\.0$/, "") + "%"; }
  function fmtSigned(v) { v = v == null ? v : tidy(v); return v == null || !isFinite(v) ? DASH : (v > 0 ? "+" : v < 0 ? "−" : "") + fmtN(Math.abs(v)); }
  var MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function fmtD(iso, short) {
    if (!iso) return DASH;
    var p = iso.slice(0, 10).split("-");
    return +p[2] + " " + MON[+p[1] - 1] + " " + (short ? p[0].slice(2) : p[0]);
  }
  var DAY = 864e5;
  function dnum(iso) { return Math.round(Date.parse(iso.slice(0, 10)) / DAY); }
  function diso(n) { return new Date(n * DAY).toISOString().slice(0, 10); }

  /* ---------- theme & chrome ---------- */
  function setTheme(t) {
    root.setAttribute("data-theme", t);
    $("theme-txt").textContent = t === "dark" ? "Light" : "Dark";
    try { localStorage.setItem("jui-theme", t); } catch (e) { /* storage unavailable */ }
  }
  var savedTheme = "light";
  try { savedTheme = localStorage.getItem("jui-theme") || "light"; } catch (e) { /* storage unavailable */ }
  setTheme(savedTheme);
  $("theme").addEventListener("click", function () { setTheme(root.getAttribute("data-theme") === "dark" ? "light" : "dark"); });
  if (window.ResizeObserver) {
    new ResizeObserver(function () { root.style.setProperty("--appbar-h", $("appbar").offsetHeight + "px"); }).observe($("appbar"));
  }
  var when = meta.dataAsOf || meta.generatedAt;
  $("asof").textContent = (meta.origin === "sample" ? "Sample export · " : "Data as of ") + (when ? fmtD(when) + ", " + when.slice(11, 16) + " IST" : DASH);
  (function banner() {
    var b = $("banner"), msg = null, tone = "warn";
    var ageH = when ? (Date.now() - Date.parse(when)) / 36e5 : 0;
    if (meta.state === "unavailable") { msg = "No data yet for this project: VisiLean could not be reached and there is no saved copy. The next refresh will try again."; tone = "bad"; }
    else if (meta.state === "stale") msg = "VisiLean could not be reached on the last refresh. You are looking at the copy fetched on " + fmtD(when) + ".";
    else if (ageH > (meta.staleAfterHours || 20)) msg = "This page was last refreshed " + Math.round(ageH) + " hours ago. Numbers may be out of date.";
    if (msg) b.innerHTML = '<span class="banner tone-' + tone + '" role="status">&#9888; ' + esc(msg) + "</span>";
  })();
  var facts = ((P.project && P.project.facts) || []).filter(function (f) { return f.label !== "Project" && f.value != null && f.value !== ""; });
  /* status as a pill beside the title; the other figures as label-over-value items */
  var status = facts.find(function (f) { return f.label === "Status"; });
  if (status) {
    var st = $("mast-status"), sv = String(status.value);
    st.textContent = sv; st.hidden = false;
    st.className = "mast-status" + (/complete|done|closed/i.test(sv) ? " is-done" : /not started|planned|idle/i.test(sv) ? " is-idle" : "");
  }
  function fact(l, v) { return "<div><dt>" + esc(l) + "</dt><dd>" + v + "</dd></div>"; }
  $("facts").innerHTML = (when ? fact("Progress as of", fmtD(when)) : "") +
    (M ? fact("Activities", fmtI(M.totals.tasks)) + fact(STL + "s", fmtI(M.totals.subtrades)) + fact("Areas", fmtI(M.totals.areas)) : "") +
    facts.filter(function (f) { return f !== status; }).map(function (f) { return fact(f.label, esc(f.value)); }).join("") +
    (M ? fact("Today", fmtD(M.today)) : "");
  $("dl").innerHTML = (meta.tables || []).length ? "Download: " + meta.tables.map(function (t) {
    var label = { "table2_tasks.csv": "Table 2 tasks", "table3_planned_daily.csv": "Table 3 planned per day", "table4_actual_daily.csv": "Table 4 actual per day",
      "master_tasks.csv": "S-curve master", "baseline_daily.csv": "S-curve baseline per day", "planned_daily.csv": "S-curve planned per day", "actual_daily.csv": "S-curve actual per day", "join_lap_plan.csv": "S-curve join on LAP Plan" }[t] || t;
    return '<a href="tables/' + encodeURIComponent(t) + '" download>' + esc(label) + "</a>";
  }).join(" · ") : "";

  /* ---------- tooltip (hover and focus) ---------- */
  var tip = $("tip");
  function showTip(html, x, y) {
    tip.innerHTML = html; tip.classList.add("on");
    var w = tip.offsetWidth, h = tip.offsetHeight;
    tip.style.left = Math.max(8, Math.min(window.innerWidth - w - 8, x - w / 2)) + "px";
    tip.style.top = (y - h - 12 < 8 ? y + 16 : y - h - 12) + "px";
  }
  function hideTip() { tip.classList.remove("on"); }
  /* an info icon's tooltip: the card's description, then any explanatory notes in the card, read
     when shown so text the page updates (units, counts) is always current */
  function infoHtml(el) {
    var box = el.closest(".card, .pk") || document, parts = [];
    var d = box.querySelector(".desc");
    if (d && d.textContent.trim()) parts.push(d.innerHTML);
    box.querySelectorAll(".inote.is-tip > span").forEach(function (n) { parts.push(n.innerHTML); });
    return parts.map(function (h) { return "<p>" + h + "</p>"; }).join("");
  }
  function tipFor(el) {
    var r = el.getBoundingClientRect(), info = el.hasAttribute("data-info");
    tip.classList.toggle("tip-info", info);
    showTip(info ? infoHtml(el) : el.getAttribute("data-tip"), r.left + r.width / 2, r.top);
  }
  document.addEventListener("mouseover", function (e) { var el = e.target.closest && e.target.closest("[data-tip],[data-info]"); if (el) tipFor(el); });
  document.addEventListener("mouseout", function (e) { if (e.target.closest && e.target.closest("[data-tip],[data-info]")) hideTip(); });
  document.addEventListener("focusin", function (e) { if (e.target.hasAttribute && (e.target.hasAttribute("data-tip") || e.target.hasAttribute("data-info"))) tipFor(e.target); });
  document.querySelectorAll(".card-head h2, .pk-head h2").forEach(function (h) {
    var head = h.parentNode, d = head.querySelector(".desc");
    if (!d && !head.closest(".card")) return;
    var b = document.createElement("button");
    b.type = "button"; b.className = "info-i"; b.setAttribute("data-info", "");
    b.setAttribute("aria-label", "About " + h.textContent.trim());
    b.textContent = "i";
    h.appendChild(b);
  });
  document.addEventListener("focusout", hideTip);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") hideTip(); });

  var EMPTY_ALL = '<div class="empty">No data yet for this project.</div>';
  if (!M) {
    ["subtrade", "locations", "progress", "q-kpis"].forEach(function (id) { $(id).innerHTML = EMPTY_ALL; });
    $("filters").hidden = true;
    return;
  }

  var T = M.facts.tasks, TODAY = M.today, TODAY_N = dnum(TODAY);
  var STATUS = { complete: "Complete", started: "Started", notStarted: "Not started" };

  /* ---------- filters ---------- */
  var F = { a: "", sl: "", st: "", u: "", s: "", cr: "", pc: "", q: "" };
  /* % complete bands: "lo-hi" on VisiLean's percentComplete; a range ending at 100 has no upper limit */
  var PC_BANDS = [["0-0", "0%"], ["1-25", "1–25%"], ["26-50", "26–50%"], ["51-75", "51–75%"], ["76-99", "76–99%"], ["100-100", "100%"]];
  function pcRange(v) {
    var m = /^(\d+)-(\d+)$/.exec(v || "");
    if (!m) return null;
    var lo = Math.min(100, +m[1]), hi = Math.min(100, +m[2]);
    return lo <= hi ? [lo, hi] : [hi, lo];
  }
  function pcIn(t, r) { return t.pc >= r[0] && (r[1] >= 100 || t.pc <= r[1]); }
  function pcLabel(v) {
    var r = pcRange(v);
    if (!r) return "";
    return r[0] === r[1] ? r[0] + "% complete" : r[1] >= 100 ? r[0] + "% complete or more" : r[0] + "–" + r[1] + "% complete";
  }
  var SEL = { u: "f-unit", s: "f-status", cr: "f-crit", q: "f-q" };
  /* area, sub-location, subtrade and % complete take several values: kept "|"-joined in F and in the URL */
  var MULTI = { a: "f-area", sl: "f-sub", st: "f-subtrade", pc: "f-pc" };
  function vals(k) { return F[k] ? F[k].split("|") : []; }
  function pcLabelShort(v) {
    var r = pcRange(v);
    return !r ? v : r[0] === r[1] ? r[0] + "%" : r[1] >= 100 ? r[0] + "%+" : r[0] + "–" + r[1] + "%";
  }
  try {
    var hp = new URLSearchParams(location.hash.slice(1));
    Object.keys(F).forEach(function (k) { if (hp.get(k)) F[k] = hp.get(k); });
  } catch (e) { /* bad hash: start unfiltered */ }

  function countBy(rows, key) {
    var m = new Map();
    rows.forEach(function (r) { m.set(r[key], (m.get(r[key]) || 0) + 1); });
    return m;
  }
  function options(id, entries, allLabel, value) {
    var el = $(id);
    el.innerHTML = '<option value="">' + esc(allLabel) + "</option>" + entries.map(function (e) {
      return '<option value="' + esc(e[0]) + '"' + (e[0] === value ? " selected" : "") + ">" + esc(e[1]) + "</option>";
    }).join("");
    el.value = value;
  }
  function byCountDesc(m) { return Array.from(m.entries()).sort(function (a, b) { return b[1] - a[1] || String(a[0]).localeCompare(String(b[0])); }); }
  /* Area as a row of pill slicers; the hidden select stays the single source of the value */
  function chipSlicer(selId, boxId) {
    var sel = $(selId), box = $(boxId);
    if (!box) return;  // the area slicer is a dropdown now
    box.innerHTML = Array.prototype.filter.call(sel.options, function (o) { return o.value; }).map(function (o) {
      return '<button type="button" class="fchip" data-v="' + esc(o.value) + '" aria-pressed="' + (sel.value === o.value) + '" title="' + esc(o.textContent) + '">' + esc(o.value) + "</button>";
    }).join("");
    box.querySelectorAll(".fchip").forEach(function (b) {
      if (box._focus === b.getAttribute("data-v")) { b.focus(); box._focus = null; }
      b.addEventListener("click", function () {
        var v = b.getAttribute("data-v");
        box._focus = v;
        sel.value = sel.value === v ? "" : v;
        sel.dispatchEvent(new Event("change"));
      });
    });
  }
  /* A dropdown of checkboxes. items: [[value, label, count]]. Re-rendered on every change, so the open
     list, its search text and the focused box are carried over. */
  var msOpen = null, msFind = {}, msFocus = null;
  function multiSelect(k, items, allLabel, extra) {
    var box = $(MULTI[k]), on = vals(k), set = {};
    on.forEach(function (v) { set[v] = true; });
    var names = {};
    items.forEach(function (it) { names[it[0]] = it[1]; });
    var label = !on.length ? allLabel : on.length === 1 ? (names[on[0]] || on[0]) : (names[on[0]] || on[0]) + " +" + (on.length - 1);
    var q = (msFind[k] || "").toLowerCase(), open = msOpen === k;
    var shown = items.filter(function (it) { return !q || String(it[1]).toLowerCase().indexOf(q) >= 0; });
    box.innerHTML = '<button type="button" class="ms-btn' + (on.length ? " on" : "") + '" aria-haspopup="true" aria-expanded="' + open + '" title="' + esc(on.map(function (v) { return names[v] || v; }).join(", ") || allLabel) + '">' +
      '<span class="ms-lbl">' + esc(label) + "</span></button>" +
      '<div class="ms-pop"' + (open ? "" : " hidden") + ' role="group" aria-label="' + esc(allLabel) + '">' +
      '<div class="ms-acts"><button type="button" data-act="all">Select all' + (q ? " shown" : "") + '</button><button type="button" data-act="none"' + (on.length ? "" : " disabled") + ">Clear</button></div>" +
      (items.length > 8 ? '<input type="search" class="ms-find" placeholder="Search…" aria-label="Search ' + esc(allLabel.toLowerCase()) + '" value="' + esc(msFind[k] || "") + '">' : "") +
      '<div class="ms-list">' + (shown.length ? shown.map(function (it) {
        return '<label class="ms-opt"><input type="checkbox" value="' + esc(it[0]) + '"' + (set[it[0]] ? " checked" : "") + "><span>" + esc(it[1]) + "</span>" + (it[2] != null ? "<small>" + fmtI(it[2]) + "</small>" : "") + "</label>";
      }).join("") : '<div class="ms-none">No matches</div>') + "</div>" + (extra || "") + "</div>";
    var btn = box.querySelector(".ms-btn"), pop = box.querySelector(".ms-pop");
    btn.addEventListener("click", function () { msOpen = msOpen === k ? null : k; msFocus = null; render(); var f = $(MULTI[k]).querySelector(".ms-find, .ms-opt input"); if (msOpen && f) f.focus(); else if (!msOpen) $(MULTI[k]).querySelector(".ms-btn").focus(); });
    function set_(list) {
      var a = document.activeElement;
      msFocus = a && box.contains(a) ? (a.type === "checkbox" ? "cb:" + a.value : a.getAttribute("data-act") ? "act:" + a.getAttribute("data-act") : a.classList[0] || null) : msFocus;
      setFilter(k, list.join("|"));
    }
    pop.querySelectorAll(".ms-opt input").forEach(function (c) {
      c.addEventListener("change", function () {
        var now = vals(k).filter(function (v) { return v !== c.value; });
        if (c.checked) now.push(c.value);
        set_(items.map(function (it) { return it[0]; }).filter(function (v) { return now.indexOf(v) >= 0; }).concat(now.filter(function (v) { return !names.hasOwnProperty(v); })));
      });
    });
    pop.querySelector('[data-act="all"]').addEventListener("click", function () {
      var now = vals(k);
      shown.forEach(function (it) { if (now.indexOf(it[0]) < 0) now.push(it[0]); });
      set_(items.map(function (it) { return it[0]; }).filter(function (v) { return now.indexOf(v) >= 0; }).concat(now.filter(function (v) { return !names.hasOwnProperty(v); })));
    });
    pop.querySelector('[data-act="none"]').addEventListener("click", function () { set_([]); });
    var find = pop.querySelector(".ms-find");
    if (find) find.addEventListener("input", function () { msFind[k] = find.value; msFocus = "ms-find"; render(); });
    if (open && msFocus) {
      var el = msFocus.indexOf("cb:") === 0 ? Array.prototype.find.call(pop.querySelectorAll(".ms-opt input"), function (c) { return c.value === msFocus.slice(3); })
        : msFocus.indexOf("act:") === 0 ? pop.querySelector('[data-act="' + msFocus.slice(4) + '"]') : box.querySelector("." + msFocus);
      if (el && !el.disabled) { el.focus(); if (el.type === "search") el.setSelectionRange(el.value.length, el.value.length); }
      msFocus = null;
    }
  }
  document.addEventListener("click", function (e) {
    if (msOpen && document.contains(e.target) && !e.target.closest(".ms")) { msOpen = null; render(); }
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && msOpen) { var k = msOpen; msOpen = null; render(); $(MULTI[k]).querySelector(".ms-btn").focus(); }
  });
  function fillFilters() {
    var areaN = byCountDesc(countBy(T, "a"));
    F.a = vals("a").filter(function (v) { return areaN.some(function (e) { return e[0] === v; }); }).join("|");
    multiSelect("a", areaN.map(function (e) { return [e[0], e[0], e[1]]; }), "All areas");
    var aOn = asSet("a"), as = vals("a");
    var subs = byCountDesc(countBy(aOn ? T.filter(function (t) { return aOn[t.a]; }) : T, "sl"));
    F.sl = vals("sl").filter(function (v) { return subs.some(function (e) { return e[0] === v; }); }).join("|");
    multiSelect("sl", subs.map(function (e) { return [e[0], e[0], e[1]]; }), as.length === 1 ? "All in " + as[0] : as.length ? "All in " + as.length + " areas" : "All sub-locations");
    multiSelect("st", Array.from(countBy(T, "st").entries()).sort(function (a, b) { return a[0].localeCompare(b[0]); }).map(function (e) { return [e[0], e[0], e[1]]; }), "All " + stl + "s");
    options("f-unit", byCountDesc(countBy(T, "u")).map(function (e) { return [e[0], e[0] + " (" + e[1] + ")"]; }), "All units", F.u);
    options("f-status", [["complete", "Complete"], ["started", "Started"], ["notStarted", "Not started"], ["overdue", "Overdue"]], "All statuses", F.s);
    // Critical Activity (task custom field, or the master schedule's through the join): only when known
    var crn = countBy(T, "cr");
    $("f-crit-fp").hidden = !crn.get("Yes") && !crn.get("No");
    options("f-crit", [["Yes", "Critical (" + fmtI(crn.get("Yes") || 0) + ")"], ["No", "Not critical (" + fmtI(crn.get("No") || 0) + ")"]], "All activities", F.cr);
    F.pc = vals("pc").filter(pcRange).join("|");
    var pcItems = PC_BANDS.map(function (b) { var r = pcRange(b[0]); return [b[0], b[1], T.filter(function (t) { return pcIn(t, r); }).length]; });
    vals("pc").forEach(function (v) {  // custom ranges join the list as their own boxes
      if (!PC_BANDS.some(function (b) { return b[0] === v; })) { var r = pcRange(v); pcItems.push([v, pcLabelShort(v) + " (custom)", T.filter(function (t) { return pcIn(t, r); }).length]); }
    });
    multiSelect("pc", pcItems, "Any % complete",
      '<div class="ms-range"><span>Custom range</span><input id="f-pc-lo" type="number" min="0" max="100" step="1" inputmode="numeric" placeholder="From %" aria-label="From % complete"><input id="f-pc-hi" type="number" min="0" max="100" step="1" inputmode="numeric" placeholder="To %" aria-label="To % complete"><button type="button" id="f-pc-add">Add</button></div>');
    $("f-pc-add").addEventListener("click", applyCustomPc);
    ["f-pc-lo", "f-pc-hi"].forEach(function (id) { $(id).addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); applyCustomPc(); } }); });
    $("f-q").value = F.q;
    Object.keys(SEL).forEach(function (k) { $(SEL[k]).classList.toggle("on", !!F[k]); });
    var active = Object.keys(F).some(function (k) { return F[k]; });
    $("reset").disabled = !active;
  }
  var pcR = [], aSet = null, slSet = null, stSet = null;
  function asSet(k) { if (!F[k]) return null; var o = {}; vals(k).forEach(function (v) { o[v] = true; }); return o; }
  function matches(t) {
    if (aSet && !aSet[t.a]) return false;
    if (slSet && !slSet[t.sl]) return false;
    if (stSet && !stSet[t.st]) return false;
    if (F.u && t.u !== F.u) return false;
    if (F.s === "overdue" ? !t.od : (F.s && t.g !== F.s)) return false;
    if (F.cr && t.cr !== F.cr) return false;
    if (pcR.length && !pcR.some(function (r) { return pcIn(t, r); })) return false;
    if (F.q) {
      var q = F.q.toLowerCase();
      if (String(t.n || "").toLowerCase().indexOf(q) < 0 && String(t.id || "").toLowerCase().indexOf(q) < 0) return false;
    }
    return true;
  }
  function setFilter(k, v) {
    F[k] = v;
    render();
  }
  Object.keys(SEL).forEach(function (k) {
    var el = $(SEL[k]);
    el.addEventListener(k === "q" ? "input" : "change", function () { setFilter(k, el.value.trim()); });
  });
  function applyCustomPc() {
    var lo = $("f-pc-lo").value, hi = $("f-pc-hi").value;
    if (lo === "" && hi === "") return;
    var r = pcRange(Math.max(0, Math.round(+lo || 0)) + "-" + Math.max(0, Math.round(hi === "" ? 100 : +hi)));
    var v = r[0] + "-" + r[1], now = vals("pc");
    if (now.indexOf(v) < 0) now.push(v);
    msFocus = "ms-find";
    setFilter("pc", now.join("|"));
  }
  $("reset").addEventListener("click", function () { msOpen = null; Object.keys(F).forEach(function (k) { F[k] = ""; }); render(); });

  /* ---------- shared table helper ---------- */
  function sortRows(rows, cols, sort) {
    var c = cols.find(function (x) { return x.k === sort.k; });
    if (!c) return rows;
    var val = c.sv || function (r) { return r[c.k]; };
    return rows.slice().sort(function (a, b) {
      var x = val(a), y = val(b);
      if (x == null && y == null) return 0;
      if (x == null) return 1;
      if (y == null) return -1;
      var d = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true });
      return sort.dir === "asc" ? d : -d;
    });
  }
  function table(el, cols, rows, sort, opts) {
    opts = opts || {};
    var h = '<div class="tbl-wrap"><table><thead><tr>' + cols.map(function (c) {
      var s = sort && c.k === sort.k ? (sort.dir === "asc" ? "ascending" : "descending") : "none";
      return '<th class="' + (c.r ? "r " : "") + (sort ? "sortable" : "") + '" data-k="' + c.k + '"' + (sort ? ' aria-sort="' + s + '" tabindex="0"' : "") + ">" + esc(c.label) + "</th>";
    }).join("") + "</tr></thead><tbody>" + (opts.body || rows.map(function (r, i) {
      return "<tr" + (opts.onRow ? ' class="clickable" tabindex="0" data-i="' + i + '"' : "") + ">" + cols.map(function (c) { return '<td class="' + (c.r ? "r " : "") + (c.cls || "") + '">' + (c.f ? c.f(r) : esc(r[c.k])) + "</td>"; }).join("") + "</tr>";
    }).join("")) + "</tbody>" + (opts.foot ? "<tfoot>" + opts.foot + "</tfoot>" : "") + "</table></div>" + (opts.after || "");
    el.innerHTML = h;
    if (opts.onRow) el.querySelectorAll("tbody tr[data-i]").forEach(function (tr) {
      function go() { opts.onRow(rows[+tr.getAttribute("data-i")]); }
      tr.addEventListener("click", go);
      tr.addEventListener("keydown", function (e) { if (e.target === tr && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); go(); } });
    });
    if (sort) el.querySelectorAll("th.sortable").forEach(function (th) {
      function go() {
        var k = th.getAttribute("data-k");
        sort.dir = sort.k === k && sort.dir === "asc" ? "desc" : (sort.k === k ? "asc" : (cols.find(function (c) { return c.k === k; }).r ? "desc" : "asc"));
        sort.k = k;
        opts.rerender();
      }
      th.addEventListener("click", go);
      th.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
    });
  }
  function downloadCSV(name, cols, rows) {
    var q = function (v) { v = v == null ? "" : String(v); return /[",\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; };
    var text = "﻿" + cols.map(function (c) { return q(c.label); }).join(",") + "\n" +
      rows.map(function (r) { return cols.map(function (c) { return q(c.csv ? c.csv(r) : r[c.k]); }).join(","); }).join("\n");
    var a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
    a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
  }
  function pbar(pct) {
    if (pct == null || !isFinite(pct)) return '<span class="faint">' + DASH + "</span>";
    return '<div class="pbar"><div class="ptrack"><div class="pfill' + (pct > 100 ? " over" : "") + '" style="width:' + Math.min(100, Math.max(0, pct)) + '%"></div></div><span>' + fmtP(pct) + "</span></div>";
  }
  function plannedToDate(t) {
    if (!t.ps || t.ps > TODAY) return 0;
    return t.pr * (dnum(t.pe < TODAY ? t.pe : TODAY) - dnum(t.ps) + 1);
  }
  function qtyUnit(rows) {
    if (F.u) return F.u;
    var top = byCountDesc(countBy(rows, "u"))[0];
    return top ? top[0] : null;
  }
  function slug() { var st = vals("st"); return (meta.key || "JUI") + (vals("a").length === 1 ? "-" + F.a : vals("a").length ? "-" + vals("a").length + "-areas" : "") + (st.length === 1 ? "-" + st[0] : st.length ? "-" + st.length + "-" + stl + "s" : ""); }

  /* ---------- KPI 1: quantity by subtrade ---------- */
  var subSort = { k: "st", dir: "asc" }, subRows = [];
  var SUB_COLS = [
    { k: "st", label: STL, cls: "wrap" },
    { k: "u", label: "Unit" },
    { k: "n", label: "Activities", r: true, f: function (r) { return fmtI(r.n); } },
    { k: "tq", label: "Total qty", r: true, f: function (r) { return fmtN(r.tq); } },
    { k: "ptd", label: "Planned to date", r: true, f: function (r) { return fmtN(r.ptd); } },
    { k: "aq", label: "Actual qty", r: true, f: function (r) { return fmtN(r.aq); } },
    { k: "v", label: "Variance (total − actual)", r: true, f: function (r) { return fmtN(r.v); } },
    { k: "vp", label: "Actual vs plan to date", r: true, f: function (r) { return '<span class="' + (r.vp < 0 ? "neg" : r.vp > 0 ? "pos" : "") + '">' + fmtSigned(r.vp) + "</span>"; } },
    { k: "pct", label: "Progress", sv: function (r) { return r.pct; }, f: function (r) { return pbar(r.pct); }, csv: function (r) { return r.pct == null ? "" : r.pct.toFixed(1); } },
    { k: "ssMin", label: "Schedule start", f: function (r) { return schedCell(r.ssMin, r.ssN, r.n, "Schedule Start", r.ssBad); }, csv: function (r) { return r.ssMin || ""; } },
    { k: "sfMax", label: "Schedule end", f: function (r) { return schedCell(r.sfMax, r.sfN, r.n, "Schedule Finish", r.ssBad); }, csv: function (r) { return r.sfMax || ""; } },
    { k: "asAll", label: "Actual start", sv: function (r) { return r.done ? r.asMin : null; }, f: function (r) { return actualCell(r, r.asMin); }, csv: function (r) { return r.done ? r.asMin || "" : ""; } },
    { k: "aeAll", label: "Actual end", sv: function (r) { return r.done ? r.aeMax : null; }, f: function (r) { return actualCell(r, r.aeMax); }, csv: function (r) { return r.done ? r.aeMax || "" : ""; } },
  ];
  /* earliest Schedule Start / latest Schedule Finish of the activities that carry the custom field */
  function schedCell(v, have, n, field, bad) {
    if (bad) return '<span class="late" title="Schedule Start is after Schedule Finish: check the custom fields in VisiLean">&#9888; ' + fmtD(v) + "</span>";
    if (!v) return '<span class="faint" title="No activity here has a ' + field + ' date">' + DASH + "</span>";
    return have < n ? '<span title="From ' + have + " of " + n + " activities; the rest have no " + field + ' date">' + fmtD(v) + '<span class="faint">*</span></span>' : fmtD(v);
  }
  /* actual dates of a subtrade only once every activity in it is complete */
  function actualCell(r, v) {
    if (!r.done) return '<span class="faint" title="' + fmtI(r.n - r.c) + " of " + fmtI(r.n) + ' activities not complete yet">' + DASH + "</span>";
    return fmtD(v);
  }
  function groupQty(rows, keyFn) {
    var m = new Map();
    rows.forEach(function (t) {
      var k = keyFn(t), g = m.get(k);
      if (!g) { g = { n: 0, tq: 0, aq: 0, ptd: 0, c: 0, s: 0, ns: 0, ssMin: null, sfMax: null, ssN: 0, sfN: 0, asMin: null, aeMax: null }; m.set(k, g); }
      g.n++; g.tq += t.tq; g.aq += t.aq; g.ptd += plannedToDate(t);
      if (t.ss) { g.ssN++; if (!g.ssMin || t.ss < g.ssMin) g.ssMin = t.ss; }
      if (t.sf) { g.sfN++; if (!g.sfMax || t.sf > g.sfMax) g.sfMax = t.sf; }
      if (t.as && (!g.asMin || t.as < g.asMin)) g.asMin = t.as;
      if (t.ae && (!g.aeMax || t.ae > g.aeMax)) g.aeMax = t.ae;
      if (t.g !== "complete" && t.fc) {  // forecast of the open work: the latest forecast finish, and where it came from
        if (!g.fcMax || t.fc > g.fcMax) g.fcMax = t.fc;
        g.fcSrc = g.fcSrc && g.fcSrc !== t.fs ? "mixed" : t.fs;
      }
      if (t.pe && (!g.peMax || t.pe > g.peMax)) g.peMax = t.pe;
      if (t.bs && (!g.bsMin || t.bs < g.bsMin)) g.bsMin = t.bs;
      if (t.be && (!g.beMax || t.be > g.beMax)) g.beMax = t.be;
      if (t.ps && (!g.psMin || t.ps < g.psMin)) g.psMin = t.ps;
      if (t.g === "complete") g.c++; else if (t.g === "started") g.s++; else g.ns++;
    });
    m.forEach(function (g) { g.v = g.tq - g.aq; g.vp = g.aq - g.ptd; g.pct = g.tq ? 100 * g.aq / g.tq : null; g.done = g.n > 0 && g.c === g.n; g.ssBad = !!(g.ssMin && g.sfMax && g.ssMin > g.sfMax); });
    return m;
  }
  function renderSubtrade(R) {
    var m = groupQty(R, function (t) { return t.st + "\u0001" + t.u; });
    subRows = Array.from(m.entries()).map(function (e) { var p = e[0].split("\u0001"); return Object.assign({ st: p[0], u: p[1] }, e[1]); });
    if (!subRows.length) { $("subtrade").innerHTML = '<div class="empty">No activities match the selected filters.</div>'; return; }
    var units = new Set(subRows.map(function (r) { return r.u; }));
    var foot;
    if (units.size === 1) {
      var tot = groupQty(R, function () { return "all"; }).get("all");
      foot = "<tr><td>Total</td><td>" + esc(subRows[0].u) + '</td><td class="r">' + fmtI(tot.n) + '</td><td class="r">' + fmtN(tot.tq) + '</td><td class="r">' + fmtN(tot.ptd) + '</td><td class="r">' + fmtN(tot.aq) + '</td><td class="r">' + fmtN(tot.v) + '</td><td class="r">' + fmtSigned(tot.vp) + "</td><td>" + pbar(tot.pct) + "</td><td>" + schedCell(tot.ssMin, tot.ssN, tot.n, "Schedule Start", tot.ssBad) + "</td><td>" + schedCell(tot.sfMax, tot.sfN, tot.n, "Schedule Finish", tot.ssBad) +
        "</td><td>" + actualCell(tot, tot.asMin) + "</td><td>" + actualCell(tot, tot.aeMax) + "</td></tr>";
    } else {
      foot = '<tr><td colspan="13" class="muted" style="font-weight:500">' + units.size + " units in view. Totals add up only within one unit: choose one in the Unit filter.</td></tr>";
    }
    table($("subtrade"), SUB_COLS, sortRows(subRows, SUB_COLS, subSort), subSort, {
      foot: foot, rerender: function () { renderSubtrade(current); },
      onRow: function (r) {
        drill({ eyebrow: STL, title: r.st + " (" + r.u + ")", sub: ctxSub(), rows: R.filter(function (t) { return t.st === r.st && t.u === r.u; }), filter: { st: r.st, u: r.u } });
      },
    });
  }
  $("csv-sub").addEventListener("click", function () { downloadCSV(slug() + "-" + stl + "-quantities.csv", SUB_COLS, sortRows(subRows, SUB_COLS, subSort)); });

  /* ---------- KPI 2: location bifurcation ---------- */
  /* subtrade · work item (one unit) > area > sub-location > activity tree, every level in that one unit */
  var locRows = [], locOpen = null;  // locOpen: expanded row keys
  var LOC_COLS = [
    { k: "name", label: STL + " · work item › area › sub-location › activity", cls: "wrap" },
    { k: "unit", label: "Unit", f: function (r) { return r.unit ? esc(r.unit) : DASH; } },
    /* the same quantity and date columns as "Quantity by subtrade"; quantities only count the row's unit */
    { k: "tq", label: "Total qty", r: true, f: function (r) { return r.qn ? fmtN(r.tq) : DASH; }, csv: function (r) { return r.qn ? r.tq : ""; } },
    { k: "ptd", label: "Planned to date", r: true, f: function (r) { return r.qn ? fmtN(r.ptd) : DASH; }, csv: function (r) { return r.qn ? r.ptd : ""; } },
    { k: "aq", label: "Actual qty", r: true, f: function (r) { return r.qn ? fmtN(r.aq) : DASH; }, csv: function (r) { return r.qn ? r.aq : ""; } },
    { k: "v", label: "Variance (total − actual)", r: true, f: function (r) { return r.qn ? fmtN(r.v) : DASH; }, csv: function (r) { return r.qn ? r.v : ""; } },
    { k: "vp", label: "Actual vs plan to date", r: true, f: function (r) { return r.qn ? '<span class="' + (r.vp < -0.005 ? "neg" : r.vp > 0.005 ? "pos" : "") + '">' + fmtSigned(r.vp) + "</span>" : DASH; }, csv: function (r) { return r.qn ? r.vp : ""; } },
    { k: "pct", label: "Progress", f: function (r) { return r.qn ? pbar(r.pct) : DASH; }, csv: function (r) { return r.pct == null ? "" : r.pct.toFixed(1); } },
    { k: "ssMin", label: "Schedule start", f: function (r) { return schedCell(r.ssMin, r.ssN, r.n, "Schedule Start", r.ssBad); }, csv: function (r) { return r.ssMin || ""; } },
    { k: "sfMax", label: "Schedule end", f: function (r) { return schedCell(r.sfMax, r.sfN, r.n, "Schedule Finish", r.ssBad); }, csv: function (r) { return r.sfMax || ""; } },
    /* an activity shows its own actual dates; a group only once every activity in it is complete */
    { k: "asAll", label: "Actual start", f: function (r) { return r.task ? (r.asMin ? fmtD(r.asMin) : DASH) : actualCell(r, r.asMin); }, csv: function (r) { return r.task || r.done ? r.asMin || "" : ""; } },
    { k: "aeAll", label: "Actual end", f: function (r) { return r.task ? (r.aeMax ? fmtD(r.aeMax) : DASH) : actualCell(r, r.aeMax); }, csv: function (r) { return r.task || r.done ? r.aeMax || "" : ""; } },
  ];
  function renderLocations(R, focusKey) {
    // only activities with a real quantity: a total and a unit, not the P6 "Units" placeholder (100 by default)
    var noUnit = (P.data && P.data.noUnit) || "No unit";
    R = R.filter(function (t) { return t.tq > 0 && t.u && t.u !== noUnit && !/^units?$/i.test(String(t.u).trim()); });
    $("loc-desc").textContent = "Each " + stl + " · work item in its own unit; activities without a total quantity or with the 'Units' placeholder are left out";
    if (!R.length) { $("locations").innerHTML = '<div class="empty">No activities with a quantity match the selected filters.</div>'; locRows = []; return; }
    function agg(rows, unit) {
      var g = groupQty(rows, function () { return "all"; }).get("all");
      g = Object.assign({}, g, { unit: unit, qn: g.n });
      g.v = g.tq - g.aq; g.vp = g.aq - g.ptd; g.pct = g.tq ? 100 * g.aq / g.tq : null;
      return g;
    }
    function nActs(n) { return fmtI(n) + " activit" + (n === 1 ? "y" : "ies"); }
    function groupBy(rows, f) { var m = new Map(); rows.forEach(function (t) { var k = f(t); if (!m.has(k)) m.set(k, []); m.get(k).push(t); }); return m; }
    // level 1: subtrade + unit, named with its work item when the subtrade has several units (Concreting, Reinforcement ...)
    var combos = groupBy(R, function (t) { return t.st + "\u0001" + t.u; }), perSt = {}, parts = new Map();
    combos.forEach(function (list, k) { var st = k.split("\u0001")[0]; perSt[st] = (perSt[st] || 0) + 1; });
    combos.forEach(function (list, k) { if (perSt[k.split("\u0001")[0]] > 1) parts.set(k, workParts(list.map(function (t) { return t.n; }))); });
    if (!locOpen) locOpen = new Set();
    locRows = [];
    var body = "", actLists = {};
    function cells(r) { return LOC_COLS.slice(1).map(function (c) { return "<td" + (c.r ? ' class="r"' : "") + ">" + c.f(r) + "</td>"; }).join(""); }
    function toggle(key, label, what) {
      var open = locOpen.has(key);
      return '<button type="button" class="tg" data-tg="' + esc(key) + '" aria-expanded="' + open + '" aria-label="' + (open ? "Hide " : "Show ") + what + " of " + esc(label) + '">&#9656;</button>';
    }
    function attrs(st, u, a, sl) { return ' data-st="' + esc(st) + '" data-u="' + esc(u) + '"' + (a != null ? ' data-a="' + esc(a) + '"' : "") + (sl != null ? ' data-sl="' + esc(sl) + '"' : ""); }
    function seq(m) {  // groups in construction sequence (earliest planned start), then by name
      function first(l) { return l.reduce(function (x, t) { return t.ps && (!x || t.ps < x) ? t.ps : x; }, null) || "9"; }
      return Array.from(m.entries()).sort(function (x, y) { return first(x[1]).localeCompare(first(y[1])) || x[0].localeCompare(y[0], undefined, { numeric: true }); });
    }
    Array.from(combos.entries()).sort(function (x, y) { return x[0].localeCompare(y[0]); }).forEach(function (ce) {
      var p = ce[0].split("\u0001"), st = p[0], u = p[1], kw = "w\u0001" + ce[0];
      var w = parts.has(ce[0]) ? workOf(parts.get(ce[0]), Array.from(parts.keys()).filter(function (k) { return k !== ce[0] && k.split("\u0001")[0] === st; }).map(function (k) { return parts.get(k); }), parts.get(ce[0])) : null;
      var work = w ? w.text : "", label = st + (work ? " · " + work : "");
      var areas = groupBy(ce[1], function (t) { return t.a; }), wOpen = locOpen.has(kw);
      var wr = Object.assign({ name: label, area: "", sub: "", st: st, work: work, level: STL + " · work item" }, agg(ce[1], u));
      locRows.push(wr);
      body += '<tr class="grp clickable lv1"' + attrs(st, u) + ' tabindex="0"><td class="lv lv1">' + toggle(kw, label, "areas") + esc(st) + (work ? ' <span class="lv-w">· ' + esc(work) + "</span>" : "") +
        ' <span class="lv-n">' + fmtI(areas.size) + " area" + (areas.size === 1 ? "" : "s") + " · " + nActs(ce[1].length) + "</span></td>" + cells(wr) + "</tr>";
      seq(areas).forEach(function (ae) {  // level 2: area
        var a = ae[0], ka = "a\u0001" + ce[0] + "\u0001" + a, aOpen = wOpen && locOpen.has(ka), subs = groupBy(ae[1], function (t) { return t.sl; });
        var ar = Object.assign({ name: a, area: a, sub: "", st: st, work: work, level: "Area" }, agg(ae[1], u));
        locRows.push(ar);
        body += '<tr class="clickable lv2"' + attrs(st, u, a) + ' tabindex="0"' + (wOpen ? "" : " hidden") + '><td class="lv lv2">' + toggle(ka, a, "sub-locations") + esc(a) +
          ' <span class="lv-n">' + fmtI(subs.size) + " sub-location" + (subs.size === 1 ? "" : "s") + "</span></td>" + cells(ar) + "</tr>";
        seq(subs).forEach(function (se) {  // level 3: sub-location
          var sl = se[0], ks = "s\u0001" + ce[0] + "\u0001" + a + "\u0001" + sl, sOpen = aOpen && locOpen.has(ks);
          var sr = Object.assign({ name: sl, area: a, sub: sl, st: st, work: work, level: "Sub-location" }, agg(se[1], u));
          locRows.push(sr);
          body += '<tr class="clickable lv3"' + attrs(st, u, a, sl) + ' tabindex="0"' + (aOpen ? "" : " hidden") + '><td class="lv lv3">' + toggle(ks, sl, "activities") + esc(sl) +
            ' <span class="lv-n">' + nActs(se[1].length) + "</span></td>" + cells(sr) + "</tr>";
          var acts = se[1].slice().sort(function (x, y) { return (x.ps || "9").localeCompare(y.ps || "9") || String(x.n).localeCompare(String(y.n)); });
          acts.forEach(function (t, i) {  // level 4: activity
            var r = Object.assign({ name: t.n, area: a, sub: sl, st: st, work: work, id: t.id, level: "Activity", task: true }, agg([t], u));
            locRows.push(r);
            if (sOpen) body += '<tr class="clickable lv4"' + attrs(st, u, a, sl) + ' data-i="' + i + '" tabindex="0"><td class="lv lv4">' + esc(t.n) + (t.id ? ' <span class="lv-n">' + esc(t.id) + "</span>" : "") + "</td>" + cells(r) + "</tr>";
          });
          if (sOpen) actLists[ks] = acts;
        });
      });
    });
    table($("locations"), LOC_COLS, [], null, { body: body });
    $("locations").querySelectorAll("tr.clickable").forEach(function (tr) {
      function go() {
        var a = tr.getAttribute("data-a"), sl = tr.getAttribute("data-sl"), st = tr.getAttribute("data-st"), u = tr.getAttribute("data-u");
        var wk = tr.closest("tbody") && (function (el) { while (el && !el.classList.contains("lv1")) el = el.previousElementSibling; return el && el.querySelector(".lv-w"); })(tr);
        var title = [st + (wk ? " " + wk.textContent : "") + " (" + u + ")", a, sl].filter(Boolean).join(" · ");
        if (tr.hasAttribute("data-i")) {
          var acts = actLists["s\u0001" + st + "\u0001" + u + "\u0001" + a + "\u0001" + sl];
          openTask(acts[+tr.getAttribute("data-i")], { eyebrow: STL, title: title, sub: ctxSub(), rows: acts, filter: { a: a, sl: sl, st: st, u: u } }, acts);
          return;
        }
        var f = { st: st, u: u };
        if (a) f.a = a;
        if (sl) f.sl = sl;
        drill({ eyebrow: sl ? "Sub-location" : a ? "Area" : STL, title: title, sub: ctxSub(), filter: f,
          rows: R.filter(function (t) { return t.st === st && t.u === u && (!a || t.a === a) && (!sl || t.sl === sl); }) });
      }
      tr.addEventListener("click", function (e) { if (!e.target.closest(".tg")) go(); });
      tr.addEventListener("keydown", function (e) {
        if (e.target !== tr) return;
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); }
        var tg = tr.querySelector(".tg");
        if (tg && ((e.key === "ArrowRight" && tg.getAttribute("aria-expanded") === "false") || (e.key === "ArrowLeft" && tg.getAttribute("aria-expanded") === "true"))) { e.preventDefault(); tg.click(); }
      });
    });
    $("locations").querySelectorAll(".tg").forEach(function (b) {
      b.addEventListener("click", function (e) {
        e.stopPropagation();
        var k = b.getAttribute("data-tg");
        if (locOpen.has(k)) locOpen.delete(k); else locOpen.add(k);
        renderLocations(current, k);
      });
    });
    if (focusKey) {
      var fb = Array.prototype.find.call($("locations").querySelectorAll(".tg"), function (b) { return b.getAttribute("data-tg") === focusKey; });
      if (fb) fb.focus();
    }
  }
  $("loc-expand").addEventListener("click", function () {  // every subtrade · work item and its areas open
    locOpen = new Set();
    current.forEach(function (t) { var k = t.st + "\u0001" + t.u; locOpen.add("w\u0001" + k); locOpen.add("a\u0001" + k + "\u0001" + t.a); });
    renderLocations(current);
  });
  $("loc-collapse").addEventListener("click", function () { locOpen = new Set(); renderLocations(current); });
  $("csv-loc").addEventListener("click", function () {
    var cols = [{ k: "level", label: "Level" }, { k: "area", label: "Area" }, { k: "sub", label: "Sub-location" }, { k: "st", label: STL }, { k: "work", label: "Work item" },
      { k: "id", label: "Activity ID" }, { k: "name", label: "Activity", csv: function (r) { return r.task ? r.name : ""; } }].concat(LOC_COLS.slice(1));
    downloadCSV(slug() + "-locations.csv", cols, locRows);
  });

  /* ---------- subtrade progress by location: a card per subtrade, grouped by area or sub-location ---------- */
  var prog = { show: "progress", loc: "", sl: [] };  // sl: the sub-locations picked (none = all of the area)
  /* Status, first match wins (the legend under the cards says the same) */
  var PK = {
    missing: { label: "Missing data", ic: "&#8854;" },
    complete: { label: "Complete", ic: "&#10003;" },
    startLate: { label: "Start overdue", ic: "&#9638;" },
    finishLate: { label: "Finish overdue", ic: "&#9888;" },
    behind: { label: "Behind plan", ic: "&#9719;" },
    onTrack: { label: "On track", ic: "&#8599;" },
  };
  var PK_ORDER = ["complete", "onTrack", "behind", "startLate", "finishLate", "missing"];  // the heading ring, going round
  function pkStatus(g) {
    if (!(g.tq > 0) || !g.peMax) return "missing";
    if (g.done || g.aq >= g.tq) return "complete";
    if (!g.aq && !g.asMin && g.psMin && g.psMin < TODAY) return "startLate";
    if (g.peMax < TODAY) return "finishLate";
    if (g.pct - g.ptdPct < -5) return "behind";
    return "onTrack";
  }
  function daysWord(n) { return fmtI(n) + " day" + (n === 1 ? "" : "s"); }
  /* The work item of a card, from its activity names ("HSD H1 - Concreting works" -> "Concreting"): the
     names split on " - ", the leading location part and location-like parts (Zone 8, DC-1, South Side, 2F ...)
     dropped; workParts counts the parts (each once per name), workOf picks the most common one that the
     same subtrade's other cards in the location do not have (those are sub-locations such as TRFM-YRD),
     ties going to the part most common for this subtrade and unit across the filtered activities.
     -> {text, top: [[part, count]]} or null */
  var LOCISH = /^(zone\b|dc-?\d|h\d\b|\d+f\b|gf\b|tf\b|ss\b|unassigned|(north|south|east|west|ne|nw|se|sw)( side)?$|.*\bside$)/i;
  function workParts(names) {
    var cnt = new Map();
    names.forEach(function (n) {
      var seg = String(n || "").split(/\s+-\s*|\s*-\s+/).map(function (x) { return x.trim(); }).filter(Boolean);
      if (seg.length < 2) return;
      seg.slice(1).filter(function (x) { return !LOCISH.test(x); }).map(function (x) { return x.replace(/\s+works?$/i, ""); })
        .filter(function (x, i, a) { return x && a.indexOf(x) === i; })
        .forEach(function (x) { cnt.set(x, (cnt.get(x) || 0) + 1); });
    });
    return cnt;
  }
  function workOf(cnt, siblings, wide) {
    if (!cnt.size) return null;
    var top = Array.from(cnt.entries()).sort(function (a, b) { return b[1] - a[1] || (wide.get(b[0]) || 0) - (wide.get(a[0]) || 0); });
    var own = top.filter(function (e) { return !siblings.some(function (m) { return m.has(e[0]); }); });
    return { text: (own[0] || top[0])[0], top: top.slice(0, 4) };
  }
  /* level 2: an activity's sub-location within its area; area-wide activities go under "Whole area" */
  function wholeName() { return (P.data && P.data.location && P.data.location.wholeArea) || "Whole area"; }
  function subOf(t) { var whole = wholeName(); return t.sl && t.sl !== whole && t.sl !== t.a ? t.sl : whole; }
  function pkRows(R, lvl) {  // lvl "area": one card per area + subtrade + unit; "sub": per sub-location
    var noSub = (P.data && P.data.noSubtrade) || "Unassigned";
    var skip = P.data && P.data.progressExclude ? new RegExp(P.data.progressExclude, "i") : null;  // e.g. the PCC subtrades
    function key(t) { return (lvl === "sub" ? subOf(t) : t.a) + "\u0001" + t.st + "\u0001" + t.u; }
    var m = groupQty(R, key), names = new Map();
    R.forEach(function (t) { var k = key(t); if (!names.has(k)) names.set(k, []); names.get(k).push(t.n); });
    return Array.from(m.entries()).map(function (e) {
      var p = e[0].split("\u0001"), g = Object.assign({ loc: p[0], st: p[1], u: p[2] }, e[1]);
      g.names = names.get(e[0]) || [];
      g.ptdPct = g.tq ? 100 * g.ptd / g.tq : null;
      g.status = pkStatus(g);
      g.attention = g.status === "finishLate" || g.status === "startLate" || g.status === "behind";
      return g;
    }).filter(function (g) {
      if (g.st === noSub || (skip && skip.test(g.st))) return false;  // no chart for tasks without a subtrade
      if (prog.show === "all") return true;
      if (prog.show === "complete") return g.status === "complete";
      return g.status !== "complete" && ((g.c + g.s) > 0 || g.attention);  // in progress: work recorded or late / behind, not yet complete
    });
  }
  function byLoc(rows) {  // -> [[loc, cards]] in construction sequence
    var groups = new Map();
    rows.forEach(function (g) { if (!groups.has(g.loc)) groups.set(g.loc, []); groups.get(g.loc).push(g); });
    function first(l) { return l.reduce(function (m, g) { return g.psMin && (!m || g.psMin < m) ? g.psMin : m; }, null) || "9"; }
    return Array.from(groups.entries()).sort(function (a, b) { return first(a[1]).localeCompare(first(b[1])) || a[0].localeCompare(b[0]); });
  }
  function addWork(list, R) {  // the work item line of each card, where a subtrade has several cards here
    var per = {}, wide = new Map();  // subtrade + unit -> its parts over every filtered activity
    list.forEach(function (g) { per[g.st] = (per[g.st] || 0) + 1; });
    list.forEach(function (g) { g.parts = per[g.st] > 1 ? workParts(g.names) : null; });
    list.forEach(function (g) {
      if (!g.parts) { g.work = null; return; }
      var k = g.st + "\u0001" + g.u;
      if (!wide.has(k)) wide.set(k, workParts(R.filter(function (t) { return t.st === g.st && t.u === g.u; }).map(function (t) { return t.n; })));
      g.work = workOf(g.parts, list.filter(function (o) { return o !== g && o.st === g.st && o.parts; }).map(function (o) { return o.parts; }), wide.get(k));
    });
    var anyWork = list.some(function (g) { return g.work; });
    list.forEach(function (g) { g.padWork = anyWork && !g.work; });  // keeps the cards' rows aligned
  }
  function locBtn(name, list, on, attr, label) {
    var need = list.filter(function (g) { return g.attention; }).length, done = list.filter(function (g) { return g.status === "complete"; }).length;
    return '<button type="button" role="tab" class="q-loc' + (label ? " all" : "") + '" ' + attr + '="' + esc(name) + '" aria-selected="' + on + '" tabindex="' + (on ? 0 : -1) + '">' + statusRing(list) +
      '<span class="q-loc-t"><b>' + esc(label || name) + "</b><small>" + fmtI(list.length) + " " + stl + (list.length === 1 ? "" : "s") + (done ? " · " + fmtI(done) + " complete" : "") + "</small></span>" +
      (need ? '<span class="q-loc-n" title="' + need + ' need attention">' + fmtI(need) + "</span>" : "") + "</button>";
  }
  function renderProgress(R) {
    var rows = pkRows(R, "area"), order = byLoc(rows);
    var fp = filterParts();  // the title names the page filters in force
    $("prog-ctx").textContent = fp.length ? "(" + fp.join(" · ") + ")" : "";
    $("prog-ctx").title = fp.length ? "Filtered by: " + fp.join(" · ") : "";
    var att = rows.filter(function (g) { return g.attention; }).length;
    $("prog-desc").textContent = rows.length ? fmtI(rows.length) + " " + stl + (rows.length === 1 ? "" : "s") + " in " + fmtI(order.length) + " area" + (order.length === 1 ? "" : "s") + " · " + fmtI(att) + " need attention" : "";
    if (!rows.length) {
      $("prog-locs").innerHTML = "";
      $("prog-subs-wrap").hidden = true;
      $("progress").innerHTML = '<div class="empty">' + (prog.show === "complete" ? "No " + stl + " is complete for these filters." : prog.show === "all" ? "No " + stl + " matches these filters." : "No " + stl + " is in progress for these filters.") + "</div>";
      return;
    }
    // level 1, one area at a time: the Area filter's area, else the one picked, else the first
    var names = order.map(function (ge) { return ge[0]; });
    if (vals("a").length === 1 && names.indexOf(F.a) >= 0) prog.loc = F.a;
    if (names.indexOf(prog.loc) < 0) { prog.loc = names[0]; prog.sl = []; }
    $("prog-locs").innerHTML = order.map(function (ge) { return locBtn(ge[0], ge[1], ge[0] === prog.loc, "data-loc"); }).join("");
    var areaList = order[names.indexOf(prog.loc)][1];
    // level 2: the sub-locations inside that area ("" = the whole area, its subtrades summed)
    var RA = R.filter(function (t) { return t.a === prog.loc; }), subs = byLoc(pkRows(RA, "sub")), sn = subs.map(function (ge) { return ge[0]; });
    var fsl = vals("sl").filter(function (v) { return sn.indexOf(v) >= 0; });
    if (fsl.length && !prog.sl.length) prog.sl = fsl;  // the page's Sub-location filter, when nothing is picked here
    prog.sl = prog.sl.filter(function (v) { return sn.indexOf(v) >= 0; });
    var slSet = prog.sl.length ? new Set(prog.sl) : null;
    var hasSubs = subs.length > 1 || (subs.length === 1 && sn[0] !== wholeName());
    $("prog-subs-wrap").hidden = !hasSubs;
    $("prog-subs").innerHTML = hasSubs ? locBtn("", areaList, !slSet, "data-sl", "All of " + prog.loc) +
      subs.map(function (ge) { return locBtn(ge[0], ge[1], !!slSet && slSet.has(ge[0]), "data-sl"); }).join("") : "";
    // several sub-locations: their activities summed per subtrade, as for the whole area
    var RS = slSet ? RA.filter(function (t) { return slSet.has(subOf(t)); }) : RA;
    var list = (!slSet ? areaList : prog.sl.length === 1 ? subs[sn.indexOf(prog.sl[0])][1] : pkRows(RS, "area")).sort(function (x, y) { return (x.psMin || "9").localeCompare(y.psMin || "9") || x.st.localeCompare(y.st); });
    addWork(list, R);
    var done = list.filter(function (g) { return g.status === "complete"; }).length, need = list.filter(function (g) { return g.attention; }).length, miss = list.filter(function (g) { return g.status === "missing"; }).length;
    var slName = !slSet ? "" : prog.sl.length <= 3 ? prog.sl.join(", ") : fmtI(prog.sl.length) + " sub-locations";
    var crumb = slSet ? '<span class="pk-crumb">›</span><span class="pk-sl" title="' + esc(prog.sl.join(", ")) + '">' + esc(slName) + "</span>" : hasSubs ? '<span class="pk-crumb">›</span><span class="muted">all sub-locations</span>' : "";
    $("progress").innerHTML = '<div class="pk-group pk-one"><div class="pk-gh"><h3>' + esc(prog.loc) + crumb + "</h3><span>" + fmtI(list.length) + " " + stl + (list.length === 1 ? "" : "s") + "</span>" +
      '<span class="pk-sum">' + statusRing(list) + fmtI(done) + " of " + fmtI(list.length) + " complete" + (need ? ' · <b class="neg">' + fmtI(need) + " need" + (need === 1 ? "s" : "") + " attention</b>" : "") + (miss ? ' · <b class="muted">' + fmtI(miss) + " missing data</b>" : "") + "</span></div>" +
      '<div class="pk-cols">' + list.map(pkCard).join("") + "</div></div>";
    $("progress").querySelectorAll(".pk-col").forEach(function (el) {
      el.addEventListener("click", function () {
        var st = el.getAttribute("data-st"), u = el.getAttribute("data-u"), wk = el.querySelector(".pk-work");
        drill({ eyebrow: STL + " progress", title: (wk && wk.textContent.trim() ? el.querySelector(".pk-name b").textContent + " · " : "") + st + " · " + prog.loc + (slSet ? " › " + slName : "") + " (" + u + ")", sub: ctxSub(), filter: null,
          rows: RS.filter(function (t) { return t.st === st && t.u === u; }) });
      });
    });
  }
  // the pickers: a click shows that area / sub-location; picking one outside the page filter clears that filter
  function pickNav(id, attr, pick, multi) {  // multi: a click toggles, the arrow keys only move the focus
    $(id).addEventListener("click", function (e) {
      var b = e.target.closest(".q-loc");
      if (!b) return;
      var v = b.getAttribute(attr);
      if (pick(v)) render(); else renderProgress(current);
      var nb = multi ? $(id).querySelector("[" + attr + '="' + (window.CSS && CSS.escape ? CSS.escape(v) : v) + '"]') : $(id).querySelector('[aria-selected="true"]');
      if (nb) nb.focus();
    });
    $(id).addEventListener("keydown", function (e) {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      var bs = Array.prototype.slice.call($(id).querySelectorAll(".q-loc"));
      var i = multi ? bs.indexOf(document.activeElement) : bs.findIndex(function (b) { return b.getAttribute("aria-selected") === "true"; });
      var nb = bs[(i + (e.key === "ArrowRight" ? 1 : bs.length - 1)) % bs.length];
      if (!nb) return;
      e.preventDefault();
      if (multi) nb.focus(); else nb.click();
    });
  }
  pickNav("prog-locs", "data-loc", function (v) {
    if (v !== prog.loc) prog.sl = [];
    prog.loc = v;
    if (F.a && vals("a").indexOf(v) < 0) { F.a = ""; F.sl = ""; return true; }
  });
  pickNav("prog-subs", "data-sl", function (v) {  // a click adds or removes a sub-location; "All of" clears them
    var i = prog.sl.indexOf(v);
    prog.sl = !v ? [] : i >= 0 ? prog.sl.filter(function (x) { return x !== v; }) : prog.sl.concat([v]);
    if (F.sl && prog.sl.some(function (x) { return vals("sl").indexOf(x) < 0; })) { F.sl = ""; return true; }
    if (F.sl && !prog.sl.length) { F.sl = ""; return true; }
  }, true);

  /* ---------- physical progress by construction phase (the master schedule's "Construction Phase"
     custom field, from the S-curve facts): per phase, the weightage earned (actual) against what the
     baseline and the working plan have due by today. Follows the Area filter. ---------- */
  var PH_ICON = [  // phase name pattern -> icon
    [/design|document|drawing/i, '<path d="m12 19 7-7 3 3-7 7z"/><path d="m18 13-1.5-7.5L2 2l3.5 14.5L13 18z"/><path d="m2 2 7.6 7.6"/><circle cx="11" cy="11" r="2"/>'],
    [/procure/i, '<path d="M1 4h13v12H1zM14 9h4l4 4v3h-8"/><circle cx="6" cy="18" r="2"/><circle cx="18" cy="18" r="2"/>'],
    [/pre-?construction|mobili|site prep/i, '<rect x="8" y="2" width="8" height="4" rx="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><path d="m9 14 2 2 4-4"/>'],
    [/mep|electric|mechanical|plumb/i, '<path d="M13 2 3 14h9l-1 8 10-12h-9z"/>'],
    [/test|commission/i, '<path d="M9 2v6l-5 9a3 3 0 0 0 2.6 5h10.8a3 3 0 0 0 2.6-5l-5-9V2"/><path d="M8 2h8M7 15h10"/>'],
    [/close|handover|hand over/i, '<path d="M4 22V4M4 4h13l-2 4 2 4H4"/>'],
    [/finish|interior/i, '<path d="M18 2H6v6h12z"/><path d="M12 8v4M8 12h8v4H8zM12 16v6"/>'],
    [/construct|civil|structur|building/i, '<path d="M2 22h20M6 22V10l6-6 6 6v12"/><path d="M10 22v-6h4v6M10 12h4"/>'],
    [/./, '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>'],
  ];
  function phIcon(name) { for (var i = 0; i < PH_ICON.length; i++) if (PH_ICON[i][0].test(name)) return PH_ICON[i][1]; return ""; }
  function renderKpis() {
    var sec = $("q-kpis").closest("section"), SC = P.metrics && P.metrics.scurve, MT = SC && SC.facts && SC.facts.tasks;
    if (!MT || !MT.length) { sec.hidden = true; return; }
    sec.hidden = false;
    var by = new Map(), W = 0;
    MT.forEach(function (t) {
      if (aSet && !aSet[t.a]) return;  // the Area filter; the other filters are about quantities
      var k = t.ph || "Unassigned";
      if (!by.has(k)) by.set(k, { n: 0, w: 0, bw: 0, pw: 0, aw: 0 });
      var g = by.get(k);
      g.n++;
      if (!t.bs) return;
      g.w += t.w; W += t.w;
      if (t.bs <= TODAY) g.bw += t.br * (Math.min(dnum(t.be), TODAY_N) - dnum(t.bs) + 1);
      if (t.ps && t.ps <= TODAY) g.pw += t.pr * (Math.min(dnum(t.pe), TODAY_N) - dnum(t.ps) + 1);
      if (t.ax) g.aw += t.ar * (dnum(t.ax) - dnum(t.as) + 1);
    });
    var rows = Array.from(by.entries()).filter(function (e) { return e[1].w > 0; }).map(function (e) {
      var g = e[1];
      return { name: e[0], n: g.n, w: g.w, b: 100 * g.bw / g.w, p: 100 * g.pw / g.w, a: 100 * g.aw / g.w };
    }).sort(function (x, y) { return y.w - x.w; });
    $("q-ov-desc").textContent = "Physical progress from the master schedule, weighted by its weightage, per construction phase" + (F.a ? " in " + vals("a").join(", ") : "") + ". Actual is earned to date; baseline and planned are what is due by today";
    if (!rows.length) { $("q-kpis").innerHTML = '<div class="empty">No weighted master-schedule task in this area.</div>'; return; }
    function pf(v) { return v == null || !isFinite(v) ? DASH : (Math.round(v * 10) / 10).toFixed(1).replace(/\.0$/, "") + "%"; }
    function ring(a, b, tone) {
      var r = 30, c = 2 * Math.PI * r, w = function (v) { return Math.max(0, Math.min(100, v || 0)); };
      var arc = function (v, cls) { return w(v) > 0 ? '<circle class="' + cls + '" cx="40" cy="40" r="' + r + '" stroke-dasharray="' + (c * w(v) / 100).toFixed(2) + " " + c.toFixed(2) + '" transform="rotate(-90 40 40)"/>' : ""; };
      var t = 2 * Math.PI * w(b) / 100 - Math.PI / 2;
      return '<svg class="qp-ring ' + tone + '" viewBox="0 0 80 80" aria-hidden="true"><circle class="r-trk" cx="40" cy="40" r="' + r + '"/>' + arc(b, "r-base") + arc(a, "r-act") +
        '<line class="r-tk" x1="' + (40 + 22 * Math.cos(t)).toFixed(1) + '" y1="' + (40 + 22 * Math.sin(t)).toFixed(1) + '" x2="' + (40 + 38 * Math.cos(t)).toFixed(1) + '" y2="' + (40 + 38 * Math.sin(t)).toFixed(1) + '"/>' +
        '<text x="40" y="44" text-anchor="middle">' + pf(a) + "</text></svg>";
    }
    $("q-kpis").innerHTML = '<div class="qp-grid">' + rows.map(function (r) {
      var d = r.a - r.b, idle = r.b < 0.05 && r.a < 0.05, tone = idle ? "idle" : d >= -0.05 ? "good" : d >= -5 ? "warn" : "bad";
      function line(cls, l, v) { return '<div class="qp-l"><span>' + l + '</span><span class="qp-t ' + cls + '"><i style="width:' + Math.max(0, Math.min(100, v || 0)).toFixed(1) + '%"></i></span><b>' + pf(v) + "</b></div>"; }
      return '<div class="qp qp-' + tone + '"><div class="qp-head"><span class="qp-ic"><svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' + phIcon(r.name) + "</svg></span>" +
        '<div class="qp-n"><b>' + esc(r.name) + "</b><small>" + fmtI(r.n) + " tasks · " + pf(100 * r.w / W) + ' of the weightage</small></div><span class="qp-d">' + (idle ? "not due yet" : Math.abs(d) < 0.05 ? "on baseline" : (d > 0 ? "+" : "−") + Math.abs(d).toFixed(1).replace(/\.0$/, "") + "%") + "</span></div>" +
        '<div class="qp-body">' + ring(r.a, r.b, tone) + '<div class="qp-bars">' + line("act", "Actual", r.a) + line("plan", "Planned", r.p) + line("base", "Baseline", r.b) + "</div></div></div>";
    }).join("") + "</div>";
  }
  function onKpi(e) {
    var t = e.target.closest("[data-qs]");
    if (!t || (e.type === "keydown" && e.key !== "Enter" && e.key !== " ")) return;
    if (e.type === "keydown") e.preventDefault();
    var k = t.getAttribute("data-qs");
    var title = { "": "All activities", complete: "Complete", started: "In progress", notStarted: "Not started", overdue: "Overdue" }[k];
    drill({ eyebrow: "Activities", title: title, sub: ctxSub(), filter: null,
      rows: current.filter(function (x) { return !k || (k === "overdue" ? x.od : x.g === k); }) });
  }
  $("q-kpis").addEventListener("click", onKpi);
  $("q-kpis").addEventListener("keydown", onKpi);

  /* ---------- quantity details: by subtrade or by area and sub-location ---------- */
  var qdView = "loc";  // by area & sub-location first
  function qdShow() {
    var sub = qdView === "sub";
    $("qd-sub").hidden = !sub; $("qd-loc").hidden = sub;
    ["loc-expand", "loc-collapse", "csv-loc"].forEach(function (id) { $(id).hidden = sub; });
    $("csv-sub").hidden = !sub;
    $("qd-view").querySelectorAll("button").forEach(function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-v") === qdView)); });
    $("qd-desc").textContent = sub ? "Total, planned to date, actual and variance (total − actual) per " + stl + " and unit. Schedule dates come from the custom fields (* = only some activities have one); actual dates show once every activity in the row is complete. Select a row for its activities"
      : ($("loc-desc").textContent || "Area and sub-location quantities") + ". Select a row for its activities";
  }
  $("qd-view").addEventListener("click", function (e) { var b = e.target.closest("button[data-v]"); if (b) { qdView = b.getAttribute("data-v"); qdShow(); } });
  /* the heading's small ring: one arc per status, sized by how many subtrades have it */
  function statusRing(list) {
    var r = 7, c = 2 * Math.PI * r, n = list.length, off = 0, cnt = {};
    list.forEach(function (g) { cnt[g.status] = (cnt[g.status] || 0) + 1; });
    var kinds = PK_ORDER.filter(function (k) { return cnt[k]; }), gap = kinds.length > 1 ? 1.2 : 0;
    return '<svg class="pk-ring" viewBox="0 0 20 20" aria-hidden="true">' + kinds.map(function (k) {
      var len = c * cnt[k] / n, seg = '<circle class="pk-' + k + '" cx="10" cy="10" r="' + r + '" stroke-dasharray="' + Math.max(0.6, len - gap).toFixed(2) + " " + c.toFixed(2) + '" stroke-dashoffset="' + (-off).toFixed(2) + '" transform="rotate(-90 10 10)"/>';
      off += len;
      return seg;
    }).join("") + "</svg>";
  }
  /* donut: light arc to plan to date, solid arc to actual, a tick at the plan */
  function pkDonut(g) {
    var R = 46, C = 2 * Math.PI * R, w = function (v) { return Math.max(0, Math.min(100, v || 0)); };
    if (g.status === "missing") return '<svg class="pk-donut" viewBox="0 0 120 120" aria-hidden="true"><circle class="pk-trk" cx="60" cy="60" r="' + R + '"/><text class="pk-big" x="60" y="62" text-anchor="middle">' + DASH + '</text><text class="pk-cap" x="60" y="80" text-anchor="middle">NO DATA</text></svg>';
    var a = w(g.pct), p = w(g.ptdPct), th = (p / 100) * 2 * Math.PI - Math.PI / 2;
    var arc = function (cls, v) { return v > 0 ? '<circle class="' + cls + '" cx="60" cy="60" r="' + R + '" stroke-dasharray="' + (C * v / 100).toFixed(2) + " " + C.toFixed(2) + '" transform="rotate(-90 60 60)"/>' : ""; };
    var tick = '<line class="pk-tk" x1="' + (60 + (R - 10) * Math.cos(th)).toFixed(1) + '" y1="' + (60 + (R - 10) * Math.sin(th)).toFixed(1) + '" x2="' + (60 + (R + 10) * Math.cos(th)).toFixed(1) + '" y2="' + (60 + (R + 10) * Math.sin(th)).toFixed(1) + '"/>';
    return '<svg class="pk-donut" viewBox="0 0 120 120" aria-hidden="true"><circle class="pk-trk" cx="60" cy="60" r="' + R + '"/>' + arc("pk-plan", p) + arc("pk-act", a) + tick +
      '<text class="pk-big" x="60" y="64" text-anchor="middle">' + fmtP(g.pct) + '</text><text class="pk-cap" x="60" y="80" text-anchor="middle">ACTUAL</text></svg>';
  }
  function pkCard(g) {
    var st = g.status, U = esc(g.u), noUnit = g.u === ((P.data && P.data.noUnit) || "No unit");
    var d = g.pct != null && g.ptdPct != null ? g.pct - g.ptdPct : null;
    var vs = d == null ? "" : Math.abs(d) < 0.05 ? "on plan" : (d > 0 ? "+" : "−") + Math.abs(d).toFixed(1).replace(/\.0$/, "") + "%";
    function kv(l, v, cls, sub) { return '<div class="pk-kv"><span>' + l + '</span><span class="' + (cls || "") + '">' + v + (sub ? '<small class="' + (cls || "") + '">' + sub + "</small>" : "") + "</span></div>"; }
    var dates = "";
    // baseline from P6 baselineStartDate / baselineEndDate, actuals from actualStartDate / actualEndDate,
    // forecast finish = the latest plannedEndDate (the working plan), with how far it is from today
    dates += kv("Baseline Start", g.bsMin ? fmtD(g.bsMin, true) : DASH);
    dates += kv("Actual Start", g.asMin ? fmtD(g.asMin, true) : DASH, !g.asMin && g.bsMin && g.bsMin < TODAY ? "late" : "",
      g.asMin ? "" : g.bsMin && g.bsMin < TODAY ? daysWord(TN_ - dnum(g.bsMin)) + " late" : "not started");
    dates += kv("Baseline End", g.beMax ? fmtD(g.beMax, true) : DASH);
    if (g.done) dates += kv("Actual Finish", g.aeMax ? fmtD(g.aeMax, true) : DASH);
    else if (g.peMax) {
      var dd = dnum(g.peMax) - TN_;
      dates += kv("Forecast Finish", fmtD(g.peMax, true), dd < 0 ? "late" : dd <= 7 ? "soon" : "", dd < 0 ? daysWord(-dd) + " overdue" : dd === 0 ? "due today" : dd === 1 ? "due tomorrow" : "due in " + daysWord(dd));
    } else dates += kv("Forecast Finish", DASH);
    var missing = st === "missing";
    return '<button type="button" class="pk-col pk-' + st + '" data-loc="' + esc(g.loc) + '" data-st="' + esc(g.st) + '" data-u="' + U + '" aria-label="' +
      esc(g.st + (g.work ? " (" + g.work.text + ")" : "") + " in " + g.loc + ": " + PK[st].label + ", " + fmtP(g.pct) + " of scope against " + fmtP(g.ptdPct) + " planned. Show the activities") + '">' +
      // the work item (Concreting, Reinforcement ...) leads where there is one, its subtrade under it
      '<div class="pk-name"><b' + (g.work ? ' title="' + esc("From the activity names: " + g.work.top.map(function (w) { return w[0] + " (" + w[1] + ")"; }).join(", ")) + '"' : "") + ">" + esc(g.work ? g.work.text : g.st) + '</b> <span class="pk-unit' + (noUnit ? " warn" : "") + '">' + (noUnit ? "no unit" : U) + "</span>" +
      (g.work ? '<span class="pk-work">' + esc(g.st) + "</span>" : g.padWork ? '<span class="pk-work" aria-hidden="true">&nbsp;</span>' : "") + "</div>" +
      '<span class="pk-pill pk-' + st + '"><i aria-hidden="true">' + PK[st].ic + "</i>" + PK[st].label + "</span>" +
      pkDonut(g) +
      (missing ? '<div class="pk-planl">No scope or planned dates in the source</div>'
        : '<div class="pk-planl">Plan <b>' + fmtP(g.ptdPct) + '</b> <span class="pk-vs">' + vs + "</span></div>") +
      '<div class="pk-rows">' + kv("Scope", missing ? DASH : fmtN(g.tq) + " " + (noUnit ? "" : U)) + kv("Plan to date", missing ? DASH : fmtN(g.ptd)) +
      kv("Actual to date", missing ? DASH : "<b>" + fmtN(g.aq) + "</b>") + '<div class="pk-sep"></div>' + dates +
      '<div class="pk-n">' + fmtI(g.n) + " activit" + (g.n === 1 ? "y" : "ies") + "</div></div></button>";
  }
  function progSeg(id, key) {
    $(id).querySelectorAll("button").forEach(function (b) {
      b.addEventListener("click", function () {
        prog[key] = b.getAttribute("data-v");
        $(id).querySelectorAll("button").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
        renderProgress(current);
      });
    });
  }
  progSeg("prog-show", "show");
  var TN_ = TODAY_N;
  function statusPill(t) {
    return '<span class="pill ' + t.g + '">' + STATUS[t.g] + "</span>" + (t.od ? ' <span class="pill overdue">Overdue</span>' : "");
  }

  /* ---------- drill-through drawer: a list of activities, then one activity in detail ---------- */
  var DW = { ctx: null, task: null, list: [], opener: null, q: "", s: "", sort: { k: "pe", dir: "asc" }, all: false };
  var KIND = { late: "Late", good: "On time / early", reschedule: "Rescheduled", quantity: "Quantity changed", info: "Update" };
  var DW_STATUS = [["", "All"], ["complete", "Complete"], ["started", "Started"], ["notStarted", "Not started"], ["overdue", "Overdue"]];
  function delayTxt(d, done) {
    if (d == null) return '<span class="faint">' + DASH + "</span>";
    if (d === 0) return "On time";
    var a = Math.abs(d);
    return '<span class="' + (d > 0 ? "late" : "early") + '">' + fmtI(a) + " day" + (a === 1 ? "" : "s") + (d > 0 ? " late" : " early") + (d > 0 && !done ? " so far" : "") + "</span>";
  }
  function dwCols() {
    return [
      { k: "id", label: "ID", sv: function (r) { return +r.id || r.id; } },
      { k: "n", label: "Activity", cls: "wrap" },
    ].concat((DW.ctx && DW.ctx.extra) || []).concat([
      { k: "st", label: STL },
      { k: "a", label: "Location", sv: function (r) { return r.a + " " + r.sl; }, f: function (r) { return esc(r.a) + (r.sl && r.sl !== r.a ? ' <span class="faint">· ' + esc(r.sl) + "</span>" : ""); }, csv: function (r) { return r.loc || r.a; } },
      { k: "g", label: "Status", f: statusPill, csv: function (r) { return STATUS[r.g] + (r.od ? " (overdue)" : ""); } },
      { k: "u", label: "Unit" },
      { k: "tq", label: "Total", r: true, f: function (r) { return fmtN(r.tq); } },
      { k: "aq", label: "Actual", r: true, f: function (r) { return fmtN(r.aq); } },
      { k: "v", label: "Variance", r: true, sv: function (r) { return r.tq - r.aq; }, f: function (r) { return fmtN(r.tq - r.aq); }, csv: function (r) { return r.tq - r.aq; } },
      { k: "pc", label: "% complete", r: true, f: function (r) { return fmtP(r.pc); } },
      { k: "pe", label: "Planned end", f: function (r) { return fmtD(r.pe); } },
      { k: "fd", label: "Finish delay", r: true, f: function (r) { return delayTxt(r.fd, !!r.ae); } },
      { k: "o", label: "Owner" },
    ]);
  }
  function dwOpen() {
    if ($("drawer").hidden) {
      DW.opener = document.activeElement;
      $("drawer").hidden = false; $("scrim").hidden = false;
      document.body.style.overflow = "hidden";
    }
    hideTip();
  }
  function dwClose() {
    $("drawer").hidden = true; $("scrim").hidden = true;
    document.body.style.overflow = "";
    DW.task = null;
    if (DW.opener && DW.opener.focus && document.contains(DW.opener)) DW.opener.focus();
  }
  /* ctx: { eyebrow, title, sub, rows, filter (page filters that reproduce it), extra (columns) } */
  function drill(ctx) {
    DW.ctx = ctx; DW.task = null; DW.q = ""; DW.s = ""; DW.all = false;
    dwOpen(); dwRenderList(); $("dw-close").focus();
  }
  function openTask(t, ctx, list) {
    DW.ctx = ctx || null; DW.list = list || [t]; DW.task = t;
    dwOpen(); dwRenderTask(); $("dw-close").focus();
  }
  function dwFiltered() {
    var q = DW.q.toLowerCase();
    return DW.ctx.rows.filter(function (t) {
      if (DW.s === "overdue" ? !t.od : (DW.s && t.g !== DW.s)) return false;
      if (q && [t.n, t.id, t.st, t.a, t.sl, t.o].join(" ").toLowerCase().indexOf(q) < 0) return false;
      return true;
    });
  }
  function sumCell(v, l, s) { return '<div><div class="sum-v">' + v + '</div><div class="sum-l">' + esc(l) + "</div>" + (s ? '<div class="sum-s">' + s + "</div>" : "") + "</div>"; }
  function dwSummary(rows) {
    var g = countBy(rows, "g"), od = rows.filter(function (t) { return t.od; }).length;
    var q = groupQty(rows, function (t) { return t.u; });
    var units = Array.from(q.entries()).sort(function (a, b) { return b[1].n - a[1].n; }).slice(0, 3);
    return '<div class="sum">' + sumCell(fmtI(rows.length), "Activities") + sumCell(fmtI(g.get("complete") || 0), "Complete") +
      sumCell(fmtI(g.get("started") || 0), "Started") + sumCell(fmtI(g.get("notStarted") || 0), "Not started") + sumCell(fmtI(od), "Overdue") +
      units.map(function (e) { return sumCell(fmtN(e[1].aq) + ' <span class="faint" style="font-weight:500;font-size:13px">/ ' + fmtN(e[1].tq) + "</span>", "Actual / total, " + e[0], fmtP(e[1].pct) + " done · variance " + fmtN(e[1].v)); }).join("") +
      "</div>";
  }
  function dwRenderList() {
    var c = DW.ctx;
    $("dw-back").hidden = true;
    $("dw-eyebrow").textContent = c.eyebrow || "Activities";
    $("dw-title").textContent = c.title;
    $("dw-sub").textContent = c.sub || "";
    var counts = { "": c.rows.length, overdue: c.rows.filter(function (t) { return t.od; }).length };
    c.rows.forEach(function (t) { counts[t.g] = (counts[t.g] || 0) + 1; });
    $("dw-body").innerHTML = dwSummary(c.rows) +
      '<div class="dw-tools"><input class="dw-search" id="dw-q" type="search" placeholder="Search activity, ID, ' + stl + ', location or owner" value="' + esc(DW.q) + '" aria-label="Search these activities">' +
      '<div class="seg" id="dw-s" role="group" aria-label="Status">' + DW_STATUS.map(function (s) {
        return '<button type="button" data-v="' + s[0] + '" aria-pressed="' + (DW.s === s[0]) + '">' + s[1] + " " + fmtI(counts[s[0]] || 0) + "</button>";
      }).join("") + "</div>" +
      (c.filter ? '<button class="btn" type="button" id="dw-apply" title="Filter the whole page to this selection">Filter the page to this</button>' : "") +
      '<button class="btn" type="button" id="dw-csv">Download CSV</button></div>' +
      '<div class="dw-count" id="dw-count"></div><div id="dw-table"></div><div class="hint">Select an activity for its dates, delays, quantities and full history.</div>';
    $("dw-q").addEventListener("input", function () { DW.q = this.value.trim(); DW.all = false; dwRenderTable(); });
    $("dw-s").querySelectorAll("button").forEach(function (b) {
      b.addEventListener("click", function () {
        DW.s = b.getAttribute("data-v"); DW.all = false;
        $("dw-s").querySelectorAll("button").forEach(function (x) { x.setAttribute("aria-pressed", String(x === b)); });
        dwRenderTable();
      });
    });
    if (c.filter) $("dw-apply").addEventListener("click", function () {
      Object.keys(c.filter).forEach(function (k) { F[k] = c.filter[k]; });
      dwClose(); render();
      $("main").scrollIntoView({ block: "start" });
    });
    $("dw-csv").addEventListener("click", function () { downloadCSV(slug() + "-" + c.title.replace(/[^\w-]+/g, "-").toLowerCase() + ".csv", dwCols(), DW.list); });
    dwRenderTable();
  }
  function dwRenderTable() {
    var cols = dwCols(), rows = dwFiltered();
    DW.list = sortRows(rows, cols, DW.sort);
    var shown = DW.all ? DW.list : DW.list.slice(0, 200);
    $("dw-count").textContent = fmtI(rows.length) + " of " + fmtI(DW.ctx.rows.length) + " activities" + (shown.length < rows.length ? ", showing the first 200" : "");
    if (!rows.length) { $("dw-table").innerHTML = '<div class="empty">No activities match this search or status.</div>'; return; }
    table($("dw-table"), cols, shown, DW.sort, {
      rerender: dwRenderTable,
      onRow: function (t) { openTask(t, DW.ctx, DW.list); },
      after: shown.length < rows.length ? '<div style="margin-top:10px"><button class="btn" type="button" id="dw-more">Show all ' + fmtI(rows.length) + "</button></div>" : "",
    });
    var more = $("dw-more");
    if (more) more.addEventListener("click", function () { DW.all = true; dwRenderTable(); });
  }
  function dwRenderTask() {
    var t = DW.task, i = DW.list.indexOf(t), U = esc(t.u);
    $("dw-back").hidden = !DW.ctx;
    $("dw-eyebrow").textContent = "Activity " + (t.id || DASH);
    $("dw-title").textContent = t.n || DASH;
    $("dw-sub").textContent = [t.st, t.a, t.sl !== t.a ? t.sl : null].filter(Boolean).join(" · ");
    var pct = t.tq ? 100 * t.aq / t.tq : null;
    var hk = countBy(t.h.map(function (e) { return { k: e[1] }; }), "k");
    var started = !!t.as, done = t.g === "complete";
    var h = "";
    if (DW.list.length > 1 && i >= 0) h += '<div class="dw-nav"><button class="btn" type="button" id="dw-prev"' + (i ? "" : " disabled") + '>&#8592; Previous</button><button class="btn" type="button" id="dw-next"' + (i < DW.list.length - 1 ? "" : " disabled") + ">Next &#8594;</button><span>" + fmtI(i + 1) + " of " + fmtI(DW.list.length) + (DW.ctx ? " in " + esc(DW.ctx.title) : "") + "</span></div>";
    h += '<div class="pills">' + statusPill(t) + (t.pri ? '<span class="pill notStarted">' + esc(t.pri) + " priority</span>" : "") + "</div>";
    h += '<div class="sec-h">Quantity <span>in ' + U + "</span></div>" +
      '<div class="sum">' + sumCell(fmtN(t.tq), "Total") + sumCell(fmtN(t.aq), "Actual") + sumCell(fmtN(t.tq - t.aq), "Variance (total − actual)") +
      sumCell(fmtN(plannedToDate(t)), "Planned to date") + "<div>" + pbar(pct) + '<div class="sum-l">Progress</div></div></div>';
    h += '<div class="sec-h">Dates and delays</div><dl class="dl">' +
      "<div><dt>Planned start</dt><dd>" + fmtD(t.ps) + "</dd></div>" +
      "<div><dt>Planned end</dt><dd>" + fmtD(t.pe) + "</dd></div>" +
      "<div><dt>Planned duration</dt><dd>" + (t.pd ? fmtI(t.pd) + " day" + (t.pd === 1 ? "" : "s") : DASH) + "</dd></div>" +
      "<div><dt>Actual start</dt><dd>" + (started ? fmtD(t.as) : "Not started") + "</dd></div>" +
      "<div><dt>Actual end</dt><dd>" + (t.ae ? fmtD(t.ae) : started ? "In progress" : DASH) + "</dd></div>" +
      "<div><dt>Actual duration</dt><dd>" + (t.ad ? fmtI(t.ad) + " day" + (t.ad === 1 ? "" : "s") + (done ? "" : " so far") : DASH) + "</dd></div>" +
      "<div><dt>Start delay</dt><dd>" + delayTxt(t.sd, started) + "</dd></div>" +
      "<div><dt>Finish delay</dt><dd>" + delayTxt(t.fd, !!t.ae) + "</dd></div></dl>";
    h += '<div class="sec-h">Daily distribution <span>Tables 3 and 4</span></div><dl class="dl">' +
      "<div><dt>Planned per day</dt><dd>" + (t.pr ? fmtN(t.pr) + " " + U + " × " + fmtI(t.pd) + " days" : DASH) + "</dd></div>" +
      "<div><dt>Actual per day</dt><dd>" + (t.ar ? fmtN(t.ar) + " " + U + " × " + fmtI(t.ad) + " days" : DASH) + "</dd></div>" +
      "<div><dt>Actual window</dt><dd>" + (t.ax ? fmtD(t.as) + " – " + fmtD(t.ax) + (done ? "" : " (today)") : DASH) + "</dd></div></dl>";
    h += '<div class="sec-h">Details</div><dl class="dl">' +
      [[STL, t.st], ["Trade", STL === "Trade" ? false : t.tr], ["Area", t.a], ["Sub-location", t.sl], ["Location in VisiLean", t.loc], ["Owner", t.o], ["Organisation", t.org], ["Planned completion week", t.wk], ["Schedule start (custom field)", t.ss ? fmtD(t.ss) + (t.sf && t.ss > t.sf ? " ⚠ after the schedule finish" : "") : null], ["Schedule finish (custom field)", t.sf ? fmtD(t.sf) : null], ["Forecast finish", t.fc ? fmtD(t.fc) + (t.fs === "baseline" ? " (P6 baseline)" : " (Schedule Finish)") : null], ["Status in VisiLean", t.s]]
        .filter(function (f) { return f[1] !== false; })  // no second Trade row when the subtrade is the trade
        .map(function (f) { return "<div><dt>" + f[0] + "</dt><dd>" + esc(f[1] == null || f[1] === "" ? DASH : f[1]) + "</dd></div>"; }).join("") + "</dl>";
    h += '<div class="sec-h">History <span>' + fmtI(t.h.length) + " event" + (t.h.length === 1 ? "" : "s") + ", newest first</span></div>";
    if (!t.h.length) h += '<div class="empty">No history events recorded for this activity.</div>';
    else {
      h += '<div class="pills" style="margin-bottom:12px">' + Object.keys(KIND).filter(function (k) { return hk.get(k); }).map(function (k) {
        return '<span class="kchip k-' + k + '"><i></i>' + KIND[k] + " " + fmtI(hk.get(k)) + "</span>";
      }).join("") + "</div>";
      h += '<ol class="tl">' + t.h.slice().reverse().map(function (e) {
        return '<li class="k-' + e[1] + '"><span class="tl-when">' + (e[0] ? fmtD(e[0]) + ", " + e[0].slice(11, 16) : DASH) + '</span><span class="tl-kind">' + KIND[e[1]] + '</span><div class="tl-text">' + esc(e[2]) + "</div>" +
          (e[3] ? '<span class="note">Note: ' + esc(e[3]) + "</span>" : "") + "</li>";
      }).join("") + "</ol>";
    }
    $("dw-body").innerHTML = h;
    $("dw-body").scrollTop = 0;
    function step(d) { DW.task = DW.list[i + d]; dwRenderTask(); var b = $(d < 0 ? "dw-prev" : "dw-next"); if (b && !b.disabled) b.focus(); }
    if ($("dw-prev")) { $("dw-prev").addEventListener("click", function () { step(-1); }); $("dw-next").addEventListener("click", function () { step(1); }); }
  }
  function dwBack() { DW.task = null; dwRenderList(); $("dw-close").focus(); }
  $("dw-close").addEventListener("click", dwClose);
  $("scrim").addEventListener("click", dwClose);
  $("dw-back").addEventListener("click", dwBack);
  document.addEventListener("keydown", function (e) {
    if ($("drawer").hidden) return;
    if (e.key === "Escape") { e.preventDefault(); if (DW.task && DW.ctx) dwBack(); else dwClose(); }
    else if (DW.task && (e.key === "ArrowLeft" || e.key === "ArrowRight") && !/INPUT|SELECT/.test(e.target.tagName)) {
      var b = $(e.key === "ArrowLeft" ? "dw-prev" : "dw-next");
      if (b && !b.disabled) b.click();
    } else if (e.key === "Tab") {
      var f = Array.prototype.filter.call($("drawer").querySelectorAll('button:not([disabled]), input, [tabindex="0"]'), function (x) { return x.offsetParent !== null; });
      if (!f.length) return;
      if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
    }
  });
  function ctxSub() { var parts = filterParts(); return parts.length ? "Within the page filters: " + parts.join(" · ") : ""; }
  /* the page filters in words: one part per active filter */
  function filterParts() {
    var parts = [];
    if (F.a) parts.push(vals("a").join(", "));
    if (F.sl) parts.push(vals("sl").join(", "));
    if (F.st) parts.push(vals("st").join(", "));
    if (F.u) parts.push(F.u);
    if (F.s) parts.push(F.s === "overdue" ? "Overdue" : STATUS[F.s]);
    if (F.cr) parts.push(F.cr === "Yes" ? "Critical" : "Not critical");
    if (F.pc) parts.push(vals("pc").length === 1 ? pcLabel(F.pc) : vals("pc").map(pcLabelShort).join(", ") + " complete");
    if (F.q) parts.push("“" + F.q + "”");
    return parts;
  }

  /* ---------- render ---------- */
  var current = [];
  function render() {
    fillFilters();
    pcR = vals("pc").map(pcRange).filter(Boolean);
    aSet = asSet("a"); slSet = asSet("sl"); stSet = asSet("st");
    current = T.filter(matches);
    renderKpis();
    renderSubtrade(current);
    renderLocations(current);
    qdShow();
    renderProgress(current);
    var h = new URLSearchParams(location.hash.slice(1));
    Object.keys(F).forEach(function (k) { if (F[k]) h.set(k, F[k]); else h.delete(k); });
    try { history.replaceState(null, "", h.toString() ? "#" + h.toString() : location.pathname + location.search); } catch (e) { /* file:// in some browsers */ }
  }
  render();
})();
