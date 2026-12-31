# QA Report - Reading list

- **Scenario:** `stuck`  |  **Architecture:** `hierarchy`
- **Outcome:** ACCEPTED  |  story v2  |  5/5 criteria verified  |  1 deferred
- **Original request:** Let logged-in users save articles to a reading list, view their list (newest first), remove items, never store duplicates, and update instantly on all their devices.

## Acceptance criteria

| ID | Criterion | Status | Evidence (check -> result) |
|---|---|---|---|
| AC1 | A logged-in user can save an article (URL plus optional title) to their reading list. | VERIFIED | `db.columns` pass, `be.add` pass, `be.validation` pass, `fe.api_add` pass |
| AC2 | Saving the same URL twice never creates a duplicate entry. | VERIFIED | `db.unique` pass, `be.dedupe` pass |
| AC3 | The reading list is shown newest first. | VERIFIED | `be.order` pass |
| AC4 | A user can remove an item from their list, and only their own items. | VERIFIED | `be.remove` pass, `be.isolation` pass, `fe.remove` pass |
| AC5 | The page shows the list with a save form and a remove button on every item. | VERIFIED | `fe.structure` pass |
| AC6 | Changes to the list appear instantly on all of the user's open devices without a refresh. | DEFERRED by PM | Deferred after escalation: v1-be-api failed after 3 attempts (be.realtime) |

## Task history (every attempt, in order)

### `v2-db-schema` (db) - final status: **passed**, 1 attempt(s), 0 retries

| Attempt | Verdict | Failed checks | QA feedback |
|---|---|---|---|
| 1 | PASS | - | - |

### `v2-be-api` (be) - final status: **passed**, 1 attempt(s), 0 retries

| Attempt | Verdict | Failed checks | QA feedback |
|---|---|---|---|
| 1 | PASS | - | - |

### `v2-fe-ui` (fe) - final status: **passed**, 1 attempt(s), 0 retries

| Attempt | Verdict | Failed checks | QA feedback |
|---|---|---|---|
| 1 | PASS | - | - |

## Tasks from superseded story versions

- `v1-db-schema`: passed after 1 attempt(s)
- `v1-be-api`: exhausted after 3 attempt(s)
- `v1-fe-ui`: passed after 1 attempt(s)

## Escalations

- **retries_exhausted** (tech_lead -> pm, story v1): v1-be-api failed after 3 attempts (be.realtime)
  - evidence: `v1-be-api` 3 attempts; failed `be.realtime` (module has no subscribe(user_id) function)

## Loop guards fired

- t=5.333s tech_lead: loop guard: v1-be-api exhausted 2/2 retries

## Run metrics

```
  outcome           ACCEPTED  (5/5 criteria verified, 1 deferred, story v2)
  LLM calls         18  (coordination 7, execution 8, qa 3)
  tokens            18,940  (in 12,042 / out 6,898)  [estimated]
  cost              $0.1396  (illustrative list price)
  coordination tax  27% of tokens spent by PM / Tech Lead / Supervisor
  prompt size       max 1,485  mean 669 tokens
  parallelism       peak 3 concurrent calls, LLM-time speedup x1.23
  control flow      2 retries, 1 escalations (1 to another agent), 1 rewrites, 1 guards fired
  wall clock        8.04s
```

## Limits of this QA

- DB: DDL executed in SQLite and introspected. BE: black-box harness executed in a subprocess against the DB agent's schema. FE: static contract checks plus `node --check` when Node is installed - the page is **not** rendered in a browser.
- Generated code is executed locally with a timeout but without OS-level sandboxing.
