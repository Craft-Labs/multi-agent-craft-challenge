# Hierarchical multi-agent crew (LangGraph POC)

A proof of concept of a **hierarchical** multi-agent system that simulates a software crew:

```
 Level 1 (strategic)   PM  <──────────────►  Tech Lead         requirements, acceptance, escalation handling
                                                 │
 Level 2 (execution)                ┌────────────┼────────────┐    decomposition, contract, retries
                                    ▼            ▼            ▼
                                DB dev        BE dev        FE dev      (run in parallel via Send)
                                    └────────────┼────────────┘
                                                 ▼
                                                QA                      (executes the code, structured pass/fail)
```

Give it a raw feature request; it produces working code (SQL schema, Python backend, HTML/JS page), a **QA report**,
a complete **audit log** and **metrics**. It also contains two **flat-supervisor baselines** so the hierarchy
can be measured against what it is supposed to beat.

| Requirement | Where it lives |
|---|---|
| Nested orchestration levels, shared typed state | [`graphs/strategic.py`](crew/graphs/strategic.py) embeds the compiled [`graphs/execution.py`](crew/graphs/execution.py) as a node; both use [`CrewState`](crew/state.py) |
| Enforced role boundaries | `RunContext.msg()` checks an edge table ([`runtime.py`](crew/runtime.py)); prompts are level-scoped ([`agents/views.py`](crew/agents/views.py)) |
| Parallel fan-out | `Send` in [`graphs/execution.py`](crew/graphs/execution.py) (`fan_out`) |
| QA validation loop + loop guards | [`agents/qa.py`](crew/agents/qa.py), [`agents/lead.py`](crew/agents/lead.py) `make_review` (per-task `retry_count`, hard cap in code), PM rewrite cap, global LLM-call budget, LangGraph recursion limit |
| Upward escalation | `lead_plan` (cannot decompose) and `lead_escalate` (retries exhausted) → `pm_handle_escalation` |
| Auditable state | `audit` channel with run-wide `seq`; `audit.jsonl`, `llm_calls.jsonl` (prompts + responses), `replay` command |
| Metrics / hierarchy vs flat | [`metrics.py`](crew/metrics.py), `bench` command, [`graphs/flat.py`](crew/graphs/flat.py) |

## Quick start

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt

.\.venv\Scripts\python -m crew chat                        # browser UI: YOU are the PM (see below)
.\.venv\Scripts\python -m crew run --scenario happy        # live trace + timeline + scorecard
.\.venv\Scripts\python -m crew run --scenario vague        # Tech Lead cannot decompose -> PM rewrites
.\.venv\Scripts\python -m crew run --scenario stuck        # retries exhausted -> escalation -> PM descopes
.\.venv\Scripts\python -m crew run --scenario stuck --arch flat-shared   # same task, flat supervisor
.\.venv\Scripts\python -m crew bench                       # all scenarios x all architectures
.\.venv\Scripts\python -m crew replay out\stuck-hierarchy  # re-read a stored run, no LLM calls
.\.venv\Scripts\python -m crew graph --out docs\graphs.md  # Mermaid diagrams
.\.venv\Scripts\python -m pytest                           # 43 tests
```

## Chat UI: be the PM

`python -m crew chat` opens `http://127.0.0.1:8765/`. You take the PM's seat at Level 1; the Tech Lead and everything
below it are the unchanged Level-2 graph.

1. **Brief the crew**: write the request, tick acceptance criteria (or type a free-text one - it is *not testable*, so the
   Tech Lead will push back), optionally inject developer mistakes (mock LLM only), or start from one of the three presets.
2. **Watch**: a chat shows every message (you → Tech Lead → developers → QA), loop-guard banners and escalations;
   the sidebar shows who is working right now, the Tech Lead's task board (attempts, retries, failing checks),
   which criteria QA has verified, live tokens/cost/coordination tax, a parallel-execution timeline, the generated code,
   and (when done) the QA report. Toggles hide Level-2 chatter and LLM-call lines.
3. **Decide**: the graph pauses at two points and the page shows a decision card.
   *Escalation* (Tech Lead could not decompose, or retries ran out): keep / defer / rewrite criteria, add new ones,
   or give up. *Delivery*: accept, or request changes (which sends a revised story back down).

Blocking criteria are unchecked by default (= deferred); re-check one to retry it and watch the guards fire again.
Refreshing the page reattaches to the session (the id lives in the URL hash). The server binds to `127.0.0.1` only and
rejects foreign `Host` headers because QA executes model-generated code. Sessions live in memory; each finished one is
written to `out/chat-<id>-hierarchy-human/`.
Implementation: [`agents/human_pm.py`](crew/agents/human_pm.py), [`graphs/human_strategic.py`](crew/graphs/human_strategic.py)
(LangGraph `interrupt` + checkpointer), [`web/session.py`](crew/web/session.py), [`web/server.py`](crew/web/server.py),
[`web/static/index.html`](crew/web/static/index.html).

Each run writes `out/<scenario>-<arch>/`: `src/` (the generated code), `qa_report.md`, `audit.jsonl`,
`llm_calls.jsonl`, `metrics.json`, `timeline.txt`.

## The three scenarios

| Scenario | Request (abridged) | What it demonstrates |
|---|---|---|
| `happy` | save / list newest-first / remove / no duplicates | Parallel fan-out; DB and BE first attempts contain **real bugs** (no UNIQUE constraint, ascending order); QA catches both by executing the code; both are re-assigned *in parallel* and pass |
| `vague` | "make saving articles feel effortless and delightful" | PM's first story has an unmeasurable criterion → Tech Lead **refuses to plan it and escalates** → PM rewrites it into testable criteria |
| `stuck` | …plus "update instantly on all devices" | BE can never satisfy the push criterion → loop guard stops retries at 2 → Tech Lead escalates **with evidence** → PM **defers** that criterion and ships the rest |

## Architectures compared

| `--arch` | Description |
|---|---|
| `hierarchy` | PM + Tech Lead + workers + QA, two nested graphs |
| `flat-shared` | One supervisor does PM + Tech Lead work; **LLM-routed after every step; every agent receives the whole transcript** (the common langgraph-supervisor shape) |
| `flat-lean` | A *tuned* flat supervisor: rules for obvious routing, workers see only their own task. The strongest honest cost competitor |

All three use identical workers, QA, contract, and loop guards, so differences are due to topology.

## LLM backends - read this before quoting numbers

* `--llm mock` (default, no API key): a deterministic stand-in. The **prompts are the real JSON payloads**, so
  **input-token and call-count comparisons are real structural measurements**. **Output text is templated, so output
  tokens and latency are simulated** (tokens use a chars/4 estimate, latency a simple model). Fault injection
  (`crew/scenarios.py`) simulates LLM mistakes so the control-flow paths trigger via *genuine QA failures*.
* `--llm anthropic` (needs `ANTHROPIC_API_KEY`): same prompts, live Claude, real usage-reported
  tokens. The adapter is implemented but **has not been run against the live API in this repository** - the numbers in
  `docs/results/` are mock-backend numbers. Re-run `bench --llm anthropic` to get the ones worth quoting. Note the
  QA checks are specific to the reading-list domain pack ([`crew/domain/`](crew/domain)).

## QA is executable

* **DB**: the DDL is executed in SQLite and introspected (columns, UNIQUE index).
* **BE**: a black-box harness runs in a subprocess (20 s timeout) against the module **and the DB agent's schema**.
* **FE**: structural checks against the Tech Lead's contract + `node --check` on the inline script (skipped with a
  note if Node is absent). The page is not rendered in a browser.
* Generated code is executed locally without OS sandboxing - fine for a POC, not for untrusted models.

## Layout

```
crew/
  state.py        shared typed state + reducers (merge_dict, merge_by_seq)
  runtime.py      RunContext: audit log, boundary enforcement, metered LLM entry point
  agents/         pm.py lead.py workers.py qa.py (+ prompts.py, views.py = what each level may see)
                  human_pm.py = the PM seat occupied by a person
  graphs/         execution.py (L2)  strategic.py (L1)  human_strategic.py (L1, human PM)  flat.py (baselines)
  domain/         the reading-list domain pack: reference artifacts + executable QA
  llm/            mock.py  anthropic_llm.py
  web/            session.py (threaded run + feed/snapshot)  server.py (stdlib HTTP)  static/index.html
  metrics.py report.py render.py cli.py runner.py scenarios.py
tests/            flows, boundaries, QA discrimination, baseline comparison
docs/             article.md  LEARNING.md  graphs.md  results/
```

See [`docs/LEARNING.md`](docs/LEARNING.md) for a guided tour and experiments, and
[`docs/article.md`](docs/article.md) for the Craftlabs article.
