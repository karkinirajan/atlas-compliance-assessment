# Research memo: reading the Asterian wage sources

Pages read: both sites as served on 2026-12-11 (saved in `data/snapshots/`).

## 1. What the sources publish

Each site has two kinds of content.

**A rate card.** The federal site's card is "Current general rate". The Bellwether card is labelled "State minimum wage" plus the date.
- Each card gives one amount, "AST per hour", an Effective date, a coverage line ("Covered, nonexempt employees") and a Rule ID (`AFWA-MW-2026.1`, `BDL-MW-2026.1`).
- The federal card also gives a source version (`2026.12.11.1`).
- On 2026-12-11 the federal card said 13.39 and the Bellwether card said 17.20, both effective that day.
- The federal card notes the rate is "sourced from the Asteria 2026 daily wage database, keyed to today's date", and Bellwether labels its effective date "(daily rate)". So the rate is expected to move day to day.

**A notice list.** Each notice has a kind, a publication date, an ID, a title, one paragraph and a details block (jurisdiction, publication status, source version).

| Notice | Kind | What it says | Atlas treatment |
|---|---|---|---|
| AFWA-2026-0042 | Final notice | Federal rate "will increase to 13.25 AST per hour effective January 1, 2027" | Future-effective rule candidate. Flagged `DIRECTION_MISMATCH` |
| AFWA-2026-0038 | Correction | Coverage threshold 24 to 25 employees; "wage rate is unchanged" | `NON_WAGE_CORRECTION`, no action |
| AFWA-2026-0031 | Proposed rule | "not effective law and must not be used as an approved wage rule" | `PROPOSAL_NOT_EFFECTIVE`, no action |
| BDL-2026-0121 | Precedence ruling | Higher state rate controls for covered work in Bellwether | Basis of the higher-of rule, no rule created |
| BDL-2026-0117 | Final wage order | Bellwether 17.50 from 2027-01-01 | Future-effective rule candidate |
| BDL-2026-0108 | Interpretive bulletin | State rate follows hours physically worked in Bellwether, including remote | Scope note, see limitations |
| BDL-2026-0099 | News release | New claim portal; "does not change a wage rate" | `INFORMATIONAL`, no action |

**Federal rate discrepancy.** AFWA-2026-0042 says the federal rate will "increase" to 13.25 on 2027-01-01, but the daily rate on 2026-12-11 is already 13.39. Either the daily rate is a different measure, or the notice is stale, or 2027 is in fact a decrease. The reviewer decides whether to approve the published amount.
- It proposes the notice like any other.
- It attaches a `DIRECTION_MISMATCH` warning.
- It leaves the call to the reviewer.

In the demo the reviewer approves it with a note. From 2027-01-01, federal-only employees are therefore checked against 13.25, unless a later daily rate card is approved.

## 2. How Atlas decides a source is authoritative

- **Source authority.** Each source is configured with one URL, one host and the one jurisdiction it speaks for. A page never decides its own authority.
- **Fetching.** A fetch that ends on any other host, for example after a redirect, fails. So do a non-HTML response and an implausibly small page.
- **Values about other jurisdictions.** The federal page quotes the state rate, and the Bellwether page quotes the federal rate.
  - Those values are parsed, but only as non-authoritative cross-checks.
  - If they disagree with what the authoritative source published for the same date, the snapshot gets a `CROSS_SOURCE_MISMATCH` audit event.
  - They never become rules.
- **Jurisdiction labels.** A notice whose details name a different jurisdiction from its source gets a `JURISDICTION_MISMATCH` warning.

## 3. Telling a real rule change from a page edit

- **Whole-page hash.** An identical page is a no-op.
- **Per-item diff.** Each rate card and notice has a stable identity: rate card = rule ID plus effective date; notice = notice ID. Each also has a content hash. Only added or changed items are classified. A "Last updated" timestamp change produces no proposal.
- **The notice kind and status do most of the work.** Proposals, open comment periods, news releases, corrections that say the rate is unchanged, precedence rulings and interpretive bulletins are recorded with `NO_ACTION` and a reason. An operator can reopen any of them.
- **Grounding.** A rule candidate needs exactly one amount in AST per hour and exactly one effective date, and both must appear verbatim in the source text. Two amounts or no date gives `AMBIGUOUS_RATE` and review.
- **Duplicates and corrections.**
  - A notice with the same jurisdiction, amount and effective date as a pending proposal is `DUPLICATE_PUBLICATION`.
  - One that matches an active rule is `DUPLICATE_OF_ACTIVE_RULE`.
  - A different amount for a date that already has an active rule is `CORRECTION_OF_ACTIVE_RULE`. Approving it writes version 2 and supersedes version 1.
- **Plausibility.** A move of more than 25% from the latest known rate is flagged `OUTLIER`. Wording that contradicts the number is flagged `DIRECTION_MISMATCH`.

## 4. What AI may decide, and what stays deterministic

AI is allowed to *propose*:
- whether an item is relevant;
- which fields it states;
- a summary for the reviewer.

It must stay behind the same contract as the heuristic classifier:
- its output is a proposal;
- every extracted value must be found verbatim in the snapshot;
- any disagreement with the heuristic classification sends the item to review.

Deterministic, and never delegated:
- activating a rule (a named human only);
- choosing the controlling rule;
- the arithmetic;
- the compliance decision;
- flag management.

The engine (`engine.py`) is a pure function, so the same inputs give the same output. The audit log holds every input it used: the employee's input hash, the rule version IDs and the ruleset hash.

## 5. Federal and state overlap

- For Bellwether employees, both rules in force on the evaluation date are candidates. The higher amount controls, per BDL-2026-0121's "requirement that provides greater protection". On a tie the state rule is named as controlling, because it is the more specific one.
- If the state rule is missing, Atlas still flags a shortfall against the federal rate, because a state rule can only add protection. It will not pass the employee.
- Federal Territory employees only have the federal rule.

## 6. Effective dates, corrections and retroactive changes

- **Effective dating.** A rule version applies from its effective date until a later-dated active version for the same jurisdiction takes over. History stays queryable for any date.
- **Future-effective rules.** They are approved like any other. A re-evaluation is queued for the effective date, and `atlas tick --date` (or the daily scheduler) runs it when that date arrives. They are never applied early.
- **Corrections.** A correction for a date that already has an active rule creates a new version and marks the old one `SUPERSEDED`. The earlier amount and its approval remain available. If the superseded rule had a queued re-evaluation that had not run yet, that is skipped, because the correction carries its own.
- **Retroactive corrections.** When the effective date is in the past, every earlier evaluation date on or after it is re-evaluated, as well as today. The demo shows this with Bellwether's 17.20 corrected to 17.30 for 2026-12-11.
- **Past re-runs.** An older result cannot update an open flag with a newer evaluation date. If the newer flag has already been resolved, the older result can open another flag.

## 7. Who is re-evaluated after a change

- A federal rule affects every employee.
- A state rule affects employees whose work location is in that state.
- Employees with an unknown work location are always included, so they keep surfacing as `INSUFFICIENT_DATA` rather than dropping out.

## 8. No duplicate flags, full history

- Every evaluation run and every result row is stored, never updated.
- **One open flag per employee.**
  - Repeated runs, or a new daily rate, update that open flag: its controlling rule, shortfall and latest evaluation.
  - Each change is written to the audit log.
  - A compliant result on the newest date resolves the flag.
  - An abstention (insufficient data, review) leaves the flag open, because it is not evidence the underpayment was fixed.
- A database constraint enforces one open flag per employee.

## 9. Monitoring the monitor

- **Every check is recorded.** Each fetch attempt is a `source_checks` row: `NEW_SNAPSHOT`, `UNCHANGED`, `FETCH_FAILED` or `PARSE_FAILED`.
- **Stale sources.** `atlas health` and the overview page show any source without a successful check in 26 hours (configurable).
- **Layout changes.** A layout change raises `ParseError` and a `PARSE_FAILED` alert, and creates no proposals. The snapshot is kept so the parser can be fixed against it.
- **Extraction failures.** These come up as `AMBIGUOUS_RATE`, `UNGROUNDED_AMOUNT` or `UNIT_UNCLEAR` warnings on a proposal that needs review.
- **What I would add for production:** alerting on these states, and a daily expected-change check. Both sources publish a dated rate card, so a missing new card by midday is itself a signal.

## 10. Before this touches real payroll

- **Authentication and approvals.**
  - Reviewers sign in, with roles.
  - Two-person approval for retroactive or large changes.
  - Approval SLAs.
- **Better employee data.** Hours worked per location, pay period, and real pay data (tips, piece rates, overtime interact with minimum wage).
- **Legal validation.**
  - Jurisdiction-specific coverage rules: employer size (see AFWA-2026-0038), exemptions, youth and training rates.
  - Legal sign-off on the precedence logic.
- **Production platform.**
  - PostgreSQL with row-level history, encryption at rest, retention policies.
  - Snapshots in object storage with a checksum.
  - A job scheduler with idempotent retries and alerting.
- **Monitoring at scale.** One parser or LLM extraction contract per source, with per-source regression fixtures.
- **Data protection.** Personal data minimisation is already in place. Add access logging for anyone reading results.

## 11. Edge cases and how each is handled

| Case | Behaviour |
|---|---|
| Wage exactly at the minimum | `COMPLIANT` |
| Salaried hourly equivalent 13.3896 against 13.39 | `NON_COMPLIANT`, shortfall reported as 0.01 |
| Start date after the evaluation date (AST-0012, AST-0036 on 2026-12-11) | `NOT_APPLICABLE`, checked again once started |
| Bellwether employee, no state rule yet | Flags a federal shortfall, otherwise `INSUFFICIENT_DATA` |
| Proposed rule, comment period open | Recorded, `NO_ACTION`, never a rule |
| Same notice republished under a new ID | `DUPLICATE_PUBLICATION`, `NO_ACTION` |
| Notice with injected instructions | `INJECTION_SUSPECTED` warning, forced to review, shown escaped |
| Implausible amount (5.00 vs 13.39) | `OUTLIER` warning |
| Page layout changes | `PARSE_FAILED`, alert, no proposals |
| Redirect to another host | Fetch fails, nothing stored |
| Same page fetched twice | `UNCHANGED`, nothing new |
| Correction to a future rule | New version, old one `SUPERSEDED` |
| Retroactive correction | Past evaluation dates re-run, today's flags follow the newest date |
| Unreviewed lower rate | Never clears an underpayment |
