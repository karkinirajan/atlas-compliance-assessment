"""Small review UI. Server-rendered, autoescaped, no JavaScript.

Source text is untrusted: it is always rendered escaped, and raw snapshots are served as
text/plain so a hostile page can never execute in the reviewer's browser.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import date
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from jinja2 import DictLoader, Environment, select_autoescape

from atlas import config, db
from atlas.evaluate import latest_results, process_due, run
from atlas.export import CSV_COLUMNS
from atlas.monitor import run_source, source_health
from atlas.registry import ReviewError, approve, reject, reopen

BASE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AWC · Atlas Wedge Compilance</title><style>
:root{color-scheme:light;--ink:#17243b;--muted:#60708a;--line:#dce4ef;--surface:#fff;
--bg:#f3f6fb;--blue:#2459aa;--blue-dark:#194784;--red:#a33434;--amber:#8a5b15;
font-family:system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
*{box-sizing:border-box} body{margin:0;background:var(--bg);color:var(--ink);font-size:14px;
line-height:1.55} a{color:var(--blue);text-decoration:none} a:hover{text-decoration:underline}
a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,
textarea:focus-visible{outline:3px solid #7aa9ee;outline-offset:2px}
.site-header{background:var(--surface);border-bottom:1px solid var(--line)}
.header-inner{max-width:1280px;margin:auto;padding:16px 24px;display:flex;align-items:center;
gap:18px 32px;flex-wrap:wrap}.brand{display:flex;align-items:center;gap:11px;color:var(--ink)}
.brand:hover{text-decoration:none}
.brand-mark{position:relative;flex:none;width:42px;height:42px;border-radius:12px;
background:linear-gradient(145deg,#335fa0,#172e54);box-shadow:inset 0 0 0 1px #ffffff26}
.brand-mark::before,.brand-mark::after{content:"";position:absolute;inset:9px 7px;
clip-path:polygon(50% 0,100% 100%,66% 100%,49% 57%,31% 100%,0 100%);background:#fff}
.brand-mark::after{inset:25px 8px 9px 19px;background:#83bdff;
clip-path:polygon(0 100%,78% 0,100% 100%)}
.brand-name{font-size:21px;font-weight:750;letter-spacing:-.04em;line-height:1}
.brand-subtitle{display:block;color:var(--muted);font-size:11px;font-weight:500;letter-spacing:.04em;
text-transform:uppercase;margin-top:4px} nav{display:flex;flex-wrap:wrap;gap:4px;margin-left:auto}
nav a{display:inline-block;padding:8px 11px;border-radius:8px;color:#3a4c66;font-weight:600}
nav a:hover{background:#edf3fc;text-decoration:none;color:var(--blue-dark)}
main{max-width:1280px;margin:0 auto;padding:32px 24px 64px;min-width:0}
h2{font-size:clamp(22px,2.5vw,30px);line-height:1.2;letter-spacing:-.035em;margin:0 0 20px}
h3{font-size:17px;line-height:1.3;margin:32px 0 12px} p{margin:12px 0;color:#41516a}
main>table,main>pre,main>form,main>ul,main>p{max-width:100%}
table{display:block;width:100%;overflow-x:auto;border-collapse:separate;border-spacing:0;
background:var(--surface);border:1px solid var(--line);border-radius:12px;margin:12px 0 24px;
box-shadow:0 3px 12px #24344d08} th,td{padding:11px 13px;text-align:left;vertical-align:top;
border-bottom:1px solid #e9eef5;min-width:92px} th{background:#f8fafd;color:#52647f;
font-size:11px;letter-spacing:.06em;text-transform:uppercase;white-space:nowrap}
tr:last-child td{border-bottom:0} tbody tr:hover td{background:#fafcff}
td{overflow-wrap:anywhere} td small{color:var(--muted)}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--surface);
border:1px solid var(--line);
border-radius:12px;padding:16px 18px;color:#33445e;line-height:1.55;overflow-x:auto}
form{display:flex;align-items:end;gap:10px;flex-wrap:wrap;margin:12px 0 18px}
form.inline{display:inline-flex} label{display:flex;flex-direction:column;gap:5px;color:#445671;
font-size:12px;font-weight:650} input,select,textarea,button{font:inherit}
input,select,textarea{min-height:39px;padding:8px 10px;border:1px solid #c9d5e6;border-radius:8px;
background:#fff;color:var(--ink);max-width:100%} select{max-width:min(100%,500px)}
button{min-height:39px;padding:8px 14px;border:1px solid var(--blue);border-radius:8px;
background:var(--blue);color:#fff;font-weight:650;cursor:pointer}
button:hover{background:var(--blue-dark);border-color:var(--blue-dark)}
.panel{background:var(--surface);border:1px solid var(--line);border-radius:12px;
padding:18px 20px;margin:16px 0 24px;box-shadow:0 3px 12px #24344d08}
.panel h3{margin:0 0 12px}.panel form:last-child{margin-bottom:0}
.actions-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
.actions-grid .panel{margin:0}.filter-links{display:flex;align-items:center;flex-wrap:wrap;gap:7px}
.filter-links a{display:inline-block;padding:5px 9px;border:1px solid var(--line);
border-radius:999px;background:#fff;font-size:12px;font-weight:650}
.tag{display:inline-block;padding:3px 8px;border-radius:999px;
background:#eaf0f9;color:#3a587c;font-size:12px;font-weight:700;vertical-align:middle}
.warn,.NON_COMPLIANT{color:var(--red);font-weight:650}.ok,.COMPLIANT{color:#16704a;
font-weight:650}.REVIEW_REQUIRED,.INSUFFICIENT_DATA{color:var(--amber);font-weight:650}
dl{display:grid;grid-template-columns:auto 1fr;gap:4px 24px} dd{margin:0;font-weight:650}
.export-links a{display:inline-block;margin-right:12px;font-weight:650}
details{min-width:150px} details summary{color:var(--blue);font-weight:650;cursor:pointer}
details small{display:block;max-width:420px;margin-top:8px;white-space:normal;
overflow-wrap:anywhere}
@media(max-width:700px){.header-inner{padding:14px 16px;gap:12px} nav{width:100%;margin:0;
flex-wrap:wrap} nav a{white-space:nowrap;padding:7px 9px}
main{padding:24px 16px 48px}.actions-grid{grid-template-columns:1fr}
form{align-items:stretch} form label,form input,form select,form button{width:100%}
th,td{padding:9px 11px;min-width:140px;white-space:nowrap}
th:first-child,td:first-child{min-width:210px;white-space:normal}
th:last-child,td:last-child{min-width:240px;white-space:normal}
.panel{padding:16px} h3{margin-top:26px}}
</style></head><body><header class="site-header"><div class="header-inner">
<a class="brand" href="/"><span class="brand-mark" aria-hidden="true"></span><span>
<span class="brand-name">AWC</span>
<span class="brand-subtitle">Atlas Wedge Compilance</span></span></a>
<nav aria-label="Main navigation"><a href="/">Overview</a><a href="/proposals">Proposals</a>
<a href="/rules">Rule registry</a><a href="/results">Results</a><a href="/flags">Flags</a>
<a href="/audit">Audit log</a></nav></div></header><main>{% block body %}{% endblock %}</main>
</body></html>"""

T = {
"base": BASE,
"index": """{% extends "base" %}{% block body %}<h2>Wage sources</h2><table><tr><th>Source</th>
<th>Last outcome</th><th>Last check</th><th>Last success</th><th>Stale</th><th>Detail</th></tr>
{% for s in health %}<tr><td>{{s.name}}<br><small>{{s.url}}</small></td><td>{{s.last_outcome}}
</td><td>{{s.last_checked_at}}</td><td>{{s.last_success_at}}</td><td class="{{'warn' if s.stale
else 'ok'}}">{{s.stale}}</td><td>{{s.detail}}</td></tr>{% endfor %}</table>
<div class="actions-grid"><section class="panel"><h3>Monitor sources</h3>
<form method="post" action="/monitor"><button>Fetch both sources now</button></form>
<form method="post" action="/monitor/replay"><label>Saved snapshot
<select name="fixture">{% for f in fixtures %}<option>{{f}}</option>{% endfor %}</select></label>
<button>Replay snapshot</button></form></section>
<section class="panel"><h3>Evaluate employees</h3>
<form method="post" action="/evaluate"><label>Evaluation date
<input type="date" name="on" value="{{today}}"></label>
<button>Evaluate all employees</button></form>
<form method="post" action="/tick"><label>Due through
<input type="date" name="on" value="{{today}}"></label>
<button>Run due re-evaluations</button></form></section></div>
<h3>Review activity</h3><dl>{% for label, total in counts.items() %}
<dt>{{label|replace("_", " ")|capitalize}}</dt><dd>{{total}}</dd>{% endfor %}</dl>{% endblock %}""",
"proposals": """{% extends "base" %}{% block body %}<h2>Proposals</h2>
<p class="filter-links">Filter: {% for s in statuses %}
<a href="?status={{s}}">{{s}}</a> {% endfor %}
<a href="?">All</a></p><table><tr><th>#</th><th>Status</th><th>Classification</th>
<th>Jurisdiction</th><th>Amount</th><th>Effective</th><th>Item</th><th>Warnings</th></tr>
{% for p in rows %}<tr><td><a href="/proposals/{{p.id}}">{{p.id}}</a></td>
<td class="{{p.status}}">{{p.status}}</td>
<td>{{p.classification}}</td><td>{{p.jurisdiction or ''}}</td><td>{{p.amount or ''}}</td>
<td>{{p.effective_from or ''}}</td><td>{{p.item_key}}</td><td class="warn">{{p.warnings|join('; ')}}
</td></tr>{% endfor %}</table>{% endblock %}""",
"proposal": """{% extends "base" %}{% block body %}<h2>Proposal {{p.id}} <span class="tag">
{{p.status}}</span></h2><table>{% for k in fields %}<tr><th>{{k}}</th><td>{{p[k]}}</td></tr>
{% endfor %}</table><h3>Reasons for this proposal</h3>
<ul>{% for r in reasons %}<li>{{r}}</li>{% endfor %}</ul>
{% if warnings %}<h3 class="warn">Warnings</h3><ul class="warn">{% for w in warnings %}<li>{{w}}
</li>{% endfor %}</ul>{% endif %}<h3>Evidence (source text, untrusted)</h3><pre>{{p.evidence}}</pre>
<p>Snapshot {{p.snapshot_id}} · sha256 {{snap.sha256}} · fetched {{snap.fetched_at}}
({{snap.origin}}) · <a href="/snapshots/{{snap.id}}">view raw HTML as text</a></p>
<h3>Change from previous snapshot</h3><pre>{{diff or 'first sighting'}}</pre>
{% if p.status == 'REVIEW_REQUIRED' %}<h3>Decision</h3>
<form method="post" action="/proposals/{{p.id}}/approve"><label>Reviewer
<input name="reviewer" required></label><label>Note <input name="note" size="60"></label>
<button>Approve as rule</button></form>
<form method="post" action="/proposals/{{p.id}}/reject"><label>Reviewer
<input name="reviewer" required></label><label>Reason
<input name="note" size="60" required></label><button>Reject</button></form>
{% elif p.status == 'NO_ACTION' %}<form method="post" action="/proposals/{{p.id}}/reopen">
<label>Reviewer <input name="reviewer" required></label>
<label>Reason for reopening <input name="note" size="60" required></label>
<button>Send to review</button></form>{% endif %}{% endblock %}""",
"rules": """{% extends "base" %}{% block body %}<h2>Rule history</h2><table><tr>
<th>Rule</th><th>Jurisdiction</th><th>Amount</th><th>Effective from</th><th>Version</th>
<th>Status</th><th>Supersedes</th><th>Approved</th><th>Source</th></tr>{% for r in rows %}<tr>
<td>{{r.id}}</td><td>{{r.jurisdiction}}</td><td>{{r.amount}} {{r.currency}}/{{r.unit}}</td>
<td>{{r.effective_from}}</td><td>v{{r.version}}</td><td>{{r.status}}</td><td>{{r.supersedes_id or
''}}</td><td>{{r.approved_by}} {{r.approved_at}}</td><td><a href="/proposals/{{r.proposal_id}}">
proposal {{r.proposal_id}}</a></td></tr>{% endfor %}</table>{% endblock %}""",
"results": """{% extends "base" %}{% block body %}<h2>Results for {{on}}</h2>
<form><label>Evaluation date <select name="on">{% for d in dates %}
<option {% if d==on %}selected{% endif %}>{{d}}</option>{% endfor %}</select></label>
<button>Show results</button></form><p class="export-links">
<a href="/results.csv?on={{on}}">Download CSV</a>
<a href="/results.json?on={{on}}">View JSON</a></p><dl>{% for label, total in summary.items() %}
<dt>{{label|replace("_", " ")|capitalize}}</dt><dd>{{total}}</dd>{% endfor %}</dl>
<table><tr><th>Employee</th>
<th>Decision</th><th>Wage</th><th>Minimum</th><th>Controlling</th><th>Shortfall/h</th>
<th>Weekly</th><th>Trace</th></tr>{% for r in rows %}<tr><td>{{r.employee_id}}<br><small>
{{r.work_jurisdiction}}</small></td><td class="{{r.decision}}">{{r.decision}}</td><td>
{{r.actual_hourly_wage or ''}}</td><td>{{r.controlling_minimum_wage or ''}}</td><td>
{{r.controlling_rule_version or ''}}</td><td>{{r.hourly_shortfall or ''}}</td><td>
{{r.estimated_weekly_underpayment or ''}}</td><td><details><summary>View trace</summary>
<small>{{r.trace|join(' | ')}}</small></details></td></tr>
{% endfor %}</table>{% endblock %}""",
"flags": """{% extends "base" %}{% block body %}<h2>Underpayment flags</h2><table><tr><th>#</th>
<th>Employee</th><th>Status</th><th>Rule</th><th>Shortfall/h</th><th>Opened</th><th>Closed</th>
</tr>{% for f in rows %}<tr><td>{{f.id}}</td><td>{{f.employee_id}}</td><td>{{f.status}}</td><td>
{{f.rule_version_id}}</td><td>{{f.hourly_shortfall}}</td><td>{{f.opened_at}}</td><td>
{{f.closed_at or ''}} {{f.close_reason or ''}}</td></tr>{% endfor %}</table>{% endblock %}""",
"audit": """{% extends "base" %}{% block body %}<h2>Audit log</h2>
<p>Showing the latest 500 events.</p><table><tr>
<th>#</th><th>At</th><th>Actor</th><th>Event</th><th>Entity</th><th>Detail</th></tr>
{% for a in rows %}<tr><td>{{a.id}}</td><td>{{a.at}}</td><td>{{a.actor}}</td><td>{{a.event}}</td>
<td>{{a.entity}} {{a.entity_id}}</td><td><details><summary>View event details</summary>
<small>{{a.detail_json}}</small></details></td></tr>{% endfor %}
</table>{% endblock %}""",
}

env = Environment(loader=DictLoader(T), autoescape=select_autoescape(default=True))
app = FastAPI(title="AWC · Atlas Wedge Compilance")


def _conn():
    return db.connect()


def page(name: str, **ctx) -> HTMLResponse:
    return HTMLResponse(env.get_template(name).render(**ctx))


def _fixtures() -> list[str]:
    return sorted(str(p.relative_to(config.FIXTURE_DIR))
                  for p in config.FIXTURE_DIR.rglob("*.html"))


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    conn = _conn()
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in (
        "snapshots", "proposals", "rule_versions", "employees", "evaluations",
        "underpayment_flags", "audit_events")}
    return page("index", health=source_health(conn), fixtures=_fixtures(),
                today=date.today().isoformat(), counts=counts)


@app.post("/monitor")
def monitor_live() -> RedirectResponse:
    conn = _conn()
    for src in config.SOURCES.values():
        run_source(conn, src, actor="ui")
    return RedirectResponse("/proposals?status=REVIEW_REQUIRED", status_code=303)


@app.post("/monitor/replay")
def monitor_replay(fixture: str = Form(...)) -> RedirectResponse:
    if fixture not in _fixtures():
        raise HTTPException(400, "unknown fixture")
    sid = "afwa" if "federal" in fixture else "bdl"
    html = (config.FIXTURE_DIR / fixture).read_text(encoding="utf-8")
    run_source(_conn(), config.SOURCES[sid], html, origin="replay", actor="ui")
    return RedirectResponse("/proposals?status=REVIEW_REQUIRED", status_code=303)


@app.get("/proposals", response_class=HTMLResponse)
def proposals(status: str | None = None) -> HTMLResponse:
    conn = _conn()
    sql, args = "SELECT * FROM proposals", ()
    if status:
        sql, args = sql + " WHERE status=?", (status,)
    rows = [dict(r) | {"warnings": json.loads(r["warnings_json"])}
            for r in conn.execute(sql + " ORDER BY id DESC", args)]
    return page("proposals", rows=rows, statuses=["REVIEW_REQUIRED", "NO_ACTION", "APPROVED",
                                                  "REJECTED"])


@app.get("/proposals/{pid}", response_class=HTMLResponse)
def proposal(pid: int) -> HTMLResponse:
    conn = _conn()
    p = conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    if p is None:
        raise HTTPException(404)
    snap = conn.execute("SELECT * FROM snapshots WHERE id=?", (p["snapshot_id"],)).fetchone()
    diff = conn.execute("SELECT diff FROM item_changes WHERE snapshot_id=? AND item_key=?",
                        (p["snapshot_id"], p["item_key"])).fetchone()
    fields = ["item_key", "classification", "jurisdiction", "amount", "currency", "unit",
              "effective_from", "published_on", "source_url", "created_at", "decided_by",
              "decided_at", "decision_note", "rule_version_id"]
    return page("proposal", p=p, snap=snap, diff=diff["diff"] if diff else None, fields=fields,
                reasons=json.loads(p["reasons_json"]), warnings=json.loads(p["warnings_json"]))


def _review(action, pid: int, reviewer: str, note: str) -> RedirectResponse:
    try:
        action(_conn(), pid, reviewer, note)
    except ReviewError as exc:
        raise HTTPException(409, str(exc)) from exc
    return RedirectResponse(f"/proposals/{pid}", status_code=303)


@app.post("/proposals/{pid}/approve")
def do_approve(pid: int, reviewer: str = Form(...), note: str = Form("")) -> RedirectResponse:
    resp = _review(approve, pid, reviewer, note)
    process_due(_conn(), date.today(), actor="ui")
    return resp


@app.post("/proposals/{pid}/reject")
def do_reject(pid: int, reviewer: str = Form(...), note: str = Form(...)) -> RedirectResponse:
    return _review(reject, pid, reviewer, note)


@app.post("/proposals/{pid}/reopen")
def do_reopen(pid: int, reviewer: str = Form(...), note: str = Form(...)) -> RedirectResponse:
    return _review(reopen, pid, reviewer, note)


@app.get("/snapshots/{sid}", response_class=PlainTextResponse)
def snapshot(sid: int) -> PlainTextResponse:
    row = _conn().execute("SELECT path FROM snapshots WHERE id=?", (sid,)).fetchone()
    if row is None:
        raise HTTPException(404)
    return PlainTextResponse(Path(row["path"]).read_text(encoding="utf-8"))


@app.get("/rules", response_class=HTMLResponse)
def rules() -> HTMLResponse:
    rows = _conn().execute("SELECT * FROM rule_versions ORDER BY jurisdiction, effective_from,"
                           " version").fetchall()
    return page("rules", rows=rows)


@app.post("/evaluate")
def do_evaluate(on: str = Form(...)) -> RedirectResponse:
    run(_conn(), date.fromisoformat(on), "ui")
    return RedirectResponse(f"/results?on={on}", status_code=303)


@app.post("/tick")
def do_tick(on: str = Form(...)) -> RedirectResponse:
    process_due(_conn(), date.fromisoformat(on), actor="ui")
    return RedirectResponse(f"/results?on={on}", status_code=303)


def _dates() -> list[str]:
    return [r[0] for r in _conn().execute(
        "SELECT DISTINCT eval_date FROM evaluation_runs ORDER BY eval_date")]


@app.get("/results", response_class=HTMLResponse)
def results(on: str | None = None) -> HTMLResponse:
    dates = _dates()
    on = on or (dates[-1] if dates else date.today().isoformat())
    rows = latest_results(_conn(), date.fromisoformat(on))
    summary: dict[str, int] = {}
    for r in rows:
        summary[r["decision"]] = summary.get(r["decision"], 0) + 1
    return page("results", rows=rows, on=on, dates=dates, summary=summary)


@app.get("/results.json")
def results_json(on: str) -> Response:
    return Response(json.dumps(latest_results(_conn(), date.fromisoformat(on)), indent=2),
                    media_type="application/json")


@app.get("/results.csv")
def results_csv(on: str) -> Response:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    w.writeheader()
    for r in latest_results(_conn(), date.fromisoformat(on)):
        w.writerow(r | {"candidate_rules": json.dumps(r["candidate_rules"]),
                        "explanation": " | ".join(r["trace"])})
    return Response(buf.getvalue(), media_type="text/csv", headers={
        "content-disposition": f"attachment; filename=results_{on}.csv"})


@app.get("/flags", response_class=HTMLResponse)
def flags() -> HTMLResponse:
    return page("flags", rows=_conn().execute(
        "SELECT * FROM underpayment_flags ORDER BY id DESC").fetchall())


@app.get("/audit", response_class=HTMLResponse)
def audit_log(request: Request) -> HTMLResponse:
    return page("audit", rows=_conn().execute(
        "SELECT * FROM audit_events ORDER BY id DESC LIMIT 500").fetchall())
