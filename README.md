# AWC | Atlas Wedge Compilance

Atlas checks employee pay against the approved minimum wage for a given date. A reviewer can trace a shortfall back to the rate, the approval and the saved publication. When a publisher corrects a rate, Atlas keeps the earlier result and checks affected employees again.

This is my submission for Niural’s AI Product Operator, Compliance assessment. To review the workflow without installing anything, start with [the demo run](outputs/demo_log.md), then open [the employee results](outputs/results_2026-12-11.csv). The [research memo](docs/MEMO.md) explains how I interpreted the sources and where the prototype needs human judgment.

## Quick start

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/) (plain `pip` works too).

```bash
uv venv && uv pip install -e '.[dev]'
source .venv/bin/activate

pytest                       # 26 tests
atlas demo                   # full loop on saved snapshots, writes ./outputs
ATLAS_DB_PATH=var/demo.db atlas serve   # browse the demo run at http://127.0.0.1:8000
```

To review a publication from either fictional wage authority:

```bash
atlas init
atlas import-employees                 # data/source/employees.csv, personal fields dropped
atlas monitor                          # fetch both sources now
atlas proposals                        # what needs review, with warnings
atlas approve <id> --by "Your Name" --note "checked against the page" --as-of 2026-12-11
atlas evaluate --date 2026-12-11       # writes outputs/results_<date>.json and .csv
atlas tick --date 2027-01-01           # run re-evaluations that have become due
atlas export --date 2026-12-11         # registry, proposals, flags, audit log as JSON
atlas serve                            # the same review steps in a browser
```

Run `atlas monitor` on a schedule (cron or a systemd timer) to keep watching. The polling interval is configuration; nothing depends on when the sites say they publish.

## The loop

```
fetch (httpx, retries, host check)
  -> snapshot (sha256, raw HTML kept on disk, identical page = no-op)
  -> parse (rate card + notices; layout change = PARSE_FAILED alert)
  -> diff against the previous good snapshot (ADDED / CHANGED / REMOVED per item)
  -> classify (rule, proposal, correction, duplicate, informational, ...)
  -> proposal  DISCOVERED -> REVIEW_REQUIRED | NO_ACTION
  -> human     REVIEW_REQUIRED -> APPROVED | REJECTED   (NO_ACTION can be reopened)
  -> rule version (append-only, per jurisdiction and effective date)
  -> pending re-evaluation, due on the rule's effective date
  -> deterministic evaluation of affected employees
  -> underpayment flag (one open flag per employee) + audit event at every step
```

| Module | Job |
|---|---|
| `config.py` | Sources, the one jurisdiction each is authoritative for, paths |
| `monitor.py` | Fetch, snapshot, diff, proposal creation, source health |
| `parse.py` | HTML to structured items; reports a layout it cannot read |
| `classify.py` | Deterministic classification, grounding and injection checks |
| `registry.py` | Approve, reject, reopen; effective-dated, versioned rules |
| `employees.py` | Import with data minimisation |
| `engine.py` | The compliance decision: pure function, no I/O, no LLM |
| `evaluate.py` | Runs, history, affected-employee selection, flags, due re-evaluations |
| `web.py` | Review UI (server-rendered, autoescaped, no JavaScript) |
| `demo.py` | Replays saved snapshots end to end |

Storage is SQLite so a reviewer can run it with no setup. Atlas keeps earlier evaluations and rule versions. It records changes to proposals and flags in the audit log.

## Decisions and money

Decision states: `COMPLIANT`, `NON_COMPLIANT`, `INSUFFICIENT_DATA`, `REVIEW_REQUIRED`, plus `NOT_APPLICABLE` for employees who are not yet employed, inactive or not covered on the evaluation date.

- **Threshold.** A wage equal to the minimum is compliant (`wage >= minimum`).
- **Precision.** Comparisons use exact decimals. A salaried employee's hourly equivalent is `salary / (scheduled hours x 52)` and is never rounded before the comparison, so rounding cannot turn an underpayment into a pass.
- **Rounding.** Wages and minimums are reported to 0.01 AST, half up. Shortfalls (hourly and weekly) are rounded up to the next 0.01 AST, so money owed is never understated.
- **Weekly underpayment.** Exact hourly shortfall times scheduled weekly hours.
- **Precedence.** For an employee working in Bellwether, both the federal and the state rule are candidates and the higher one controls (Bellwether notice BDL-2026-0121). Federal Territory employees only have the federal rule.
- **Abstention.**
  - Missing or unreadable pay data, an unknown work location, a non-AST currency or no approved federal rule gives `INSUFFICIENT_DATA`.
  - A Bellwether employee with no approved state rule is `NON_COMPLIANT` if they are below the federal minimum, because that much is certain whatever the state rate is. Otherwise they are `INSUFFICIENT_DATA`.
  - A proposal still awaiting review that would turn a pass into an underpayment withholds the pass (`REVIEW_REQUIRED`).
  - A pending proposal that would lower the minimum never clears a flag until a human approves it. An unreviewed or hostile notice therefore cannot make anyone look compliant.

Each result carries the employee ID, evaluation date, work jurisdiction, actual hourly wage and currency, the candidate rules, the controlling amount, jurisdiction and rule version, the decision, the shortfalls, the source URL and evidence text, a step-by-step trace and a timestamp.

## Outputs in this repository

`outputs/` is produced by `atlas demo`:

- `results_2026-12-11.json` / `.csv`, `results_2026-12-12.*`, `results_2027-01-01.*`: compliance results for all 48 employees on each date.
- `rule_registry.json`: every rule version, including superseded ones.
- `proposals.json`: every proposal with its classification, warnings and decision.
- `snapshots.json`, `source_checks.json`, `item_changes.json`: what was fetched, when, and what changed.
- `underpayment_flags.json`, `audit_log.json`: flags and the full event trail.
- `demo_log.md`: a readable account of the run.

## What is real and what is simulated

- `data/snapshots/federal_2026-12-11.html` and `bellwether_2026-12-11.html` are the pages the two sites served on 2026-12-11. They were captured through a scraping service, because this build environment could not reach the sites directly. The monitor's own `httpx` fetcher is covered by tests with a mocked transport; run `atlas monitor` on your machine to exercise it live.
- `data/snapshots/replay/*_SIMULATED.html` are day-2 pages generated by `scripts/make_replay_fixtures.py` from the real ones. Every edit is listed in that script: a daily rate move, a duplicate republication, a hostile notice with injected instructions, a future correction, a retroactive correction and a broken layout.
- `data/source/employees.csv` contains the supplied synthetic records with only the columns used in evaluation.
- Approvals in the demo are made by a reviewer named `demo-reviewer`.

## Known limitations

- **Two layouts only.** The parser is written against the two sites' current layouts. A new source needs its own parser and a configured jurisdiction. A layout change stops ingestion for that source and raises an alert; it does not silently produce nothing.
- **Remote work.** The Bellwether interpretive bulletin (BDL-2026-0108) ties the state rate to hours physically worked in Bellwether. The employee file only has a work location. Where home and work state differ and the answer would depend on it, the result asks for review.
- **Removed items.** A notice that disappears from a page is recorded and audited but does not revoke an approved rule. That needs a human.
- **No authentication.** The UI takes a reviewer name as typed. A real deployment would put approvals behind SSO with roles, and require two-person approval for retroactive corrections.
- **No LLM by default.** Classification is deterministic heuristics. An LLM classifier would sit behind the same contract: its output is a proposal, every extracted value must appear verbatim in the source text, and a disagreement with the heuristics sends the item to review.
