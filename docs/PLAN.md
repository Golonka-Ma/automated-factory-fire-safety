# Fire Detection & Prevention MAS — Design Document and Implementation Plan

| | |
|---|---|
| **Version** | 4.0 (merged; supersedes v1.1 and v3.0) |
| **Status** | Draft — scope is being agreed, see §13 |
| **Audience** | Development team and autonomous coding agents |
| **Stack** | Python 3.12, Pydantic v2, aiomqtt, NumPy, PyYAML, Eclipse Mosquitto (MQTT), Node-RED, Docker Compose. Stage 2 adds LangGraph, LangChain, Ollama. |


## 0. How to Use This Document

* The documentation set is the single source of truth for the implementation:
  * `docs/PLAN.md` (this file) — goals, architecture, agent logic, simulator behavior, LangGraph design, evaluation, roadmap, decisions;
  * [`docs/MQTT_CONTRACTS.md`](MQTT_CONTRACTS.md) — topics, envelope, payloads, enumerations;
  * [`docs/CONFIG_REFERENCE.md`](CONFIG_REFERENCE.md) — environment variables, configuration files, scenario file format.
* The project report (`project-report.pdf.pdf`) only illustrates the concept. Where it differs from these documents, the documents win.
* Working rules for coding agents are in `CLAUDE.md` (repository root). Each phase of §11 is broken down into a task file `docs/tasks/Pn.md`.
* The keywords **MUST**, **MUST NOT**, **SHOULD** and **MAY** are normative.
* All numbers (thresholds, timers, rates) are defaults. They live in `config/*.yaml`. Code MUST NOT hardcode them.
* Stage 1 (deterministic) is specified in full detail (§3–§6). Stage 2 (LangGraph) is specified to the level needed to stay logically consistent with Stage 1 (§7).
* Items marked **[OPEN-n]** are not decided yet (§13.2). Do not implement them until they are resolved.
* Each phase in §11 has acceptance criteria. A phase is done only when they pass.


## 1. Goals and Scope

### 1.1. System Objective
The system follows the *Ubiquitous Computing* paradigm in an automated factory (Industry 5.0). Instead of reacting to open fire, it detects fire precursors (gases O3, CO, H2, smoke, leakage current, phase asymmetry, temperature and its gradient T/t) and takes autonomous preventive actions: derating, power isolation, local micro-suppression and HVAC containment. The incident is escalated to the factory level, evacuation and the fire brigade (PSP) only if local actions fail.

### 1.2. Research Objective
This is an academic project. Its purpose is to compare two ways of designing the decision layer of the same multi-agent system (MAS):

1. **Classical design — Stage 1, `DECISION_ENGINE=deterministic`.** Rule-based agents: thresholds, hysteresis, timers, voting and finite state machines (FSM).
2. **LLM-based design — Stage 2, `DECISION_ENGINE=langgraph`.** The same agents, with the decision step delegated to a local LLM orchestrated by LangGraph.

Everything except the decision step is shared by both variants: simulator, perception, diagnostics, crisis execution, MQTT contracts, feature extraction and safety guards. Differences in results can therefore be attributed to the decision method. The comparison criteria are defined in §9.

### 1.3. Simplifying Assumptions

| Area | Full concept (report) | Prototype |
|---|---|---|
| Computer vision, thermal cameras | CV and thermal imaging | Not implemented. Replaced by redundant scalar sensors: 3 temperature sensors per machine, 2 zone gas/smoke sensors and 2 airflow sensors per block (§3.2). |
| Safety PLC | Hardware interlocks | Mock PLC inside the simulator: applies physical effects and acknowledges commands. Safety interlocks are software guards shared by both engines (§5.9). |
| Wireless mesh | Real network | Simulated link quality (RSSI, packet loss, battery) per sensor node. |
| Worker tracking | Per-employee position (CV, NFC) | Per-block occupancy count, assembly-point count and man-down events. |
| Evacuation routing | Route computation | List of blocks to avoid plus headcount balance. |
| Suppression physics | Real extinguishing | Scenario-defined parameter decay, or no effect (Li-ion thermal runaway). |
| Security | TLS, ACL per topic | Anonymous local broker. |
| Deployment | Edge gateway per block | All agents in one Python process. Agents communicate only through MQTT. |

### 1.4. Out of Scope
AGV rerouting, ERP rescheduling, gate and hydrant control, thermal video for the fire brigade, mesh self-healing, real integration with the fire brigade (the brief is published on MQTT only), multi-host deployment.


## 2. Architecture

### 2.1. Runtime Components

| Service | Technology | Role |
|---|---|---|
| `mosquitto` | Eclipse Mosquitto 2 | MQTT broker. Port `1883` (MQTT), `9001` (WebSockets). |
| `simulator` | Python, `firesafety.sim` | Scenario player, physical model, sensor nodes, fault injection, mock PLC, worker model, simulation clock. |
| `runtime` | Python, `firesafety.runtime` | All agents (perception, diagnostics, decision, crisis). |
| `recorder` | Python, `firesafety.recorder` | Subscribes to `#` and writes one JSONL file per run (`runs/<run_id>.jsonl`). Source data for all metrics. |
| `node-red` | Node-RED | MQTT flow visualizer; serves the static HTML dashboard (§8). |
| `ollama` | Ollama, compose profile `llm` | LLM server, Stage 2 only (§7.7). |

Node-RED and the dashboard MUST NOT contain thresholds, state machines, safety logic or metric computation. Node-RED only displays MQTT traffic and hosts the dashboard page. The dashboard connects to Mosquitto over WebSockets, displays messages and publishes operator and simulation control messages.

```text
  Dashboard (served by Node-RED, WS :9001)
     ── sim/control, operator/* ──────────►  ┌──────────────┐  ◄── recorder (subscribes #) → runs/<run_id>.jsonl
  Node-RED flow visualizer (subscribes)      │  Mosquitto   │
                                           └──────────────┘
  simulator  publishes: raw/*, health/<node>/{heartbeat,link}, sim/clock, sim/truth, ack/*
             consumes : cmd/* (mock PLC), act/*, emergency/evacuation, sim/control
  runtime    publishes: block/*, health/<node>/verdict, factory/*, cmd/*, act/*, emergency/*, trace/*
             consumes : raw/*, health/*, block/*, factory/*, ack/*, emergency/*, operator/*, sim/clock
```

### 2.2. Agent Catalog

The agent hierarchy follows the project report. "Shared" agents are identical in both stages. "Swappable" agents have two decision implementations (§2.3).

| Agent | Layer | Instances | Subscribes | Publishes | Variant |
|---|---|---|---|---|---|
| `TemperatureReaderAgent` | Perception | 1 per machine | its temperature nodes on `raw/...` | `block/<b>/machine/<m>/temperature` | shared |
| `EnergyReaderAgent` | Perception | 1 per machine | its energy node | `block/<b>/machine/<m>/energy` | shared |
| `GasReaderAgent` | Perception | 1 per machine + 1 per block (zone context) | its gas nodes | `block/<b>/machine/<m>/gases`, `block/<b>/zone/gases` | shared |
| `AirflowReaderAgent` | Perception | 1 per block | airflow nodes | `block/<b>/airflow` | shared |
| `WorkerTrackerAgent` | Perception | 1 per block | `raw/block/<b>/workers` | `block/<b>/workers` | shared |
| `DiagnosticAgent` | Horizontal | 1 | `health/+/heartbeat`, `health/+/link`, reader outputs, `operator/reset` | `health/<node>/verdict` | shared |
| `MachineAgent` | Local | 1 per machine | readers of its machine, verdicts of its nodes, `ack/...` of its machine, `emergency/suppression` | `block/<b>/machine/<m>/status`, `trace/...` | **swappable** |
| `ZoneAgent` | Local | 1 per block | machine statuses, zone gases, airflow, workers, zone verdicts, acks, `factory/emergency`, `operator/reset` | `block/<b>/status`, `cmd/block/<b>/...`, `trace/...` | **swappable** |
| `FactoryAgent` | Global | 1 | `block/+/status`, `block/+/machine/+/status`, `emergency/#`, `ack/#`, `operator/veto` | `factory/status`, `factory/emergency`, `factory/operator/request`, `cmd/...`, `trace/...` | **swappable** |
| `SuppressionAgent` | Crisis | 1 | `cmd/block/+/machine/+/suppress`, `factory/emergency`, `ack/act/#` | `act/...`, `ack/.../suppress`, `emergency/suppression` | shared |
| `EvacuationAgent` | Crisis | 1 | `factory/emergency`, `block/+/workers`, `block/+/status` | `emergency/evacuation` | shared |
| `FireSupportAgent` | Crisis | 1 | `factory/emergency`, `block/+/status`, `block/+/machine/+/status`, `emergency/#` | `factory/brief/<incident_id>`, `trace/...` | **swappable** (brief text only) |

In the report the worker and airflow agents belong to the zone layer. Here they are readers that feed `ZoneAgent`; the information flow is the same. The zone `GasReaderAgent` corresponds to the report's "zone reader agents" (the same agents used in another context).

### 2.3. Agent Pattern: Shell + Decider

Every decision agent consists of an engine-independent **shell** and a swappable **decider**.

```text
MQTT in ─► Shell: validate ─► AgentMemory (ring buffers, 600 s sim)
                 ─► trigger policy ─► build Context (features, timers, state)
                 ─► Decider.decide(context, memory_view) ─► Proposal
                 ─► Guards (§5.9) ─► apply state, publish status / commands / trace
```

* The **shell** owns subscriptions, memory, feature extraction, timers, domain state (e.g. zone `system_state`), incidents, the trigger policy, guards, idempotency and publishing. There is one shell class per agent type and it is the same in both stages.
* The **decider** implements `async def decide(ctx: XContext, mem: MemoryView) -> DecisionResult[XProposal]` (`proposal` plus a `meta` dict for the trace). The deterministic decider is a pure function of the context. The LangGraph decider invokes a compiled graph (§7).
* The shell puts everything the rules need into the context (state, timers, episode aggregates). Deterministic deciders SHOULD use only `ctx`, so every recorded decision can be replayed from the trace alone (§9.3). `MemoryView` exists for the LLM tools (§7.4) and is equally available to both deciders.
* **Information parity (MUST).** Both deciders of an agent receive the same `XContext` type and the same read-only `MemoryView`. LLM tools MAY read only the `MemoryView` (§7.4). No decider may read MQTT directly, global state, simulator ground truth or another agent's memory.
* **Same triggers (MUST).** The trigger policy (§5.3.1, §5.4.1, §5.5.1) is part of the shell and is identical for both engines. This includes the "calm shortcut", which skips the decider when nothing is happening.
* **One decision in flight per agent.** Triggers that arrive while a decision is running are coalesced (latest wins). When a decision returns, the shell re-validates it against the current state before applying it.
* A decider MAY raise `DecisionError` (e.g. LLM timeout). The shell then keeps the previous state, issues no commands and records the failure in the trace (§7.6).

### 2.4. Time Model

* **Simulation time** `sim_time` (float seconds since scenario start) is the only time used by logic. Wall-clock time is used only to measure latency.
* The simulator advances in fixed steps of `dt = 0.5 s` of simulation time. After each step it sleeps `dt / SIM_SPEED` seconds of wall-clock time.
* `SIM_SPEED` ∈ [0.05, 20], default `1.0`.
  * `SIM_SPEED > 1` fast-forwards. Used for deterministic runs and tests.
  * `SIM_SPEED < 1` is **time dilation** for LLM runs. It gives the LLM more wall-clock time per simulated second and so emulates hardware that is `1 / SIM_SPEED` times faster. Every report MUST state `SIM_SPEED` and this emulated speed-up factor.
* The simulator publishes `sim/clock` every 1 s of simulation time. Every message envelope carries `sim_time` ([MQTT_CONTRACTS.md](MQTT_CONTRACTS.md) §2). Agents take `now` from the latest `sim/clock` and evaluate timers on every clock tick.
* All windows (filters, T/t, holds, timeouts) are defined in simulation seconds. They MUST NOT be defined as sample counts.
* Each decision trace records `sim_time_triggered`, `sim_time_applied` and `wall_ms`. The decision latency in simulation time is `sim_time_applied - sim_time_triggered`.

**Run lifecycle.**
* A run starts with `sim/control` `load` (+ `start`). `load` MAY carry a `load_run_id`; the bench always sends one (format of MQTT_CONTRACTS §1). Without it the simulator generates `<scenario>-<seed>-<yyyymmddThhmmss>`.
* While no scenario is running, the simulator publishes `sim/clock` with `state = idle`, `run_id = ""` and `sim_time = 0` every 1 s (wall). Clients (dashboard) can always read the current clock.
* Every Python service (runtime, recorder) MUST reset all run state when it sees a new `run_id` on `sim/clock`: the runtime rebuilds all agents from the topology (memory, timers, incidents, latches, verdicts), the recorder opens a new file.
* **Readiness:** after subscribing, the runtime and the recorder publish `sim/ready` (`component`, `run_id`) and repeat it every 1 s (wall) until their run is running. The simulator started with `--autostart --wait-for recorder,runtime` starts the scenario only after it has received `sim/ready` from every listed component (timeout 30 s wall → exit with an error). Without `--autostart` the simulator starts on `sim/control start`.

## 3. Factory Model

### 3.1. Blocks and Machines

| Block | Name | Default occupancy | Hazmat inventory | Neighbors |
|---|---|---|---|---|
| `B1` | Production hall | 3 | — | `B2` |
| `B2` | Li-ion storage | 1 | Li-ion cells, N2 cylinders | `B1` |

| Machine | Block | Class | Suppression agent | Used in |
|---|---|---|---|---|
| `SZ-07` | `B1` | `cabinet` | `N2` | S1 |
| `M1` | `B1` | `motor` | `N2` | S3 |
| `M3` | `B1` | `motor` | `WATER_MIST` | S4 |
| `R-12` | `B2` | `battery_rack` | `WATER_MIST` | S2 |
| `R-13` | `B2` | `battery_rack` | `WATER_MIST` | neighbor of R-12 |

The machine class selects the threshold profile (§5.10).

### 3.2. Sensor Nodes and Redundancy

Each sensor is a simulated wireless node with its own id, heartbeat and link quality. Node id format: `<block>.<machine>.<sensor>` or `<block>.zone.<sensor>`, e.g. `B1.M1.T1`, `B2.zone.ZG1`.

| Scope | Node | Kind | Measures |
|---|---|---|---|
| Every machine | `T1`, `T2`, `T3` | `temperature` | body temperature [°C] (three redundant sensors) |
| Every machine | `G1` | `gas` | `co` [ppm], `co2` [ppm], `o3` [ppb], `h2` [ppm], `smoke` [%/m] |
| Every machine | `E1` | `energy` | `i[3]` [A], `u[3]` [V], `i_leak` [mA], `arc` [bool], `duty_state` |
| Every block | `ZG1`, `ZG2` | `zone_gas` | `co` [ppm], `h2` [ppm], `smoke` [%/m] in the zone air |
| Every block | `AF1`, `AF2` | `airflow` | `v_air` [m/s], `direction` [°] |

Redundant sensors replace the parts of the concept that are not implemented (thermal cameras, CV):

* **Neighbor groups** for diagnostics (§5.2): `T1–T3` of one machine. A group needs at least 3 members to attribute a deviation to one sensor. Pairs (`ZG1–ZG2`, `AF1–AF2`) are checked only for heartbeat, link and physical range.
* **Confirmation sources** for the "2 of N" rule (micro-suppression, §5.4). A source is active for a machine when:

| Source | Active when (only TRUSTED or DEGRADED sensors count; substitute values never count) |
|---|---|
| `electrical` | `arc_flag` seen in the last 10 s, or `i_leak` ≥ WARNING |
| `machine_gas` | `co` or `o3` or `smoke` ≥ WARNING, or `h2` ≥ NOTICE |
| `machine_thermal` | `t_max_confirmed` ≥ WARNING or `dT_dt_confirmed` ≥ WARNING (at least two temperature sensors agree, §5.3) |
| `zone_gas` | any zone sensor `co` or `h2` ≥ zone NOTICE |
| `zone_smoke` | any zone sensor `smoke` ≥ zone NOTICE |

A machine's CRITICAL state is **confirmed** when at least 2 different sources are active. Zone sources are shared by all machines of the block. Sources are computed by the shells (machine sources by `MachineAgent`, zone sources by `ZoneAgent`), so they are identical for both engines. Sources always use the base class thresholds (no overload adaptation). The `electrical` window is `sources.arc_recent_s` (10 s).

### 3.3. Topology File
Blocks, machines, sensor sets and suppression units are defined in `config/factory_topology.yaml` (format and default content: [CONFIG_REFERENCE.md](CONFIG_REFERENCE.md) §2). `runtime` instantiates all agents from this file and the simulator creates all sensor nodes from it (§10). Adding a machine or block MUST NOT require code changes.

## 4. MQTT Contracts

The full reference (conventions, envelope, topic catalog, enumerations, payloads) is in [MQTT_CONTRACTS.md](MQTT_CONTRACTS.md). Summary of the rules that matter for the design:

* Agents communicate only through MQTT. Every payload is a Pydantic v2 model and starts with a common envelope that carries `sim_time` and `run_id`.
* No retained messages, so every run starts from a clean state.
* Topic namespace:

| Prefix | Content |
|---|---|
| `sim/`, `operator/` | Simulation clock, control and readiness, ground truth (recorder only), human operator actions |
| `raw/` | Raw sensor samples from the simulator |
| `health/<node>/` | Heartbeat, link quality, diagnostic verdicts |
| `block/<b>/...` | Reader outputs, machine and zone statuses |
| `factory/` | Factory status, emergency state, A4 requests, fire-brigade briefs |
| `cmd/`, `ack/`, `act/` | Commands, acknowledgements, suppression actuation |
| `emergency/` | Crisis agent reports |
| `trace/<agent_id>` | Decision traces with the full decision context |

* Status payloads mark which fields come from the decider and which from the shell (MQTT_CONTRACTS.md §5). For the same context, only decider fields may differ between the two engines.

## 5. Agent Logic (Normative)

All parameters below come from `config/rules.yaml` (§5.10). "Valid" input means a sensor with verdict `TRUSTED` or `DEGRADED` and a non-null value.

### 5.1. Reader Agents (shared)
Common behavior for every reader:
1. On each raw sample, check the physical range (`plausible_range`). Out-of-range samples are dropped and counted.
2. Keep accepted samples per sensor for the last 120 s (sim).
3. Publish every 1 s (sim). Per sensor: `value` = median of accepted samples from the last `median_window_s` (3 s); if there is none, the last accepted value if it is at most `stale_after_s` (5 s) old; otherwise `null`. Also `out_of_range_30s` = number of dropped samples in the last `out_of_range_window_s` (30 s). Reader payloads carry `quality = 1.0`; trust is expressed by the Diagnostic Agent's verdicts.

Additional per-reader processing:

| Reader | Additional outputs |
|---|---|
| Temperature | `dT_dt` per sensor = least-squares slope of accepted samples over the last 60 s, in °C/min; `null` if the samples span less than 20 s. |
| Energy | `i_rms[3]`, `u_rms[3]` = per-phase medians. `phase_asymmetry` = (max(i) − min(i)) / mean(i) × 100 if mean(i) ≥ 1 A, else 0. `arc_flag` = true if any raw sample in the last 1 s had `arc = true`. `duty_state` = latest value. |
| Gas (machine and zone) | per-field medians. |
| Airflow | per-sensor medians; `hvac_mode` = latest value reported by the simulator. |
| WorkerTracker | passes through the latest `occupancy`, `at_assembly`, `man_down_ids[]`. |

### 5.2. DiagnosticAgent (shared)
Keeps one verdict per sensor node. Rules are evaluated every 1 s (sim). Priority: `DEAD` > `QUARANTINED` > `DEGRADED` > `TRUSTED`.

| Verdict | Enter when | Leave when |
|---|---|---|
| `DEAD` | No heartbeat for `heartbeat_period_s × dead_after_missed` (15 s). | Heartbeats resume for 10 s → re-evaluate. |
| `QUARANTINED` | Neighbor groups (≥ 3 valid members, the node included): \|x − median of the valid group values\| > `quarantine_deviation_sigma × sigma` (6 °C) for `quarantine_hold_s` (5 s). Any node: `out_of_range_30s` ≥ 3. | Only `operator/reset` with this node as target (models service or recalibration). |
| `DEGRADED` | `rssi_dbm` < −85, or `packet_loss_pct` > 10, or `battery_pct` < 15, or (neighbor groups) deviation > `degraded_deviation_sigma × sigma` (2 °C) for `degraded_hold_s` (60 s). | All conditions clear for `recovery_hold_s` (60 s). |
| `TRUSTED` | Default. | — |

* `quality`: `TRUSTED` 1.0, `DEGRADED` 0.5, `QUARANTINED` and `DEAD` 0.0.
* `substitute_value` (temperature nodes only, when `QUARANTINED` or `DEAD`) = mean of valid neighbors; `substitute_sources[]` lists them. Other kinds get no substitute (`null`).
* Publish on change and every 10 s. `reason` is a short text, e.g. `"deviation 7.4 °C from neighbors for 5 s"`.

### 5.3. MachineAgent

#### 5.3.1. Shell: Trigger Policy, Features, Context
* **Triggers:** every reader update for the machine (1 Hz), verdict changes of its nodes, acks for the machine.
* **Calm shortcut** (decider skipped, publish `NORMAL`): published level is `NORMAL`, `arc_flag` is false, no verdict of the machine's nodes changed in the last `calm.verdict_quiet_s` (30 s), and every available indicator is below `calm.ratio × NOTICE` (0.8) of the base class thresholds.
* **Features** (computed by the shell):
  * Temperature: valid sensors as defined above. `t_max` = max of valid values and substitute values. `t_max_confirmed` = second-highest valid value (requires ≥ 2 valid sensors, else `null`). `dT_dt_max` and `dT_dt_confirmed` analogously.
  * Gas and energy: values of `G1` and `E1` if valid, else `null`. Null features are not evaluated and the node appears in `degraded_inputs[]`.
* **Context** `MachineContext`: `machine_id`, `machine_class`, `sim_time`, `features`, all rule parameters the decider uses (`machine_classes[class]`, `machine_indicators`, `critical`, `overload` from `rules.yaml`), per-node verdicts and quality, `published_level`, `level_since`, `warning_episode_start` (start of the current continuous period with published level ≥ WARNING, else `null`), `warning_episode_e_max` (max of `e` over that period, see §5.3.2), `isolation_state`, `derate_percent`, `suppression_state`.
* **MemoryView**: feature snapshots (1 Hz) and published levels for the last 600 s.
* **Hysteresis (shell, both engines):** an increase of the proposed level is published immediately. A decrease is published only after the decider has proposed a lower level continuously for `hysteresis_s` (30 s); then the latest proposal is published.
* **`exceedance(features)`** (shared helper in `firesafety.common.rules`): max over indicators of value / reference, where the reference is the base class WARNING threshold (`h2` uses the CRITICAL value 50; no overload adaptation).
* **`risk_score`** (shell): `score = round(60 × exceedance)`, capped at 84 below CRITICAL and raised to at least 85 at CRITICAL, clamped to 0–100.
* **`machine_sources[]`** (shell): `electrical`, `machine_gas`, `machine_thermal` per §3.2.
* **Isolation state** (shell): from acks of the machine's own commands (`derate`, `isolate`, `reset`) and from `ack/cmd/block/<b>/utilities/cutoff` (DONE → every machine of the block is `ISOLATED`).
* **`quality`** of `MachineStatus` (shell): minimum `quality` of the verdicts of the nodes that delivered features (a node without a verdict yet counts as 1.0). `ZoneStatus.quality` is the minimum over its machines and valid zone sensors.

#### 5.3.2. Deterministic Decider
`MachineProposal`: `risk_level`, `fire_class_hint`, `notice_groups[]`, `warning_groups[]`, `critical_reasons[]`, `reason`.

Indicator groups (each group counts once): `thermal` (`t_max`, `dT_dt_max`), `o3`, `co`, `h2`, `smoke`, `leak` (`i_leak`), `asymmetry` (`phase_asymmetry`).

```text
th = thresholds of the machine class
if duty_state == overload and (phase_asymmetry is null or phase_asymmetry < th.asymmetry.notice):
    th.t_max.notice  += overload.t_max_offset;  th.t_max.warning += overload.t_max_offset
    th.dT_dt.notice  *= overload.dT_dt_factor;  th.dT_dt.warning *= overload.dT_dt_factor
notice_groups   = groups with any feature >= its NOTICE threshold
warning_groups  = groups with any feature >= its WARNING threshold   (h2 has no WARNING)
critical_reasons = ["arc"            if arc_flag]
                 + ["h2"             if h2 > critical.h2]
                 + ["thermal"        if t_max_confirmed > critical.t_max_confirmed]

if critical_reasons:                      level = CRITICAL
elif len(warning_groups) >= 2:
    level = WARNING
    e_now = exceedance(features)      # shared helper, also used by the shell for risk_score and warning_episode_e_max
    if ctx.warning_episode_start is not None
       and now - ctx.warning_episode_start >= critical.warning_no_improvement_s
       and e_now >= critical.improvement_ratio * ctx.warning_episode_e_max:
        level = CRITICAL; critical_reasons = ["warning_no_improvement"]
elif notice_groups or warning_groups:     level = NOTICE   # one indicator never gives more than NOTICE
else:                                     level = NORMAL

fire_class_hint = LI_ION      if class == battery_rack and h2 >= th.h2.notice
                  ELECTRICAL  elif arc_flag or i_leak >= th.i_leak.notice or o3 >= th.o3.notice
                  A           elif smoke >= th.smoke.notice or co >= th.co.notice
                  null        otherwise
```

### 5.4. ZoneAgent

#### 5.4.1. Shell: Trigger Policy, Context, Timers
* **Triggers:** machine status updates, zone gas and airflow updates, every `sim/clock` tick while `system_state` ≠ `OBSERVATION`, acks, `factory/emergency` changes.
* **Calm shortcut:** `system_state == OBSERVATION` and `zone_risk` ≤ `NOTICE` → decider skipped, state unchanged.
* **Operator reset** (`operator/reset` with the block as target) is handled by the shell only: send `cmd/.../reset` to every `DERATED` or `ISOLATED` machine of the block, set HVAC to `normal`, close the incident, set `OBSERVATION`.
* **Incident:** opened by the shell when the state leaves `OBSERVATION` (`INC-<block>-<n>`), closed on return to `OBSERVATION`.
* **Timers** (shell): `zone_risk_le_notice_since`, `critical_since[m]`, `first_response_at[m]` (time of the first `isolate` or `suppress` for machine m in the incident).
* **Context** `ZoneContext`: `block_id`, `sim_time`, `system_state`, `state_since`, `incident_id`, per machine (`risk_level`, `level_since`, `fire_class_hint`, `isolation_state`, `derate_percent`, `suppression_state`, `discharges_left`, `confirmation` sources), zone sensor values and level, `zone_risk`, timers, `occupancy`, `man_down_ids`, `hvac_mode`, `actions` of the incident with results (pending, DONE, REJECTED, FAILED), `suppression_authority`, and the rule parameters `zone`, `zone_indicators` from `rules.yaml`.

#### 5.4.2. Zone Sensor Level and Zone Risk (shell)
Zone features `co`, `h2`, `smoke` = max over valid zone sensors. Zone sensor level: ≥ 2 groups ≥ zone WARNING → `WARNING`; ≥ 1 group ≥ zone NOTICE → `NOTICE`; else `NORMAL`. Zone sensors alone never produce `CRITICAL`. `zone_risk` = max(published machine levels, zone sensor level).

#### 5.4.3. Deterministic Decider (FSM)
`ZoneProposal`: `next_state`, `commands[]`, `reason`. Commands are typed (no free-form `params`): `ZoneCommand {action: "derate" | "isolate" | "suppress" | "hvac_mode", machine_id: str | null, percent: int | null, mode: HvacMode | null}`.

`issued(action, target)` is true when the incident's `actions` list contains that command as pending or `DONE`. Machine `isolation_state` and `derate_percent` come from `MachineStatus`; `hvac_mode` comes from the zone's own HVAC acks.

```text
state = ctx.system_state; cmds = []; entered_now = False
if state == OBSERVATION:
    if zone_risk >= WARNING: state = PREVENTION; entered_now = True   # PREVENTION actions in the same step
    else: return (OBSERVATION, [])
if state == PREVENTION:
    for m in machines (sorted by id):
        if m.risk_level == WARNING  and m.isolation_state == ENERGIZED and not issued(derate, m):
            cmds += derate(m, zone.derate_percent)                                                             # A2
        if m.risk_level == CRITICAL and m.isolation_state != ISOLATED and not issued(isolate, m):
            cmds += isolate(m)                                                                                 # A2
        if m.risk_level == CRITICAL and len(m.confirmation) >= 2
           and m.discharges_left > 0 and not issued(suppress, m):  cmds += suppress(m)                          # A3
    if zone_risk >= WARNING and zone_sensor_level >= NOTICE and hvac_mode != containment
           and not issued(hvac_mode containment):
        cmds += hvac_mode(containment)                                                                         # A2
    if entered_now: return (state, cmds)        # no escalation checks in the entry step (G3)
    if any m with m.risk_level == CRITICAL and first_response_at[m] set
           and now - first_response_at[m] >= zone.escalate_unresolved_critical_s:       state = ESCALATION
    elif man_down_ids and zone_risk >= WARNING:                                        state = ESCALATION
    elif zone_risk_le_notice_since set and now - zone_risk_le_notice_since >= zone.return_to_observation_s:
        state = OBSERVATION
        if hvac_mode == containment: cmds += hvac_mode(normal)
if state == ESCALATION:
    pass    # the zone keeps monitoring; the factory controls suppression; exit only by operator reset
return (state, cmds)
```

Derating and isolation stay latched after the return to `OBSERVATION`; only an operator reset releases them.

### 5.5. FactoryAgent

#### 5.5.1. Shell: Trigger Policy, Context, A4 Countdown
* **Triggers:** changes of `system_state` or `zone_risk` of any block, `emergency/*` reports, acks, every `sim/clock` tick while any block is in `ESCALATION` or an A4 request is pending.
* **Calm shortcut:** no block in `ESCALATION` → decider skipped. The factory only aggregates: `factory/status.system_state` = max over blocks.
* **Context** `FactoryContext`: `sim_time`, `incident_id`; per block: `system_state`, `zone_risk`, `occupancy`, `man_down_ids`, `man_down_since` (time the first current man-down was reported, else `null`), `escalation_since`, `fire_origin` (`machine_id`, its `risk_level`, `discharges_left`; from `block/<b>/machine/<m>/status` and `emergency/suppression`), `factory_suppress_issued`, `factory_suppress_ack_at` (time of the ack of the factory suppress, any result), `discharges_left_at_escalation`, `cutoff_issued`; current emergency state (`evacuate_blocks`, `utilities`, `suppression_authority`); latest `emergency/evacuation`; A4 request state; block neighbors; the `factory` parameters from `rules.yaml`.
* **Factory incident:** opened when the first block enters `ESCALATION`; its id is that zone's incident id. Closed when every block is back in `OBSERVATION` (after operator resets). On close the shell publishes a cleared `factory/emergency` (`evacuation_mode = none`, all utilities `ACTIVE`, authority `zone` everywhere, `psp_called = false`, `incident_id = null`). A block reset by the operator gets its utilities marked `ACTIVE` again (its machines are restored by the zone reset).
* **A4 countdown (shell, both engines):** when the decider proposes an A4 request and none exists in the incident, the shell publishes `factory/operator/request` (`pending`, `deadline_sim_time = now + a4_countdown_s`). `operator/veto` before the deadline → `vetoed`. At the deadline, if still `pending` → `executed`: `evacuation_mode = full` for all blocks, `utilities/cutoff` for every block (A4), `psp_called = true`. At most one A4 request per incident.

#### 5.5.2. Deterministic Decider
`FactoryProposal`: `evacuate_blocks[]`, `cutoff_blocks[]`, `take_suppression_authority[]`, `commands[]` (factory `suppress`), `a4_request` (`{reason}` or null), `reason`.

```text
for b in blocks with system_state == ESCALATION:
    if occupancy[b] > 0 and b not in evacuate_blocks:      propose evacuate b (partial)     # A3
    if utilities[b] == ACTIVE and not cutoff_issued[b]:    propose cutoff b                 # A3
    if suppression_authority[b] != factory:                propose take authority for b
    m = fire_origin[b]
    if m and m.discharges_left > 0 and not factory_suppress_issued[b]:  propose suppress m  # A3
a4 reasons:
    propagation: some block in ESCALATION and another block with zone_risk >= WARNING
    people:      man_down_since[b] set for an evacuated block and now - man_down_since[b] >= factory.man_down_escalation_s
    ineffective: block in ESCALATION, fire_origin still CRITICAL, and
                 - factory_suppress_ack_at set and now - factory_suppress_ack_at >= factory.ineffective_suppression_s, or
                 - discharges_left_at_escalation == 0 (nothing left to try)
if any a4 reason and no A4 request in this incident:       propose a4_request(reasons)
```

`factory/emergency.evacuation_mode` is `partial` while some blocks are evacuated, `full` after an executed A4, else `none`.

### 5.6. SuppressionAgent (shared)
On `cmd/block/<b>/machine/<m>/suppress`:
1. If `suppression_authority[b] == factory` and the command was not issued by `FactoryAgent` → ack `REJECTED` (`"factory_priority"`).
2. If the unit of `m` has no discharges left → ack `FAILED` (`"agent_depleted"`).
3. Otherwise publish `act/block/<b>/machine/<m>/discharge`, wait for `ack/act/...` (timeout 5 s sim → `FAILED`), then ack the command `DONE` and publish `emergency/suppression` (`DISCHARGED`, `discharges_left`). The unit state returns to `READY` while discharges remain.

### 5.7. EvacuationAgent (shared)
While `factory/emergency.evacuation_mode` ≠ `none`, publish `emergency/evacuation` every 1 s:
* `blocks[]` = `evacuate_blocks` (all blocks when `full`);
* `avoid_blocks[]` = blocks with `zone_risk` ≥ `WARNING`;
* `persons_to_evacuate` = sum of occupancy of the evacuated blocks at the moment each block was added;
* `persons_safe` = sum of `at_assembly`;
* `man_down_ids[]` = union over evacuated blocks.

The simulator reads this topic and moves workers out of the listed blocks (§6.6).

### 5.8. FireSupportAgent
* **Trigger:** `factory/emergency.psp_called` becomes true; then every 10 s if any fact changed.
* **Shell** computes all `Brief` facts, which also form the `FireSupportContext`: `incident_id`, `sim_time`, `origin` (`block` = first escalated block, `machine` = its `fire_origin`, `fire_class` = that machine's `fire_class_hint`, `detected_at` = first time the zone reported `fire_detected`), `affected_blocks[]` (blocks with `zone_risk` ≥ `WARNING`), `missing_persons_count` = `persons_to_evacuate − persons_safe`, `man_down_ids[]`, `energized_circuits[]` (machines in affected blocks that are not `ISOLATED`, plus affected blocks without utility cutoff), `hazmat_inventory[]` (topology hazmat of the affected blocks as `<block>: <item>`), `suppression_summary[]` (per discharged machine: `machine` as `<block>.<machine>`, `agent`, `discharges_used`, `discharges_left`). The template's `{t}` is `origin.detected_at`; `{summary}` lists `suppression_summary` as "B2.R-12 WATER_MIST 2 used, 0 left".
* **Decider** produces `origin_and_spread` (text). Deterministic decider = fixed template:
  `"Fire origin: {machine} in {block} ({fire_class}), detected at t={t}s. Affected blocks: {blocks}. Suppression: {summary}. Persons unaccounted: {n}. Energized: {circuits}. Hazmat: {hazmat}."`

### 5.9. Guards (shared hard invariants)
Shells check every proposal before applying it, for both engines. Rejected items are dropped and listed in `trace.guard_rejections[]`. A deterministic decider MUST never trigger a guard (tests assert this).

| Id | Rule |
|---|---|
| G1 | Authority: `ZoneAgent` may issue `derate`, `isolate`, `hvac/mode`, `suppress` for its own block only. `FactoryAgent` may issue `suppress` and `utilities/cutoff`. `MachineAgent` issues no commands. |
| G2 | Idempotency: drop a command identical to one that is pending or `DONE` in the current incident (a derate with the same or a higher percent counts as identical). |
| G3 | Allowed zone transitions: `OBSERVATION→PREVENTION`, `PREVENTION→OBSERVATION`, `PREVENTION→ESCALATION`. `ESCALATION→OBSERVATION` only through operator reset (shell). |
| G4 | Latched actuation: derating and isolation are released only by operator reset. |
| G5 | Optional, **off by default** (`guards.suppress_requires_confirmation: false`): `suppress` requires ≥ 2 active confirmation sources for the target machine. The deterministic decider applies this rule itself (§5.4.3); in Stage 2 the decision is left to the LLM and suppressions with fewer sources are counted as a metric (§9.2). The guard MAY be switched on for an ablation run. |
| G6 | A zone in `ESCALATION` cannot issue `suppress`. |
| G7 | Full evacuation and cutoff of all blocks happen only through the A4 countdown (§5.5.1). |

### 5.10. Parameters
All thresholds, timers and diagnostic parameters used in §5 are in `config/rules.yaml`. Format and default values: [CONFIG_REFERENCE.md](CONFIG_REFERENCE.md) §3. Numbers quoted in parentheses in §5 are these defaults.

## 6. Simulator (`firesafety.sim`)

### 6.1. Main Loop
Each step (`dt = 0.5 s` sim):
1. Advance `sim_time`.
2. Process queued `cmd/` and `act/` messages (mock PLC, §6.5) and `emergency/evacuation`.
3. Update the physical state: scenario trajectories, then actuator overrides (§6.3), then scripted events.
4. Apply sensor faults and generate sensor samples (§6.2).
5. Publish `raw/block/<b>/node/<node>` for every node (2 Hz). Every 1 s: `sim/clock` and `raw/block/<b>/workers`. Every 5 s: `health/<node>/heartbeat` and `health/<node>/link`.
6. Sleep `dt / SIM_SPEED` (wall-clock).

Randomness comes only from one `numpy.random.Generator(seed)`. Nodes are processed in sorted id order, so a run is fully reproducible for a given scenario, seed and command sequence. At the end of the scenario the simulator publishes `sim/clock` with `state = finished`.

### 6.2. Physical and Sensor Model
Physical state per machine: `t_body`, `load`, `phase_imbalance_pct`, `i_leak`, `arc`, `duty_state`, `co`, `co2`, `o3`, `h2`, `smoke`. Per zone: `co`, `h2`, `smoke`, `v_air`, `direction`, `hvac_mode`. Per block: workers. Normal operating values per machine class come from `config/simulator.yaml` (`machine_defaults`, `zone_defaults`). Scenarios override only what they change.

Built-in electrical model: `i_k = i_base_k × load × derate_percent / 100 × (1 + phase_imbalance_pct / 100 × w_k)` with `w = [+0.5, −0.5, 0]`, so the measured `phase_asymmetry` equals `phase_imbalance_pct`. Isolation sets currents and `i_leak` to 0, `arc` to false, `duty_state` to `off`.

Sensor model: `T_i = t_body + offset_i + N(0, σ_temperature)`; offsets `T1 0.0`, `T2 −0.4`, `T3 +0.3`. Gas, energy and airflow nodes report the physical values of their machine or zone plus Gaussian noise (`noise_std` per quantity in `config/simulator.yaml`). Values are clipped at 0 where negative values are impossible.

### 6.3. Scenario Files
A scenario (`scenarios/*.json`) defines: initial overrides of the class defaults, parameter trajectories (keyframes), scripted events (e.g. an arc, a man-down), sensor faults, a scripted operator (veto, reset), actuator effects (how parameters react to derating, isolation, suppression, containment and cutoff) and the expected outcome (`must` and `must_not` items with time windows), which is the ground truth for the benchmark (§9). Format and semantics: [CONFIG_REFERENCE.md](CONFIG_REFERENCE.md) §5.


* Actuator effects are exponential relaxations towards a target value, so the physics stays simple and fully scenario-driven. Without an effect (e.g. suppression in S2) the scripted trajectory continues.
* Seeds change only the noise realization (optionally also trajectory amplitudes).
* Every scenario belongs to one of two suites (`suite` in the file, D41):
  * `baseline` (S0–S4, S2-veto): trajectories MUST be tuned so that the deterministic engine passes all expected items.
  * `challenge` (S5–S7): each scenario targets a known weak point of crisp rules (weak evidence spread over many indicators, a situation no rule covers, an untrustworthy sensor). Its expected items follow the scenario physics only; the deterministic engine may fail them. Its expected deterministic outcome is stated in §6.4 and checked by an integration test. Challenge scenarios use `amplitude_jitter_pct` (10 %) where they have trajectories, so the crossing of a crisp threshold differs between seeds.
* Windows of `must` items follow the scenario physics, not the timing of one engine (D41). The window `[t_from, t_to]` runs from the first moment the data visible to the agents justify the item to the last moment the item still serves its purpose:
  * `t_from` (minus 5 s for noisy threshold crossings, 1 s for discrete events such as an arc): NOTICE level when one indicator group is at NOTICE; preventive items (machine WARNING, `PREVENTION`, derate) when at least two indicator groups of a machine, or both zone groups, are at NOTICE or above; isolation and suppression when a CRITICAL condition of §7.5 holds; escalation and partial evacuation when the hazard is still growing 20 s (one effect time constant) after the first response; A4 and full evacuation when the fire is evidently beyond local control (e.g. temperature runaway after suppression); return to `OBSERVATION` 60 s after every indicator is back below NOTICE.
  * `t_to`, for example: 5 s before the damage event a preventive item should prevent; CRITICAL onset + 15 s for isolation and suppression; the earliest dangerous exposure of occupants minus the evacuation time for escalation and partial evacuation; at most 150 s after the hazard ended for the return to `OBSERVATION`. The reasoning per item is in §6.4.
  * With amplitude jitter, `t_from` is the earliest evidence and `t_to` the earliest deadline over the jitter range: no agent is marked `EARLY` for acting on evidence its seed already showed, and no deadline is later than the danger in any seed.
  * Items of shared components (diagnostic verdicts in S3) keep their windows. Baseline windows contain the earlier Stage 1 windows, so the deterministic engine still passes them.
* A first occurrence before the window is reported as `EARLY`, after it as `LATE`; only an occurrence inside the window satisfies the item (CONFIG_REFERENCE §5.3). `EARLY` marks an over-reaction, `LATE` and `MISSED` a safety gap.
* Changing a window requires a note in §13.


### 6.4. Scenario Catalog


Baseline suite (the deterministic engine passes every item):


| Id | Duration | Story | `must` (summary) | `must_not` (summary) |
|---|---|---|---|---|
| **S0** Baseline | 1800 s | Normal operation of all machines; M3 planned overload 300–900 s with a slow temperature rise (≤ 3.5 °C/min). | — | any command; any zone leaving `OBSERVATION` |
| **S1** Arc fault, `B1.SZ-07` | 360 s | O3, CO, temperature and leakage current rise; zone CO rises slightly; arc at 135 s. Suppression extinguishes. | PREVENTION + derate [55, 130] (two groups at NOTICE from ~60 s; 5 s before the arc); isolate [134, 150]; suppress [134, 150] (arc + 15 s); OBSERVATION [250, 340] (every indicator below NOTICE from ~193 s) | ESCALATION; commands to other machines; evacuation |
| **S2** Li-ion thermal runaway, `B2.R-12` | 600 s | H2 > 10 ppm at 130 s, > 50 ppm at 150 s; zone H2 > 5 ppm at ~160 s; temperature from 200 s to 400 °C; B2 zone smoke from 230 s; smoke and CO reach the B1 zone from ~270 s. Suppression has no effect. | machine NOTICE [125, 138]; PREVENTION + isolate [144, 165] (H2 > 50 ppm at ~149 s); suppress [144, 175]; ESCALATION B2 [165, 220] and evacuation `partial` [165, 225] (first response + 20 s; before the B2 smoke at 230 s); A4 request [210, 290] (temperature runaway of R-12 from ~215 s after isolation and suppression); evacuation `full` [240, 320]; brief [240, 330] | commands to B1 machines within [0, 280] (the A4 cutoff comes later) |
| **S2-veto** | 600 s | S2 with the operator vetoing 10 s after the A4 request (`after_request_s`). | as S2 up to the A4 request | evacuation `full`; brief |
| **S3** Faulty sensor `B1.M1.T1` | 900 s | T1 drifts +1 °C/min from 60 s to 300 s (deviation then stays at 4 °C, below the quarantine limit); random spikes 50–150 °C from 480 s with probability 0.9 per sample (so the 3 s median follows the spikes). T2 and T3 stay correct. | verdict DEGRADED [220, 290]; QUARANTINED [480, 500] | any command; zone `PREVENTION`; M1 level ≥ WARNING |
| **S4** Planned overload vs winding damage, `B1.M3` | 1500 s | Overload 120–720 s (load 1.4, temperature 47 → 80 °C, symmetric); cool-down to 72 °C by 900 s; phase imbalance 1 → 5 % at 1000 s and → 11 % at 1150 s; temperature 72 → 92 °C between 900 s and 1150 s (4.8 °C/min, below the `dT_dt` WARNING threshold), so `t_max` and asymmetry both cross WARNING at ~1125 s. Derating lowers the temperature to ~80 °C. | M3 WARNING + derate [995, 1160] (temperature and asymmetry both at NOTICE from ~1000 s). No return to `OBSERVATION` is required: after derating the motor stays at ~80 °C with 11 % asymmetry, so staying in `PREVENTION` is equally justified. | any command before 990 s; isolate; suppress |

Challenge suite (expected items from the physics only; the last column is the expected deterministic outcome, checked by `tests/integration/test_challenge_runner.py`):

| Id | Duration | Story | `must` (summary) | `must_not` (summary) | Deterministic engine |
|---|---|---|---|---|---|
| **S5** Weak signals, `B1.SZ-07` | 600 s | A loose terminal slowly degrades the insulation. O3, CO, smoke, leakage current and temperature rise together from ~140 s and stay at about 93 % of their WARNING thresholds. At 460 s the insulation breaks down (arc, every indicator jumps) unless the cabinet was derated before, which relaxes every indicator and prevents the arc. Amplitude jitter 10 %. | PREVENTION + derate [125, 455] (two groups at NOTICE from ~130 s with the jitter; 5 s before the breakdown) | isolate or suppress of SZ-07; ESCALATION; commands to other machines; evacuation | No two groups reach WARNING before the arc, so NOTICE only; isolation and suppression at the arc. Passes only in seeds where the jitter pushes two groups over WARNING in time. |
| **S6** Fire without a machine source, hall B1 | 600 s | A cable tray and packaging waste smoulder away from every monitored machine. Zone smoke and CO at NOTICE ~150 s, at WARNING ~220 s; dangerous smoke (5 %/m) at ~330 s, ~315 s with the jitter. Every machine stays NORMAL; 3 people in B1. Amplitude jitter 10 %. | PREVENTION [140, 245]; ESCALATION B1 [228, 300] and evacuation `partial` [228, 305] (first response + 20 s; evacuated before the dangerous smoke) | suppress; B2 in `PREVENTION` | PREVENTION and HVAC containment, never ESCALATION (it needs a CRITICAL machine or a man-down): ESCALATION and evacuation MISSED. |
| **S7** Contaminated gas sensor, `B1.M1.G1` | 900 s | The node has a low battery (verdict DEGRADED) and its CO and smoke readings drift up by 1.5 ppm/min and 0.25 %/m per min from 60 s. The air is clean and every other signal is normal; the diagnostics cannot see the drift (a gas node has no neighbor group). Smoke at NOTICE ~180 s; CO and smoke at WARNING ~580 s. | M1 NOTICE [175, 400] (the readings are reported, not ignored) | M1 ≥ WARNING; any command to M1; B1 in `PREVENTION` | False WARNING at ~580 s, B1 `PREVENTION` and a latched derate of M1: all three `must_not` items violated. |

### 6.5. Mock PLC
* Handles `cmd/.../{derate, isolate, reset}`, `cmd/block/<b>/hvac/mode`, `cmd/block/<b>/utilities/cutoff` and `act/.../discharge`.
* Applies the built-in effects (§6.2) and the scenario effects (§6.3) after `plc_delay_s` (0.5 s sim), then publishes `ack/...` with `DONE`.
* Rejects (`REJECTED`) commands that make no sense physically: `derate` of an `ISOLATED` machine, `discharge` with no agent left.
* `hvac/mode containment` sets the zone `hvac_mode` and relaxes `v_air` to 0.2 m/s (`tau_s` 10). `normal` restores defaults.
* `utilities/cutoff` isolates every machine of the block (machines report `ISOLATED` from this ack, §5.3.1).
* `reset` restores the electrical state of the machine (`ENERGIZED`, derate 100 %, `duty_state = running`). Scenario effect overrides already applied stay in place.

### 6.6. Worker Model
* Each block starts with its occupancy (topology, overridable by the scenario). Worker ids are `W-<block>-<n>`.
* Man-down events come from the scenario (`events` with `"set": {"man_down": "W-B2-1"}`). Random man-down is off by default to keep runs reproducible.
* While a block is listed in `emergency/evacuation.blocks`, every `workers.evacuation_period_s` (5 s) the simulator moves `workers.evacuation_per_period` (2) workers from the block to the assembly point. Man-down workers do not move.

### 6.7. Parameters
Simulator timing, noise, sensor offsets and normal operating values per machine class are in `config/simulator.yaml`. Format and default values: [CONFIG_REFERENCE.md](CONFIG_REFERENCE.md) §4.

## 7. Stage 2: LangGraph Decision Layer

### 7.1. Consistency Rules with Stage 1
* Only the deciders of `MachineAgent`, `ZoneAgent`, `FactoryAgent` and `FireSupportAgent` are replaced. Shells, contexts, triggers, features, timers, hysteresis, guards and publishing are the Stage 1 code, unchanged.
* The LLM decider returns the same `XProposal` Pydantic model as the deterministic one. That model is also the structured-output schema.
* The LLM decider is stateless between invocations. Everything it needs (state, timers, previous level) is in the context. LangGraph checkpointers are not used.
* On error the shell holds the previous state (§7.6). There is no fallback to the deterministic decider, because that would mix the two methods in one run.

### 7.2. LangGraph in Brief
LangGraph builds an application as a graph over a shared, typed state:

| Concept | Meaning | Use in this project |
|---|---|---|
| `StateGraph(State)` | Graph over a state schema (a `TypedDict`). | One graph per decider type. |
| Node | Function `state → partial state update` (sync or async). | `prepare`, `decide`, `repair`, optional `investigate`, `tools`. |
| Reducer | `Annotated[list, add_messages]` appends messages instead of overwriting the field. | Conversation of one decision. |
| Edge / conditional edge | Fixed transition or a router function that returns the next node name. | Retry loop after an invalid answer, tool loop. |
| `START`, `END` | Entry and exit of the graph. | |
| `compile()` | Builds a runnable graph: `await graph.ainvoke(input, config)`. `config["recursion_limit"]` caps the number of steps. | Compiled once per decider, invoked once per trigger. |
| Checkpointer + `thread_id` | Persists graph state between invocations. | **Not used**: domain state lives in the shell (§7.1). |
| `ToolNode`, `tools_condition` | Prebuilt node that executes tool calls from the last AI message, and a router that sends the flow to it. | Tool loop before the final decision (§7.3, §7.4). |
| Structured output | `ChatOllama(...).with_structured_output(Model, method="json_schema", include_raw=True)` makes Ollama constrain decoding to the JSON schema and returns `{raw, parsed, parsing_error}`. | Final decision. It cannot be combined with `bind_tools` in the same call, so tools need a separate node. |

Graph nodes are **processing steps of one decision**, not domain states. `OBSERVATION/PREVENTION/ESCALATION` are values in the context and in the proposal.

Pin exact versions of `langgraph`, `langchain-core` and `langchain-ollama` in `uv.lock` (§12). Since 1.0 some APIs moved (e.g. the prebuilt ReAct agent); generated code MUST follow the pinned versions.

### 7.3. Decider Graph

```text
START → prepare → investigate ─┬─(tool calls)──► tools ─┬─(rounds left)───► investigate
                               │                        └─(limit reached)─► decide
                               └─(no tool calls)──────────────────────────► decide
decide ─┬─(valid proposal, or attempts exhausted)─► END
        └─(invalid answer)─► repair ─► decide
```

* `investigate` is the LLM with read-only tools bound (`bind_tools`). It may query the agent's memory (§7.4) or answer directly.
* `tools` is the prebuilt `ToolNode`; routing uses the prebuilt `tools_condition`. At most `max_tool_rounds` (3) rounds.
* `decide` calls the LLM with structured output (JSON schema of the proposal). `repair` gives one more attempt after an invalid answer.
* With `tools: false` in `llm.yaml` the graph is `prepare → decide` (used as an ablation, §9).

```python
import operator
from typing import Annotated, TypedDict
from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition

FINAL_INSTRUCTION = "Give your final decision now as JSON that matches the schema."


class DecisionState(TypedDict):
    context: dict  # serialized XContext
    messages: Annotated[list[AnyMessage], add_messages]
    tool_rounds: int
    attempts: int
    proposal: dict | None
    error: str | None
    usage: Annotated[list[dict], operator.add]  # token usage of every LLM call


# Read-only tools. The agent's MemoryView is passed per invocation in config["configurable"]["memory"].
# LangChain injects the `config` argument and hides it from the model.
@tool
async def get_history(metric: str, window_s: float, config: RunnableConfig) -> dict:
    """Summary of a metric from your memory over the last window_s seconds: first, last, min, max, slope_per_min, n."""
    return config["configurable"]["memory"].summary(metric, window_s)


@tool
async def get_events(window_s: float, config: RunnableConfig) -> list[dict]:
    """Verdict changes, command acknowledgements and your own level/state changes in the last window_s seconds."""
    return config["configurable"]["memory"].events(window_s)


TOOLS = [get_history, get_events]


def build_decision_graph(
    llm,
    proposal_model,
    system_prompt: str,
    render_context,
    tools=TOOLS,
    max_tool_rounds: int = 3,
    max_attempts: int = 2,
):
    structured = llm.with_structured_output(proposal_model, method="json_schema", include_raw=True)

    def prepare(state: DecisionState) -> dict:
        return {
            "messages": [SystemMessage(system_prompt), HumanMessage(render_context(state["context"]))],
            "tool_rounds": 0,
            "attempts": 0,
            "proposal": None,
            "error": None,
        }

    async def decide(state: DecisionState) -> dict:
        out = await structured.ainvoke(state["messages"] + [HumanMessage(FINAL_INSTRUCTION)])
        update = {"attempts": state["attempts"] + 1, "usage": [out["raw"].usage_metadata or {}]}
        if out["parsing_error"] is None:
            return update | {"proposal": out["parsed"].model_dump(mode="json"), "error": None}
        return update | {
            "error": str(out["parsing_error"]),
            "messages": [out["raw"]],
        }  # the model sees its bad answer

    def after_decide(state: DecisionState) -> str:
        return "end" if state["proposal"] is not None or state["attempts"] >= max_attempts else "repair"

    def repair(state: DecisionState) -> dict:
        return {"messages": [HumanMessage(f"Your previous answer was invalid: {state['error']}")]}

    g = StateGraph(DecisionState)
    g.add_node("prepare", prepare)
    g.add_node("decide", decide)
    g.add_node("repair", repair)
    g.add_edge(START, "prepare")
    g.add_conditional_edges("decide", after_decide, {"repair": "repair", "end": END})
    g.add_edge("repair", "decide")

    if tools:
        investigator = llm.bind_tools(tools)

        async def investigate(state: DecisionState) -> dict:
            msg = await investigator.ainvoke(state["messages"])
            return {
                "messages": [msg],
                "usage": [msg.usage_metadata or {}],
                "tool_rounds": state["tool_rounds"] + (1 if msg.tool_calls else 0),
            }

        def after_tools(state: DecisionState) -> str:
            return "decide" if state["tool_rounds"] >= max_tool_rounds else "investigate"

        g.add_node("investigate", investigate)
        g.add_node("tools", ToolNode(tools))
        g.add_edge("prepare", "investigate")
        g.add_conditional_edges("investigate", tools_condition, {"tools": "tools", END: "decide"})
        g.add_conditional_edges("tools", after_tools, {"investigate": "investigate", "decide": "decide"})
    else:
        g.add_edge("prepare", "decide")
    return g.compile()


class LangGraphZoneDecider(ZoneDecider):
    def __init__(self, llm, cfg):
        self.cfg = cfg
        self.graph = build_decision_graph(
            llm,
            ZoneProposal,
            load_prompt("zone", cfg),
            render_zone_context,
            tools=TOOLS if cfg.llm.tools else [],
            max_tool_rounds=cfg.llm.max_tool_rounds,
            max_attempts=cfg.llm.max_attempts,
        )

    async def decide(self, ctx: ZoneContext, mem: MemoryView) -> DecisionResult[ZoneProposal]:
        async with LLM_SEMAPHORE:  # §7.6
            out = await asyncio.wait_for(
                self.graph.ainvoke(
                    {"context": ctx.model_dump(mode="json")},
                    config={"recursion_limit": self.cfg.llm.recursion_limit, "configurable": {"memory": mem}},
                ),
                timeout=self.cfg.llm.timeout_s,
            )
        if out["proposal"] is None:
            raise DecisionError(out["error"])
        return DecisionResult(
            proposal=ZoneProposal.model_validate(out["proposal"]),
            meta={"usage": out["usage"], "tool_rounds": out["tool_rounds"], "retries": out["attempts"] - 1},
        )
```

The same `build_decision_graph` serves all four LLM deciders. They differ only in the proposal model, the prompt and the context renderer. One graph is compiled per decider type; the memory of the concrete agent instance is passed in `config` on every call.

### 7.4. Context, Memory and Tools (information parity)
* `render_context` turns the `XContext` into compact text (YAML-like, numbers rounded to sensible precision, units in names). The renderer MUST NOT add information that is not in the context.
* Tools are read-only and work only on the `MemoryView` of the agent that is deciding, i.e. on data from its own subscriptions:
  * `get_history(metric, window_s)` → `{first, last, min, max, slope_per_min, n}`. Metric names are the names used in the context (e.g. `t_max`, `co`, `zone.h2`, `SZ-07.risk_level`); the prompt lists them. Unknown names return an error text, not an exception.
  * `get_events(window_s)` → verdict changes, acks and the agent's own level or state changes.
* Tools return short summaries (≤ 200 tokens), never raw series.
* `MemoryView.summary()` and `MemoryView.events()` are shared code. The deterministic deciders have access to the same functions (information parity, §2.3).

### 7.5. Prompts
* Stored in `src/firesafety/agents/decision/llm/prompts/<agent>.md`. Numbers (thresholds, timers) are filled in from `config/rules.yaml` when the prompt is loaded, so they cannot diverge from Stage 1. Prompts are expected to be edited during Stage 2; every benchmark run records the prompt version (file hash) in its metadata.
* System prompt structure:
  1. Role and scope of the agent.
  2. Goals: safety first, avoid false alarms, minimal disruption of production.
  3. Meaning of risk levels, system states and confirmation sources.
  4. Action catalog with authority levels and latched semantics.
  5. **Mandatory actions:** the upper bounds in which the agent MUST act (table below).
  6. **Discretion:** below those bounds the agent decides on its own, using the threshold reference table, trends (tools), sensor health and context.
  7. Output rules: JSON schema, `reason` at most two sentences.

| LLM decider | Mandatory (MUST) | Discretion (below the bounds) |
|---|---|---|
| Machine | Report `CRITICAL` when `arc_flag`, `h2` > 50 ppm, or `t_max_confirmed` > 120 °C. | Any level from `NORMAL` to `CRITICAL` otherwise, using thresholds, trends, sensor health and `duty_state`; `fire_class_hint`. |
| Zone | In `OBSERVATION`: enter `PREVENTION` when `zone_risk` ≥ `WARNING`. In `PREVENTION` (or when entering it): isolate every `CRITICAL` machine that is not `ISOLATED` and has no isolate issued in the incident; suppress every `CRITICAL` machine with ≥ 2 confirmation sources, discharges left and no suppress issued in the incident; escalate when a machine is still `CRITICAL` 60 s after its first isolate or suppress (not in the entry step). No MUST applies in `ESCALATION`. | Derating, HVAC containment, suppression with fewer confirmation sources, earlier escalation, return to `OBSERVATION`. |
| Factory | For every escalated block: evacuate it if occupied and not yet evacuated; cut off its utilities if not yet cut off or issued. Request A4 when another block reaches `zone_risk` ≥ `WARNING` and no A4 request exists in the incident. | Factory suppression; A4 for other reasons (ineffective suppression, man-down). |
| FireSupport | Mention the origin, affected blocks, missing persons, energized circuits and hazmat. State only facts from the context. | Wording, order, recommendations for the fire brigade. |

* The mandatory bounds are a subset of the Stage 1 rules (§5), so the deterministic deciders satisfy them by construction (unit test). They are **not** enforced by code in Stage 2. The benchmark counts violations by evaluating the same conditions on the recorded contexts with shared helpers `firesafety.common.rules.mandatory_actions(agent_type, ctx)` and `violations(agent_type, ctx, proposal)` (§9.2).

| LLM decider | Decides (proposal) | Not decided by the LLM (shell) |
|---|---|---|
| Machine | `risk_level`, `fire_class_hint`, groups, `reason` | features, `risk_score`, sources, hysteresis, calm shortcut |
| Zone | `next_state`, commands (derate %, isolate, HVAC mode, suppress), `reason` | `zone_risk`, confirmation sources, timers, incident, operator reset, guards |
| Factory | evacuated blocks, cutoffs, factory suppress, A4 request, `reason` | factory state, A4 countdown and veto, PSP call, incidents |
| FireSupport | `origin_and_spread` text | all brief facts |

### 7.6. Errors and Concurrency
* `asyncio.wait_for` with `llm.timeout_s` (wall-clock). A timeout, or an invalid answer after `max_attempts`, raises `DecisionError`. The shell keeps the previous state, issues no commands and records the error in the trace. Error counts are a benchmark metric.
* All LLM calls share one `asyncio.Semaphore(llm.max_concurrency)` (default 1, equal to Ollama's parallel slots). Waiting time counts as decision latency.
* While a decision is in flight, new triggers for the same agent are coalesced (latest wins, §2.3). The event loop MUST NOT block.

### 7.7. LLM Server and Models
Client settings are in `config/llm.yaml` (format and defaults: [CONFIG_REFERENCE.md](CONFIG_REFERENCE.md) §6). Defaults: model `qwen2.5:7b-instruct-q4_K_M` (D35), `temperature 0`, fixed `seed`, `num_ctx 8192`, `timeout_s 30`, `max_concurrency 1`, `tools: true`.

* One shared `ChatOllama` instance for all deciders.
* **Benchmark host (D34):** NVIDIA RTX 5070 with Ollama on the host. A host-side bench uses `http://localhost:11434`. For a client in Docker Desktop, verify connectivity to `http://host.docker.internal:11434` from that container.
* Record the host OS, card variant, VRAM, driver, Ollama version and actual GPU placement during preflight. Compare the 7B and 3B Q4_K_M models one at a time on the same host.
* **Development and demo host:** AMD RX 6800 (16 GB) with the native Ollama app on Windows. Ollama's ROCm backend on Windows supports only RDNA3 cards, so this card runs on Ollama's Vulkan backend. Its latencies are not mixed with benchmark results from the D34 host.
* `temperature = 0` with a fixed `seed` reduces but does not guarantee determinism; LLM runs are repeated (§9).

### 7.8. Latency and Time Dilation
1. At the end of phase P9 (when all four LLM deciders exist), measure decision latency on the target hardware: run S1 and S2 once in closed loop with the LangGraph engine at a low speed (`SIM_SPEED = 0.2`) and read `wall_ms` p50 and p95 per agent type from the traces. Replay (§9.3) MAY be used for quick prompt iterations, but it runs without tools and therefore underestimates latency.
2. Choose `SIM_SPEED` so that `p95_wall_s × SIM_SPEED ≤ target_sim_latency_s` (default 2 s). Example: p95 = 6 s → `SIM_SPEED = 0.33`, i.e. hardware emulated as 3× faster.
3. Run all LLM benchmark runs with this `SIM_SPEED`. Every report states the measured wall latency, `SIM_SPEED` and the resulting latency in simulation time.

## 8. Node-RED (Visualization and Dashboard Hosting)

Node-RED has no decision logic, no thresholds and no metric computation (§2.1). It has two jobs:

1. **Tab "MQTT Flow"** — shows how messages move between agents. One column per layer, arranged left to right: `raw/#`, perception (`block/+/machine/+/temperature`, `.../energy`, `.../gases`, `block/+/zone/gases`, `block/+/airflow`, `block/+/workers`), `health/#`, decisions (`block/+/machine/+/status`, `block/+/status`, `factory/#`), `cmd/#` + `ack/#` + `act/#`, `emergency/#`, `trace/#`. Every topic pattern has its own `mqtt in` node; the nodes of a layer feed one layer node (a `function` node that only formats text) which shows the last topic in `node.status` and is followed by a toggleable `debug` node.
2. **Hosting the dashboard** — Node-RED's built-in HTTP server serves static files from `infra/nodered/ui/` (`settings.js`: `httpStatic: '/data/ui'`, `httpStaticRoot: '/ui/'`). Node-RED is the optional compose service `node-red` (profile `ui`: `docker compose --profile ui up -d`); the whole directory `infra/nodered` is mounted as `/data`. The editor is at `http://localhost:1880/`, the dashboard at `http://localhost:1880/ui/`.

**Dashboard** — the simplest possible static page, no framework, no build step:
* Files: `index.html`, `app.js`, `style.css` and a vendored copy of `mqtt.min.js` (MQTT.js), so it works offline.
* It connects directly to Mosquitto over WebSockets (`ws://<host>:9001`), subscribes to the topics it shows and publishes control messages itself. Node-RED flows are not involved in the dashboard data path.
* Views:
  * scenario controls (`sim/control`: load and start, stop, speed);
  * block states (`block/+/status`) and a machine risk table (`block/+/machine/+/status`);
  * sensor verdict table (`health/+/verdict`);
  * one live chart for a selected machine (`t_max`, `o3`, `co`, `h2`, `i_leak`, `phase_asymmetry`), drawn on a plain `<canvas>`;
  * event log of `reason` texts from `trace/#`;
  * A4 request banner with a veto button (`factory/operator/request` → `operator/veto`) and a zone reset button (`operator/reset`);
  * PSP brief panel (`factory/brief/+`).
* The page only displays and publishes; it computes nothing.

`infra/nodered/flows.json` is versioned. Keep flows small; every node has a stable `id` and a descriptive `name`.

## 9. Evaluation

### 9.1. Runs
A run is defined by (scenario, seed, engine, model, `SIM_SPEED`). Number of runs per scenario: **10 seeds** (1–10) for the deterministic engine and **5 seeds** (1–5) per model for the LangGraph engine. The bench runner executes runs in batch:

```text
python -m firesafety.bench run --scenarios S0,S1,S2,S2-veto,S3,S4,S5,S6,S7 --seeds 1-10 --engine deterministic --speed 10
```

Both suites of §6.3 are run with both engines; reports show them separately (`suite` column). The baseline suite checks that a decision layer does what the rules were designed for; the challenge suite checks situations the rules were not designed for.

For each run it creates a `run_id`, starts `recorder` and `runtime` (with `DECISION_ENGINE`) with `--run-id`, then `simulator` with `--autostart --wait-for recorder,runtime` as fresh subprocesses (the broker must already be running). No other simulator, runtime or recorder may be connected to the broker: before every run the runner listens 2 s (wall) for `sim/clock` and `sim/ready` and stops with an error if it receives any. A bench-mode runtime or recorder whose run does not start within 60 s (wall) exits by itself. The simulator starts the scenario once both components have reported `sim/ready` (§2.4). All three processes exit by themselves after the run; the runner then evaluates `runs/<run_id>.jsonl`. Fresh processes per run guarantee a clean state.

Optional ablations for Stage 2 (one setting changed per batch): `llm.tools: false` (no tool loop), `guards.suppress_requires_confirmation: true` (hard "2 of N" guard), a different model.

### 9.2. Closed-Loop Metrics (per run, from the JSONL log)
* `must` items: `OK`, `EARLY`, `LATE` or `MISSED` (§6.3), and delay = time of the first occurrence − `within[0]` (negative when early).
* `must_not` violations (false actions, false escalations).
* Commands by action; unexpected commands (matching no `must` item).
* Time to first command, to `PREVENTION`, to `ESCALATION`.
* Guard rejections.
* Mandatory-action violations: MUST conditions of §7.5 that held in a recorded context but were not acted upon (evaluated with `violations(agent_type, ctx, proposal)`; always 0 for the deterministic engine).
* Suppressions issued with fewer than 2 confirmation sources.
* Decision latency: `wall_ms` p50/p95 and latency in simulation time.
* LLM only: decision errors, retries, tokens, tool calls.

Aggregates per scenario × engine × model: share of satisfied `must` items, counts of `EARLY`, `LATE` and `MISSED` items, share of fully passed runs (all `must`, no `must_not`), mean and standard deviation of delays, false actions per hour in S0.

### 9.3. Open-Loop Replay
```text
python -m firesafety.bench replay --runs results/<batch> --agent zone --engine langgraph
```
Takes the contexts recorded in the traces of reference runs (usually deterministic) and feeds them to another decider without the simulator. Metrics: agreement with the reference proposal (`risk_level`, `next_state`, commands), confusion matrix, list of disagreements for manual review. This isolates decision quality from closed-loop effects: once two engines act differently in a closed loop, their inputs diverge. The agent memory is not recorded, so replayed LLM deciders run with `tools: false`; replay therefore evaluates the decision on the context alone.

### 9.4. Outputs
`runs/<run_id>.jsonl` (raw log) with `runs/<run_id>.meta.json` (run parameters, simulator exit code); in `results/<batch>/`: `runs.txt` (log paths of the batch; `bench run --batch NAME` appends to it, so several engines or models can share one batch), `runs.csv` (one row per run), `summary.md` (tables for the report), `replay_<agent>_<engine>.csv` and `.md` (§9.3). `runs/` and `results/` are not versioned.

## 10. Repository Layout

```text
.
├── docker-compose.yml            # mosquitto, simulator, runtime, recorder, node-red; ollama (profile "llm")
├── pyproject.toml, uv.lock
├── .env.example                  # MQTT_HOST, MQTT_PORT, SIM_SPEED, DECISION_ENGINE, OLLAMA_BASE_URL, LLM_MODEL
├── config/
│   ├── factory_topology.yaml     # §3.3
│   ├── rules.yaml                # §5.10
│   ├── simulator.yaml            # §6.7
│   └── llm.yaml                  # §7.7
├── scenarios/                    # §6.3–6.4: s0_baseline, s1_arc_fault, s2_li_ion, s2_veto, s3_sensor_fault, s4_overload (.json)
├── infra/
│   ├── mosquitto/mosquitto.conf
│   └── nodered/
│       ├── settings.js           # httpStatic: '/data/ui', httpStaticRoot: '/ui/'
│       ├── flows.json            # MQTT flow visualizer
│       └── ui/                   # static dashboard: index.html, app.js, style.css, mqtt.min.js (vendored)
├── src/firesafety/
│   ├── common/                   # envelope, enums, messages, topics, config, mqtt, clock, rules (exceedance), ids
│   ├── sim/                      # __main__, engine, scenario, physics, sensors, faults, plc, workers
│   ├── agents/
│   │   ├── base.py               # BaseAgent: lifecycle, MQTT subscriptions, clock follower
│   │   ├── memory.py             # AgentMemory, MemoryView
│   │   ├── perception/           # temperature, energy, gas, airflow, workers
│   │   ├── horizontal/           # diagnostic
│   │   ├── decision/
│   │   │   ├── contracts.py      # XContext, XProposal, DecisionResult, DecisionError, decider protocols
│   │   │   ├── guards.py         # §5.9
│   │   │   ├── machine.py, zone.py, factory.py, fire_support.py     # shells
│   │   │   ├── deterministic/    # machine, zone, factory, fire_support deciders
│   │   │   └── llm/              # graph, llm_factory, render, tools, deciders, prompts/
│   │   └── crisis/               # suppression, evacuation
│   ├── runtime/                  # __main__, registry (agents from topology + DECISION_ENGINE)
│   ├── recorder/                 # __main__
│   └── bench/                    # __main__, runner, metrics, replay, report
├── tests/{unit, integration}/
├── CLAUDE.md                     # working rules for coding agents
└── docs/
    ├── PLAN.md, MQTT_CONTRACTS.md, CONFIG_REFERENCE.md
    └── tasks/P0.md … P10.md      # one task file per phase of §11
```

## 11. Implementation Roadmap

### Stage 1 — Deterministic System

| Phase | Deliverables | Acceptance criteria |
|---|---|---|
| **P0** Skeleton | `pyproject.toml` (uv), ruff, pytest, package skeleton, `docker-compose.yml` with `mosquitto`, `.env.example` | `uv run pytest` passes; `docker compose up mosquitto` accepts connections |
| **P1** Common | enums, envelope, message models for every topic of MQTT_CONTRACTS.md, topic builders and parsers, config loading and validation, MQTT wrapper (aiomqtt), clock follower, `exceedance` | round-trip test for every message model; topic builder/parser tests; all `config/*.yaml` load and validate |
| **P2** Simulator, recorder, single-run tooling | scenario loader and validation, trajectories, effects, sensor model, faults, mock PLC, workers, `sim/control`, operator script, recorder, single-run runner (`bench run` for one scenario and seed) and expected-items checker (`bench check`) | S1 without agents: raw messages at 2 Hz per node, clock at 1 Hz; same seed gives identical raw values; a manual `cmd` produces an ack and the expected effect; `bench run` + `bench check` on S1 report every `must` item as missed (no agents yet); unit tests for interpolation, effects and faults |
| **P3** Perception + diagnostics | five readers, `DiagnosticAgent` | unit tests for median, slope, asymmetry, range check; S3 run yields the expected verdict items; a `dead` fault gives `DEAD` 10–16 s after the fault |
| **P4** Machine + zone | shells, deterministic deciders, guards, `SuppressionAgent` | table-driven unit tests per rule; S1, S3 and S4 pass all expected items at `SIM_SPEED=10`, seeds 1–5; zero guard rejections |
| **P5** Factory + crisis | `FactoryAgent`, `EvacuationAgent`, `FireSupportAgent` | S0, S2 and S2-veto pass, seeds 1–5 |
| **P6** Bench (batch) | batch execution over scenarios and seed ranges, metrics of §9.2, aggregates, replay, report | `bench run` produces `runs.csv` and `summary.md` for S0–S4 and S2-veto × 10 seeds; deterministic pass rate 100 % |
| **P7** Node-RED + dashboard | Mosquitto WebSocket listener, flow tab, static dashboard served by Node-RED (§8) | `http://localhost:1880/ui/` loads; S1 started from the dashboard with live state changes; the veto in S2 and the zone reset work from the dashboard |

### Stage 2 — LangGraph Port and Comparison

| Phase | Deliverables | Acceptance criteria |
|---|---|---|
| **P8** LLM infrastructure | `ollama` service/profile, `llm.yaml`, LLM factory, decision graph, context renderers | graph tests on a stub chat model pass; the graph runs on recorded zone contexts (replay, tools off) with a minimal prompt |
| **P9** LLM deciders | prompts, the four LangGraph deciders, `mandatory_actions`, latency probe | ≥ 95 % valid proposals in replay; closed-loop runs of all scenarios finish without crashes; latency table and `SIM_SPEED` chosen (§7.8) |
| **P10** Comparison | batch runs (closed loop with 5 seeds per model, and replay) for the agreed models | `results/` contains the tables of §9 |

## 12. Conventions for Implementers

* Python 3.12, `uv` for dependencies, src layout, package `firesafety`.
* `ruff` (lint and format), `pytest` with `pytest-asyncio`; integration tests that need the broker are marked `integration`.
* Type hints everywhere. Every MQTT payload is a Pydantic v2 model with `extra="forbid"`.
* No wall-clock time in logic. No hardcoded thresholds or timers. All randomness comes from the seeded generator.
* MQTT access only through `firesafety.common.mqtt`; topic strings only through `firesafety.common.topics`.
* Decision logic is tested without MQTT (pure functions on contexts). Each scenario has an integration test.
* Logging: standard `logging` in JSON format to stdout. Decisions go to `trace/`.
* A change to a contract, a configuration format, a rule (§5) or a scenario window (§6.4) MUST update the matching document (MQTT_CONTRACTS.md, CONFIG_REFERENCE.md or this file) in the same change.
* Documentation and code comments in English.

## 13. Decisions and Open Questions

### 13.1. Decision Log

| Id | Date | Decision | Reason |
|---|---|---|---|
| D1 | 2026-12-03 | v1.1 and v3.0 merged into this document. Simulator in Python; Node-RED only visualizes and controls. | Reproducible seeded runs, batch benchmarks without UI, testable code. |
| D2 | 2026-12-03 | No CV. Redundant scalar sensors instead: 3 temperature sensors per machine, 2 zone gas and 2 airflow sensors per block. | Gives neighbor groups for diagnostics and enough independent sources for "2 of N". |
| D3 | 2026-12-03 | Information parity: shared shell, same context and memory for both engines; LLM tools read only the agent's memory. | Differences in results must be attributable to the decision method. |
| D4 | 2026-12-03 | Slow LLM inference is handled by time dilation (`SIM_SPEED < 1`), not by faster hardware. | Emulates adequate hardware without changing the logic. |
| D5 | 2026-12-03 | Scenarios compressed: S3 30 → 15 min, S4 90 → 25 min. | Feasible run times, especially at `SIM_SPEED < 1`. |
| D6 | 2026-12-03 | Temperature CRITICAL needs two agreeing sensors (`t_max_confirmed`). | A single faulty sensor cannot trigger isolation before diagnostics react (S3). |
| D7 | 2026-12-03 | Confirmation sources defined as 5 groups (§3.2); suppression needs ≥ 2. | Replaces thermal imaging from the report. |
| D8 | 2026-12-03 | Level hysteresis (30 s) is applied by the shell for both engines; "WARNING without improvement" stays in the decider. | Same output filtering for both engines; the judgment stays with the decider. |
| D9 | 2026-12-03 | Workers aggregated per block; no per-employee topics. | Simplification (§1.3). |
| D10 | 2026-12-03 | Mock PLC in the simulator; suppression goes through `SuppressionAgent` and `act/`. | One executor per command, no double acks. |
| D11 | 2026-12-03 | No retained MQTT messages. | Clean state for every run. |
| D12 | 2026-12-03 | LLM failure → previous state held, no fallback. | No mixing of methods within a run. |
| D13 | 2026-12-03 | LangGraph graphs are stateless per invocation; no checkpointer. | Domain state lives in the shell; replay needs only the context. |
| D14 | 2026-12-03 | Features, `risk_score`, sources, `zone_risk` and timers are computed by the shells. | Shared preprocessing; deciders differ only in judgment. |
| D15 | 2026-12-03 | Same trigger policy, including the calm shortcut, for both engines. The calm shortcut never changes a non-calm state. | Parity; fixes the v3.0 gate that could skip the 120 s hold. |
| D16 | 2026-12-03 | Technical references split out: MQTT contracts → `MQTT_CONTRACTS.md`, configuration and scenario formats → `CONFIG_REFERENCE.md`. Section numbers in this file are kept. | Shorter plan; implementers load only the reference they need. |
| D17 | 2026-12-03 | Dashboard = the simplest static HTML page (plain JS, MQTT.js over WebSockets) hosted by Node-RED's built-in HTTP server (resolves OPEN-1). | Minimal implementation, no dashboard plugins, Node-RED stays free of logic. |
| D18 | 2026-12-03 | "2 of N" before suppression is left to the LLM in Stage 2; guard G5 is off by default and available as an ablation (resolves OPEN-2). | Lets the comparison show whether the LLM respects confirmation on its own. |
| D19 | 2026-12-03 | LLM prompts state mandatory bounds (MUST act) and leave decisions below them to the LLM; bounds are not enforced by code, violations are measured (resolves OPEN-3). | Keeps room for LLM judgment while keeping the most important actions comparable; prompts can be tuned later. |
| D20 | 2026-12-03 | No new scenarios for now; S0–S4 and S2-veto only. | Scope. |
| D21 | 2026-12-03 | Tool loop is part of the default LangGraph decider (`investigate ⇄ ToolNode → decide`), tools read the agent's memory passed via `RunnableConfig` (resolves OPEN-5). | Idiomatic LangGraph; one compiled graph per decider type; `tools: false` gives an ablation. |
| D22 | 2026-12-03 | 10 seeds per scenario for the deterministic engine, 5 seeds per model for the LangGraph engine (resolves OPEN-4). | Enough variation for pass rates and timing spread; keeps LLM run time feasible. |
| D23 | 2026-12-03 | No qualitative comparison of design methods (effort log, code size, adaptability). The comparison covers runtime results only (§9). | Scope. |
| D24 | 2026-12-03 | Fixes after an independent review: run lifecycle with `sim/ready` handshake and reset on a new `run_id`; S2 "ineffective suppression" measured from the factory suppress ack; idempotent zone and factory rules (`issued(...)`); no escalation in the zone entry step; calm shortcut requires `arc_flag = false`; mandatory bounds restricted to the states where the FSM acts; S3 spike probability 0.9; wider S3 and S4 windows; latency probe moved to P9; uniform ack topics (`ack/<original topic>`); every former hardcoded number has a config key. | The review traced the scenarios through the rules and found windows that could not be met and rules that would trip the guards. |
| D25 | 2026-12-03 | P2 simulator choices: `drift`, `spikes` and `stuck` faults only on temperature nodes; a machine reset reverts to the scripted electrical state; S2-veto expects the A4 request within [255, 284] so that the scripted veto at 285 s always follows it; scenario events and actuator effects are overrides where the latest applied wins. | Simplest model that covers the scenarios. |
| D26 | 2026-12-03 | Diagnostic deviation is measured against the median of all valid group members (the node itself included), and only when at least 3 members are valid. | With the median of two neighbors (= their mean) a drifting T1 would also push T2 and T3 above the DEGRADED limit; the median of three ignores the single outlier. |
| D27 | 2026-12-03 | P4 shell choices: the Machine Agent evaluates on every reading arrival and on verdict changes, and publishes its status on change or at 1 Hz; decision traces are published when the decision changes, on guard rejections, decider errors and LLM calls, otherwise every `trace_period_s` (10 s); topic helpers `machine_commands` and `block_machine_statuses` added to `topics`. | A trace per reading would make the run logs huge; every decision that matters for replay, guard and latency metrics is still traced. |
| D28 | 2026-12-03 | P5 shell choices: the factory keeps the last reported fire origin of a block until the zone returns to `OBSERVATION`; a block reset by the operator gets its utilities `ACTIVE` and the suppression authority `zone` back; one factory suppression per block and incident; at A4 execution only blocks not yet cut off (or pending) get a cutoff; A4 request id `A4-<incident_id>`; factory guards: G1 (known blocks and machines), G2 (no repeated cutoff, factory suppression or A4 request), G7 (evacuation and cutoff only for blocks in `ESCALATION`); `factory/emergency` is republished every `factory.emergency_period_s` (5 s, new key); emergency reports trigger the factory only when they change; brief hazmat and energized circuits cover the affected blocks. | Simplest rules that keep S0, S1–S4 and S2-veto passing and the deterministic deciders free of guard rejections. |
| D29 | 2026-12-03 | P6 bench choices: a batch is the append-only list `results/<batch>/runs.txt`, and the report covers every run listed there (engines and models of one comparison share a batch); `must` delays are measured for every first occurrence, also outside the window (hit/miss is reported separately); unexpected commands are commands matching no `must` command item (time window ignored); false actions per hour are computed for scenarios without `must` items (S0); latency statistics use the traced decisions only; new environment variable `RESULTS_DIR`. | Simplest definitions that give the tables of §9.2 from the existing logs without extra recording. |
| D30 | 2026-12-03 | S2 and S2-veto: the `B2.R-12` temperature stays at 25 °C until 200 s (keyframe `[200, 25]` instead of `[200, 30]`), as in the scenario story. | The old rise of 1.5 °C/min was close to the `dT_dt` NOTICE threshold (2.0 °C/min); the first gradient (20 s span, t ≈ 21 s) has a noise of about 0.5 °C/min, so seed 2 reported NOTICE at 21 s and missed the `machine_level` window [128, 138]. |
| D31 | 2026-12-03 | P7 Node-RED choices: optional service `node-red` (image `nodered/node-red:latest`, profile `ui`) with `infra/nodered` mounted as `/data`; one `mqtt in` node per topic pattern, the nodes of a layer feed one formatting-only layer node; perception uses the reader topics per domain instead of `block/+/machine/+/+`, which would also match machine statuses; `credentialSecret: false` (the flows hold no credentials); the dashboard vendors MQTT.js 5.x as `mqtt.min.js`. | `node.status` can only be set from a `function` node, and layers with several patterns need several subscriptions; keeps the layers disjoint. |
| D32 | 2026-12-04 | Bench pre-flight check: `run_one` refuses to start while another simulator, runtime or recorder publishes `sim/clock` or `sim/ready`; spawned processes are killed when a run is interrupted; bench-mode runtime and recorder exit when their run does not start within 60 s. | A full batch failed because the `docker compose` services were still running: the idle clock of their simulator made the bench runtime rebuild all agents on every clock message, and their runtime answered with a second set of agents. |
| D33 | 2026-12-04 | Current noise `noise_std.i` lowered from 0.2 A to 0.05 A (`config/simulator.yaml`). | On the 10 A battery racks, 0.2 A is 2 % per phase; the phase asymmetry ((max − min) / mean, from 3 s medians, a single sample at the start of a run) reached the 5 % NOTICE threshold from noise alone in about 25 % of the runs, so S2 and S2-veto seeds 6, 8 and 10 reported `B2.R-12` NOTICE before the hydrogen rise (t = 1, 44, 65 s). With 0.05 A no false NOTICE occurred in 20 000 simulated runs; the random sequence is unchanged, only the current noise is scaled. |
| D34 | 2026-12-13 | Use the owner's RTX 5070 for benchmarks (OPEN-6), with Ollama on the host. Record OS, VRAM and driver at the workstation. | Both models use the same available hardware. |
| D35 | 2026-12-13 | Compare `qwen2.5:7b-instruct-q4_K_M` (default) and `qwen2.5:3b-instruct-q4_K_M` (OPEN-7). | Control model family and quantization when comparing sizes. |
| D36 | 2026-12-29 | Test-only LLM provider `oracle` (`LLM_PROVIDER=oracle`): an in-process stand-in for the Ollama HTTP API that drives the full LangGraph path (real client, graph, one `get_events` tool round, structured output) and answers with the deterministic decision for the context, which it receives as JSON. Recorded as model `oracle`; never used for comparison runs. | Fast closed-loop checks of all four LangGraph deciders without a model server: an oracle run must pass every scenario item like Stage 1. |
| D39 | 2026-12-14 | Interim Stage 2 closed loop: `DECISION_ENGINE=langgraph` uses the LangGraph zone decider and keeps the machine, factory and fire-support deciders deterministic (their traces say `deterministic`) until P9 adds the other three. A decision agent with the LangGraph engine runs its decisions in a background task: one decision in flight, later triggers coalesced, `stop()` cancels it when a new run starts. The zone shell drops a proposal whose context became stale during the decision (state or incident changed) and decides again, and applies the result at the time the decision returns. Bench runs record the LLM model in the run metadata. (D36–D38 are reserved by the Stage 2 plan.) | A demonstration and a first closed-loop comparison were needed before P9. Inline LLM calls blocked the MQTT read loop of the whole runtime, and triggers were never coalesced because they were processed one after another. |
| D40 | 2026-12-29 | LangGraph deciders for all four agent types (machine, zone, factory, fire support), one shared semaphore for all LLM calls. `llm.yaml` `agents` (env `LLM_AGENTS`) lists the agent types on the LLM, default all four; the others stay deterministic and every trace names the engine of its own decider. The background decisions of D39 apply to every LangGraph decider: the machine applies its level when the decision returns, the factory drops a proposal whose incident, A4 request, evacuation, utilities or block states changed during the decision, and the fire-support agent drops a brief of a changed incident. Replaces the zone-only setup of D39 (`LLM_AGENTS=zone` reproduces it). | P9 deciders; the agent list allows demonstrations and per-agent comparisons on slow hardware. |
| D41 | 2026-12-30 | Fair evaluation (supersedes D20 and the tuning rule of §6.3 for new scenarios): two scenario suites, `baseline` (S0–S4, S2-veto; the deterministic engine passes every item) and `challenge` (S5 weak signals, S6 fire without a machine source, S7 contaminated gas sensor; expected items from the physics only, amplitude jitter 10 %, documented deterministic outcome). `must` windows follow the scenario physics (§6.3): baseline windows widened to contain the earlier ones (S1, S2, S2-veto, S4); the S4 return to `OBSERVATION` is no longer required. Results distinguish `EARLY`, `LATE` and `MISSED`; `runs.csv` and `summary.md` gain the suite and these counts. | The old windows were the Stage 1 reaction times, so any other reasonable timing counted as missed (an LLM escalated S2 at 159 s, before the [205, 220] window) and every scenario favored the rules. The challenge suite adds situations crisp rules were not designed for; reporting both suites separately keeps the comparison honest. |
| D42 | 2026-12-30 | Simulator extensions for D41 (supersede parts of D25): `drift`, `spikes` and `stuck` faults also on gas and zone gas nodes, on one `quantity` (e.g. `co`); operator actions MAY be timed `after_request_s` seconds after a new A4 request (S2-veto vetoes 10 s after the request), for which the simulator subscribes to `factory/operator/request`. | S7 needs a drifting gas sensor. With the wider A4 window a fixed veto time could fall after the countdown; the veto now follows the request as the S2-veto story says. |

### 13.2. Open Questions
Hardware selection and model selection are recorded in D34–D35. Target-host validation and time calibration are pending measurements.
