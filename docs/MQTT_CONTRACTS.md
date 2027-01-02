# MQTT Contracts

Technical reference for all messages exchanged over the MQTT broker. Design decisions, agent behavior and the meaning of the values are in [PLAN.md](PLAN.md); references of the form "PLAN §x" point there.

Every payload described here is implemented as a Pydantic v2 model in `firesafety.common.messages`. A change to this file and to the models MUST be made in the same change.

## 1. Conventions
* Payloads are JSON (UTF-8). Every payload model uses `extra="forbid"`.
* QoS 1 for `cmd/`, `ack/`, `act/`, `operator/`, `sim/control`, `factory/emergency`, `factory/operator/request`. QoS 0 for everything else.
* **No retained messages.** Every run must start from a clean state.
* Receivers drop duplicate deliveries by `msg_id`: a client with overlapping subscriptions (e.g. `#` and `operator/reset`) receives a message once per matching subscription (`firesafety.common.mqtt.MqttBus` does this).
* Topic strings MUST be built only with helpers from `firesafety.common.topics`.
* Ids: block `B1`, machine `SZ-07`, node `B1.SZ-07.T1`, incident `INC-<block>-<n>`, worker `W-<block>-<n>`. Run: `<scenario>-<seed>-<engine>-<yyyymmddThhmmss>` when created by the bench; the simulator generates `<scenario>-<seed>-<yyyymmddThhmmss>` when `load` has no `run_id`.
* Machine references outside a machine topic (e.g. `SuppressionReport.target`, `ZoneAction.target`, scenario targets): `<block>.<machine>`, e.g. `B1.SZ-07`; block-level targets use the block id.
* Agent ids (`src` field and `trace/<agent_id>`): `reader.<domain>.<block>.<machine|zone>`, `diagnostic`, `machine.<block>.<machine>`, `zone.<block>`, `factory`, `suppression`, `evacuation`, `fire_support`. Other publishers: `simulator`, `recorder`, `bench`, `dashboard`, `operator`.
* Acknowledgement topic = `ack/` + the full original topic, e.g. `cmd/block/B1/machine/SZ-07/isolate` → `ack/cmd/block/B1/machine/SZ-07/isolate`, `act/block/B2/machine/R-12/discharge` → `ack/act/block/B2/machine/R-12/discharge`.

### 1.1. Topic Namespace Overview

| Prefix | Content |
|---|---|
| `sim/` | Simulation clock, control, readiness and ground truth |
| `operator/` | Human operator actions (veto, reset) |
| `raw/` | Raw sensor samples from the simulator |
| `health/<node>/` | Node heartbeat, link quality and diagnostic verdicts |
| `block/<b>/...` | Reader outputs, machine and zone statuses |
| `factory/` | Factory status, emergency state, operator requests, fire-brigade briefs |
| `cmd/`, `ack/`, `act/` | Commands, acknowledgements, suppression actuation |
| `emergency/` | Crisis agent reports |
| `trace/<agent_id>` | Decision traces |

## 2. Envelope
Every payload starts with these fields:

| Field | Type | Meaning |
|---|---|---|
| `msg_id` | str (UUIDv7) | Unique message id. Python 3.12 has no `uuid7`; use the `uuid-utils` package. |
| `ts` | str (ISO-8601 UTC) | Wall-clock publish time. |
| `sim_time` | float [s] | Simulation time the data refers to. |
| `run_id` | str | Current run, taken from `sim/clock`. |
| `src` | str | Id of the publishing agent or node. |
| `schema_ver` | str | `"1"` |

Measurement payloads (readers, statuses) also carry `quality` (float 0–1): readers always 1.0; statuses per PLAN §5.3.1.

## 3. Topic Catalog

### 3.1. Simulation and Operator Control

| Topic | Publisher → Subscribers | Rate | Payload |
|---|---|---|---|
| `sim/clock` | simulator → all | 1 Hz (sim) while running; 1 Hz (wall) while idle | `scenario_id`, `state` (`idle`, `running`, `finished`), `speed`. While `idle`: `run_id = ""`, `sim_time = 0`. |
| `sim/control` | dashboard, bench → simulator | on demand | `action` (`load`, `start`, `stop`, `set_speed`, `inject_fault`), `scenario_id`, `seed`, `speed`, `load_run_id` (optional, with `load`: id of the run to create; the envelope `run_id` is the current run), `fault` (fault format: [CONFIG_REFERENCE.md](CONFIG_REFERENCE.md) §5) |
| `sim/truth` | simulator → recorder only | on event | `event` (e.g. `scenario_event`, `fault`, `effect`), `target`, `data`: ground-truth markers. Agents MUST NOT subscribe. |
| `sim/ready` | runtime, recorder → simulator, bench | after subscribing, then every 1 s (wall) while idle | `component` (`runtime`, `recorder`), `run_id` (the run it is ready for, or `""`) |
| `operator/veto` | dashboard, bench, scenario operator script → FactoryAgent | on demand | `request_id` (optional; without it the current pending A4 request is vetoed) |
| `operator/reset` | dashboard, bench, scenario operator script → ZoneAgent, DiagnosticAgent | on demand | `target`: block id (zone reset, releases latched isolation and derating) or node id (sensor back in service) |

### 3.2. Perception

| Topic | Publisher → Subscribers | Rate | Payload |
|---|---|---|---|
| `raw/block/<b>/node/<node>` | simulator → readers | 2 Hz (sim) | `kind` and the raw values of the node kind (PLAN §3.2) |
| `raw/block/<b>/workers` | simulator → WorkerTrackerAgent | 1 Hz | `occupancy`, `at_assembly`, `man_down_ids[]` |
| `health/<node>/heartbeat` | simulator → DiagnosticAgent | every 5 s | `alive`, `uptime_s`, `battery_pct` |
| `health/<node>/link` | simulator → DiagnosticAgent | every 5 s | `rssi_dbm`, `packet_loss_pct` |
| `block/<b>/machine/<m>/temperature` | TemperatureReader → MachineAgent, DiagnosticAgent | 1 Hz | `sensors: {T1: {value, dT_dt, out_of_range_30s}, ...}` |
| `block/<b>/machine/<m>/energy` | EnergyReader → MachineAgent | 1 Hz | `i_rms[3]`, `u_rms[3]`, `phase_asymmetry`, `i_leak`, `arc_flag`, `duty_state`, `out_of_range_30s` |
| `block/<b>/machine/<m>/gases` | GasReader → MachineAgent | 1 Hz | `sensors: {G1: {co, co2, o3, h2, smoke, out_of_range_30s}}` |
| `block/<b>/zone/gases` | GasReader (zone) → ZoneAgent | 1 Hz | `sensors: {ZG1: {co, h2, smoke, out_of_range_30s}, ZG2: {...}}` |
| `block/<b>/airflow` | AirflowReader → ZoneAgent | 1 Hz | `sensors: {AF1: {v_air, direction, out_of_range_30s}, ...}`, `hvac_mode` |
| `block/<b>/workers` | WorkerTracker → ZoneAgent, EvacuationAgent | 1 Hz | `occupancy`, `at_assembly`, `man_down_ids[]` |

A reader value is `null` when the sensor delivered no valid sample in the last 5 s.
Raw values per node kind (units as in PLAN §3.2):

| `kind` | Fields |
|---|---|
| `temperature` | `value` |
| `gas` | `co`, `co2`, `o3`, `h2`, `smoke` |
| `energy` | `i[3]`, `u[3]`, `i_leak`, `arc`, `duty_state` |
| `zone_gas` | `co`, `h2`, `smoke` |
| `airflow` | `v_air`, `direction`, `hvac_mode` |

### 3.3. Horizontal Layer

| Topic | Publisher → Subscribers | Rate | Payload |
|---|---|---|---|
| `health/<node>/verdict` | DiagnosticAgent → MachineAgent, ZoneAgent | on change + every 10 s | `verdict` (HealthVerdict), `reason`, `quality`, `substitute_value` (temperature nodes only, else `null`), `substitute_sources[]` |

### 3.4. Local and Global Layers

| Topic | Publisher → Subscribers | Rate | Payload |
|---|---|---|---|
| `block/<b>/machine/<m>/status` | MachineAgent → ZoneAgent, FireSupportAgent | 1 Hz + on change | `MachineStatus` (§5) |
| `block/<b>/status` | ZoneAgent → FactoryAgent, EvacuationAgent, FireSupportAgent | 1 Hz + on change | `ZoneStatus` (§5) |
| `factory/status` | FactoryAgent → UI | 1 Hz | `system_state`, `blocks: {b: system_state}`, `active_incidents[]` |
| `factory/emergency` | FactoryAgent → ZoneAgent, SuppressionAgent, EvacuationAgent, FireSupportAgent | on change + every `factory.emergency_period_s` (5 s) | `incident_id`, `evacuation_mode`, `evacuate_blocks[]`, `utilities: {b: UtilityState}`, `suppression_authority: {b: "zone"\|"factory"}`, `psp_called` |
| `factory/operator/request` | FactoryAgent → UI, bench, simulator (scripted operator reactions, CONFIG_REFERENCE §5.1) | on change | `request_id`, `action` (`full_evacuation`), `reason`, `deadline_sim_time`, `state` (`pending`, `vetoed`, `executed`) |
| `factory/brief/<incident_id>` | FireSupportAgent → UI | on change, at most every 10 s | `Brief` (§5) |

### 3.5. Commands, Acknowledgements, Actuation

| Topic | Issuer → Executor | Params |
|---|---|---|
| `cmd/block/<b>/machine/<m>/derate` | ZoneAgent → simulator (mock PLC) | `percent` (power limit, e.g. 70) |
| `cmd/block/<b>/machine/<m>/isolate` | ZoneAgent → simulator | — |
| `cmd/block/<b>/machine/<m>/reset` | ZoneAgent (after `operator/reset`) → simulator | — |
| `cmd/block/<b>/machine/<m>/suppress` | ZoneAgent, FactoryAgent → SuppressionAgent | — |
| `cmd/block/<b>/hvac/mode` | ZoneAgent → simulator | `mode` (`normal`, `containment`) |
| `cmd/block/<b>/utilities/cutoff` | FactoryAgent → simulator | — |
| `act/block/<b>/machine/<m>/discharge` | SuppressionAgent → simulator | `agent` (`N2`, `WATER_MIST`) |
| `ack/<original topic>` (see §1) | executor → issuer | `cmd_msg_id`, `result` (`DONE`, `REJECTED`, `FAILED`), `detail` |

Every `cmd/` payload contains `authority_level` (A1–A4), `params`, `reason` and `incident_id`. The simulator acts as the mock Safety PLC for all `cmd/` topics except `suppress`. Suppression always goes through `SuppressionAgent`, which arbitrates and then actuates via `act/` (PLAN §5.6).

### 3.6. Crisis Reports and Observability

| Topic | Publisher → Subscribers | Rate | Payload |
|---|---|---|---|
| `emergency/suppression` | SuppressionAgent → MachineAgent, FactoryAgent, FireSupportAgent | on change | `target`, `ordered_by`, `agent`, `suppression_state`, `discharges_left` |
| `emergency/evacuation` | EvacuationAgent → simulator, FactoryAgent, FireSupportAgent | 1 Hz while evacuating | `evacuation_mode`, `blocks[]`, `avoid_blocks[]`, `persons_to_evacuate`, `persons_safe`, `man_down_ids[]` |
| `trace/<agent_id>` | every decision agent → recorder, UI | when the decision changes, on guard rejections, decider errors and LLM calls; otherwise every `trace_period_s` | `DecisionTrace` (§5) |

## 4. Enumerations

| Enum | Values |
|---|---|
| `RiskLevel` | `NORMAL`, `NOTICE`, `WARNING`, `CRITICAL` (ordered) |
| `SystemState` | `OBSERVATION`, `PREVENTION`, `ESCALATION` (ordered) |
| `HealthVerdict` | `TRUSTED`, `DEGRADED`, `QUARANTINED`, `DEAD` |
| `FireClass` | `A`, `B`, `C`, `D`, `F`, `ELECTRICAL`, `LI_ION` |
| `IsolationState` | `ENERGIZED`, `DERATED`, `ISOLATED` |
| `SuppressionState` | `READY`, `DISCHARGED`, `FAULT` |
| `UtilityState` | `ACTIVE`, `CUTOFF` |
| `EvacuationMode` | `none`, `partial`, `full` |
| `AuthorityLevel` | `A1`, `A2`, `A3`, `A4` |
| `AckResult` | `DONE`, `REJECTED`, `FAILED` |
| `DutyState` | `off`, `idle`, `running`, `overload` |
| `HvacMode` | `normal`, `containment` |

## 5. Main Payloads

The "Computed by" column says which part of a decision agent fills the field (PLAN §2.3): the swappable **decider** or the shared **shell**.

### 5.1. `MachineStatus`

| Field | Type | Computed by |
|---|---|---|
| `risk_level` | RiskLevel | decider |
| `fire_class_hint` | FireClass \| null | decider |
| `reason` | str | decider |
| `risk_score` | int 0–100 | shell (PLAN §5.3.1) |
| `level_since` | float [s] | shell |
| `notice_groups[]`, `warning_groups[]`, `critical_reasons[]` | str[] | decider (explanation of the level, PLAN §5.3.2) |
| `machine_sources[]` | str[] | shell (PLAN §3.2) |
| `features` | object: `t_max`, `t_max_confirmed`, `dT_dt_max`, `dT_dt_confirmed`, `co`, `o3`, `h2`, `smoke`, `i_leak`, `phase_asymmetry`, `arc_flag`, `duty_state` | shell |
| `isolation_state`, `derate_percent` | IsolationState, int | shell (from acks) |
| `suppression_state`, `discharges_left` | SuppressionState, int | shell (from `emergency/suppression`) |
| `degraded_inputs[]` | str[] (node ids not TRUSTED) | shell |

### 5.2. `ZoneStatus`

| Field | Type | Computed by |
|---|---|---|
| `system_state`, `state_since` | SystemState, float | shell (applies the decider's proposal after guards) |
| `zone_risk` | RiskLevel | shell: max of machine `risk_level` and zone sensor level (PLAN §5.4.2) |
| `incident_id` | str \| null | shell |
| `fire_detected` | bool | shell: any machine CRITICAL and confirmed |
| `fire_origin` | `{machine_id, confidence}` \| null | shell: confirmed CRITICAL machine with the highest `risk_score`; `confidence` = min(1, active sources / 3) |
| `confirmation` | `{machine_id: [sources]}` | shell |
| `occupancy`, `man_down_ids[]` | int, str[] | shell |
| `hvac_mode` | HvacMode | shell (from acks) |
| `actions[]` | list of `{cmd, target, result, sim_time}` in the current incident | shell |
| `reason` | str | decider |

### 5.3. `Brief`
Topic `factory/brief/<incident_id>`: `origin_and_spread` (text, decider), `origin: {block, machine, fire_class}`, `affected_blocks[]`, `missing_persons_count`, `man_down_ids[]`, `energized_circuits[]`, `hazmat_inventory[]`, `suppression_summary`. All fields except the text are computed by the shell.

### 5.4. `DecisionTrace`
Topic `trace/<agent_id>`: `engine`, `trigger`, `sim_time_triggered`, `sim_time_applied`, `wall_ms`, `context` (full serialized context, used for replay), `proposal`, `guard_rejections[]`, `error`, and for LLM runs `llm: {model, prompt_hash, input_tokens, output_tokens, tool_rounds, retries}` (token counts summed over all LLM calls of the decision).