# Industrial Fire Detection & Prevention MAS
Academic prototype of a multi-agent system (MAS) for early fire-precursor detection and autonomous prevention in an automated factory (Industry 5.0). The project compares two ways of designing the decision layer of the same system: classical rule-based agents (finite state machines) and LLM-based agents built with LangGraph.

> **Status:** Stage 1 (deterministic engine, phases P0–P7) is implemented; Stage 2 is in progress: the machine, zone, factory and fire-support agents have LangGraph deciders (replay and closed loop); the comparison runs follow. The implementation follows [docs/PLAN.md](docs/PLAN.md).

## Overview
Instead of reacting to open fire, the system monitors fire precursors: gases ($O_3$, $CO$, $H_2$), smoke, leakage current, phase asymmetry, temperature and its gradient ($\Delta T/\Delta t$). When an anomaly develops, agents act locally before a fire starts: power derating, circuit isolation, micro-suppression and HVAC containment. Evacuation and the fire brigade are involved only if local actions fail.

## Two Decision Engines
The same system runs with one of two decision engines, selected with `DECISION_ENGINE`:

| Stage | `DECISION_ENGINE` | Decision layer |
|---|---|---|
| 1 | `deterministic` | Thresholds, hysteresis, timers, voting and finite state machines in Python. |
| 2 | `langgraph` | The same agents with the decision step delegated to a local LLM (Ollama), orchestrated by LangGraph. |

Everything else is shared by both engines: simulator, perception, sensor diagnostics, crisis execution, MQTT contracts and safety guards. Both engines receive exactly the same information, so differences in results come from the decision method. They are compared on the same simulated scenarios: detection, timing of actions, false alarms and decision latency.

## Architecture
* **Perception layer:** reader agents filter raw sensor data (temperature, gases, energy, airflow, workers).
* **Horizontal layer:** a diagnostic agent rates every sensor (`TRUSTED`, `DEGRADED`, `QUARANTINED`, `DEAD`) and provides substitute values.
* **Local layer:** machine agents assess risk; zone agents run the zone state (`OBSERVATION`, `PREVENTION`, `ESCALATION`) and issue preventive commands.
* **Global and crisis layer:** the factory agent coordinates escalation, evacuation and the operator-confirmed (A4) full evacuation. Suppression, evacuation and fire-brigade support agents carry out the crisis actions.

Runtime components (Docker Compose): Mosquitto (MQTT broker), a Python simulator (scenario player, sensor model, fault injection, mock safety PLC), a Python runtime with all agents, a recorder that logs every message, Node-RED (MQTT flow visualizer and host of a simple HTML dashboard), and Ollama for Stage 2.

## Scenarios
| Id | Scenario | Expected outcome |
|---|---|---|
| S0 | Normal operation with a planned overload | No actions |
| S1 | Arcing in a control cabinet | Derating, isolation, local suppression; handled locally |
| S2 | Li-ion thermal runaway | Escalation, evacuation, fire-brigade brief (S2-veto: operator vetoes full evacuation) |
| S3 | Faulty temperature sensor | Sensor quarantined, no false alarm |
| S4 | Planned overload vs. winding damage | No alarm during the overload; derating when the damage appears |
| S5 | Weak signals: slow insulation fault | Derating while every indicator is still below WARNING, so the arc never happens |
| S6 | Smouldering fire without a machine source | Escalation and evacuation before the smoke becomes dangerous |
| S7 | Contaminated gas sensor | Readings reported as NOTICE, no false alarm and no derating |

S0–S4 and S2-veto form the baseline suite, which the rule-based engine passes. S5–S7 form the challenge suite: each targets a weak point of crisp rules (weak evidence spread over many indicators, a situation no rule covers, an untrustworthy sensor), its expected outcome follows the scenario physics only, and the rule-based engine is expected to fail it. Expected-item windows run from the first moment the data justify an action to the last moment it still helps; results distinguish early, late and missed actions ([docs/PLAN.md](docs/PLAN.md) §6.3–6.4).

## Tech Stack
* **Core:** Python 3.12, asyncio, Pydantic v2, NumPy, aiomqtt
* **Messaging:** Eclipse Mosquitto (MQTT, WebSockets)
* **LLM agents (Stage 2):** LangGraph, LangChain, Ollama (local 3B–7B models)
* **Visualization and infrastructure:** Node-RED, Docker Compose

## Documentation
* [docs/PLAN.md](docs/PLAN.md) — design and implementation plan: architecture, agent logic, simulator, LangGraph design, evaluation, roadmap, decisions
* [docs/MQTT_CONTRACTS.md](docs/MQTT_CONTRACTS.md) — MQTT topics and message formats
* [docs/CONFIG_REFERENCE.md](docs/CONFIG_REFERENCE.md) — environment variables, configuration files, scenario format
* [Project report (PDF)](project-report.pdf.pdf) — original concept (illustrative; the documents above take precedence)

## Getting Started

### Prerequisites
* **Git**
* **Docker** with Compose: Docker Desktop on Windows and macOS, Docker Engine with the Compose plugin on Linux.
* **uv**, which installs Python 3.12+ and every dependency, so no system Python is needed:
  * Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
  * macOS and Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`

  Install uv globally, not inside a virtual environment. Afterwards, open a new terminal and check it with `uv --version`.

Ports used on the host: 1883 (MQTT), 9001 (MQTT over WebSockets, used by the dashboard), 1880 (Node-RED).

### 1. Clone and install
```text
git clone https://github.com/Golonka-Ma/automated-factory-fire-safety.git
cd automated-factory-fire-safety
uv sync
```

`uv sync` creates `.venv/` with Python and all dependencies. Run every Python command through `uv run`; activating the environment is not needed. Copying `.env.example` to `.env` is optional, because every variable has a default ([docs/CONFIG_REFERENCE.md](docs/CONFIG_REFERENCE.md) §1).

### 2. Run the system with the dashboard
```text
docker compose --profile ui up -d --build
```

This starts the broker, simulator, agent runtime, recorder and Node-RED.

* **Dashboard:** http://localhost:1880/ui/. Choose a scenario (e.g. `S1`), a seed and a speed, then press **Load and start**. The page shows block and machine states, sensor verdicts, a live chart, the event log, the A4 banner with the veto button, and the fire-brigade brief.
* **Node-RED editor:** http://localhost:1880/. The **MQTT Flow** tab shows the messages of every layer.
* **Run logs:** `runs/<run_id>.jsonl`.
* **Stop everything:** `docker compose --profile ui down`.

Without `--profile ui`, Node-RED is not started. Runs can then be started with the bench (step 4).

### 3. Run the tests

The bench and the integration tests start their own simulator, runtime and recorder for every run. **Only the broker may be running.** If the full stack from step 2 is up, stop those three services first. Otherwise two simulators and two sets of agents serve the same run:

```text
docker compose stop simulator runtime recorder      # if step 2 is running
docker compose up -d mosquitto                       # otherwise: start the broker only
```

Then:
```text
uv run ruff check . && uv run ruff format --check .    # lint
uv run pytest -m "not integration"                     # unit tests, no broker needed
uv run pytest -m "integration and not slow" -rs        # quick integration tests (minutes)
uv run pytest -m slow -rs                              # full scenario batches (about 2.5 h)
```

Node-RED may keep running during bench runs; the dashboard then shows them live. `tests/integration/test_nodered_ui.py` is skipped when Node-RED is not running.

### 4. Benchmark runs

```text
uv run python -m firesafety.bench run --scenarios S0,S1,S2,S2-veto,S3,S4,S5,S6,S7 --seeds 1-10 --engine deterministic --speed 10 --batch det-baseline
uv run python -m firesafety.bench replay --runs results/det-baseline --agent zone --engine deterministic
uv run python -m firesafety.bench check runs/<run_id>.jsonl
```

* **`run`** writes `results/<batch>/summary.md` (tables per scenario and engine, with the suite and the early, late and missed items), `runs.csv` (one row per run) and `runs.txt`. Several `run` calls with the same `--batch` add their runs to one report. The batch above reports the challenge scenarios S5–S7 as failed by design.
* **`replay`** feeds the recorded decision contexts to a decider and reports the agreement.
* **`check`** evaluates one run log against its scenario.

### 5. First Stage 2 zone decision

Use Python 3.12+ on the host. Install the optional dependencies with `uv sync --extra llm`. The two benchmark models are Qwen2.5 Instruct 7B and 3B, both Q4_K_M on the RTX 5070. Host processes use Ollama at `http://localhost:11434` by default. On Windows with an AMD RX 6800, Ollama runs the models on its Vulkan backend (its ROCm backend on Windows supports only RDNA3 cards); check with `ollama ps` that the model is on the GPU.

```text
uv run --extra llm pytest tests/unit/test_llm_graph.py -q
ollama pull qwen2.5:7b-instruct-q4_K_M
uv run --extra llm pytest tests/integration/test_llm_zone_smoke.py -rs -s
```

The first command exercises the compiled graph and real Ollama client with scripted HTTP responses. The smoke tests print the model's actual proposal and elapsed time. A skipped smoke test means the service or model was unavailable. To repeat with the smaller model, pull `qwen2.5:3b-instruct-q4_K_M` and set `LLM_MODEL` to that exact tag in the shell.

With the broker running as in step 3, generate a small reference batch and replay up to 20 zone decisions. Use a fresh batch name when starting a new experiment.

```text
uv run python -m firesafety.bench run --scenarios S1,S2 --seeds 1 --engine deterministic --speed 10 --batch det-smoke
uv run --extra llm python -m firesafety.bench replay --runs results/det-smoke --agent zone --engine langgraph --scenarios S1 --changes-only --limit 20
```

Replay disables memory tools because the logs contain the decision context only. Each LLM replay writes a fresh result directory with the model, configuration, prompt hash, decisions, errors, wall times and agreement. A valid decision may differ from the deterministic reference.

### 6. LangGraph engine in closed loop

With `DECISION_ENGINE=langgraph` the machine, zone, factory and fire-support agents decide with the LLM. `LLM_AGENTS` limits this to some agent types (e.g. `LLM_AGENTS=zone` for the zone-only setup); the others stay deterministic (PLAN §13.1, D40). LLM decisions run in the background, so the runtime keeps receiving messages while the model answers, and triggers that arrive meanwhile are merged into one more decision.

Fast checks without a model server use the test-only `oracle` provider, which answers with the deterministic decisions through the full LangGraph path (D36):

```text
uv run --extra llm pytest tests/unit/test_llm_agents.py tests/unit/test_llm_runtime_wiring.py -q
uv run --extra llm pytest tests/integration/test_llm_oracle_runner.py -rs        # broker only, ~3 min
uv run --extra llm pytest tests/integration/test_llm_agents_smoke.py -rs -s      # one real decision per agent type
```

Dashboard, with the runtime on the host and the other services in Docker (do not start the compose `runtime` service at the same time):

```text
docker compose --profile ui up -d mosquitto simulator recorder node-red
$env:DECISION_ENGINE = "langgraph"        # PowerShell; bash: export DECISION_ENGINE=langgraph
uv run --extra llm python -m firesafety.runtime
```

Open http://localhost:1880/ui/, choose S1 or S2 and a low speed (with all four agent types on the LLM, start with 0.25 to 0.5). The event log shows the reasons written by the model, and the runtime log shows one line per LLM decision.

Bench, closed loop with scenario checks and metrics (only the broker may run):

```text
uv run --extra llm python -m firesafety.bench run --scenarios S1,S2 --seeds 1 --engine langgraph --speed 1 --batch llm-smoke
```

The run metadata records the model (`LLM_MODEL` or `llm.yaml`), so runs of several models and of the deterministic engine can share one batch and appear as separate rows in `summary.md`. Keep the speed low enough that one decision takes at most about 2 s of simulation time (PLAN §7.8).

### Troubleshooting
* **`uv` not found:** open a new terminal. In VS Code, a virtual environment activated automatically may hide the global `uv`; use a terminal where `uv --version` works.
* **Docker cannot pull an image:** check the connection to Docker Hub with `docker pull eclipse-mosquitto:2`.
* **The dashboard shows "disconnected":** the browser connects to `ws://<host>:9001`; the `mosquitto` service must be running and port 9001 reachable.
* **`other components are connected to the broker`:** the bench refuses to run while another simulator, runtime or recorder is connected (it would disturb every run). Stop the compose services (`docker compose stop simulator runtime recorder`, check with `docker compose ps`) and end leftover `python -m firesafety...` processes of an interrupted run.