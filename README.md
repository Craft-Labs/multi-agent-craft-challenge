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
.\.venv\Scripts\python -m pytest                           # 78 tests
```

## Chat UI: be the PM

`python -m crew chat` opens `http://127.0.0.1:8765/`. You take the PM's seat at Level 1; the Tech Lead and everything
below it are the unchanged Level-2 graph.

1. **Brief the crew**: write the request, tick acceptance criteria (or type a free-text one - it is *not testable*, so the
   Tech Lead will push back), optionally inject developer mistakes (mock LLM only), or start from one of the three
   presets (shown by title; hover for what each one demonstrates). The **model badge at the top right** always shows
   which backend and model are in use: dashed while you are choosing, solid once a run is live.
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
* `--llm ollama --model <name>` (needs a running Ollama and an installed model): same prompts, local model, real
  usage-reported token counts, cost shown as $0. Requests bypass proxy settings (Ollama is local) and use
  `format: json`, a 16k context and one automatic retry on invalid JSON. Small models often return unusable output
  (bad JSON, missing keys); the run then ends `ABORTED: ModelOutputError` rather than crashing. The chat UI lists your
  installed models automatically. Tested against a fake Ollama server, and run for real with two local models on a
  6 GB laptop GPU (Ollama, Q4_K_M GGUF, ~64 GB RAM):
  * `qwen3-coder-30b-a3b-instruct` (mixture-of-experts, ~3B active parameters): **`ACCEPTED`, 5/5 criteria verified** in
    5 min - 9 LLM calls, 13,119 real tokens, 3 developers in parallel, 1 QA-driven retry
    (evidence in `docs/results/real-qwen3-coder-30b-*`).
  * `qwen2.5-coder-7b-instruct`: never passed QA on the backend, so runs end `FAILED` (~13 min, 30-50 calls) - after the
    hierarchy exercised every guard, escalation and PM rewrite on genuine failures. Details in the Findings section below.
  Getting a model behind a corporate proxy: `ollama pull hf.co/...` fails when the proxy intercepts `hf.co`; download the
  `.gguf` in a browser instead and import it offline: `Set-Content Modelfile "FROM ./model.gguf"; ollama create my-model -f Modelfile`.
* `--llm anthropic` (needs `ANTHROPIC_API_KEY`): same prompts, live Claude, real usage-reported
  tokens. The adapter is implemented but **has not been run against the live API in this repository** - the numbers in
  `docs/results/` are mock-backend numbers. Re-run `bench --llm anthropic` to get the ones worth quoting. Note the
  QA checks are specific to the reading-list domain pack ([`crew/domain/`](crew/domain)).

## Findings from running a real local model

Running `qwen2.5-coder-7b-instruct` (via Ollama) instead of the mock exposed things the mock cannot:

| Observation | Consequence in the code |
|---|---|
| Wrote file contents as `{"path":..,"content":..}`, `[{..}]` or `{"a.py": {"content":..}}` | `clean_files` accepts those shapes and rejects unsafe paths (`../`, absolute, drive letters) |
| Labelled all tasks `FE` | Which layer must verify a criterion comes from the platform (`TOPIC_LAYERS`), never from the model's labels; otherwise "no duplicates" would be "verified" by a frontend task with no check for it |
| PM invented a vague criterion ("the user feels satisfied") | Organic `cannot_decompose` escalation; the PM deferred it. Topics and `testable` come from the domain pack, so an invented topic can't pass vacuously |
| Wrote Postgres-style code against SQLite | The contract was missing a fact (`conn` is a `sqlite3.Connection`). Fixed in `platform_contract` |
| QA's own error was `KeyError: 'url'`; the 7B QA agent then paraphrased it wrongly | Harness failures are now developer-readable: what shape was expected/received, plus the file, line and source of any exception (`... [reading_list.py line 15: return 201, {'id': conn.lastrowid, ...}]`) |
| The Tech Lead's re-assignment instructions paraphrased the QA evidence away, so the developer repeated the same bug 3 times (`conn.lastrowid`, `cursor` used before assignment) | The raw QA evidence is always forwarded to the developer verbatim, with identical failures collapsed into one line (`group_evidence`) |
| A 30B model wrapped its INSERT in `try/except` and returned `{'error': 'Failed to save item'}`, hiding the real cause | The harness traces database errors raised inside generated code and reports the swallowed one (`NOT NULL constraint failed: reading_list_items.title`) |
| ...that error revealed a missing rule: the contract never said what to do when the optional title is omitted | Contract rules added (`title` defaults to the url; columns NOT NULL; saved_at set by the backend). The contract is the Tech Lead's deliverable, and a model can't follow a rule nobody wrote down |
| Sorted on a second-resolution `saved_at`, so three quick saves came back oldest-first | The ordering failure now explains the same-second tie and the fix (`ORDER BY saved_at DESC, id DESC`) |
| Backend never satisfied all 6 requirements (returns a message instead of the item, no URL validation, tuples instead of dicts) | Runs end `FAILED`; the guards stop the loops and the failure is reported to the stakeholder |

**Model size mattered, but so did the contract.** Isolated backend probe (`out/be_experiment.py`, best-case feedback):
`qwen2.5-coder-7b` never converged in 5 attempts, not even on a 2-criterion task (the same missing `import` five times);
`qwen3-coder-30b-a3b` (mixture-of-experts, ~3B active parameters, runs from RAM on a 6 GB GPU) reached 3/7, then 6/7
once the contract was fixed, then **7/7 in 2 attempts** once QA explained the tie-break. Most of the remaining gaps were
missing facts in our contract/QA, not model weakness - which only became visible with a model strong enough to expose them.

Lessons: (1) a model proposes, code enforces structure and verification obligations; (2) QA evidence must survive the
chain QA model -> Tech Lead -> developer, so it is forwarded verbatim rather than trusting each hop's paraphrase;
(3) a bigger model (14B, or Claude) is the obvious next experiment - the plumbing is the same.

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
