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