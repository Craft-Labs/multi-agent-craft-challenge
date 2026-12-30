# Learning guide: how this crew works, and why

Read this next to the code. Each section names a concept, shows where it lives, and ends with something you can
run or break to see it for yourself.

---

## 1. One state, many graphs

[`crew/state.py`](../crew/state.py) defines `CrewState`, a `TypedDict` shared by the PM graph, the Tech Lead graph and
the flat baselines. Fields are either *plain* (last write wins: `story`, `escalation`, `outcome`) or have a
**reducer** that says how concurrent writes combine:

| Channel | Reducer | Why |
|---|---|---|
| `tasks`, `artifacts` | `merge_dict` | Three workers run at once; each writes *its own key*, nobody overwrites anybody |
| `audit`, `qa_log`, `escalations`, `transcript` | `merge_by_seq` | Append-only logs, de-duplicated by a run-wide sequence number |

**Gotcha worth remembering.** When a compiled subgraph shares keys with its parent, it *returns its whole state*,
and the parent applies the reducer to it. With `operator.add` your log doubles. I verified it:

```python
# parent writes "pre", then runs a subgraph that writes "sub"; both share `log: Annotated[list, operator.add]`
-> {'log': ['pre', 'pre', 'sub']}
```

`merge_by_seq` makes merging idempotent (same `seq` ⇒ same entry) and keeps the log ordered even though events are
produced by parallel threads. `tests/test_levels_and_boundaries.py::test_audit_trail_is_ordered_unique_and_complete`
guards this.

> **Try it:** change `audit` to `Annotated[list, operator.add]` in `state.py` and run `pytest`. Watch the audit test fail.

## 2. Nested orchestration levels

* **Level 2** - [`graphs/execution.py`](../crew/graphs/execution.py): `lead_plan → workers → qa → lead_review → …`.
  It is a complete graph: `tests/test_levels_and_boundaries.py::test_execution_level_runs_and_passes_on_its_own`
  runs it with no PM and no strategic graph.
* **Level 1** - [`graphs/strategic.py`](../crew/graphs/strategic.py): `pm_intake → execution_level → acceptance`.
  `execution_level` is simply `g.add_node("execution_level", execution_graph)` - the compiled Level-2 graph used as a node.

Why bother? Because each level can be **tested, prompted and reasoned about on its own**. Level 2's contract with the
level above is tiny: *give me a story, I return `outcome = delivered | escalated`*. See `docs/graphs.md` (run
`python -m crew graph`) for generated diagrams, including an X-ray view with the subgraph inlined.

## 3. Role boundaries are enforced twice

1. **Routing** - `RunContext.msg()` consults an edge table (`HIERARCHY_EDGES` in `runtime.py`). `pm → fe` raises
   `BoundaryViolation` *and logs the attempt*. Flat topology has a different table. This is a runtime guarantee, not a
   convention.
2. **Information** - `agents/views.py` defines what each level may *see*. The PM's prompt contains criteria and
   verified/unverified ids - never code, tasks, or schemas. A worker sees its own task, the contract and its own previous
   files. `test_pm_never_sees_code_or_tasks_but_flat_workers_see_everything` asserts this against recorded prompts.

The second is where the **token savings** come from: smaller prompts per role.

## 4. Parallel fan-out (`Send`)

```python
def fan_out(state, statuses):
    return [Send(f"{t['role']}_worker", {...task payload...}) for t in active_tasks(state) if t["status"] in statuses]
g.add_conditional_edges("lead_plan", after_plan, [...])
```

A conditional edge that returns a list of `Send` objects fans out dynamically: LangGraph runs the targets concurrently
(separate threads - the tests assert distinct thread ids and overlapping time spans) and `qa` runs only after every
branch finished (the join). Run `python -m crew run --scenario happy` and read the timeline: three `worker_*` bars
start at the same column.

Fan-out is only safe because the Tech Lead hands out an **API/schema contract** first. Tasks are independent *given
the contract*; integration risk is then caught by QA rather than avoided by serialising work.

## 4b. Retries re-use the same fan-out

After QA, `lead_review` marks failed tasks `needs_rework` and `after_review` sends *only those* back out. In `happy`,
DB and BE fail for different reasons and are retried concurrently while FE (already passed) is untouched.

## 5. The QA loop and its guards

QA executes the code (`domain/checks.py`), so failures are real. Control flow:

```
submitted ──QA──► passed
              └─► failed ──lead_review──► needs_rework (retry_count += 1) ──worker──► submitted …
                                      └─► exhausted ──► escalate
```

Guards, from innermost to outermost - **each is enforced in code, never trusted to an LLM**:

| Guard | Limit | Where |
|---|---|---|
| Per-task retries | `max_retries=2` (3 attempts) | `make_review` - even if the LLM says "reassign", `retry_count >= cap` ⇒ exhausted |
| Deadlock | tasks blocked with nothing to unblock them | `make_review` |
| PM rewrites | `max_pm_rewrites=2` | `pm_handle_escalation` - then `status=failed`, reported to the user |
| LLM budget | `max_llm_calls=80` | `RunContext.call` → `BudgetExceeded` |
| Super-steps | `recursion_limit=120` | LangGraph - last resort |

> **Try it:** `python -m crew run --scenario stuck --max-retries 0` (one attempt, escalate immediately), or
> `--max-rewrites 0` (run ends `FAILED` and tells the stakeholder instead of looping).

A subtle design point: a task whose backend tests need the DB schema is **blocked, not failed**, if that schema doesn't
execute. That way a backend developer never burns a retry on someone else's bug.

## 6. Escalation is a first-class path

Two triggers, one shape (`escalation` dict: `kind`, `reason`, `failing_criteria`, `evidence`):

* **`cannot_decompose`** - raised by `lead_plan` when a criterion isn't testable (or no task covers it).
  Nothing is built. See scenario `vague`.
* **`retries_exhausted`** - raised by `lead_escalate` with QA evidence per task. See scenario `stuck`.

Both return control to the PM through a normal graph edge (`execution_level → pm_handle_escalation`), where the PM
rewrites the story (new version → new task ids → fresh plan) or consciously **defers** criteria. The PM, not the Tech
Lead, owns scope. That authority split is what a hierarchy buys you.

> **Observation worth discussing:** after the PM descopes in `stuck`, v2 re-plans and re-builds DB and FE work that
> already passed in v1. An incremental re-plan that keeps passing tasks would save those tokens. It is an obvious next step.

## 7. The audit trail

Every message and action is an event with a unique `seq`, timestamp, level, actor, kind and target. They live in
`state["audit"]` (and are mirrored in `ctx.events`; a test asserts they are identical). `llm_calls.jsonl` also stores the
exact prompts and responses. `python -m crew replay out/stuck-hierarchy` re-renders the story of a run with **no LLM
calls**. True deterministic re-execution would additionally feed the recorded responses back through a cassette LLM -
a small addition, not done here.

## 8. Reading the metrics

`python -m crew bench` prints, per scenario and architecture: calls, input/output tokens, cost, **max prompt size**,
**coordination tax** (share of tokens spent by PM/Tech Lead/Supervisor rather than doing or checking work),
retries, escalations, wall time.

How to read them honestly:

* **Input tokens and call counts** are structural properties of the topology (with the mock LLM they are real).
* **Output tokens and latency** are simulated with the mock. Re-run with `--llm anthropic` for numbers worth quoting.
* A hierarchy adds at least two LLM calls that a flat design does not need (PM intake and acceptance) plus the Tech
  Lead's plan. That overhead is **the price of separation of authority**; what you get in return is not visible in
  cost metrics. Success rate is 3/3 for every architecture here - the hierarchy is not "more accurate" in this POC.
* `cross_agent_escalations` counts escalations that hand a decision to a *different* agent. A flat supervisor escalates
  to itself (0 by construction).

## 9. Putting a human in the PM's chair (`python -m crew chat`)

This is the best demonstration of why separable levels matter: to replace the PM we swapped **two Level-1 nodes** and
touched nothing below them ([`human_strategic.py`](../crew/graphs/human_strategic.py) is the same shape as `strategic.py`).
The Tech Lead cannot tell whether its boss is a model or a person; it just receives work orders and sends deliveries or
escalations. The same boundary table applies to the human: the PM may message only the Tech Lead.

Three LangGraph ideas to take away:

* **`interrupt()` + checkpointer.** `human_review` calls `decision = interrupt(ask)`. The graph stops, the checkpointer
  (`InMemorySaver`) keeps the state, and `graph.stream(Command(resume=decision), config)` continues it. The thread id in
  `config` is what ties the resume to the paused run. See `ChatSession._run`.
* **Nodes re-run from the top on resume.** Everything before `interrupt()` executes *again*, so it must be free of side
  effects. That is why `human_review` emits its audit events only *after* the decision arrives. Move one `ctx.msg(...)`
  above the `interrupt()` and every run will log it twice.
* **Observing without polluting the audit.** `RunContext.listeners` lets the UI watch events and "LLM call started/ended"
  without writing to the audit log (a test still asserts that the state's audit trail equals every event emitted).
  `stream_mode="values", subgraphs=True` additionally yields the *inner* Level-2 state, which is how the task board updates
  while the Tech Lead's graph is mid-run.

Also notice what a human PM changes in the metrics: the PM makes **zero LLM calls**, so the "coordination tax" falls to
the Tech Lead's share alone. The cost moved from tokens to your attention, which is exactly the trade-off a hierarchy
lets you choose per level.

> **Try it:** tick the free-text criterion and send it (the Tech Lead refuses and escalates to you); then re-check a
> blocking criterion after the `stuck` escalation and watch the guards fire a second time until the rewrite budget ends the run.

## 10. Experiments to run

1. **Break a guard** - set `max_retries` to 5 in `stuck`; count the extra calls. What is a retry worth?
2. **Add a fault** - in `llm/mock.py` make the FE worker drop the `remove-btn` class on its first try; watch a third
   task enter the retry loop.
3. **Cross a boundary** - make `pm_acceptance` call `ctx.msg(1, "pm", "qa", ...)` and see `BoundaryViolation`.
4. **Flatten on purpose** - run `bench` and compare `flat-lean` vs `hierarchy`; then ask what the extra ~10 % of tokens
   bought and whether that is worth it for your use case.
5. **Go live** - `$env:ANTHROPIC_API_KEY="..."; python -m crew bench --llm anthropic --reps 1` and compare against
   `docs/results/bench-mock.md`.
6. **Extend the domain** - add a new topic to `domain/__init__.py` plus checks in `domain/checks.py`.
