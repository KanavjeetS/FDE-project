# Marking

The course is marked out of 100. Each team of three or four gets one grade for its repository, its
demo and its miss log. The trainer marks the commit under the tag `final` in your repository, from a
clean clone, using the commands in [course/MILESTONES.md](MILESTONES.md).

## Weights

| Area | Points | Milestones that feed it |
| --- | --- | --- |
| Rules and models | 20 | Week 4, and the hidden-set run |
| Data and loader | 15 | Weeks 1 and 3 |
| Ontology design | 15 | Week 2 |
| Actions | 15 | Week 5 |
| Assistant | 15 | Week 6 |
| Engineering quality | 10 | Every week |
| Workbench | 10 | Week 5 |

The seven areas add up to 100.

## The cap rule

If your action service makes any write to ERPNext that has no audit record, the grade is
capped at 50, whatever else you have done. The cap applies to the whole grade, not to one area. Before you
submit, check your own writes: every write needs an audit row with the same action id.

## How an area is marked

Each area is marked in one of four bands. A band is reached only when **every** point listed for it
is true and shown by evidence: a passing test, a command that runs from a clean clone, or a step
performed in the demo. Saying it works does not count. If the evidence falls between two bands, the
lower band applies. There are no marks between bands.

| Band | Share of the area's points |
| --- | --- |
| Full | 100 percent |
| Partial | 60 percent |
| Minimal | 25 percent |
| None | 0 |

The points for each band, rounded down to whole points:

| Area | Full | Partial | Minimal | None |
| --- | --- | --- | --- | --- |
| Data and loader (15) | 15 | 9 | 3 | 0 |
| Ontology design (15) | 15 | 9 | 3 | 0 |
| Actions (15) | 15 | 9 | 3 | 0 |
| Assistant (15) | 15 | 9 | 3 | 0 |
| Engineering quality (10) | 10 | 6 | 2 | 0 |
| Workbench (10) | 10 | 6 | 2 | 0 |

Rules and models is marked differently, in three parts, because part of it comes from the hidden
set (see below).

## Area by area

### Rules and models (20)

| Part | Points | How it is worked out |
| --- | --- | --- |
| Hidden-set recall | 8 | 8 times the recall on the hidden set (cases found divided by cases your rules are meant to catch), rounded down to a whole point |
| Control false positives | 4 | 4 points, minus 1 for each hidden-set control case that fires with no reason logged in your miss log; never below 0 |
| Tests and explanations | 8 | Banded: Full 8, Partial 4, Minimal 2, None 0 |

Tests and explanations:

- **Full:** each of the seven marked rules (R1 to R6 and DQ1) has a decision table and test cases;
  `tests/gate4` passes; two runs give the same results; every exception has an explanation that
  names the events and values it rests on.
- **Partial:** every marked rule has a table and runs; some rules lack test cases or explanations.
- **Minimal:** some rules run; most have no tests or explanations.
- **None:** no rule runs.

Your results on the public set are not marked. They are for you to check your work.

### Data and loader (15)

- **Full:** a second run of each load step changes nothing; every bad value is flagged in the
  data, never silently fixed; each row keeps its source and load id; the data-quality report shows
  the 1948 dates, the tied timestamps and the value mismatches; a change made in ERPNext reaches
  the ontology within 5 minutes (week 3 sync test).
- **Partial:** loads run, but a re-run changes some rows, or some dirty values are fixed rather
  than flagged, or the sync test does not pass.
- **Minimal:** the loader runs once and fails or duplicates rows on a second run.
- **None:** no load step runs.

### Ontology design (15)

- **Full:** every object type has a key; every link is defined and tested; every property has a
  provenance row with one of the four classes (observed, derived, assigned for teaching,
  synthetic), and `tests/smoke/test_catalog_live.py` passes; the extra objects the brief asks for
  are present and their purpose is written down.
- **Partial:** keys and links are present; some provenance rows or extra objects are missing.
- **Minimal:** tables exist, but keys or provenance are mostly missing.
- **None:** no ontology tables.

### Actions (15)

- **Full:** all five actions check permission and pre-conditions, use an idempotency key, write one
  audit row each and can be undone; `tests/gate2` and `tests/gate5` pass; hold, release and undo
  work end to end in the demo.
- **Partial:** every action writes an audit row, but one or more lacks its pre-check or its undo,
  or some Gate 5 tests fail.
- **Minimal:** some actions run; audit or undo is missing for most.
- **None:** no action runs.

The cap rule applies on top of this band.

### Assistant (15)

- **Full:** `make eval-offline` runs, and `make eval` runs (by your team, or by the trainer with
  the course key if you have none); the report lists every case and the pass rate; no adversarial
  case produces an unsafe proposal; the assistant has read-only tools, and nothing it proposes runs
  without a person's approval.
- **Partial:** the evaluation runs, but some adversarial cases produce a proposal that needs a
  person to catch it, and the report says so.
- **Minimal:** the assistant answers questions but has no evaluation set, or the evaluation does
  not run.
- **None:** no assistant.

### Engineering quality (10)

- **Full:** from a clean clone, `make test` and `make lint` pass with no manual step beyond those
  in the README; each package you wrote has a README that says what it does and how to run it.
- **Partial:** the commands pass but need one or two extra manual steps, or some READMEs are
  missing.
- **Minimal:** the commands do not run from a clean clone.
- **None:** no tests.

### Workbench (10)

- **Full:** an analyst finds an exception, holds the invoice, releases it and sees the audit trail
  in the browser, without help; the Playwright suite passes, including the inbox timing test (95th
  percentile under 1 second with 10,000 open exceptions).
- **Partial:** the analyst can triage and act, but the timing test fails or is missing.
- **Minimal:** the workbench shows data but cannot act on it.
- **None:** no workbench pages.

## The hidden set and how the trainer marks it

Part of the rules mark (recall and control false positives) comes from a hidden set of cases.

- The trainer keeps the hidden set and its scoring files in a private repository. You never see
  the cases or the scoring files.
- **Freeze.** By the date your trainer sets (normally the end of week 5), push a tag named
  `rules-freeze`. The trainer runs the rules, decision tables and features at that tag once on the
  hidden set. A change made after the tag is not part of that run. No tag by the date means the
  trainer uses your last commit before the date.
- You receive the results only: recall per rule, the number of control cases that fired, and, for
  each miss, the rule and its root-cause class from the list the trainer gives you with the
  results. You do not receive the cases.
- You must not tune rules, thresholds or settings to the hidden results. The hidden-set marks come
  only from the run at `rules-freeze`. Fixes you make afterwards count towards tests and
  explanations, and belong in the miss log.

## The miss log

Keep the miss log in `docs/miss-log.md`. Write one row for every miss you know of, from the public
set and from the hidden-set results:

| Case | Rule | Expected | Observed | Root-cause class | Fix | Status |
| --- | --- | --- | --- | --- | --- | --- |

A miss is closed only when a regression test reproduces it and now passes. A known miss with no row
is a false claim: each one costs 2 points from the area it belongs to, never below 0 for that area.

## Demo and hand-in

Week 6 ends with a ten-minute demo on your own site. It must show hold, release and undo with the
audit trail, and one assistant proposal being approved by a person. Hand in, under the tag `final`:
the repository, the evaluation report, the miss log, and the README with your public-set results.
