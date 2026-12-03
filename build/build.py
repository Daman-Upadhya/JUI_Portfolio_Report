# -*- coding: utf-8 -*-
"""The Build Process. For each <CODE>/ folder holding a project.json:

    project.json (+ build/project_defaults.json)
        -> fetch_raw (live | cache | sample)
        -> calculation.build_tables -> data/<CODE>/table1..4.csv   (all four, local + CI artifact)
                                    -> dist/<CODE>/tables/table2..4.csv (published, no private columns)
        -> calculation.compute
        -> inject into Template/Dashboard.html
        -> dist/<CODE>/index.html + dist/<CODE>/build.json

then the landing page from every build.json -> dist/index.html, plus dist/.nojekyll.

A project is never dropped from dist: a project without data gets an "unavailable" page.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import json
import os
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from . import DATA_DIR, DEFAULTS_FILE, DIST_DIR, ROOT, TEMPLATE_DIR
from . import fetch as F
from . import inject as I

IST = timezone(timedelta(hours=5, minutes=30))
KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,30}$")


def log(msg: str) -> None:
    print(msg, flush=True)


# ----------------------------------------------------------------------------- loading

def load_calculation():
    """Import Template/calculation.py by path so the Template folder stays a plain folder."""
    spec = importlib.util.spec_from_file_location("jui_calculation", os.path.join(TEMPLATE_DIR, "calculation.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read_json(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]


def strip_private(obj):
    """Drop _comment keys (anything starting with _) before embedding."""
    if isinstance(obj, dict):
        return {k: strip_private(v) for k, v in obj.items() if not str(k).startswith("_")}
    if isinstance(obj, list):
        return [strip_private(v) for v in obj]
    return obj


def deep_merge(base, over):
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for k, v in over.items():
            out[k] = deep_merge(base.get(k), v) if k in base else v
        return out
    return copy.deepcopy(over) if over is not None else base


def natural(key: str) -> list:
    """P2 before P10: digit runs compare as numbers."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", key)]


def project_sort_key(p: dict):
    return (p.get("order", 1000), natural(p["key"]))


def with_defaults(own: dict, defaults: dict) -> dict:
    """project.json over build/project_defaults.json; facts merge by label; {key} -> folder name."""
    key = own["key"]

    def fill(v):
        if isinstance(v, str):
            return v.replace("{key}", key)
        if isinstance(v, dict):
            return {k: fill(x) for k, x in v.items()}
        if isinstance(v, list):
            return [fill(x) for x in v]
        return v
    base = fill(copy.deepcopy(defaults))
    cfg = deep_merge(base, {k: v for k, v in own.items() if k != "facts"})
    cfg["title"] = own.get("title") or key
    facts = [dict(f) for f in base.get("facts") or []]
    labels = {f["label"]: f for f in facts}
    for f in own.get("facts") or []:
        if f.get("label") in labels:
            labels[f["label"]]["value"] = f.get("value")
        else:
            facts.append(dict(f))
    for f in facts:
        if f["label"] == "Project" and not f.get("value"):
            f["value"] = cfg["title"]
        if f["label"] == "Client" and not f.get("value"):
            f["value"] = cfg.get("client") or None
    cfg["facts"] = facts
    return cfg


def discover_projects(only: list[str] | None = None) -> list[dict]:
    """Every top-level folder that holds a project.json is a project."""
    found = []
    defaults = read_json(DEFAULTS_FILE)
    for name in sorted(os.listdir(ROOT)):
        pdir = os.path.join(ROOT, name)
        pj = os.path.join(pdir, "project.json")
        if not os.path.isdir(pdir) or name.startswith((".", "_")) or not os.path.exists(pj):
            continue
        own = read_json(pj)
        own.setdefault("key", name)
        if own["key"] != name:
            raise SystemExit("%s/project.json: key %r must equal the folder name" % (name, own["key"]))
        if not KEY_RE.match(name):
            raise SystemExit("%s: folder name must match %s" % (name, KEY_RE.pattern))
        cfg = with_defaults(own, defaults)
        cfg["_dir"] = pdir
        found.append(cfg)
    if only:
        wanted = {k.lower() for k in only}
        found = [p for p in found if p["key"].lower() in wanted]
        missing = wanted - {p["key"].lower() for p in found}
        if missing:
            raise SystemExit("no such project folder: %s" % ", ".join(sorted(missing)))
    found.sort(key=project_sort_key)
    return found


def public_project(cfg: dict) -> dict:
    """What the page may know about the project: never projectId, never source."""
    return {"key": cfg["key"], "title": cfg.get("title") or cfg["key"], "client": cfg.get("client"),
            "facts": strip_private(cfg.get("facts") or [])}


def scurve_source(cfg: dict) -> dict | None:
    """project.json "scurve" -> a fetchable feed config for fetch.fetch_raw (its own token key,
    cache and sample file), or None when the project has no S-curve."""
    sc = cfg.get("scurve")
    if not sc or not sc.get("projectId"):
        return None
    k = sc.get("tokenKey") or cfg["key"] + "-scurve"
    src = dict(cfg.get("source") or {})
    src.update({"type": "task", "extraQuery": sc.get("extraQuery", src.get("extraQuery", "")),
                "sampleFile": sc.get("sampleFile") or "sample/%s.tasks.json.gz" % k})
    return {"key": k, "projectId": sc["projectId"], "source": src}


def relations_source(cfg: dict) -> dict | None:
    """The master schedule's logic (type=taskRelationship: each activity's predecessors and successors)
    for the Critical path page (display.logic): the S-curve feed's project and token, its own key
    (<scurve key>-REL) for its cache and sample file. None without an S-curve."""
    sc = scurve_source(cfg)
    if not sc:
        return None
    k = sc["key"] + "-REL"
    src = dict(sc["source"])
    src.update({"type": "taskRelationship", "extraQuery": "", "sampleFile": "sample/%s.json.gz" % k})
    return {"key": k, "tokenKey": sc["key"], "projectId": sc["projectId"], "source": src}


def workforce_source(cfg: dict) -> dict | None:
    """project.json "workforce" -> a fetchable feed config (type=workForce), or None when the
    project has no workforce page. Its own key (<project>-WF) names its cache and sample file;
    its token is the project's own (tokenKey, default the project key): one VisiLean token
    serves every type= of a project."""
    wf = cfg.get("workforce")
    if not wf:
        return None
    k = cfg["key"] + "-WF"
    src = dict(cfg.get("source") or {})
    src.update({"type": wf.get("type", "workForce"), "extraQuery": wf.get("extraQuery", ""),
                "sampleFile": wf.get("sampleFile") or "sample/%s.workforce.json.gz" % k})
    return {"key": k, "tokenKey": wf.get("tokenKey") or cfg["key"],
            "projectId": wf.get("projectId") or cfg.get("projectId"), "source": src}


def forbidden_strings(cfg: dict) -> list[str]:
    out = [str(cfg["projectId"])] if cfg.get("projectId") else []
    for sc in (scurve_source(cfg), workforce_source(cfg)):
        if not sc:
            continue
        out.append(sc["projectId"])
        try:
            out += [tok for tok, _ in F.token_candidates(sc.get("tokenKey") or sc["key"])]
        except F.TokenMissing:
            pass
    base = ((cfg.get("source") or {}).get("baseUrl")) or ""
    host = re.sub(r"^https?://", "", base).split("/")[0]
    if host:
        out.append(host)
    try:
        out += [tok for tok, _ in F.token_candidates(cfg["key"])]
    except F.TokenMissing:
        pass
    return out


# ----------------------------------------------------------------------------- assets

class Assets:
    def __init__(self):
        self.tokens_css = read_text(os.path.join(TEMPLATE_DIR, "tokens.css"))
        self.app_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "app.js"))
        self.dashboard = read_text(os.path.join(TEMPLATE_DIR, "Dashboard.html"))
        # the S-curve page of a project with a weightage master schedule (project.json "scurve")
        self.scurve_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "scurve.js"))
        self.msel_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "msel.js"))  # the multi-select filter (before the pages that use it)
        # the Site progress page (project.json "progressDeck"), and the tabs, which run last
        self.sitepics_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "sitepics.js"))
        # the 3D model viewer (WebGL, no library) and the site model card that uses it
        self.ifcview_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "ifcview.js"))
        self.model3d_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "model3d.js"))
        # the Workforce page (project.json "workforce")
        self.workforce_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "workforce.js"))
        # the WBS page (project.json display.wbs): loads dist/<key>/wbs.json when opened
        self.wbs_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "wbs.js"))
        # the Procurement page (project.json display.procurement)
        self.proc_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "procurement.js"))
        # shared parts of the Procurement page's two trackers (KPI cards, stage flow, switch)
        self.procui_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "procui.js"))
        # activity drill-through drawer of the two procurement pages
        self.actdrill_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "actdrill.js"))
        # the MEP procurement page (project.json display.mepProcurement)
        self.mep_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "mep.js"))
        # the Milestones page (project.json display.milestones)
        self.ms_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "milestones.js"))
        # the 4D viewer page (project.json display.fourD): loads dist/<key>/4d/ in a frame when opened
        self.fd_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "fourd.js"))
        # appended to the published 4D viewer: its #embed mode for the Overview page's model card
        self.fd_embed_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "fourd-embed.js"))
        # the Commissioning page (project.json display.commissioning)
        self.tc_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "commissioning.js"))
        # the Critical path page (project.json display.logic): loads dist/<key>/logic.json when opened
        self.lg_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "logic.js"))
        self.tabs_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "tabs.js"))
        # per-viewer "hide this visual" buttons; last, once every title has its info icon
        self.cardhide_js = read_text(os.path.join(TEMPLATE_DIR, "scripts", "cardhide.js"))
        self.landing = read_text(os.path.join(TEMPLATE_DIR, "Landing.html"))
        self.logo = png_data_uri(os.path.join(TEMPLATE_DIR, "assets", "logo-visilean.png"))
        self.logo_tata = png_data_uri(os.path.join(TEMPLATE_DIR, "assets", "logo-tata-projects.png"))
        self.data = read_json(os.path.join(TEMPLATE_DIR, "dashboard_data.json"))
        self.logic_hash = short_hash(read_text(os.path.join(TEMPLATE_DIR, "calculation.py")))
        self.calc = load_calculation()


def element_boxes(base: str) -> list | None:
    """Per element of a web model (python -m build.ifc_model): [minx, miny, minz, maxx, maxy, maxz]
    in metres, read from <base>.bin with the standard library."""
    from array import array
    try:
        idx = read_json(base + ".json")
        with open(base + ".bin", "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    if not idx.get("elementOffset"):
        return None
    nv, n = idx["vertices"], idx["elements"]
    pos = array("H"); pos.frombytes(raw[:nv * 6])
    ids = array("H" if idx["elementType"] == "u16" else "I")
    w = ids.itemsize
    ids.frombytes(raw[idx["elementOffset"]:idx["elementOffset"] + nv * w])
    if sys.byteorder != "little":
        pos.byteswap(); ids.byteswap()
    lo, hi = idx["bbox"]
    sc = [(hi[k] - lo[k]) / 65535.0 for k in range(3)]
    inf = float("inf")
    mn = [[inf, inf, inf] for _ in range(n)]
    mx = [[-inf, -inf, -inf] for _ in range(n)]
    for v in range(nv):
        e = ids[v]
        a, b = mn[e], mx[e]
        for k in range(3):
            c = lo[k] + pos[v * 3 + k] * sc[k]
            if c < a[k]:
                a[k] = c
            if c > b[k]:
                b[k] = c
    return [a + b for a, b in zip(mn, mx)]


def png_data_uri(path: str) -> str:
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise SystemExit("%s is not a PNG file" % path)
    return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


def fmt_when(dt: datetime) -> str:
    return "%d %s %d, %02d:%02d IST" % (dt.day, dt.strftime("%b"), dt.year, dt.hour, dt.minute)


def write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def resolve_today(origin: str, run_date: date, data_as_of: str | None) -> date:
    """Live: the run date. Cache: the day the copy was fetched. Sample: the run date."""
    if origin == "cache" and data_as_of:
        return datetime.fromisoformat(data_as_of).astimezone(IST).date()
    return run_date


# ----------------------------------------------------------------------------- one project

def build_project(cfg: dict, assets: Assets, mode: str, run_date: date, now: datetime) -> dict:
    key = cfg["key"]
    data = deep_merge(assets.data, cfg.get("display") or {})
    now_iso = now.isoformat(timespec="seconds")
    state, origin, data_as_of, metrics, error, token_rejected = "fresh", None, None, None, None, False
    today = run_date
    out_dir = os.path.join(DIST_DIR, key)

    qsrc = data.get("quantitySource") or None  # the P6 master schedule as the Quantity tracking feed
    if qsrc and qsrc.get("feed") != "scurve":
        qsrc = None
    fetched, meta_src = {}, {}  # meta_src: the master schedule's origin / data-as-of when it is the page's feed

    def master_rows():
        """The master schedule feed (project.json "scurve"), fetched once per build."""
        if "sc" not in fetched:
            fetched["sc"] = F.fetch_raw(scurve_source(cfg), mode, now_iso, log)
        return fetched["sc"]

    def compute(rows):
        m = compute_main(rows)
        m["workforce"] = workforce(rows)
        return m

    def compute_main(rows):
        # Every page from the master schedule (data.quantitySource) or this project's own feed; with
        # quantitySource this project's own feed is used only by the Workforce page, and the S-curve
        # has no quantity project to join to.
        if qsrc:
            origin_q, rows, asof_q = master_rows()
            meta_src.update(origin=origin_q, dataAsOf=asof_q)
            log("%s: Quantity tracking from the master schedule (%s, %s): totalQuantity / quantityUnits (without %s) x percent complete, subtrade from %s, area = location building"
                % (key, cfg["scurve"].get("title"), origin_q, ", ".join(repr(u) for u in qsrc.get("excludeUnits") or []) or "no unit left out", qsrc.get("subtradeColumn") or qsrc.get("subtradeField") or data.get("subtradeField", "Subtrade")))
        tables = assets.calc.build_tables(rows, data, today, qsrc)
        m = assets.calc.compute(tables, data, today)
        problems = assets.calc.invariants(tables, m)
        if problems:
            raise RuntimeError("invariants failed: " + "; ".join(problems))

        log("%s: Table 1 %d rows, Table 2 %d tasks, Table 3 %d task-days, Table 4 %d task-days -> data/%s/"
            % (key, len(tables["raw"]), len(tables["tasks"]), len(tables["planned"]), len(tables["actual"]), key))
        m["scurve"] = scurve(None if qsrc else tables["tasks"])
        # forecast finish: the master schedule's baseline end via the join, else Schedule Finish
        assets.calc.apply_forecast(m, tables["tasks"], ((m["scurve"] or {}).get("join") or {}).get("rows"))
        assets.calc.apply_critical(m, tables["tasks"], ((m["scurve"] or {}).get("join") or {}).get("rows"))
        assets.calc.write_tables(tables, os.path.join(DATA_DIR, key), os.path.join(out_dir, "tables"))
        log("%s: forecast finish from the P6 baseline for %d activities, from Schedule Finish for %d"
            % (key, m["totals"]["forecastBaseline"], m["totals"]["forecastSchedule"]))
        m["progress"] = site_progress(tables["tasks"])
        publish_model_images()
        m["bim"] = bim(tables["tasks"])
        return m

    def bim(tasks):
        """The 3D model's element table (<model>.meta.json, from build/ifc_model.py) linked to this
        project's tasks by element mark; None without a model view or its element table."""
        views = ((cfg.get("display") or {}).get("model3d") or {}).get("views") or []
        mv = next((v for v in views if v.get("model")), None)
        path = mv and os.path.join(cfg["_dir"], "model", mv["model"] + ".meta.json")
        if not path or not os.path.isfile(path):
            return None
        meta = read_json(path)
        links = assets.calc.bim_links(meta, tasks, data, today, element_boxes(os.path.join(cfg["_dir"], "model", mv["model"])))
        st = links["stats"]
        log("%s: 3D model links: %d of %d tasks with an element mark linked to %d elements (%s)"
            % (key, st.get("linked", 0), st.get("tasks with a mark", 0), st.get("elements linked", 0),
               ", ".join("%s %d" % (k, v) for k, v in sorted(st.items()) if k.startswith("not linked:"))))
        return links

    def publish_model_images():
        """The site model images (display.model3d.views) from <project>/model/ to dist/<key>/model/."""
        views = ((cfg.get("display") or {}).get("model3d") or {}).get("views") or []
        if not views:
            return
        import shutil
        os.makedirs(os.path.join(out_dir, "model"), exist_ok=True)
        for v in views:
            # an image view, or the 3D model view (python -m build.ifc_model writes <model>.json and .bin)
            names = [v["image"]] if v.get("image") else [v["model"] + ".json", v["model"] + ".bin", v["model"] + ".meta.json"] if v.get("model") else []
            for name in names:
                src = os.path.join(cfg["_dir"], "model", name)
                if os.path.isfile(src):
                    shutil.copyfile(src, os.path.join(out_dir, "model", name))
                else:
                    log("::warning title=%s model file missing::%s (for the 3D model run: python -m build.ifc_model %s)" % (key, os.path.relpath(src, ROOT), key))

    def site_progress(tasks):
        """The Site progress page: the drawings of project.json "progressDeck" (a .pptx), matched
        to this project's areas, sub-locations and subtrades. None when not configured."""
        deck = cfg.get("progressDeck")
        if not deck:
            return None
        path = deck if os.path.isabs(deck) else os.path.join(ROOT, deck)
        if not os.path.exists(path):
            log("::warning title=%s progress deck missing::%s not found; the Site progress page is skipped" % (key, deck))
            return None
        from . import progress_deck as PD
        slides = PD.read_deck(path)
        PD.write_images(path, slides, os.path.join(out_dir, "progress"))
        PD.match_slides(slides, tasks, data, assets.calc.split_location)
        for sl in slides:
            if not sl.get("subtrade"):
                log("::warning title=%s progress slide %d::no subtrade matches %r" % (key, sl["n"], sl["title"]))
        log("%s: site progress deck %s, %d slides -> dist/%s/progress/" % (key, os.path.basename(path), len(slides), key))
        return {"source": os.path.basename(path), "updated": datetime.fromtimestamp(os.path.getmtime(path), IST).isoformat(timespec="minutes"),
                "slides": PD.page_payload(slides)}

    def workforce(task_rows):
        """The Workforce page: the type=workForce feed matched guid to guid to this project's task
        feed (every row), or to the master schedule's (workforce.taskFeed "scurve"), and then kept to
        the activities under the WBS node named workforce.wbs (e.g. JUI01-DLR) when it is set.
        None when not configured; {"unavailable": true} when it has no data."""
        ws = workforce_source(cfg)
        if not ws:
            return None
        wcfg = cfg["workforce"]
        try:
            origin3, rows3, asof3 = F.fetch_raw(ws, mode, now_iso, log)
            if wcfg.get("taskFeed") == "scurve":
                task_rows = master_rows()[1]
        except (F.Unreachable, F.TokenRejected, F.TokenMissing) as e:
            log("::warning title=%s workforce unavailable::%s" % (key, e))
            return {"unavailable": True, "title": wcfg.get("title")}
        if wcfg.get("wbs"):
            under = assets.calc.guids_under(task_rows, wcfg["wbs"])
            if not under:
                log("::warning title=%s workforce WBS not found::no WBS node named %s in the task feed" % (key, wcfg["wbs"]))
            kept = [w for w in rows3 if str(w.get("activityGuid") or "").upper() in under]
            log("%s: workforce: %d of %d activities are under the WBS %s" % (key, len(kept), len(rows3), wcfg["wbs"]))
            rows3 = kept
        tables = assets.calc.workforce_tables(rows3, task_rows, data)
        m = assets.calc.compute_workforce(tables, data, today)
        problems = assets.calc.workforce_invariants(tables, m)
        if problems:
            raise RuntimeError("workforce invariants failed: " + "; ".join(problems))
        m["source"] = {"title": cfg["workforce"].get("title"), "origin": origin3, "dataAsOf": asof3}
        assets.calc.write_workforce_tables(tables, os.path.join(DATA_DIR, key, "workforce"), os.path.join(out_dir, "tables"))
        t = m["totals"]
        log("%s: workforce %d activities (%d matched to the task feed, %d not), %d day records over %d reporting days, %s actual man-days -> data/%s/workforce/"
            % (key, t["activities"], t["matched"], t["unmatched"], t["points"], t["days"], round(t["actualManDays"]), key))
        return m

    def procurement(tree):
        """The Procurement page (project.json display.procurement): stage-wise tracking of one WBS
        branch of the master schedule. Small, so it is embedded in the page."""
        p = assets.calc.procurement(tree, data, today)
        if not p:
            log("::warning title=%s procurement branch not found::display.procurement.path matches no WBS branch" % key)
            return None
        assets.calc._write_csv(os.path.join(DATA_DIR, key, "scurve", "procurement.csv"), assets.calc.procurement_csv_rows(p),
                               assets.calc.PROCUREMENT_COLUMNS)
        a = p["activities"]
        log("%s: procurement %s: %d items, %d activities (%d complete, %d overdue, %d other-stage) -> data/%s/scurve/procurement.csv"
            % (key, p["branch"], len(p["items"]), len(a), sum(x["group"] == "complete" for x in a), sum(x["overdue"] for x in a),
               sum(x["stage"] == len(p["stages"]) - 1 for x in a), key))
        return p

    def mep(tree):
        """The MEP procurement page (project.json display.mepProcurement): material-wise tracking of a
        WBS branch whose activity names carry stage, discipline and material. Embedded in the page."""
        p = assets.calc.mep_procurement(tree, data, today)
        if not p:
            log("::warning title=%s MEP procurement branch not found::display.mepProcurement.path matches no WBS branch" % key)
            return None
        assets.calc._write_csv(os.path.join(DATA_DIR, key, "scurve", "mep_procurement.csv"), assets.calc.mep_procurement_csv_rows(p),
                               assets.calc.MEP_PROCUREMENT_COLUMNS)
        a, it = p["activities"], p["items"]
        for kept, joined in p.pop("merged", []):
            log("%s: MEP procurement: \"%s\" matched to \"%s\"" % (key, joined, kept))
        log("%s: MEP procurement %s: %d materials, %d document rows (%d documents), %d activities (%d complete, %d overdue, %d other-stage) -> data/%s/scurve/mep_procurement.csv"
            % (key, p["branch"], sum(x["kind"] == "material" for x in it), sum(x["kind"] == "docs" for x in it),
               sum(x["kind"] == "doc" for x in it), len(a), sum(x["group"] == "complete" for x in a), sum(x["overdue"] for x in a),
               sum(x["stage"] == len(p["stages"]) - 1 for x in a), key))
        return p

    def fourd(tree, asof):
        """The 4D viewer page (project.json display.fourD): the visilean-4d-link viewer published as it
        is to dist/<key>/<out>/index.html, its task status and planned dates refreshed from the master
        schedule. Loaded in a frame only when its tab opens."""
        fd = data["fourD"]
        src = os.path.join(ROOT, fd.get("viewer") or "")
        if not fd.get("viewer") or not os.path.isfile(src):
            log("::warning title=%s 4D viewer not found::display.fourD.viewer %s does not exist" % (key, fd.get("viewer")))
            return None
        when = datetime.fromisoformat(asof) if asof else datetime.combine(today, datetime.min.time())
        mk = os.path.join(os.path.dirname(src), "element_marks.json")  # build/fourd_marks.py: GlobalId -> Mark
        marks = json.loads(read_text(mk)).get("marks", {}) if os.path.isfile(mk) else {}
        html, info = assets.calc.fourd_refresh(read_text(src), tree, "%d %s %d" % (when.day, when.strftime("%b"), when.year), marks)
        html, skipped = assets.calc.fourd_patch(html)
        if skipped:
            log("::warning title=%s 4D viewer colour changes skipped::%s no longer match the viewer" % (key, ", ".join(skipped)))
        html += '<script type="module">\n' + assets.fd_embed_js + "</script>\n"  # #embed mode (Overview card)
        I.assert_clean(html, forbidden_strings(cfg))
        out = fd.get("out") or "4d"
        write(os.path.join(out_dir, out, "index.html"), html)
        info.update({"file": out + "/", "title": fd.get("title") or "4D model link", "bytes": len(html.encode("utf-8")),
                     "areaMap": strip_private(fd.get("areaMap") or {})})
        log("%s: 4D viewer: %d of %d activities refreshed from the master schedule (%d status changes, %d not found), %s elements -> dist/%s/%s/index.html (%d KB)"
            % (key, info["updated"], info["tasks"], info["statusChanged"], info["missingCount"], info["elements"], key, out, info["bytes"] // 1024))
        log("%s: 4D viewer: %d activities without an external ID linked by name to %d elements (%d with no matching activity name, %d whose mark no element has; %d element marks known)"
            % (key, info["nameLinked"], info["nameElements"], info["nameUnmatched"], info["nameNoMark"], len(marks)))
        return info

    def milestones(tree):
        """The Milestones page (project.json display.milestones): the project milestones WBS branch."""
        p = assets.calc.milestones(tree, data, today)
        if not p:
            log("::warning title=%s milestones branch not found::display.milestones.path matches no WBS branch" % key)
            return None
        assets.calc._write_csv(os.path.join(DATA_DIR, key, "scurve", "milestones.csv"), p["items"], assets.calc.MILESTONE_COLUMNS)
        c = Counter(x["msStatus"] for x in p["items"])
        log("%s: milestones %s: %d in %d groups (%d complete, %d on track, %d at risk, %d delayed) -> data/%s/scurve/milestones.csv"
            % (key, p["branch"], len(p["items"]), len(p["groups"]), c["complete"], c["ontrack"], c["risk"], c["delayed"], key))
        return p

    def commissioning(tree):
        """The Commissioning page (project.json display.commissioning): level-wise tracking of the
        testing & commissioning WBS branch, one row per phase, discipline and equipment type."""
        p = assets.calc.commissioning(tree, data, today)
        if not p:
            log("::warning title=%s commissioning branch not found::display.commissioning.path matches no WBS branch" % key)
            return None
        assets.calc._write_csv(os.path.join(DATA_DIR, key, "scurve", "commissioning.csv"), assets.calc.commissioning_csv_rows(p),
                               assets.calc.COMMISSIONING_COLUMNS)
        a = p["activities"]
        log("%s: commissioning %s: %d phases, %d equipment types, %d activities (%d complete, %d overdue, %d milestones left out) by level %s -> data/%s/scurve/commissioning.csv"
            % (key, p["branch"], len(p["phases"]), len(p["items"]), len(a), sum(x["group"] == "complete" for x in a), sum(x["overdue"] for x in a), p["milestonesSkipped"],
               ", ".join("%s %d" % (l["key"], sum(x["stage"] == k for x in a)) for k, l in enumerate(p["levels"])), key))
        return p

    def logic(master_rows):
        """The Critical path page (project.json display.logic): the master schedule's relationships
        (type=taskRelationship) over its task feed, scheduled from today. Too big to embed: the
        network goes to dist/<key>/logic.json, loaded when the tab opens; the page gets the summary."""
        rs = relations_source(cfg)
        try:
            origin4, rel, asof4 = F.fetch_raw(rs, mode, now_iso, log)
        except (F.Unreachable, F.TokenRejected, F.TokenMissing) as e:
            log("::warning title=%s relationships unavailable::%s" % (key, e))
            return {"unavailable": True, "title": (data.get("logic") or {}).get("title")}
        out = assets.calc.schedule_logic(master_rows, rel, data, today)
        if not out:
            log("::warning title=%s no relationships::the taskRelationship feed matched no master schedule activity" % key)
            return {"unavailable": True, "title": (data.get("logic") or {}).get("title")}
        s, detail = out
        text = I.to_json(detail)
        I.assert_clean(text, forbidden_strings(cfg))
        write(os.path.join(out_dir, "logic.json"), text)
        assets.calc._write_csv(os.path.join(DATA_DIR, key, "scurve", "schedule_logic.csv"), assets.calc.logic_csv_rows(detail), assets.calc.LOGIC_COLUMNS)
        s["source"] = {"origin": origin4, "dataAsOf": asof4}
        s["bytes"] = len(text.encode("utf-8"))
        log("%s: logic %d activities, %d links (%d loop links left out), forecast finish %s (%+d d vs planned %s), %d critical, %d delayed (%d root causes), driving path %d -> dist/%s/logic.json (%d KB)"
            % (key, s["activities"], s["links"], s["loops"], s["forecastFinish"], s["finishSlip"] or 0, s["plannedFinish"], s["critical"], s["delayed"], s["roots"], s["path"], key, s["bytes"] // 1024))
        return s

    def wbs(tree):
        """The WBS page (project.json display.wbs): the master schedule's whole parentGUID tree,
        parents included. Too big to embed, so it goes to dist/<key>/wbs.json, which the page
        loads when its tab opens; the page itself only gets the counts."""
        text = I.to_json(tree)
        I.assert_clean(text, forbidden_strings(cfg))
        write(os.path.join(out_dir, "wbs.json"), text)
        assets.calc._write_csv(os.path.join(DATA_DIR, key, "scurve", "wbs_tree.csv"), assets.calc.wbs_csv_rows(tree),
                               ["row"] + assets.calc.WBS_NODE)
        n = tree["nodes"]
        info = {"file": "wbs.json", "nodes": len(n), "parents": sum(1 for x in n if x[2]),
                "levels": 1 + max((x[1] for x in n), default=-1), "roots": sum(1 for x in n if x[0] < 0),
                "bytes": len(text.encode("utf-8"))}
        log("%s: WBS %d activities (%d parents), %d levels, %d root(s) -> dist/%s/wbs.json (%d KB)"
            % (key, info["nodes"], info["parents"], info["levels"], info["roots"], key, info["bytes"] // 1024))
        return info

    def scurve(jui_tasks):
        """The S-curve page: the weightage master schedule (project.json "scurve"), joined to this
        project's Table 2. None when not configured; {"unavailable": true} when it has no data."""
        sc = scurve_source(cfg)
        if not sc:
            return None
        try:
            origin2, rows2, asof2 = master_rows()
        except (F.Unreachable, F.TokenRejected, F.TokenMissing) as e:
            log("::warning title=%s S-curve unavailable::%s" % (key, e))
            return {"unavailable": True, "title": cfg["scurve"].get("title")}
        tables = assets.calc.build_scurve_tables(rows2, data, today, jui_tasks)
        m = assets.calc.compute_scurve(tables, data, today)
        problems = assets.calc.scurve_invariants(tables, m)
        if problems:
            raise RuntimeError("S-curve invariants failed: " + "; ".join(problems))
        m["join"]["project"] = cfg.get("title") or key
        m["source"] = {"title": cfg["scurve"].get("title"), "origin": origin2, "dataAsOf": asof2}
        assets.calc.write_scurve_tables(tables, os.path.join(DATA_DIR, key, "scurve"), os.path.join(out_dir, "tables"))
        tree = assets.calc.wbs_tree(rows2)
        # Progress by area: each task's area from its WBS (the nearest parent named like an area)
        blank = data.get("noLocation", "Unassigned")
        names = {t["a"] for t in m["facts"]["tasks"] if t.get("a") and t["a"] != blank}
        wa = assets.calc.wbs_areas(tree, names)
        for t in m["facts"]["tasks"] + m["facts"].get("other", []):
            t["wa"] = wa.get(str(t.get("id")), "")
        log("%s: S-curve: %d of %d tasks sit under an area WBS (%s)" % (key, sum(1 for t in m["facts"]["tasks"] if t["wa"]), len(m["facts"]["tasks"]), ", ".join(sorted(names))))
        if data.get("fourD"):
            m["fourD"] = fourd(tree, asof2)
        if data.get("milestones"):
            m["milestones"] = milestones(tree)
        if data.get("commissioning"):
            m["commissioning"] = commissioning(tree)
        if data.get("logic"):
            m["logic"] = logic(rows2)
        if data.get("wbs") or data.get("procurement") or data.get("mepProcurement"):
            if data.get("wbs"):
                m["wbs"] = wbs(tree)
            if data.get("procurement"):
                m["procurement"] = procurement(tree)
            if data.get("mepProcurement"):
                m["mep"] = mep(tree)
        t = m["totals"]
        log("%s: S-curve master %d tasks (%d weighted), baseline %d, planned %d, actual %d task-days, join %d matched / %d master only / %d %s only -> data/%s/scurve/"
            % (key, t["tasks"], t["weighted"], t["baselineDays"], t["plannedDays"], t["actualDays"], t["joinBoth"], t["joinMasterOnly"], t["joinLinkedOnly"], key, key))
        return m

    # Every page from the master schedule (Quantity tracking via quantitySource, Workforce via
    # workforce.taskFeed "scurve"): the project's own feed would go unused, so it is not fetched and
    # the master schedule's single download (and its one token) serves as the main feed too.
    master_only = bool(qsrc) and (not cfg.get("workforce") or cfg["workforce"].get("taskFeed") == "scurve")
    main_key = scurve_source(cfg)["key"] if master_only else key
    if master_only:
        log("%s: every page reads the master schedule (%s): no separate project feed" % (key, cfg["scurve"].get("title") or main_key))
    try:
        origin, rows, data_as_of = master_rows() if master_only else F.fetch_raw(cfg, mode, now_iso, log)
        today = resolve_today(origin, run_date, data_as_of)
        metrics = compute(rows)
        origin, data_as_of = meta_src.get("origin", origin), meta_src.get("dataAsOf", data_as_of)
        if origin == "cache":
            state = "stale"
    except F.TokenRejected as e:
        token_rejected, state, error = True, "unavailable", str(e)
        log("::error title=%s token rejected::%s" % (key, e))
        cached = F.read_cache(main_key)
        if cached:
            data_as_of, origin, state = cached[0], "cache", "stale"
            today = resolve_today("cache", run_date, data_as_of)
            metrics = compute(cached[1])
    except F.Unreachable as e:
        state, error = "unavailable", str(e)
        log("::warning title=%s no data::%s" % (key, e))

    for f in cfg.get("facts") or []:
        if f["label"] == "Status" and not f.get("value"):
            f["value"] = assets.calc.project_status(metrics)

    build_id = short_hash(assets.dashboard + (I.to_json(metrics) if metrics else "") + now_iso)
    meta = {
        "key": key, "state": state, "origin": origin, "generatedAt": now_iso, "dataAsOf": data_as_of,
        "today": today.isoformat(), "buildId": build_id, "logicHash": assets.logic_hash,
        "staleAfterHours": data.get("staleAfterHours", 20), "locale": data.get("locale", "en-IN"),
        "tokenRejected": token_rejected,
        "tables": sorted(os.listdir(os.path.join(out_dir, "tables"))) if metrics and os.path.isdir(os.path.join(out_dir, "tables")) else [],
    }
    payload = {"meta": meta, "project": public_project(cfg), "data": strip_private(data), "metrics": metrics}

    page = I.inline_assets(assets.dashboard, assets.tokens_css, "", "\n".join((assets.msel_js, assets.app_js, assets.scurve_js, assets.ifcview_js, assets.model3d_js, assets.sitepics_js, assets.workforce_js, assets.wbs_js, assets.actdrill_js, assets.procui_js, assets.proc_js, assets.mep_js, assets.tc_js, assets.ms_js, assets.fd_js, assets.lg_js, assets.tabs_js, assets.cardhide_js)))
    page = I.fill(page, {
        "TITLE": cfg.get("title") or key, "EYEBROW": data.get("eyebrow", "JUI Portfolio"),
        "GENERATED_AT": fmt_when(now), "BUILD_ID": build_id, "LOGIC_HASH": assets.logic_hash,
        "HOME_HREF": "../", "LOGO_VISILEAN": assets.logo, "LOGO_TATA": assets.logo_tata,
    })
    I.assert_filled(page)
    page = I.embed(page, payload)
    I.assert_clean(page, forbidden_strings(cfg))

    write(os.path.join(out_dir, "index.html"), page)
    t = (metrics or {}).get("totals") or {}
    st = ((metrics or {}).get("scurve") or {}).get("totals") or {}
    summary = {
        "key": key, "title": payload["project"]["title"], "client": cfg.get("client"), "order": cfg.get("order", 1000),
        "state": state, "origin": origin, "generatedAt": now_iso, "dataAsOf": data_as_of, "today": today.isoformat(),
        "tokenRejected": token_rejected, "error": error, "buildId": build_id, "logicHash": assets.logic_hash,
        "href": "./%s/" % key,
        "projectStatus": next((f["value"] for f in cfg.get("facts") or [] if f["label"] == "Status"), None),
        **{k: t.get(k) for k in ("tasks", "complete", "started", "notStarted", "completePct", "overdue", "subtrades", "areas")},
        "scurveBaselinePct": st.get("baselinePct"), "scurveActualPct": st.get("actualPct"), "scurvePlannedPct": st.get("plannedPct"),
        "scurveTasks": st.get("tasks"), "scurveComplete": st.get("complete"),
    }
    # the landing card: the S-curve and finish variance
    sc = (metrics or {}).get("scurve") or {}
    if sc.get("facts"):
        summary["portfolio"] = assets.calc.portfolio_scurve(sc, today)
    write(os.path.join(out_dir, "build.json"), json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    log("%s: %s (%s) -> dist/%s/index.html %d KB" % (key, state, origin or "no data", key, len(page.encode("utf-8")) // 1024))
    return summary


# ----------------------------------------------------------------------------- landing

def build_landing(summaries: list[dict], assets: Assets, now: datetime, title: str) -> None:
    now_iso = now.isoformat(timespec="seconds")
    build_id = short_hash(assets.landing + json.dumps(summaries, sort_keys=True) + now_iso)
    projects = [{k: v for k, v in s.items() if k not in ("error", "logicHash", "buildId")} for s in summaries]
    payload = {
        "meta": {"state": "fresh", "generatedAt": now_iso, "buildId": build_id, "logicHash": assets.logic_hash,
                 "staleAfterHours": assets.data.get("staleAfterHours", 20), "locale": assets.data.get("locale", "en-IN")},
        "projects": projects,
    }
    page = I.inline_assets(assets.landing, assets.tokens_css, "", "")
    page = I.fill(page, {"TITLE": title, "EYEBROW": assets.data.get("eyebrow", "JUI Portfolio"),
                         "GENERATED_AT": fmt_when(now), "BUILD_ID": build_id, "LOGIC_HASH": assets.logic_hash,
                         "LOGO_VISILEAN": assets.logo, "LOGO_TATA": assets.logo_tata})
    I.assert_filled(page)
    page = I.embed(page, payload)
    I.assert_clean(page, [])
    write(os.path.join(DIST_DIR, "index.html"), page)
    write(os.path.join(DIST_DIR, ".nojekyll"), "")
    write(os.path.join(DIST_DIR, "portfolio.json"), json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    log("landing: %d projects -> dist/index.html" % len(projects))


def published_summaries(fresh: list[dict]) -> list[dict]:
    """The summaries just built plus every other project's build.json already in dist/."""
    keys = {s["key"].lower() for s in fresh}
    out = list(fresh)
    for cfg in discover_projects(None):
        bj = os.path.join(DIST_DIR, cfg["key"], "build.json")
        if cfg["key"].lower() not in keys and os.path.exists(bj):
            out.append({**read_json(bj), "order": cfg.get("order", 1000)})
    out.sort(key=project_sort_key)
    return out


def run_landing(title: str) -> int:
    now = datetime.now(IST).replace(microsecond=0)
    summaries = published_summaries([])
    if not summaries:
        log("::warning::no project has been built yet; the landing page lists none")
    build_landing(summaries, Assets(), now, title)
    return 0


def run(only: list[str] | None, mode: str, today: date | None, title: str, landing: bool = True) -> int:
    now = datetime.now(IST).replace(microsecond=0)
    assets = Assets()
    projects = discover_projects(only)
    if not projects:
        log("no project folders found (a project is a top-level folder holding project.json)")
    summaries = [build_project(cfg, assets, mode, today or now.date(), now) for cfg in projects]
    if landing:
        build_landing(published_summaries(summaries), assets, now, title)
    rejected = [s["key"] for s in summaries if s.get("tokenRejected")]
    if rejected:
        log("::error::token rejected for: %s" % ", ".join(rejected))
        return 2
    return 0
