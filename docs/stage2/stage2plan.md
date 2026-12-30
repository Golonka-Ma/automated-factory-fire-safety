# Stage 2 Execution Plan: LangGraph Deciders (P8–P10)


Status: draft — waiting for OPEN-6 and OPEN-7 (checkpoint 0)


This is the step-by-step execution plan for phases P8, P9 and P10. The design is in PLAN §7 and §9; the acceptance criteria of `docs/tasks/P8.md`, `P9.md` and `P10.md` still apply. This plan adds the order of work, checkpoints with fast validation, and a few test tools that make fast validation possible (marked **new** and listed in §8 as decision-log candidates).


Principle: **every checkpoint is validated by tests that finish in minutes**. Long closed-loop runs with a real LLM, full replays and benchmark batches run only once, at the end (checkpoints 13–16).


## 1. Test Tiers


| Tier | Command | Needs | Time | When |
|---|---|---|---|---|
| T0 lint + unit | `uv run ruff check . && uv run ruff format --check . && uv run pytest -m "not integration and not llm"` | nothing | < 1 min | every checkpoint |
| T1 quick integration | `uv run pytest -m "integration and not slow and not llm" -rs` | broker | 3–6 min | checkpoints that touch runtime, bench or shells |
| T2 LLM smoke | `uv run pytest -m "llm and not slow" -rs` | Ollama + pulled model | 1–10 min | checkpoints 4, 10, 11 |
| T3 slow | `uv run pytest -m slow -rs` and `uv run pytest -m "llm and slow" -rs` | broker, Ollama | hours | checkpoints 13–16 only |


Rules for new tests:
* Every test that imports `langgraph` or `langchain_*` starts with `pytest.importorskip("langgraph")`, so T0 still passes in an environment without the `llm` extra.
* Every `llm` test skips (not fails) when Ollama is not reachable at `OLLAMA_BASE_URL` or the model is not pulled, with a message saying which. Same pattern as the broker check in the existing integration tests.
* Tests that read `results/det-baseline` skip when it is missing (existing convention).
* Tests that depend on model quality do not assert quality. They assert validity (schema, guards, no crash) and **print** agreement tables. Quality is a result, not a bug (P9).


## 2. Code Layout (target)


```text
src/firesafety/agents/decision/llm/
  __init__.py
  llm_factory.py     make_chat_model(llm_cfg, agent_type): ChatOllama, or the oracle stub (provider "oracle")
  stub.py            ScriptedChatModel (unit tests) and OracleChatModel (fast closed-loop tests)   [new]
  graph.py           DecisionState, get_history, get_events, build_decision_graph, run_decision_graph
  render.py          render_machine_context, render_zone_context, render_factory_context, render_fire_support_context
  prompts.py         load_prompt(agent_type, rules) -> (text, sha256)
  prompts/           machine.md, zone.md, factory.md, fire_support.md
  deciders.py        LangGraphMachineDecider, LangGraphZoneDecider, LangGraphFactoryDecider, LangGraphFireSupportDecider
src/firesafety/common/config.py   LlmConfig, load_llm_config (llm.yaml + ${VAR} + LLM_MODEL / LLM_PROVIDER overrides)
src/firesafety/common/rules.py    mandatory_actions, violations
src/firesafety/runtime/registry.py  deciders(engine, app_config, llm_config)
src/firesafety/bench/             replay sampling options, run metadata for LLM runs, report --compare
config/llm.yaml
tests/helpers/contexts.py          shared context builders (moved from the unit tests), golden cases     [new]
```


PLAN §10 names one `deciders` module; the task file P9 names four files. This plan uses one `deciders.py` (four small classes).


## 3. Checkpoint 0 — Decisions and Environment (before P8)


No code. Must be resolved by the user (CLAUDE.md: OPEN items are not implemented without a decision).


| Item | Question | Proposal (to confirm) |
|---|---|---|
| OPEN-6 | Hardware and OS for LLM runs; where Ollama runs | Windows host with the RX 6800 (16 GB VRAM). Native Ollama app for Windows (AMD GPU support). `OLLAMA_BASE_URL=http://localhost:11434` for bench runs (runtime runs on the host); `http://host.docker.internal:11434` for the compose `runtime`. The compose service `ollama` (ROCm image) is still added for Linux hosts. |
| OPEN-7 | Which models are compared | Two sizes of one family, both with tool calling and JSON-schema output in Ollama: `qwen2.5:7b-instruct-q4_K_M` (default) and `qwen2.5:3b-instruct-q4_K_M`. Optional third (if time allows): a different family of similar size, e.g. `llama3.1:8b-instruct-q4_K_M`. |


Validation (user, ~5 min):
```text
ollama pull qwen2.5:7b-instruct-q4_K_M
ollama pull qwen2.5:3b-instruct-q4_K_M
ollama run qwen2.5:7b-instruct-q4_K_M "Reply with OK"     # GPU is used: check `ollama ps` (PROCESSOR = 100% GPU)
curl http://localhost:11434/api/tags
```


Done when: both decisions are written to PLAN §13.1 (D34, D35) and removed from §13.2.


## 4. P8 — LLM Infrastructure


### Checkpoint 1 — Dependencies and configuration


Work:
* `pyproject.toml`: extra `llm = ["langgraph==…", "langchain-core==…", "langchain-ollama==…"]` with the versions current at that moment; `uv.lock` updated. Record the versions in the decision log.
* `config/llm.yaml` as CONFIG_REFERENCE §6, plus `provider: ollama` (**new**: `ollama` or `oracle`, §8 D36).
* `LlmConfig` (frozen, `extra="forbid"`) and `load_llm_config(config_dir, environ)`: `${VAR}` substitution with defaults, `LLM_MODEL` and `LLM_PROVIDER` overrides. Loaded only when the engine is `langgraph` (Stage 1 runs never read it).
* `docker-compose.yaml`: service `ollama` (profile `llm`, `ollama/ollama:rocm`, `/dev/kfd`, `/dev/dri`, volume `ollama-models`); `runtime` gets `OLLAMA_BASE_URL`, `LLM_MODEL`, `LLM_PROVIDER`.
* `.env.example`, CONFIG_REFERENCE §1 and §6, README (Stage 2 setup for Windows and Linux).


Tests (T0): `llm.yaml` loads and validates; `${OLLAMA_BASE_URL}` substitution and default; `LLM_MODEL` and `LLM_PROVIDER` override; unknown key rejected.


Validate:
```text
uv sync --extra llm
uv run pytest tests/unit/test_config.py -q
uv run pytest -m "not integration and not llm"          # Stage 1 suite unchanged
```


### Checkpoint 2 — Stub chat models and the decision graph


Work:
* `stub.py` — `ScriptedChatModel(BaseChatModel)`: answers from a script (list of `AIMessage` or a callable `respond(messages, tools_bound) -> AIMessage`); implements `bind_tools` (returns a copy that knows the tools) and `with_structured_output(schema, method="json_schema", include_raw=True)` with the same output contract as `ChatOllama`: `{"raw": AIMessage, "parsed": schema | None, "parsing_error": Exception | None}`. Reports `usage_metadata`.
* `graph.py` — `DecisionState`, `get_history`, `get_events`, `build_decision_graph(...)` exactly as PLAN §7.3; `run_decision_graph(graph, ctx, mem, llm_cfg)` = semaphore (`max_concurrency`) + `asyncio.wait_for(timeout_s)` + `recursion_limit`; raises `DecisionError` on timeout or when `proposal is None`; returns proposal, summed token usage, `tool_rounds`, `retries`.


Tests (T0, `tests/unit/test_llm_graph.py`, the six cases of P8 plus three):
1. valid answer on the first try;
2. invalid then valid (one repair, `retries == 1`);
3. invalid twice → `DecisionError`;
4. one tool round then decision (the tool really ran: its result is in the messages);
5. tool-round limit reached → goes to `decide`;
6. `tools=[]` builds `prepare → decide` (the stub never sees bound tools);
7. token usage of every call is summed;
8. timeout → `DecisionError` (stub that sleeps longer than `timeout_s`);
9. the semaphore serializes two concurrent decisions (`max_concurrency = 1`).


Validate: `uv run pytest tests/unit/test_llm_graph.py -q` (seconds).


### Checkpoint 3 — Tools and context renderers


Work:
* Tools read `config["configurable"]["memory"]` (`MemoryView.summary`, `.events`); unknown metric → the error text of `MemoryView.summary`, not an exception; results trimmed to ≤ 200 tokens (cap the number of events).
* `render.py`: four renderers, compact YAML-like text, numbers rounded (temperatures 0.1, gases 0.1, timers 1 s), units in names (`t_max_c`, `h2_ppm`), `null` written as `n/a`, no information beyond the context.
* Move the context builders of `test_deciders_and_guards.py` and `test_global_layer.py` to `tests/helpers/contexts.py` (pytest `pythonpath = ["tests"]`) and add **golden cases**: per agent 5–8 named contexts that cover every rule of PLAN §5.3.2, §5.4.3, §5.5.2 (e.g. machine: calm-but-not-calm NOTICE, two WARNING groups, arc, H2 > 50, overload with symmetric phases, warning without improvement; zone: enter PREVENTION, isolate + suppress with 2 sources, suppress denied with 1 source, escalate after 60 s, return to OBSERVATION; factory: evacuate + cutoff + suppress, A4 by propagation, A4 by ineffective suppression). Existing tests import from there; behavior unchanged.


Tests (T0):
* tools on a filled `AgentMemory`: summary values, events window, unknown metric text;
* renderers: snapshot of one golden context per agent (`tests/unit/snapshots/*.txt`), every leaf field of the context appears in the text, rendered length below a budget (e.g. 6 000 characters, so prompt + context fit `num_ctx`);
* the moved builders: existing tests still pass.


Validate: `uv run pytest -m "not integration and not llm"`.


### Checkpoint 4 — LLM factory and the first real call


Work:
* `llm_factory.py`: `make_chat_model(llm_cfg, agent_type)` → one shared `ChatOllama` (`base_url`, `model`, `temperature`, `seed`, `num_ctx`, `num_predict`, `keep_alive`) for provider `ollama`.
* Test fixture `ollama_ready` (skips with a message when the server or the model is missing).


Tests (T2, `tests/integration/test_llm_smoke.py`, marker `llm`):
* server answers `/api/tags` and the configured model is pulled;
* structured output on a trivial schema returns a parsed object;
* `build_decision_graph` with a **temporary minimal zone prompt** on one golden zone context returns a valid `ZoneProposal` or a `DecisionError` (no other exception); tools on and off.


Validate: `uv run pytest -m "llm and not slow" -rs` (< 1 min). Report the printed latency of the three calls.


### Checkpoint 5 — Replay with the LangGraph engine (closes P8)


Work:
* `deciders(engine, app_config, llm_config)`: the `langgraph` branch builds the LLM deciders (at this point with the temporary minimal prompt); callers updated (`registry`, `bench replay`, tests).
* `bench replay` (**new** options, §8 D37): `--scenarios S1,S2` (filter logs by scenario), `--changes-only` (only traces whose decision differs from the previous trace of the same agent in the same run, plus the first one), `--limit N` (first N per agent type after the filters). Defaults keep today's behavior.
* `bench replay --engine langgraph` runs with `tools: false` (PLAN §9.3) and prints progress (n/total, mean latency).


Tests:
* T0: sampling options on a synthetic log (unit).
* T2 (needs `results/det-baseline`): `bench replay --runs results/det-baseline --agent zone --engine langgraph --scenarios S1 --changes-only --limit 20` completes; every row is a proposal or a recorded `DecisionError`.


Validate:
```text
uv run pytest -m "not integration and not llm"
uv run python -m firesafety.bench replay --runs results/det-baseline --agent zone --engine langgraph --scenarios S1 --changes-only --limit 20
```
(~2–4 min.) **P8 done** when the P8 acceptance criteria pass with the sampled replay.


## 5. P9 — LangGraph Deciders


### Checkpoint 6 — Mandatory actions


Work: `common/rules.py` — `mandatory_actions(agent_type, ctx) -> list[MandatoryAction]` and `violations(agent_type, ctx, proposal) -> list[str]` for every MUST row of PLAN §7.5, with their state preconditions; numbers only from `rules.yaml`.


Tests:
* T0: table test per MUST row on golden contexts (condition met → action listed; met and done → no violation; met and missing → violation; precondition not met → nothing listed).
* T0: for every golden context, the deterministic proposal has zero violations.
* T1-sized check (`integration`, not slow, skips without `results/det-baseline`): zero violations over the S1 and S2 seed-1 traces. The full det-baseline check runs at checkpoint 14.


Validate: `uv run pytest tests/unit/test_mandatory_actions.py -q`.


### Checkpoint 7 — Prompts


Work: four prompt files with the structure of PLAN §7.5 (role, goals, semantics, action catalog with authority levels, **Mandatory actions**, **Discretion**, threshold table, metric names for the tools, output rules); placeholders `{critical.h2}` etc.; `load_prompt(agent_type, rules)` fills them from `rules.yaml` and returns the SHA-256 of the final text.


Tests (T0):
* no `{…}` left after loading; every number equals `rules.yaml` (parse the threshold table back);
* the metric names listed in each prompt exist in the memory of the matching shell after a few steps on `FakeBus` (prevents the LLM calling tools with names that do not exist);
* the hash changes when a threshold changes.


Validate: `uv run pytest -m "not integration and not llm"`.


### Checkpoint 8 — Deciders, registry and the oracle provider


Work:
* `deciders.py`: four `LangGraph*Decider` classes (proposal model, prompt, renderer per agent; one compiled graph per class; memory passed per call). `DecisionResult.meta = {"llm": {model, prompt_hash, input_tokens, output_tokens, tool_rounds, retries}}`, the shape that `LlmTraceInfo` and the shell trace already expect. Fix the example in PLAN §7.3 (it shows other keys).
* Registry: `DECISION_ENGINE=langgraph` selects them; nothing else changes.
* **New** `OracleChatModel` (provider `oracle`, §8 D36): a test-only stand-in for the LLM that drives the full LangGraph path. With provider `oracle` the context is rendered as exact JSON; the oracle's first `investigate` answer calls `get_events(60)` once (so the tool loop runs in the real runtime), and its `decide` answer is the deterministic decider's proposal for that context, as JSON. A closed-loop run with the oracle must therefore behave exactly like Stage 1. Run metadata records the provider; the report refuses to compare oracle batches.


Tests:
* T0: deciders with `ScriptedChatModel`: valid proposal and meta that validates as `LlmTraceInfo`; invalid twice → `DecisionError`; timeout → `DecisionError`; the shell keeps its previous state and publishes a trace with `error` (existing shell on `FakeBus`).
* T0: for every golden context, the oracle decider returns the same proposal as the deterministic decider.
* T1 (`tests/integration/test_llm_oracle_runner.py`, integration, not slow, broker only, no Ollama): closed-loop `S1` and `S2` seed 1 with `DECISION_ENGINE=langgraph`, `LLM_PROVIDER=oracle`, speed 20 → every scenario item passes, zero guard rejections, zero decision errors, traces carry `llm` info and `tool_rounds ≥ 1`.


Validate:
```text
uv run pytest -m "not integration and not llm"
uv run pytest tests/integration/test_llm_oracle_runner.py -rs        # ~3 min
```
This checkpoint proves the wiring (registry, graph, tools, memory, structured parsing, traces, metrics) end to end without Ollama.


### Checkpoint 9 — Metrics for LLM runs


Work: `mandatory_violations` per run from `violations(...)` on every trace; LLM columns (`decision_errors`, `llm_retries`, tokens, `llm_tool_rounds`) checked; run metadata for langgraph runs: model, provider, prompt hashes, `llm.yaml` values, git commit (`git rev-parse HEAD`, `null` outside git).


Tests (T0): metrics on a synthetic log with LLM traces (tokens summed, errors counted, violations counted); metadata written by `run_one` for both engines.


Validate: `uv run pytest -m "not integration and not llm"`; re-run the oracle runner test and look at its `runs.csv` row.


### Checkpoint 10 — First real decisions (prompt iteration loop)


Work: prompt tuning loop with fast feedback only.


Tests and tools (T2):
* `tests/integration/test_llm_golden.py` (marker `llm`): every golden context through the real LangGraph decider, tools on and off. Asserts: no exception, proposal valid or `DecisionError` recorded, no guard rejection on validated proposals. Prints a table: case, deterministic decision, LLM decision, mandatory violations, latency, tokens.
* Sampled replay per agent on S1 and S2: `bench replay --runs results/det-baseline --agent <agent> --engine langgraph --scenarios S1,S2 --changes-only --limit 30`.


Gate: ≥ 95 % valid proposals in each sampled replay (P9 criterion, sampled here; full at checkpoint 14). Mandatory violations and agreement are reported, not gated.


Validate: `uv run pytest -m "llm and not slow" -rs` plus the four replay commands (5–15 min in total). Repeat after each prompt change; note the prompt hash in the commit message.


### Checkpoint 11 — Short closed loop with the real LLM


Work: none, or fixes from the run.


Test (T2-sized, run once, ~6–8 min): `bench run --scenarios S1 --seeds 1 --engine langgraph --speed 1 --batch llm-smoke`. Asserts: the run finishes, no crash, traces carry `llm` info, decision errors are counted (not necessarily zero). Look at `wall_ms` of machine and zone decisions and at the coalescing (how many triggers were merged): this is the first reading of risk R2 (§9).


**P9 functionally done.** The P9 acceptance runs (latency probe, closed loop of all scenarios) are long and are part of the final validation below.


## 6. P10 Preparation (fast)


### Checkpoint 12 — Comparison report tool


Work: `bench report --compare det-final llm-<model> …` → `results/comparison.md`: side-by-side aggregates of PLAN §9.2, replay agreement, latency (wall and simulation time, `SIM_SPEED`, emulated hardware factor), LLM errors, mandatory violations, suppressions without confirmation, 3–5 sampled `reason` texts per engine for S1 and S2; refuses oracle batches; every number traceable to `runs.csv` or a replay CSV.


Test (T0): `report --compare` on two synthetic batches (P10 test).


## 7. Final Validation (slow, at the end)


Run in this order; each step needs the previous one. Before starting: only the broker runs (`docker compose stop simulator runtime recorder`), Ollama is warm (`keep_alive`), the machine does not sleep.


| Step | Command (summary) | Estimated wall time |
|---|---|---|
| 13. Latency probe (PLAN §7.8) | S1 and S2, seed 1, `--engine langgraph --speed 0.2`, tools on; p50/p95 `wall_ms` per agent type → `results/latency/summary.md`; choose `SIM_SPEED` with `p95_wall_s × SIM_SPEED ≤ 2`; record in PLAN §13.1 (D38) | ~80 min |
| 14. P9 acceptance | Stage 1 suite unchanged (`-m slow`, ~2.5 h); full mandatory-subset check over all det-baseline traces; closed loop `S0,S1,S2,S2-veto,S3,S4 --seeds 1 --engine langgraph --speed <chosen>`: every run finishes (scenario checks may fail; that is a result); full replay per agent (≥ 95 % valid) | 2.5 h + ~5 h + replay |
| 15. Final batches (P10) | `det-final` (deterministic, seeds 1–10, speed 10); `llm-<model>` per model (seeds 1–5, chosen speed); optional ablations `llm-<model>-notools`, `llm-<model>-g5` | 1.6 h + ~24 h per model at speed 0.33 |
| 16. Replay and report | replay of every model and agent on `det-final` (`--engine langgraph`); `bench report --compare …` → `results/comparison.md` | 1–3 h |


Total scenario time is 5 760 s of simulation per seed (S0 1800, S1 360, S2 600, S2-veto 600, S3 900, S4 1500). At `SIM_SPEED` 0.33 that is ~4.8 h per seed and model; see risk R1.


## 8. Decision-Log Candidates (to add when the checkpoint lands)


| Id | Checkpoint | Decision |
|---|---|---|
| D34 | 0 | Hardware and Ollama location (OPEN-6). |
| D35 | 0 | Compared models (OPEN-7). |
| D36 | 1, 8 | Test-only LLM provider `oracle`: drives the LangGraph path with the deterministic answers, renders the context as JSON; used only for fast closed-loop tests, never in comparison batches. |
| D37 | 5 | `bench replay` sampling options `--scenarios`, `--changes-only`, `--limit` for fast checkpoints; full replay at the end. |
| D38 | 13 | Chosen `SIM_SPEED` and the measured latency table. |
| — | 1 | Pinned versions of `langgraph`, `langchain-core`, `langchain-ollama`. |


Each lands together with the matching documentation change (CONFIG_REFERENCE §6 for `provider`, PLAN §7.3 example meta, PLAN §9.3 for replay sampling).


## 9. Risks and Open Points


| Id | Risk | Mitigation / decision needed |
|---|---|---|
| R1 | Benchmark wall time: ~24 h per model for 5 seeds at speed 0.33, mostly spent in calm periods of S0, S3 and S4 where no LLM call happens. | Options (decide after checkpoint 13): (a) run overnight as planned; (b) fewer seeds for the long calm scenarios (changes D22); (c) adaptive pacing: the simulator runs fast while no LLM decision is in flight and slows to the chosen `SIM_SPEED` while one is (changes the time model, PLAN §2.4, and needs a new topic). Not part of this plan unless approved. |
| R2 | Trigger rate: the Machine Agent evaluates on every reading (≈ 3 per simulated second); with one LLM slot, machine decisions can delay zone and factory decisions. Coalescing keeps one pending trigger per agent, but the shared semaphore queues agents. | Measure at checkpoints 11 and 13 (`wall_ms` includes waiting). If waiting dominates: rate-limit decisions per agent in the shell for **both** engines (parity), e.g. at most one machine decision per simulated second. Needs approval (changes D27). |
| R3 | Small models (3B) may fail structured output or tool calling often. | One repair attempt; validity measured at checkpoint 10; a model below 95 % valid is reported as such, not tuned around. |
| R4 | LLM nondeterminism despite `temperature 0` and `seed`. | 5 seeds; model digest and prompt hash in the run metadata. |
| R5 | Context plus prompt exceed `num_ctx`. | Length budget test at checkpoint 3; token usage printed at checkpoints 4 and 10. |
| R6 | Replay runs without tools, so it underestimates latency and the value of the tools. | Latency only from closed-loop runs; replay is for decision agreement. |
| R7 | Windows specifics: Ollama outside Docker, event-loop policy. | `OLLAMA_BASE_URL` per run location; `run_async` as today; the oracle runner test covers the runtime path on Windows. |


## 10. Checkpoint Summary


| CP | Phase | Delivers | Fast validation |
|---|---|---|---|
| 0 | — | OPEN-6, OPEN-7, Ollama with models | `ollama ps`, `/api/tags` |
| 1 | P8 | extra `llm`, `llm.yaml`, `LlmConfig`, compose service | T0 |
| 2 | P8 | stub chat model, decision graph | T0 (graph tests) |
| 3 | P8 | tools, renderers, golden cases | T0 |
| 4 | P8 | `ChatOllama` factory, first real call | T2 smoke |
| 5 | P8 | replay with langgraph + sampling | T0 + sampled replay |
| 6 | P9 | mandatory actions | T0 + small det-trace check |
| 7 | P9 | prompts + loader | T0 |
| 8 | P9 | four deciders, registry, oracle provider | T0 + T1 oracle closed loop |
| 9 | P9 | LLM metrics and run metadata | T0 |
| 10 | P9 | prompt iteration with real LLM | T2 golden + sampled replay |
| 11 | P9 | short real closed loop | one S1 run (~8 min) |
| 12 | P10 | `report --compare` | T0 |
| 13–16 | P9/P10 | latency probe, acceptance, batches, report | T3 (slow) |
