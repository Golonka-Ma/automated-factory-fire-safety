# Design Document and Implementation Plan: Fire Detection and Prevention System (MAS / LangGraph)

**Document Version:** 1.1
**Purpose:** Technical specification for implementing agents (AI Coding Agents) and the development team.
**Tech Stack:** Python 3.11+, Eclipse Mosquitto (MQTT), Node-RED, LangGraph, LangChain, Ollama, Pydantic v2, Docker Compose.

---

## 1. Project Analysis and Prototype Scope
### 1.1. System Objective
The system implements the *Ubiquitous Computing* paradigm in an automated factory (Industry 5.0). Instead of reacting to an open fire, the system detects fire precursors (gases: $O_3, CO, H_2$, leakage current, phase asymmetry, gradient $\Delta T/\Delta t$) and takes autonomous preventive actions (derating, power isolation, local micro-suppression, HVAC containment), escalating the incident to the factory level and emergency services (PSP) only in the event of local action failure.

### 1.2. Key Requirement: Dual Architecture (Strategy Pattern)
The system must allow running the same simulation scenarios in two decision-making modes (switched via the `DECISION_ENGINE=deterministic|langgraph` environment variable):
  1. **Deterministic Mode (`deterministic`):** Agents defined in pure Python as independent classes implementing finite state machines (FSM) based on strict threshold rules, trends, and voting logic (2 out of N).
  2. **LLM Agent Mode (`langgraph`):** Agents implemented as dedicated classes wrapping state graphs in **LangGraph**, making decisions based on structured context (Structured Outputs / Tool Calling) using local models (e.g., `qwen2.5:7b`, `llama3.1:8b`) served by **Ollama**.

### 1.3. Simplifying Assumptions (Scope Excluded from Implementation)
For the simulation prototype, the following simplifications relative to the full documentation are assumed:

  * **No Computer Vision (CV):** Image analysis and video streams are omitted. Only raw scalar signals (temperature, gases, voltages/currents) are simulated.
  * **Ideal Actuators (Mock PLC):** Safety PLC hardware layer is assumed absent. Every `cmd/.../{derate,isolate,suppress,containment}` command sent by an agent is immediately and faultlessly acknowledged (`ack/...` with status `DONE`) by the environment simulator.
  * **Simplified Evacuation:** No pathfinding/A* algorithms. `EvacuationAgent` publishes only a list of dangerous zones to avoid (`avoid_zones[]`) and monitors the headcount balance.
  * **Simplified Suppression:** The system does not control extinguishing agent physics. The agents' task is to correctly locate the source (`fire_origin`) and issue a `suppress` command. Upon receiving the command, the simulator automatically starts decaying parameters (unless the scenario assumes Li-ion cell *thermal runaway*).
  * **Stochastic Worker Model:** No real-time position tracking. The simulator periodically publishes the number of people in a zone and random events (`man_down_flag = true` low probability or getting lost in the zone during evacuation).

# Design Document and Implementation Plan: Fire Detection and Prevention System (MAS / LangGraph + Node-RED)

**Document Version:** 3.0 (Two-Stage Prototype Roadmap: Pure Python FSM vs. LangGraph Edge-LLM Benchmark)  
**Purpose:** Technical specification for implementing AI Coding Agents and the development team.  
**Tech Stack:** Python 3.11+ (All Operational, Deterministic & Agentic Logic), Node-RED (MQTT Flow Visualizer, Environment Simulator & WebSocket Dashboard Bridge), Eclipse Mosquitto (MQTT), LangGraph, LangChain, Ollama (Edge-sized models for AMD RX 6800 16GB), Pydantic v2, Docker Compose.

---

## 1. Project Analysis and Prototype Scope

### 1.1. System Objective
The system implements the *Ubiquitous Computing* paradigm in an automated factory (Industry 5.0). Instead of reacting to an open fire, the system detects fire precursors (gases: $O_3, CO, H_2$, leakage current, phase asymmetry, gradient $\Delta T/\Delta t$) and takes autonomous preventive actions (derating, power isolation, local micro-suppression, HVAC containment), escalating the incident to the factory level and emergency services (PSP) only in the event of local action failure.

### 1.2. Two-Stage Development & Research Methodology
The project is structured into two sequential implementation stages designed for an objective comparative benchmark (measuring **detection effectiveness/accuracy** and **reaction latency** across scenarios S1–S4):

* **Stage 1 — Pure Python Deterministic Prototype (`DECISION_ENGINE=deterministic`):**
  * 100% deterministic multi-agent system built in pure Python.
  * All state storage, sliding windows, threshold rules (Section 3.3 of specification), and finite state machines (FSM: `OBSERVATION` $\rightarrow$ `PREVENTION` $\rightarrow$ `ESCALATION`) reside in Python memory.
  * Node-RED operates strictly as a non-intrusive MQTT plugin: generating raw simulated sensor streams, visualizing inter-agent message flows, and displaying state/metrics on the web dashboard.
* **Stage 2 — LangGraph Port of Decision Agents (`DECISION_ENGINE=langgraph`):**
  * **Shared Deterministic Foundation (Reused 1:1 from Stage 1):** Trivial/high-frequency DSP tasks—such as raw data ingestion, noise filtering, gradient calculation ($\Delta T/\Delta t$), and $3\sigma$ sensor health diagnostics—remain pure deterministic Python classes (`Perception` & `Horizontal` layers).
  * **LangGraph Decision Layer:** High-level decision agents (`MachineAgent`, `ZoneAgent`, `FactoryAgent`, `FireSupportAgent`) are ported to **LangGraph** (`StateGraph`) modeling the exact same state transitions (`OBSERVATION` $\rightarrow$ `PREVENTION` $\rightarrow$ `ESCALATION`), augmented with **LangChain Tools** allowing agents to actively query neighbor machine states, historical sensor trends, and factory topology before acting.
  * **Edge Hardware Target (AMD RX 6800, 16 GB VRAM):** Models served via Ollama must be lightweight, edge-compatible models (e.g., `qwen2.5:3b`, `qwen2.5:7b-instruct-q4_K_M`, `llama3.2:3b`, or `phi3.5:3.8b`) with ROCm acceleration, reflecting realistic factory Edge Gateway constraints.

### 1.3. Strict Architectural Boundary: Python vs. Node-RED
* **Operational & Decision-Making Logic (100% Python `mas-runtime`):** All DSP filtering, anomaly detection ($3\sigma$), FSM state transitions, LangGraph reasoning, and crisis coordination **must be implemented exclusively in Python**. Node-RED must **never** contain threshold rules, state transitions, or safety logic.
* **Node-RED Scope (Strictly Two Purposes):**
  1. **Visualizing MQTT Data Flows Between Python Agents:** Live, inspectable flow tabs (`debug` nodes, `node.status` badges, and telemetry taps) mapping how messages propagate across layers (`raw/...` $\rightarrow$ `block/...` $\rightarrow$ `health/...` $\rightarrow$ `factory/...` $\rightarrow$ `cmd/...` $\rightarrow$ `ack/...`).
  2. **Extracting Simulation & Telemetry Data for the Dashboard:** Running the physical environment/scenario simulator, recording reaction timestamps for latency benchmarking, aggregating state snapshots, and streaming them via WebSocket to the standalone web dashboard.

### 1.4. Simplifying Assumptions (Scope Excluded from Implementation)
* **No Computer Vision (CV):** Image analysis and video streams are omitted. Only raw scalar signals (temperature, gases, voltages/currents) are simulated.
* **Ideal Actuators (Mock PLC):** Safety PLC hardware layer is assumed absent. Every `cmd/.../{derate,isolate,suppress,containment}` command sent by a Python agent is immediately acknowledged (`ack/...` with status `DONE`) by the Node-RED simulator.
* **Simplified Evacuation:** No pathfinding/A* algorithms. Python's `EvacuationAgent` publishes only a list of dangerous zones to avoid (`avoid_zones[]`) and monitors headcount balance.
* **Simplified Suppression:** The Node-RED simulator reacts to `suppress` commands by decaying physical parameters according to active scenario rules (unless the scenario simulates Li-ion cell *thermal runaway* in S2).
* **Stochastic Worker Model:** Simulated inside Node-RED; periodically publishes zone occupancy and random `man_down_flag = true` events during evacuation.

---

## 2. System Architecture and Communication Topology

### 2.1. Infrastructure Components (Docker Compose)
The architecture consists of **4 containers**:
1. **`mosquitto`**: MQTT Broker (port `1883`, WebSockets `9001`) serving as the Event Bus for all layers.
2. **`node-red`**: Visualization & Simulation environment built exclusively with **core nodes** (no third-party `node-red-dashboard` required):
   * **Tab 1 — Environment Simulator & Scenario Player:** Generates high-frequency raw telemetry (`raw/...`), interpolates scenario trajectories (S1–S4), injects sensor faults upon UI trigger, and updates physical state when Python agents publish `cmd/#`.
   * **Tab 2 — Inter-Agent MQTT Flow Visualizer:** Subscribes to every MQTT layer (`raw/#`, `block/+/machine/+/+`, `health/#`, `block/+/status`, `factory/#`, `cmd/#`, `ack/#`, `emergency/#`) arranged left-to-right in architectural order with live `node.status` indicators and toggleable `debug` nodes.
   * **Tab 3 — Dashboard Data Extractor, Benchmark Logger & WebSocket Bridge:** Extracts simulation states, Python agent outputs, and reaction-time metrics (`t_anomaly_start` vs. `t_first_cmd_ack`) into `flow` context, pushing updates over WebSocket (`/ws/factory`), while serving standalone UI files (`index.html`, `styles.css`, `app.js`) and `POST /api/sim`.
3. **`ollama`**: Local LLM server configured for AMD ROCm (`HSA_OVERRIDE_GFX_VERSION=10.3.0` for RX 6800) running edge-sized quantized models (`3B`–`7B` parameters, `< 6 GB` VRAM footprint) on port `11434`.
4. **`mas-runtime`**: Python process executing **all** operational, deterministic, and LangGraph agent logic.

### 2.2. Agent Class Hierarchy & Code Reuse Split (Python `mas-runtime`)
All agents inherit from `BaseAgent` (`src/agents/base_agent.py`), which handles MQTT pub/sub, UUIDv7 message headers, and simulation clock synchronization (`sim/clock`).

#### Shared Deterministic Core (~75% of Python codebase — identical in Stage 1 & Stage 2):
* **Perception Layer (`src/agents/perception/`):**
  * `EnergyReaderAgent`: Processes raw samples $I_1, I_2, I_3, U_1, U_2, U_3$, calculates `phase_asymmetry`, `i_leak`, detects `arc_flag`.
  * `TemperatureReaderAgent`: Buffers samples in sliding window, applies median spike filter, calculates `t_max`, `t_avg`, and `dT_dt` ($^\circ\text{C/min}$).
  * `GasPrecursorReaderAgent`: Aggregates $CO, CO_2, O_3, H_2$ readings and `smoke_obscuration`.
  * `AirflowReaderAgent`: Processes ventilation data (`v_air`, `direction`, `hvac_mode`).
  * `WorkerTrackerAgent`: Aggregates raw zone presence events (`occupancy_count`) and `man_down_flag`.
* **Horizontal Layer (`src/agents/horizontal/`):**
  * `DiagnosticAgent`: Monitors `heartbeat`, `rssi`, and neighbor deviations ($>3\sigma$). Issues verdicts (`TRUSTED`, `DEGRADED`, `QUARANTINED`, `DEAD`) and calculates `substitute_value`.
* **Crisis Execution Layer (`src/agents/crisis/`):**
  * `SuppressionAgent`, `EvacuationAgent`: Execute deterministic safety actuation and headcount tracking upon receiving `cmd/...` or `factory/emergency`.

#### Swappable Decision Layer (~25% of Python codebase — switched via `DECISION_ENGINE`):
* **Stage 1 (`src/agents/deterministic/`):**
  * `DeterministicMachineAgent`: Pure Python rule engine evaluating `thresholds.yaml`, sensor health verdicts, and `duty_state == "overload"` adaptive rules.
  * `DeterministicZoneAgent`: Pure Python FSM managing `OBSERVATION` $\leftrightarrow$ `PREVENTION` $\rightarrow$ `ESCALATION`, 2-of-N voting for A3 suppression, and `60s`/`120s` timers.
  * `DeterministicFactoryAgent` & `DeterministicFireSupportAgent`: Global state aggregation, A4 `30s` operator countdown, and template-based PSP brief generation.
* **Stage 2 (`src/agents/langgraph_llm/`):**
  * `LangGraphMachineAgent`, `LangGraphZoneAgent`, `LangGraphFactoryAgent`, `LangGraphFireSupportAgent`: Wrap a compiled LangGraph `StateGraph` modeling the exact same state machine (`OBSERVATION`, `PREVENTION`, `ESCALATION`) and risk levels (`NORMAL`, `NOTICE`, `WARNING`, `CRITICAL`).
  * **Active Sensor & Neighbor Query Tools (`tools.py`):** Unlike passive deterministic agents, LangGraph agents are equipped with read-only inspection tools (e.g., `query_sensor_history(machine_id, metric, window_sec)`, `inspect_neighbor_machines(block_id)`, `check_diagnostic_verdicts(block_id)`) alongside idempotent action tools (`dispatch_machine_command`, `set_hvac_containment`) to actively investigate anomalies before committing to high-cost A2/A3 actions.

---

## 3. Project Directory Structure

```text
fire-prevention-mas/
├── docker-compose.yml              # Orchestration: Mosquitto, Node-RED, Ollama (ROCm), MAS-Runtime
├── pyproject.toml                  # Python dependencies (langgraph, langchain-ollama, paho-mqtt, pydantic, numpy)
├── .env.example                    # Configuration (MQTT_HOST, DECISION_ENGINE, OLLAMA_MODEL)
├── README.md                       # Setup, ROCm GPU config, and benchmark execution guide
│
├── infra/                          # Infrastructure & Node-RED configuration
│   ├── mosquitto/
│   │   └── mosquitto.conf          # Broker configuration (allow_anonymous true, websockets)
│   └── nodered/
│       ├── settings.js             # Configured with httpStatic: '/data/ui' to serve external UI files
│       ├── flows.json              # Node-RED flows: Simulator, MQTT Flow Visualizer, Dashboard Bridge
│       ├── scenarios/              # Scenario definitions mounted into Node-RED (/data/scenarios)
│       │   ├── s1_arc_fault.json   # Arc fault in cabinet SZ-07 (Block B1) -> handled locally
│       │   ├── s2_li_ion.json      # Cell thermal runaway in R-12 (Block B2) -> escalation & PSP
│       │   ├── s3_sensor_fault.json# Drift & spikes of T1 sensor on M1 -> A1 quarantine
│       │   └── s4_overload.json    # Planned overload vs M3 winding damage -> 70% derating
│       └── ui/                     # Separated Frontend Files (served natively by Node-RED)
│           ├── index.html          # Main Dashboard, Benchmark Metrics & Simulator Control HTML
│           ├── styles.css          # Dark industrial theme, responsive grid, status badges
│           └── app.js              # WebSocket client, Canvas charts, latency table, REST API triggers
│
├── config/                         # Declarative factory & threshold configuration for Python MAS
│   ├── factory_topology.yaml       # Definition of blocks (B1, B2), machines (SZ-07, R-12, M1, M3)
│   └── thresholds.yaml             # NOTICE, WARNING, CRITICAL thresholds (used strictly by Python)
│
├── src/                            # Python Multi-Agent System (ALL operational & decision logic)
│   ├── common/
│   │   ├── __init__.py
│   │   ├── schemas.py              # Pydantic v2 models for raw readings, MQTT messages, and state store
│   │   ├── enums.py                # RiskLevel, SystemState, FireClass, HealthVerdict, AuthorityLevel
│   │   ├── mqtt_client.py          # Asynchronous MQTT wrapper with UUIDv7 support
│   │   ├── state_store.py          # Thread-safe in-memory state & rolling history store (used by FSM & LG tools)
│   │   └── config_loader.py        # Loading YAML and environment variables
│   │
│   ├── agents/
│   │   ├── base_agent.py           # Base class BaseAgent (lifecycle, MQTT subscriptions, sim/clock sync)
│   │   ├── perception/             # Shared Stage 1 & 2: Energy, Temperature, Gas, Airflow, Worker Readers
│   │   ├── horizontal/             # Shared Stage 1 & 2: DiagnosticAgent (3-sigma statistics, quarantine)
│   │   ├── deterministic/          # Stage 1: Deterministic Machine, Zone, Factory, FireSupport Agents
│   │   ├── langgraph_llm/          # Stage 2: LangGraph StateGraphs, Sensor Query Tools & Edge-LLM Agents
│   │   └── crisis/                 # Shared Stage 1 & 2: SuppressionAgent, EvacuationAgent
│   │
│   └── main.py                     # Agent registry instantiating the system per DECISION_ENGINE
│
└── tests/                          # Unit, integration, and benchmark comparison tests
    ├── test_schemas.py
    ├── test_perception_agents.py
    └── test_benchmark_e2e.py       # Automated runner comparing Deterministic vs. LangGraph latency & accuracy
```

---

## 4. Node-RED Architecture: MQTT Flow Visualization & Dashboard Data Extraction

Node-RED uses **zero external dashboard plugins** and contains **zero operational/decision rules**. Everything runs on built-in core nodes (`inject`, `function`, `mqtt in`, `mqtt out`, `http in`, `http response`, `file in`, `websocket out`, `link in/out`, `debug`).

### 4.1. Separating UI Files from `flows.json`
1. **`docker-compose.yml`** mounts `./infra/nodered/ui` to `/data/ui` and `./infra/nodered/scenarios` to `/data/scenarios` inside the `node-red` container.
2. **`infra/nodered/settings.js`** enables static asset serving:
   ```javascript
   httpStatic: '/data/ui',
   httpStaticRoot: '/ui/', // Serves /data/ui/styles.css at http://localhost:1880/ui/styles.css
   ```
3. **Entry Route (`GET /factory`)**:
   * `http in` (`GET /factory`) $\rightarrow$ `file in` (`/data/ui/index.html`) $\rightarrow$ `http response` (`Content-Type: text/html; charset=utf-8`).

### 4.2. Tab 1: Environment Simulator & Scenario Player (`tab_sim`)
* **Scenario & Fault Control (`POST /api/sim`)**:
  * `{ "action": "scenario", "value": "S1|S2|S3|S4|NORMAL" }` — loads scenario JSON from `/data/scenarios/` via `file in` + `json` node, records `anomaly_start_sim_time` for benchmarking, and initializes `global.sim`.
  * `{ "action": "speed", "value": 1|2|5|10 }` — adjusts simulation time step $\Delta t_{sim} = \Delta t_{real} \times \text{speed\_multiplier}$.
  * `{ "action": "inject", "value": "SPIKE|STALE|OUT_OF_RANGE|GARBAGE|MAN_DOWN" }` — pushes one-off raw anomalies into `sim.queue` to test Python Reader/Diagnostic agents.
  * `{ "action": "veto" }` / `{ "action": "reset" }` — publishes operator inputs to `sim/control` for Python `FactoryAgent`.
* **5 Hz Telemetry Generator (`inject` every `0.2s`)**: Advances `sim.sim_time_sec`, interpolates trajectories ($O_3, CO, H_2, T_{base}, I_{base}, I_{leak}$) with Gaussian noise, and publishes to `raw/block/<b>/machine/<m>/sensors`, `raw/block/<b>/zone/sensors`, and `sim/clock`.
* **Actuator Physics Response (`mqtt in` on `cmd/#`)**: Updates physical state in `global.sim` upon receiving Python commands and publishes `ack/<scope>/<target>/<action>` (`{"status": "DONE"}`).

### 4.3. Tab 2: Inter-Agent MQTT Flow Visualizer (`tab_mqtt_viz`)
Dedicated purely to **observability of MQTT traffic between Python agents**, arranged in 5 columns matching the MAS hierarchy:
1. **Column 1 — Raw Simulator Output:** `raw/#` $\rightarrow$ `node.status` badge + `debug` node.
2. **Column 2 — Python Perception Layer:** `block/+/machine/+/energy`, `temperature`, `gases`, `block/+/airflow/+`, `block/+/employee/+` $\rightarrow$ `node.status` badge + `debug` node.
3. **Column 3 — Python Horizontal Layer:** `health/+/verdict` $\rightarrow$ `node.status` badge (`TRUSTED` green, `DEGRADED` yellow, `QUARANTINED`/`DEAD` red) + `debug` node.
4. **Column 4 — Python Local & Global Decision Agents:** `block/+/machine/+/status`, `block/+/status`, `factory/#` $\rightarrow$ `node.status` badge (`RiskLevel`, `SystemState`, LLM `reasoning` summary) + `debug` node.
5. **Column 5 — Python Commands, ACKs & Crisis:** `cmd/#`, `ack/#`, `emergency/#` $\rightarrow$ `node.status` badge + `debug` node.

All branches forward messages via `link out` to Tab 3.

### 4.4. Tab 3: Dashboard Data Extractor, Benchmark Tracker & WebSocket Bridge (`tab_bridge`)
* Aggregates incoming MQTT messages from Tab 2 (`link in`) into a normalized `flow` state snapshot (`sim_clock`, `machines`, `blocks`, `health_verdicts`, `factory_state`, `active_commands`, `psp_brief`, `event_log`, and rolling chart series).
* **Benchmark Metrics Extractor:** Automatically measures and records key comparison metrics per scenario run:
  * `time_to_notice_sec` / `time_to_warning_sec` / `time_to_critical_sec` (in `sim_time_sec`)
  * `first_action_latency_ms` (wall-clock inference/decision latency from threshold breach to `cmd/...` publication)
  * `false_alarm_count` (specifically tracked during `S3` sensor fault and `S4` planned overload)
  * `llm_tool_calls_count` & `llm_tokens_per_sec` (in `langgraph` mode)
* Streams the JSON snapshot at 1 Hz (and on state transitions) via `websocket out` (`/ws/factory`).

---

## 5. Stage 2 LangGraph Architecture & Edge-LLM Optimization (RX 6800 16 GB)

To ensure fair comparison with Stage 1 while running smoothly on an **AMD RX 6800 (16 GB VRAM)**:

1. **Same State Graph Topology:** Each `LangGraph*Agent` implements a `StateGraph` whose nodes and conditional edges mirror the exact states of the deterministic specification (`OBSERVATION` $\rightarrow$ `PREVENTION` $\rightarrow$ `ESCALATION`), ensuring identical state semantics on MQTT topics.
2. **Event-Driven Gate (Zero Idle LLM Overhead):**
   * `LangGraphMachineAgent` and `LangGraphZoneAgent` do **not** invoke Ollama every 1 second when the factory is calm.
   * A fast Python pre-filter checks if all readings are `< 0.8 * NOTICE` and no `DEGRADED`/`QUARANTINED` verdicts or neighbor alerts exist. If calm, it immediately emits `NORMAL` / `OBSERVATION` in `< 1 ms`.
   * Once any indicator crosses `0.8 * NOTICE` or a state transition is candidate, the agent enters its LangGraph `StateGraph`.
3. **Active Sensor & Context Query Tools (`src/agents/langgraph_llm/tools.py`):**
   * Backed by `InMemoryStateStore` (`src/common/state_store.py`), the LLM can invoke lightweight read tools during its reasoning step:
     * `get_machine_telemetry_window(block_id, machine_id, seconds=30)`: Retrieves recent filtered trends ($\Delta T/\Delta t$, $O_3$, $CO$, $H_2$, $I_{leak}$) to verify whether an anomaly is rising or stabilizing.
     * `get_zone_peer_statuses(block_id)`: Checks neighboring machines and zone airflow in the same block (e.g., to distinguish localized cabinet arcing in `SZ-07` from general block heating or cross-machine smoke propagation).
     * `get_sensor_health_report(block_id, machine_id)`: Inspects `DiagnosticAgent` verdicts (`TRUSTED`, `DEGRADED`, `QUARANTINED`) so the LLM ignores quarantined sensors.
   * Action tools (`issue_derate_command`, `issue_isolate_command`, `issue_suppress_command`, `issue_containment_command`) are strictly idempotent and bound to the agent's authority level (`A2`/`A3`).
4. **Edge Model Selection (Ollama + ROCm):**
   * Primary model: `qwen2.5:7b-instruct-q4_K_M` (~4.7 GB VRAM) or `qwen2.5:3b` (~2.0 GB VRAM) for ultra-low latency (`< 400 ms` per decision turn on RX 6800), using `temperature=0.0` and Pydantic structured outputs (`with_structured_output`).

---

## 6. Implementation Plan (Two-Stage Execution Roadmap)

### Stage 1: Pure Python Deterministic System + Node-RED Flow Visualizer & Simulator

#### Phase 1.1: Infrastructure, Node-RED Setup & Declarative Scenarios
1. Create `docker-compose.yml` (`mosquitto`, `node-red` with `/data/ui` and `/data/scenarios` mounts, `mas-runtime`, and `ollama` profile).
2. Configure `infra/nodered/settings.js` (`httpStatic: '/data/ui'`, `httpStaticRoot: '/ui/'`).
3. Create declarative scenario JSON files in `infra/nodered/scenarios/` (`s1_arc_fault.json`, `s2_li_ion.json`, `s3_sensor_fault.json`, `s4_overload.json`) plus `config/factory_topology.yaml` and `config/thresholds.yaml`.

#### Phase 1.2: Node-RED Simulator, MQTT Flow Visualizer & Standalone Web UI
1. Implement standalone UI files in `infra/nodered/ui/` (`index.html`, `styles.css`, `app.js`) including the live **Benchmark Comparison Panel** (displaying detection times, reaction latency, and false alarm counters).
2. Build `infra/nodered/flows.json` with:
   * **Tab 1 (`Environment Simulator`)**: `POST /api/sim`, `file in` scenario loader, 5 Hz physics engine, and `cmd/#` actuator physics listener.
   * **Tab 2 (`MQTT Inter-Agent Flow Visualizer`)**: Layer-by-layer `mqtt in` subscribers with live `node.status` badges and debug taps.
   * **Tab 3 (`Dashboard Data Bridge & Web UI`)**: `link in` state & benchmark extractor, 1 Hz `websocket out` (`/ws/factory`), and `GET /factory` static route.

#### Phase 1.3: Python Shared Core, Perception, Horizontal & Deterministic Agents
1. Implement `src/common/` (`enums.py`, `schemas.py`, `mqtt_client.py`, `state_store.py`, `config_loader.py`).
2. Implement `BaseAgent` synchronized with `sim/clock` (`sim_time_sec`).
3. Implement shared deterministic Perception Readers (`Energy`, `Temperature`, `GasPrecursor`, `Airflow`, `WorkerTracker`) and `DiagnosticAgent` ($3\sigma$ quarantine).
4. Implement Stage 1 deterministic decision agents (`DeterministicMachineAgent`, `DeterministicZoneAgent`, `DeterministicFactoryAgent`, `DeterministicFireSupportAgent`) and Crisis agents (`SuppressionAgent`, `EvacuationAgent`).
5. Run all 4 scenarios (`S1`–`S4`) in `DECISION_ENGINE=deterministic` mode and record baseline effectiveness and reaction-time metrics.

---

### Stage 2: LangGraph Decision Layer Port & Comparative Benchmark

#### Phase 2.1: Edge-LLM Gateway & Sensor Inspection Tools
1. Configure `ollama` container with ROCm support for AMD RX 6800 and pull lightweight edge models (`qwen2.5:7b-instruct-q4_K_M`, `qwen2.5:3b`).
2. Implement `src/agents/langgraph_llm/llm_factory.py` (deterministic `temperature=0.0`, Pydantic structured outputs) and `tools.py` (sensor history/neighbor query tools + idempotent MQTT actuation tools).

#### Phase 2.2: LangGraph StateGraph Agents
1. Implement `LangGraphMachineAgent`, `LangGraphZoneAgent`, `LangGraphFactoryAgent`, and `LangGraphFireSupportAgent` modeling the Stage 1 state graph (`OBSERVATION` $\rightarrow$ `PREVENTION` $\rightarrow$ `ESCALATION`) with the Event-Driven Gate.
2. Stream LLM `reasoning` and tool-call traces to MQTT (`block/<b>/machine/<m>/status`, `block/<b>/status`) so they appear live in Node-RED Tab 2 and the Web UI feed.

#### Phase 2.3: Comparative Evaluation (`Deterministic` vs. `LangGraph`)
1. Execute identical runs of `S1`–`S4` (plus injected fault tests) in `DECISION_ENGINE=langgraph` mode across `3B` and `7B` edge models.
2. Compare Stage 1 vs. Stage 2 metrics captured by Node-RED's Benchmark Extractor:
   * **Effectiveness:** True positive rate on `S1`/`S2`, false positive suppression on `S3` (sensor fault) and `S4` (planned overload), and appropriateness of selected actions (`derate`, `isolate`, `suppress`, `containment`).
   * **Reaction Time:** Simulation time to state transition (`sim_time_sec`) and wall-clock inference latency (`ms`).

---

## 7. Implementation Best Practices

* **Zero Decision Logic in Node-RED:** Never implement threshold comparisons, sensor voting, state machines, or safety interlocks inside Node-RED `function` nodes. Node-RED is strictly a simulator, MQTT traffic visualizer, and dashboard data bridge.
* **Simulation Clock Synchronization (`sim/clock`):** All time windows in Python Reader Agents ($\Delta T/\Delta t$) and FSM/LangGraph timers (`60s` CRITICAL escalation, `30s` A4 operator countdown) must rely on `sim_time_sec` published by Node-RED rather than wall-clock `time.time()`, while wall-clock timestamps are logged separately to measure LLM inference latency.
* **Clean Layer Separation:** Higher-layer Python agents (`MachineAgent`, `ZoneAgent`) never subscribe to `raw/...` topics; they consume only filtered 1 Hz streams published by Python Reader Agents (and query `InMemoryStateStore` via LangGraph tools in Stage 2).
* **Edge VRAM Discipline (RX 6800 16 GB):** Instantiate a single shared `ChatOllama` client configuration across agents (`keep_alive="10m"`, `num_ctx=4096`) to prevent model reloading thrashing and keep VRAM usage well below 8 GB.
## 2. System Architecture and Communication Topology
### 2.1. Infrastructure Components (Docker Compose)

1. **`mosquitto`**: MQTT Broker (port `1883`, WebSockets `9001`) serving as an Event Bus for all layers.
2. **`node-red`**: Visualization layer (Live Dashboard), scenario control panel (triggering scenarios S1-S4 from JSON files, simulating operator objection A4), and event logging.
3. **`ollama`**: Local LLM server with GPU support (port `11434`).
4. **`simulator`**: Physics engine and JSON scenario player. Publishes **high-frequency raw readings** (e.g., 5-10 Hz) to `raw/...` topics, responds to `cmd/...` commands, and manages worker state.
5. **`mas-runtime`**: Main process launching the complete agent class hierarchy (Perception, Horizontal, Local, Global, and Crisis Layers).

### 2.2. Agent Class Hierarchy (Full Separation of Concerns)
All layers are implemented as explicit, separate classes inheriting from `BaseAgent`:

  * **Perception Layer (Reader Agents — shared deterministic DSP base):**
  Receive the high-frequency raw stream (`raw/block/<b>/...`) from the simulator, perform noise filtering, windowed averaging, feature extraction (e.g., $\Delta T/\Delta t$, phase asymmetry), and publish normalized data at a lower frequency (1 Hz) along with their own `heartbeat` and `link`.
    * `EnergyReaderAgent`: Processes raw samples $I_1, I_2, I_3, U_1, U_2, U_3$, calculates `phase_asymmetry`, `i_leak`, detects `arc_flag`.
    * `TemperatureReaderAgent`: Buffers temperature samples, filters impulse noise, calculates `t_max`, `t_avg`, and the gradient `dT_dt` ($^\circ\text{C/min}$).
    * `GasPrecursorReaderAgent`: Aggregates $CO, CO_2, O_3, H_2$ readings and `smoke_obscuration`.
    * `AirflowReaderAgent`: Processes ventilation data (`v_air`, `direction`, `hvac_mode`).
    * `WorkerTrackerAgent`: Aggregates raw zone presence events (`occupancy_count`) and `man_down_flag` flags.
  * **Horizontal Layer:**
    * `DiagnosticAgent`: Monitors `heartbeat`, `rssi`, and neighbor deviations ($>3\sigma$). Issues verdicts (`TRUSTED`, `DEGRADED`, `QUARANTINED`, `DEAD`) and calculates `substitute_value`.
  * **Local Layer (Available in `Deterministic*` and `LangGraph*` variants):**
    * `DeterministicMachineAgent` / `LangGraphMachineAgent`: Aggregates processed data from reader agents for a given machine (accounting for diagnostic verdicts), assesses `risk_level`, and classifies the fire (`FireClass`).
    * `DeterministicZoneAgent` / `LangGraphZoneAgent`: Aggregates machine statuses, airflow, and human presence. Manages zone state (`OBSERVATION`, `PREVENTION`, `ESCALATION`), issues A2 commands (`derate`, `isolate`, `containment`), and orders A3 (`suppress`).
  * **Global and Crisis Layers (Available in `Deterministic*` and `LangGraph*` variants):**
    * `DeterministicFactoryAgent` / `LangGraphFactoryAgent`: Aggregates zone states, manages global factory state, coordinates escalation and the A4 procedure (30s countdown for operator reaction).
    * `SuppressionAgent`: Handles confirmation logic and reporting of extinguishing system states (`READY`, `DISCHARGED`).
    * `EvacuationAgent`: Determines zones to avoid (`avoid_zones`), counts evacuated personnel, and detects `man_down_flag`.
    * `DeterministicFireSupportAgent` / `LangGraphFireSupportAgent`: Generates the PSP package (`factory/brief/<incident-id>`).

## 3. Project Directory Structure

```text
fire-prevention-mas/
├── docker-compose.yml              # Orchestration: Mosquitto, Node-RED, Ollama, Simulator, MAS
├── pyproject.toml                  # Python dependencies (langgraph, langchain-ollama, paho-mqtt, pydantic, numpy)
├── .env.example                    # Configuration (MQTT_HOST, DECISION_ENGINE, OLLAMA_MODEL)
├── README.md                       # Setup and testing instructions
│
├── infra/                          # Infrastructure configuration
│   ├── mosquitto/
│   │   └── mosquitto.conf          # Broker configuration (allow_anonymous true, websockets)
│   └── nodered/
│       ├── flows.json              # Ready Node-RED flow: Dashboard + Scenario Trigger
│       └── settings.js
│
├── config/                         # Declarative factory, threshold, and scenario configuration
│   ├── factory_topology.yaml       # Definition of blocks (B1, B2), machines (SZ-07, R-12, M1, M3), sensor neighborhoods
│   ├── thresholds.yaml             # NOTICE, WARNING, CRITICAL thresholds (matching section 3.3.2 of doc)
│   └── scenarios/                  # Declarative scenario definitions in JSON (instead of hardcoding in Python)
│       ├── s1_arc_fault.json       # Arc fault in cabinet SZ-07 (Block B1) -> handled locally
│       ├── s2_li_ion.json          # Cell thermal runaway in R-12 (Block B2) -> escalation and PSP
│       ├── s3_sensor_fault.json    # Drift and spikes of T1 sensor on machine M1 -> A1 quarantine
│       └── s4_overload.json        # Planned overload vs M3 winding damage -> 70% derating
│
├── src/
│   ├── common/                     # Shared models and utilities
│   │   ├── __init__.py
│   │   ├── schemas.py              # Pydantic v2 models for raw readings and MQTT messages
│   │   ├── enums.py                # RiskLevel, SystemState, FireClass, HealthVerdict, AuthorityLevel
│   │   ├── mqtt_client.py          # Asynchronous MQTT wrapper with UUIDv7 support
│   │   └── config_loader.py        # Loading YAML, scenario JSONs, and environment variables
│   │
│   ├── simulator/                  # Universal simulation engine driven by JSON files
│   │   ├── __init__.py
│   │   ├── engine.py               # Main simulation loop (publishes raw/... data at high frequency)
│   │   ├── scenario_player.py      # Time trajectory interpolator from config/scenarios/*.json files
│   │   ├── actuator_effects.py     # Physical modifiers upon receiving cmd (derate, isolate, suppress)
│   │   └── workers.py              # Simplified worker model (count in zone + random man_down)
│   │
│   ├── agents/                     # Agent class hierarchy
│   │   ├── base_agent.py           # Base class BaseAgent (lifecycle, MQTT subscriptions, event queue)
│   │   │
│   │   ├── perception/             # PERCEPTION LAYER (Reader Agents - raw/... stream aggregation)
│   │   │   ├── __init__.py
│   │   │   ├── base_reader.py      # Common time window logic, noise filtering, and heartbeat
│   │   │   ├── energy_agent.py     # EnergyReaderAgent class
│   │   │   ├── temperature_agent.py# TemperatureReaderAgent class (calculating dT/dt)
│   │   │   ├── gas_agent.py        # GasPrecursorReaderAgent class
│   │   │   ├── airflow_agent.py    # AirflowReaderAgent class
│   │   │   └── worker_agent.py     # WorkerTrackerAgent class
│   │   │
│   │   ├── horizontal/             # HORIZONTAL LAYER
│   │   │   ├── __init__.py
│   │   │   └── diagnostic_agent.py # DiagnosticAgent class (3-sigma statistics, quarantine, substitute values)
│   │   │
│   │   ├── deterministic/          # APPROACH 1: Deterministic Agent Classes (FSM)
│   │   │   ├── __init__.py
│   │   │   ├── machine_agent.py    # DeterministicMachineAgent class
│   │   │   ├── zone_agent.py       # DeterministicZoneAgent class
│   │   │   ├── factory_agent.py    # DeterministicFactoryAgent class
│   │   │   └── fire_support_agent.py # DeterministicFireSupportAgent class
│   │   │
│   │   ├── langgraph_llm/          # APPROACH 2: LLM Agent Classes (LangGraph + Ollama)
│   │   │   ├── __init__.py
│   │   │   ├── llm_factory.py      # ChatOllama configuration (Structured Outputs / Tool Calling)
│   │   │   ├── tools.py            # LangChain tools publishing MQTT commands (cmd/...)
│   │   │   ├── prompts.py          # System prompt templates for individual agents
│   │   │   ├── machine_agent.py    # LangGraphMachineAgent class (with internal StateGraph)
│   │   │   ├── zone_agent.py       # LangGraphZoneAgent class (with internal StateGraph + ToolNode)
│   │   │   ├── factory_agent.py    # LangGraphFactoryAgent class (with internal StateGraph)
│   │   │   └── fire_support_agent.py # LangGraphFireSupportAgent class (PSP report generation)
│   │   │
│   │   └── crisis/                 # Shared crisis agent execution classes
│   │       ├── __init__.py
│   │       ├── suppression_agent.py# SuppressionAgent class
│   │       └── evacuation_agent.py # EvacuationAgent class
│   │
│   └── main.py                     # Agent registry instantiating the system per DECISION_ENGINE
│
└── tests/                          # Unit and integration tests
    ├── test_schemas.py
    ├── test_perception_agents.py
    ├── test_scenario_player.py
    └── test_agents_e2e.py
```

## 4. Declarative Scenario Format (`config/scenarios/*.json`)

Instead of hardcoding the logic of each scenario in Python code, the simulator loads JSON files defining:
  1. Initial conditions of machines and zones.
  2. Parameter trajectories as keyframes (with linear/exponential interpolation and Gaussian noise).
  3. Discrete events (e.g., injecting an electrical arc `arc_flag`, sensor failure, planned `overload`).
  4. Physical reaction rules to agent actions (e.g., whether `suppress` successfully extinguishes the fire, or whether cell *thermal runaway* occurs).

### Example structure of `config/scenarios/s1_arc_fault.json`:

```json
{
  "scenario_id": "S1",
  "name": "Arc fault in control cabinet SZ-07",
  "description": "Rise of O3, CO, and leakage current before smoke appears. Handled locally.",
  "duration_sec": 300,
  "sample_rate_hz": 5,
  "initial_state": {
    "blocks": {
      "B1": { "occupancy": 3, "airflow_v": 1.2 },
      "B2": { "occupancy": 1, "airflow_v": 1.5 }
    },
    "machines": {
      "B1.SZ-07": {
        "duty_state": "running",
        "t_base": 38.0,
        "i_base": [15.0, 15.1, 14.9],
        "u_base": [230.0, 231.0, 229.0],
        "i_leak": 4.0,
        "o3": 20.0,
        "co": 3.0,
        "h2": 0.0,
        "smoke": 0.0
      }
    }
  },
  "trajectories": [
    {
      "target": "B1.SZ-07",
      "parameter": "o3",
      "noise_std": 3.5,
      "keyframes": [
        { "t": 0, "value": 20.0 },
        { "t": 60, "value": 85.0 },
        { "t": 90, "value": 145.0 },
        { "t": 135, "value": 205.0 }
      ]
    },
    {
      "target": "B1.SZ-07",
      "parameter": "co",
      "noise_std": 0.8,
      "keyframes": [
        { "t": 0, "value": 3.0 },
        { "t": 90, "value": 18.0 },
        { "t": 135, "value": 38.0 }
      ]
    },
    {
      "target": "B1.SZ-07",
      "parameter": "t_base",
      "noise_std": 0.3,
      "keyframes": [
        { "t": 0, "value": 38.0 },
        { "t": 90, "value": 48.0 },
        { "t": 135, "value": 61.0 }
      ]
    },
    {
      "target": "B1.SZ-07",
      "parameter": "i_leak",
      "noise_std": 0.5,
      "keyframes": [
        { "t": 0, "value": 4.0 },
        { "t": 110, "value": 12.0 },
        { "t": 135, "value": 42.0 }
      ]
    }
  ],
  "discrete_events": [
    { "t": 135, "target": "B1.SZ-07", "set": { "arc_flag": true } }
  ],
  "actuator_responses": {
    "B1.SZ-07": {
      "on_derate": { "heat_generation_factor": 0.6, "gas_rate_factor": 0.7 },
      "on_isolate": { "i_base": [0.0, 0.0, 0.0], "i_leak": 0.0, "arc_flag": false },
      "on_suppress": {
        "extinguishes": true,
        "decay_time_sec": 30,
        "target_values": { "o3": 25.0, "co": 4.0, "t_base": 35.0 }
      }
    }
  }
}
```

*(Similarly, files `s2_li_ion.json` with `"extinguishes": false` for simulating uncontrolled cell decay, `s3_sensor_fault.json` with single sensor `T1` drift injection, and `s4_overload.json` with `duty_state` change to `overload` are created.)*

## 5. Data Contracts and MQTT Stream Flow (`src/common/schemas.py`)

The system separates the raw measurement stream from the simulator (`raw/...`) from processed agent messages compliant with the Data Dictionary:

1. **High-frequency raw stream (Simulator $\rightarrow$ Reader Agents, 5-10 Hz):**
   * `raw/block/<b>/machine/<m>/sensors`: raw physical samples (`raw_i: list[float]`, `raw_u: list[float]`, `raw_i_leak: float`, `raw_arc: bool`, `raw_temps: dict[str, float]` e.g., `{"T1": 45.1, "T2": 44.9, "T3": 45.0}`, `raw_gases: dict[str, float]`, `duty_state: str`).
   * `raw/block/<b>/zone/sensors`: raw zone sensors (`co_zone`, `smoke_zone`, `v_air`, `direction`, `workers_present: list[str]`, `worker_fallen_id: Optional[str]`).

2. **Perception Layer (Reader Agents $\rightarrow$ Machine/Zone/Diagnostic Agents, 1 Hz):**
   * `block/<b>/machine/<m>/energy` (`EnergyReaderAgent`)
   * `block/<b>/machine/<m>/temperature` (`TemperatureReaderAgent` — contains calculated `dT_dt`)
   * `block/<b>/machine/<m>/gases` (`GasPrecursorReaderAgent`)
   * `block/<b>/airflow/<airflow-id>` (`AirflowReaderAgent`)
   * `block/<b>/employee/<employee-id>` (`WorkerTrackerAgent`)
   * `health/<node>/heartbeat` and `health/<node>/link` (emitted by every Reader Agent)

3. **Horizontal Layer (`DiagnosticAgent` $\rightarrow$ `MachineAgent`, `ZoneAgent`):**
   * `health/<node>/verdict`: `verdict` (`TRUSTED`, `DEGRADED`, `QUARANTINED`, `DEAD`), `substitute_value`, `reason`.

4. **Local, Global, Command, and Crisis Layers (per Data Dictionary):**
   * `block/<b>/machine/<m>/status`
   * `block/<b>/status`
   * `factory/status`, `factory/emergency`, `factory/brief/<incident-id>`
   * `cmd/<scope>/<target>/<action>` and `ack/<scope>/<target>/<action>`
   * `emergency/suppression`, `emergency/evacuation`
   * `sim/control` (Node-RED control: loading scenario JSON file, changing `speed_multiplier`, sending `operator_veto`).

## 6. Environment Simulator and Node-RED Control

### 6.1. Simulation Engine (`src/simulator/engine.py`)
The simulator operates in an `asyncio` loop with a step $\Delta t = 1\text{s}$ (scalable via `speed_multiplier`, e.g., `5x` for fast testing of 90-minute scenarios like S4).
* Maintains physical machine states (`SZ-07`, `R-12`, `M1`, `M3`) and zones (`B1`, `B2`) in memory.
* Listens on `cmd/#`:
  * Upon receiving `derate` (e.g., 70%): reduces generated heat and power consumption in the physical machine model.
  * Upon receiving `isolate`: sets current to `0 A`, disables `arc_flag`, starts slow machine cooling.
  * Upon receiving `suppress`: in scenario S1, extinguishes the fire (drop in $CO, O_3, T$ within 25 seconds). In scenario S2 (Li-ion *thermal runaway*), inert suppression **does not stop** the increase of $H_2$ and temperature (per documentation, p. 32).
  * Immediately returns `ack/<scope>/<target>/<action>` with status `DONE`.
* **Worker Simulation (`workers.py`):** Publishes status for each block every 5 seconds. In evacuation mode, workers leave the block at a rate of ~2 people / 5s, with a 5% chance of a `man_down_flag = true` event for a random worker ID.

### 6.2. Node-RED Integration (`infra/nodered/flows.json`)
Node-RED serves two functions:
1. **Simulation Control Panel (UI Dashboard):**
   * Buttons to start scenarios: `[Start S1: Arc Fault]`, `[Start S2: Li-ion Runaway]`, `[Start S3: Sensor Failure]`, `[Start S4: Overload vs Windings]`, `[Reset Simulation]`.
   * Simulation time acceleration slider (`1x`, `2x`, `5x`, `10x`).
   * Operator intervention button for level A4: `[OPERATOR VETO (A4 VETO)]` active during the 30-second countdown.
2. **Live Monitoring Dashboard:**
   * Live charts (Ozone, $CO$, $H_2$, Temperature, Leakage current) subscribing to `block/#` topics.
   * Zone status controls (`OBSERVATION` / `PREVENTION` / `ESCALATION`) and diagnostic verdicts (`TRUSTED` / `QUARANTINED`).
   * Log window presenting agent decision justifications (`reason` / `reasoning` from LLM) and the generated PSP report.


## 7. Agent Class Design Pattern

To keep the code clean and modular, each agent is an independent class inheriting from `BaseAgent`.

### 7.1. Example: Perception Layer (`src/agents/perception/temperature_agent.py`)
```python
class TemperatureReaderAgent(BaseAgent):
    """
    Temperature Reader Agent:
    - Subscribes to high-frequency raw stream (raw/block/<b>/machine/<m>/sensors).
    - Buffers samples in a sliding window (e.g., 10 seconds).
    - Filters out single noise spikes (median filter).
    - Calculates change gradient dT/dt [°C/min].
    - Publishes normalized state every 1s to block/<b>/machine/<m>/temperature.
    """
    def __init__(self, block_id: str, machine_id: str, sensor_id: str, mqtt_client: AsyncMqttClient):
        super().__init__(agent_id=f"reader.temp.{block_id}.{machine_id}.{sensor_id}", mqtt_client=mqtt_client)
        self.window = deque(maxlen=50)  # 10s at 5Hz
        ...
```

### 7.2. Example: Dual Machine Agent Implementation
The common `AbstractMachineAgent` interface defines subscriptions (`energy`, `temperature`, `gases`, `health/+/verdict`) and the abstract method `async def evaluate_machine_state(self) -> MachineStatusMessage`:

* **`DeterministicMachineAgent(AbstractMachineAgent)`** (`src/agents/deterministic/machine_agent.py`):
  * Implements deterministic threshold rules from `config/thresholds.yaml`.
  * Handles adaptive thresholds for `duty_state == "overload"` under symmetrical phases.
  * Accounts for `QUARANTINED`/`DEGRADED` verdicts from `DiagnosticAgent`.

* **`LangGraphMachineAgent(AbstractMachineAgent)`** (`src/agents/langgraph_llm/machine_agent.py`):
  * Features its own internal class-contained LangGraph graph (`self.graph = self._build_graph()`).
  * Employs an **Event-Driven Gate**: if all readings are well within normal limits (`< 0.8 * NOTICE`) and there are no new alerts, it returns `NORMAL` without calling Ollama; upon threshold breach, it triggers the LLM graph (`filter_health_node` $\rightarrow$ `llm_reasoning_node`), returning a structured assessment `MachineRiskAssessment` along with the `reasoning` field.

Class pairs for `ZoneAgent` (`DeterministicZoneAgent` vs `LangGraphZoneAgent` with `ToolNode` invoking MQTT commands), `FactoryAgent`, and `FireSupportAgent` are built analogously.



## 8. Implementation Plan (Steps for Coding Agents)

### Phase 1: Infrastructure, Data Schemas, and JSON/YAML Configuration
  1. Create `docker-compose.yml` (`mosquitto`, `node-red`, `ollama` with GPU support).
  2. Implement `src/common/enums.py`, `src/common/schemas.py` (separating `RawSensorPayload` from normalized Data Dictionary models), and `src/common/mqtt_client.py`.
  3. Create `config/factory_topology.yaml`, `config/thresholds.yaml`, and 4 declarative scenario files in `config/scenarios/` (`s1_arc_fault.json`, `s2_li_ion.json`, `s3_sensor_fault.json`, `s4_overload.json`).

### Phase 2: Universal Environment Simulator (`src/simulator/`)
  1. Implement `ScenarioPlayer` (`scenario_player.py`), which loads any JSON file from `config/scenarios/`, interpolates value curves over time `t`, and adds measurement noise.
  2. Implement `ActuatorEffects` (`actuator_effects.py`), which modifies physical parameters on the fly upon receiving `cmd/...` (`derate`, `isolate`, `suppress`, `containment`).
  3. Implement `SimulationEngine` (`engine.py`) publishing high-frequency raw readings (5 Hz) and `WorkerSimulator` (`workers.py`).

### Phase 3: Perception Layer and Horizontal Layer
  1. Implement `BaseAgent` (`src/agents/base_agent.py`).
  2. Implement reader agent classes in `src/agents/perception/` (`EnergyReaderAgent`, `TemperatureReaderAgent`, `GasPrecursorReaderAgent`, `AirflowReaderAgent`, `WorkerTrackerAgent`) along with windowed buffering, noise filtering, and derivative calculation logic ($\Delta T/\Delta t$, phase asymmetry).
  3. Implement `DiagnosticAgent` (`src/agents/horizontal/diagnostic_agent.py`) detecting drift/deviations $>3\sigma$ between neighboring sensors (e.g., `T1`, `T2`, `T3` on machine `M1` in scenario S3).

### Phase 4: Deterministic and Crisis Agent Classes
  1. Implement classes in `src/agents/deterministic/`: `DeterministicMachineAgent`, `DeterministicZoneAgent`, `DeterministicFactoryAgent`, `DeterministicFireSupportAgent`.
  2. Implement shared crisis execution classes in `src/agents/crisis/`: `SuppressionAgent` and `EvacuationAgent`.
  3. Implement `src/main.py` as a registry instantiating all classes based on `config/factory_topology.yaml`.
  4. Verify all 4 JSON scenarios in `DECISION_ENGINE=deterministic` mode.

### Phase 5: LLM Agent Classes (LangGraph + Ollama)
  1. Implement `llm_factory.py`, `tools.py` (validated MQTT tools), and `prompts.py`.
  2. Implement classes in `src/agents/langgraph_llm/`: `LangGraphMachineAgent`, `LangGraphZoneAgent`, `LangGraphFactoryAgent`, `LangGraphFireSupportAgent` — each with its own `StateGraph` graph and *Event-Driven Triggering* mechanism.
  3. Verify scenarios S1-S4 in `DECISION_ENGINE=langgraph` mode using a local model in Ollama (e.g., `qwen2.5:7b`).

### Phase 6: Node-RED Dashboard and Full Containerization
  1. Create `infra/nodered/flows.json` with a JSON scenario selector panel (`S1`-`S4`), time speed slider (`1x`-`10x`), `VETO A4` button, live charts, and agent decision justification view (`reasoning`).
  2. Add `simulator` and `mas-runtime` services to `docker-compose.yml` and complete `README.md`.



## 9. Tips for Implementing Agents (Best Practices)

  * **Simulation Clock (`sim/clock`):** The simulator publishes the current simulation time `sim_time_sec` and `speed_multiplier`. All time windows in reader agents (calculating $\Delta T/\Delta t$) and timers in decision agents (`60s` in `CRITICAL`, `120s` return to `OBSERVATION`, `30s` A4 countdown) must be based on `sim_time_sec` (or message `ts`), so time acceleration in Node-RED does not distort physics or FSM logic.
  * **Clean Layer Separation:** Higher layer agents (`MachineAgent`, `ZoneAgent`) **never** subscribe to `raw/...` topics. They exclusively use streams published by Reader Agents (`block/<b>/...`), faithfully mirroring the Edge/Local architecture from the documentation.
  * **Guardrails for LangGraph:** In `LangGraph*Agent` classes, model outputs must be enforced via `.with_structured_output(PydanticModel)` or `bind_tools(...)`, and each MQTT tool call must be idempotent (verifying whether a given command has not already been sent and acknowledged in the current incident).