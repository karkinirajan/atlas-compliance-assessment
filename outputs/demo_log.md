# Atlas demo run

- imported employees: {'added': 48, 'changed': 0, 'unchanged': 0}

## Day 1: real pages saved 2026-12-11
- monitor afwa <- federal_2026-12-11.html: NEW_SNAPSHOT, 4 item changes, 4 new proposals
- monitor bdl <- bellwether_2026-12-11.html: NEW_SNAPSHOT, 5 item changes, 5 new proposals
- evaluate 2026-12-11: {'INSUFFICIENT_DATA': 46, 'NOT_APPLICABLE': 2}
- APPROVED proposal 1 -> rule 1: AS-FED 13.39 from 2026-12-11 v1
  - re-evaluated 2026-12-11 ({'NON_COMPLIANT': 26, 'NOT_APPLICABLE': 2, 'COMPLIANT': 10, 'INSUFFICIENT_DATA': 10})
- APPROVED proposal 5 -> rule 2: AS-BW 17.20 from 2026-12-11 v1
  - re-evaluated 2026-12-11 ({'COMPLIANT': 6, 'NON_COMPLIANT': 17, 'NOT_APPLICABLE': 1})
- APPROVED proposal 4 -> rule 3: AS-FED 13.25 from 2027-01-01 v1
- APPROVED proposal 8 -> rule 4: AS-BW 17.50 from 2027-01-01 v1

## Day 2: SIMULATED pages for 2026-12-12
- monitor afwa <- federal_2026-12-12_SIMULATED.html: NEW_SNAPSHOT, 4 item changes, 3 new proposals
- monitor bdl <- bellwether_2026-12-12_SIMULATED.html: NEW_SNAPSHOT, 4 item changes, 3 new proposals
- evaluate 2026-12-12: {'NON_COMPLIANT': 31, 'COMPLIANT': 16, 'NOT_APPLICABLE': 1}
- REJECTED proposal 12 (hostile notice)
- APPROVED proposal 10 -> rule 5: AS-FED 13.41 from 2026-12-12 v1
  - re-evaluated 2026-12-12 ({'NON_COMPLIANT': 31, 'COMPLIANT': 16, 'NOT_APPLICABLE': 1})
- APPROVED proposal 13 -> rule 6: AS-BW 17.24 from 2026-12-12 v1
  - re-evaluated 2026-12-12 ({'COMPLIANT': 6, 'NON_COMPLIANT': 17, 'NOT_APPLICABLE': 1})
- APPROVED proposal 14 -> rule 7: AS-BW 17.65 from 2027-01-01 v2
- APPROVED proposal 15 -> rule 8: AS-BW 17.30 from 2026-12-11 v2
  - re-evaluated 2026-12-11 ({'COMPLIANT': 6, 'NON_COMPLIANT': 17, 'NOT_APPLICABLE': 1})
  - re-evaluated 2026-12-12 ({'COMPLIANT': 6, 'NON_COMPLIANT': 17, 'NOT_APPLICABLE': 1})

## Idempotency and failure handling
- monitor afwa <- federal_2026-12-12_SIMULATED.html: UNCHANGED, 0 item changes, 0 new proposals
- monitor afwa <- federal_BROKEN_LAYOUT_SIMULATED.html: PARSE_FAILED, 0 item changes, 0 new proposals (rate card (aside.rate-card) not found)

## A future-effective rule comes into force
- re-evaluated 2027-01-01 ({'NON_COMPLIANT': 33, 'COMPLIANT': 15})
- re-evaluated 2027-01-01 ({'NON_COMPLIANT': 19, 'COMPLIANT': 5})

## Flags
{"OPEN": 33}
