# Do you need a hierarchy? Building, running and *measuring* a multi-level agent crew

*Craftlabs practical challenge - Hierarchical Agents (Multi-Level Orchestration)*

**TL;DR.** We built a software crew in LangGraph: a strategic level (PM ↔ Tech Lead) delegating to an execution level
(DB / BE / FE developers + QA), with parallel fan-out, a QA retry loop, upward escalation and loop guards. We then
benchmarked it against two flat-supervisor versions of the same crew. The result is not "hierarchy wins". It is more
useful than that:

* A **naive flat supervisor** (LLM routing after every step, shared transcript) cost **4.4× more tokens** than the
  hierarchy and its biggest prompt was **~12× larger** than the PM's.
* A **tuned flat supervisor** was **~9 % cheaper in tokens and 22 % cheaper in calls** than the hierarchy. This matches our
  team's earlier finding that a flat supervisor on Claude is more efficient than a multi-agent hierarchy.
* What the hierarchy buys is **not visible in a cost column**: separate authority for *scope* and *acceptance*, escalation
  to a different decision-maker with evidence, and levels that can be tested and prompted independently.

So the honest question is not "which is better?" but "is the separation of authority worth roughly 10 % more tokens
for this use case?". For a crew where requirements and delivery have different owners: yes. For a single-owner
pipeline: no, use the lean flat design.

*All numbers below come from the repo's deterministic mock-LLM backend, in which prompts are real but outputs and latency are
simulated. Input tokens and call counts are genuine structural measurements; absolute dollars are illustrative. See
[Limits](#what-this-does-and-does-not-prove).*

---

## 1. The use case

A raw feature request goes in ("let users save articles to a reading list, newest first, no duplicates…"). Out come
working artifacts (a SQLite schema, a Python backend, an HTML/JS page), a **QA report** and an **audit log**.

The work has natural layers. Somebody decides *what* "done" means (acceptance criteria). Somebody decides *how* to build
it (decomposition, contract, assignment). Four specialists build and verify. Those are three kinds of decisions with
three kinds of context, which is the reason to even consider a hierarchy.

```
 Level 1   PM ◄──────────► Tech Lead        story, acceptance, scope decisions
                               │
 Level 2          ┌────────────┼────────────┐   contract, assignment, retry budget
                  ▼            ▼            ▼
                DB dev       BE dev       FE dev     ← parallel (Send)
                  └────────────┼────────────┘
                               ▼
                              QA              ← executes the code
```

## 2. Five mechanisms, in code

**Nested levels with shared typed state.** Level 2 is a complete `StateGraph`; Level 1 embeds it as a node:

```python
g = StateGraph(CrewState)
g.add_node("pm_intake", make_pm_intake(ctx))
g.add_node("execution_level", execution_graph)          # compiled Level-2 graph, used as a node
g.add_node("pm_acceptance", ...); g.add_node("pm_handle_escalation", ...)
```

Level 2 runs on its own in the test suite with no PM present. Its entire contract with the level above is
`outcome = delivered | escalated`.

**Enforced role boundaries.** Boundaries are a runtime check, not a prompt suggestion. Every message goes through
`ctx.msg()`, which consults an edge table; `pm → fe` raises `BoundaryViolation` and the attempt is itself audited.
Information is fenced as well: the PM's prompt holds criteria and verified/unverified ids, never code or tasks (a test
asserts this on the recorded prompts).

**Parallel fan-out.** The Tech Lead first writes a contract (schema, routes, DOM hooks). Tasks are independent *given the
contract*, so a conditional edge returns one `Send` per task:

```python
return [Send(f"{t['role']}_worker", {"task": t, "contract": state["contract"], ...}) for t in runnable]
```

LangGraph runs them concurrently and `qa` joins after all of them (tests assert distinct threads and overlapping spans).
Retries reuse the same fan-out, sending back only the failed tasks.

**A QA loop with guards that live in code.** QA does not "review" code, it executes it: DDL in SQLite, the backend in a
subprocess against the *DB agent's* schema, the page against the contract plus `node --check`. A failure returns structured
pass/fail per check, mapped to the acceptance criterion it endangers. The Tech Lead re-assigns with feedback, but the
cap is enforced by code, not by trusting the model:

```python
if t["retry_count"] >= cap or d.get("action") == "escalate":   # LLM may *recommend*; code decides
    updates[t["id"]] = {**t, "status": "exhausted"}
```

Guards, inner to outer: per-task retries (2), deadlock detection, PM rewrite cap (2), a global LLM-call budget, and
LangGraph's recursion limit. A task whose tests depend on a schema that does not even execute is *blocked*, not failed, so a
developer never burns a retry on someone else's bug.

**Escalation as a first-class path.** Two triggers share one structured shape (`kind`, `reason`, `failing_criteria`,
`evidence`): the Tech Lead cannot decompose a story, or retries are exhausted. Control returns to the PM through a normal
graph edge; the PM rewrites the story or consciously **defers** criteria. Scope is the PM's decision.

## 3. What a run looks like

The `stuck` scenario: the request adds *"update instantly on all devices"*, which the simulated backend developer can never
satisfy. Condensed from the audit log:

```
[ 0.27s] L1 pm         -> tech_lead   work order: story v1, 6 acceptance criteria
[ 1.04s] L2 tech_lead  -> db/be/fe    assign v1-db-schema / v1-be-api / v1-fe-ui          (parallel fan-out)
[ 2.16s] L2 qa         -> tech_lead   v1-be-api attempt 1: FAIL (be.realtime)
[ 2.70s] L2 tech_lead  -> be          re-assign v1-be-api (retry 1/2) with QA feedback
[ 3.89s] L2 qa         -> tech_lead   v1-be-api attempt 2: FAIL (be.realtime)
[ 3.98s] L2 tech_lead  -> be          re-assign v1-be-api (retry 2/2) with QA feedback
[ 5.13s] L2 qa         -> tech_lead   v1-be-api attempt 3: FAIL (be.realtime)
[ 5.13s] L2 tech_lead  guard          loop guard: v1-be-api exhausted 2/2 retries
[ 5.13s] L2 tech_lead  -> pm          ESCALATE retries_exhausted: v1-be-api failed after 3 attempts (be.realtime)
[ 5.42s] L1 pm         action         story v1 -> v2: Deferred ['AC6'] to a follow-up story; shipping the verified remainder
[ 8.09s] L1 pm         -> user        ACCEPTED story v2: All acceptance criteria verified by QA.
```

The QA report lists 5/5 criteria verified, one **deferred by the PM** with the reason, every attempt per task, and
the guard that fired. In the `happy` scenario the DB and BE first attempts contain *real* bugs (missing UNIQUE
constraint, ascending sort); QA catches them by running the code, and both are fixed in parallel.

## 4. The measurement

We ran 3 scenarios × 3 architectures. Same workers, QA, contract and guards in all of them, so the differences are
topology:

* **hierarchy**: PM + Tech Lead + workers + QA, two nested graphs.
* **flat-shared**: one supervisor does both jobs; an LLM routing call after every step; every agent receives the whole
  transcript (the common supervisor pattern).
* **flat-lean**: a tuned flat supervisor: rules for obvious routing, workers see only their own task.

| Architecture | Success | LLM calls | Total tokens | Cost (illustr.) | Tokens vs hierarchy |
|---|---|---|---|---|---|
| hierarchy | 3/3 | 37 | 35,057 | $0.261 | 1.00× |
| flat-shared | 3/3 | 43 | 152,426 | $0.613 | **4.35×** |
| flat-lean | 3/3 | **29** | **31,846** | **$0.251** | **0.91×** |

Per scenario, `stuck` (the most demanding):

| | Calls | Tokens | Largest prompt | Coordination tax* |
|---|---|---|---|---|
| hierarchy | 18 | 18,940 | 1,485 (worker) | 27 % |
| flat-shared | 23 | 100,579 | **7,127 (supervisor)** | 51 % |
| flat-lean | 15 | 17,689 | 1,485 (worker) | 22 % |

\*share of tokens spent by PM / Tech Lead / Supervisor instead of building or checking.

Per-role maximum prompt in `stuck`: hierarchy PM **608**, Tech Lead **400**, versus a shared-context supervisor **7,127**.

What the data says:

1. **Context sharing is the expensive part, not the number of agents.** Flat-shared pays 4.4× because every call
   re-reads everyone's code, and that grows with every retry (`happy` → `stuck`: 38k → 101k tokens, versus 10k → 19k for the hierarchy).
2. **Once the flat supervisor is tuned, it is cheaper than the hierarchy.** The gap is roughly two extra calls per story (the PM's separate intake and its independent acceptance review, on top of the Tech Lead's planning), which adds up to
   +28 % calls, +10 % tokens, +4 % dollars (output tokens dominate price). In this simulation the wall-clock time
   difference was within noise, as QA and code execution dominate.
3. **Success was 3/3 everywhere.** The hierarchy is not "more accurate" here, and we found no cost metric that would justify it by itself.
4. **Parallelism is architecture-independent.** All three reached 3 concurrent calls; LLM-time speedup ×1.2-1.3,
   limited because the slowest worker dominates each fan-out.

## 5. So why a hierarchy?

The brief names the test: *multiple orchestration levels, distinct authority, and an upward escalation path* are what
separate a hierarchy from a single supervisor. Here is how each plays out in the code and the data.

**Distinct authority.** In the hierarchy the party that fails to deliver (Tech Lead) is not the party that decides to
drop the requirement (PM), and acceptance is done by someone who did not plan the work. The flat supervisor writes the
story, plans it, grades QA and, when stuck, *rewrites its own goals* before approving its own result ("DONE
(self-approved)" is literally the message in our flat graph). This is a governance property, and it is exactly the thing
cost metrics cannot capture. Whether it matters depends on who owns requirements in your organisation.

**Upward escalation.** `cross_agent_escalations` is 1 in the hierarchy's `stuck` run and 0 for both flat variants by
construction. The Tech Lead's escalation carries structured evidence (task, attempts, failing checks, failing criteria)
to a different agent whose job is scope. A flat supervisor has no one above it, so "escalation" collapses into a retry.

**Multiple levels.** Level 2 can be tested, prompted and replaced on its own. The PM never needs to be told the
schema. Information hiding is what keeps PM and Tech Lead prompts at 400-600 tokens. **But the flat-lean result is the honest
caveat:** a tuned flat supervisor gets the same per-worker context isolation for free. What it cannot get is a second
decision-maker.

**Verdict for this case.** Against a naive flat supervisor the hierarchy is clearly better: ~4× cheaper, with smaller
prompts at every role. Against a tuned flat supervisor it costs roughly 10 % more tokens and buys separation of
authority and an escalation path. Pay that if scope and acceptance are separate responsibilities. Do not if one owner
decides everything.

A simple rubric:

| If… | Prefer |
|---|---|
| One owner for requirements *and* delivery; tasks are small | flat-lean |
| Acceptance must be independent of the builder; scope changes need an owner and a paper trail | hierarchy |
| Many specialists, long histories, prompts hitting context limits | hierarchy (or flat-lean with strict context scoping) |
| You can't yet say what each level is *allowed to decide* | flat-lean, then promote roles when a real boundary appears |

## 6. What this does and does not prove

* **Mock LLM for the benchmark; one real local run.** Prompts are the real JSON payloads, so input tokens and call counts
  in the tables are real structural measurements. Output text is templated, and output tokens and latency are simulated.
  Prices are illustrative list prices, and real outputs vary, so treat the cost ratios as a hypothesis. We did run the
  hierarchy once for real on a local model (Qwen3-Coder-30B-A3B via Ollama): it was accepted with 5/5 criteria verified in
  5 minutes, 9 calls and 13,119 real tokens, after one QA-driven retry (`docs/results/real-qwen3-coder-30b-*`). A smaller
  7B model could not pass the backend checks at all, and the hierarchy handled that safely (capped retries, evidence-carrying
  escalations, a failed run reported honestly). **We have not run the flat baselines against a real model, nor the live
  Claude API**, so the real-model comparison between architectures is still open.
* **One domain, three scenarios.** The QA checks are specific to the reading-list domain pack; the success-rate ties (3/3) say
  nothing about reliability on messy real tasks, where flat supervisors are likely to fail more often as context grows.
  That is the experiment worth running next.
* **Known inefficiency.** After the PM descopes, the Tech Lead re-plans and re-builds DB and FE work that had already
  passed. An incremental re-plan would narrow the hierarchy's cost gap.
* **QA is real but limited.** The page is not rendered in a browser, and generated code runs locally without OS sandboxing.

## 7. Reproduce it

```powershell
python -m venv .venv ; .\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m crew run --scenario stuck                 # watch escalation + guards
.\.venv\Scripts\python -m crew run --scenario stuck --arch flat-shared
.\.venv\Scripts\python -m crew bench                                # the tables above
.\.venv\Scripts\python -m crew bench --llm anthropic --reps 1       # live numbers (needs ANTHROPIC_API_KEY)
.\.venv\Scripts\python -m pytest                                    # 78 tests
```

Artifacts, QA report, audit log and metrics land in `out/<scenario>-<arch>/`; `python -m crew replay <dir>`
re-narrates a stored run without any LLM calls.
