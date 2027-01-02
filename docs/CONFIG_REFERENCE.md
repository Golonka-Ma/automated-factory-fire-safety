# Configuration and File Format Reference
Technical reference for environment variables, configuration files and scenario files. The meaning of the values and the behavior they control are described in [PLAN.md](PLAN.md); references of the form "PLAN §x" point there. MQTT messages are described in [MQTT_CONTRACTS.md](MQTT_CONTRACTS.md).

All files are loaded into Pydantic v2 models with unknown keys rejected: configuration files in `firesafety.common.config`, scenario files in `firesafety.sim.scenario`. The examples below are the default contents of the files.

## 1. Environment Variables
| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `MQTT_HOST` | `localhost` | all Python services | Broker host. Commands run on the host (tests, bench) use `localhost`; `docker-compose.yml` sets `mosquitto` for containers. |
| `MQTT_PORT` | `1883` | all Python services | Broker port. |
| `SIM_SPEED` | `1.0` | simulator | Simulation speed, range [0.05, 20]. Values below 1 dilate time for LLM runs (PLAN §2.4). |
| `DECISION_ENGINE` | `deterministic` | runtime | `deterministic` or `langgraph` (PLAN §1.2). With `langgraph`, the agent types in `llm.yaml` `agents` use LangGraph deciders; the others stay deterministic (PLAN §13.1, D40). |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | runtime, bench (Stage 2) | LLM server address (PLAN §7.7). |
| `LLM_MODEL` | value from `llm.yaml` | runtime, bench (Stage 2) | Overrides `model` in `llm.yaml`. |
| `LLM_PROVIDER` | `ollama` | runtime, bench (Stage 2) | `ollama`, or `oracle` for tests: an in-process stand-in that answers with the deterministic decision through the full LangGraph path (D36). |
| `LLM_AGENTS` | value from `llm.yaml` | runtime, bench (Stage 2) | Comma-separated agent types on the LLM, e.g. `zone` or `zone,factory`; overrides `agents` in `llm.yaml` (D40). |
| `CONFIG_DIR` | `config` | all Python services | Directory with the YAML files below. |
| `SCENARIOS_DIR` | `scenarios` | simulator, bench | Directory with scenario files. |
| `RUNS_DIR` | `runs` | recorder, bench | Output directory for run logs. |
| `RESULTS_DIR` | `results` | bench | Output directory for batch results (`<batch>/runs.csv`, `summary.md`, replay files). |

## 2. `config/factory_topology.yaml`
Blocks, machines and sensors (PLAN §3). `runtime` instantiates all agents from this file and the simulator creates all sensor nodes from it.

```yaml
blocks:
  B1:
    name: Production hall
    occupancy: 3
    hazmat: []
    neighbors: [B2]
    zone_sensors: { zone_gas: [ZG1, ZG2], airflow: [AF1, AF2] }
    machines:
      SZ-07: { class: cabinet, suppression: N2 }
      M1:    { class: motor, suppression: N2 }
      M3:    { class: motor, suppression: WATER_MIST }
  B2:
    name: Li-ion storage
    occupancy: 1
    hazmat: ["Li-ion cells", "N2 cylinders"]
    neighbors: [B1]
    zone_sensors: { zone_gas: [ZG1, ZG2], airflow: [AF1, AF2] }
    machines:
      R-12: { class: battery_rack, suppression: WATER_MIST }
      R-13: { class: battery_rack, suppression: WATER_MIST }

machine_sensors:          # applied to every machine
  temperature: [T1, T2, T3]
  gas: [G1]
  energy: [E1]

suppression_units:        # per machine
  N2:         { discharges: 2 }
  WATER_MIST: { discharges: 2 }
```

## 3. `config/rules.yaml`
Thresholds, timers and diagnostic parameters used by the shells and the deterministic deciders (PLAN §5). The LLM prompts are filled from the same file (PLAN §7.5).

```yaml
machine_classes:                 # thermal thresholds per class [°C]
  cabinet:      { t_max: { notice: 45, warning: 60 } }
  motor:        { t_max: { notice: 75, warning: 90 } }
  battery_rack: { t_max: { notice: 45, warning: 60 } }
machine_indicators:              # common to all classes
  dT_dt:           { notice: 2.0, warning: 5.0 }    # °C/min, group "thermal"
  o3:              { notice: 80,  warning: 120 }    # ppb
  co:              { notice: 10,  warning: 15 }     # ppm
  h2:              { notice: 10 }                   # ppm, no WARNING level
  smoke:           { notice: 0.5, warning: 2.0 }    # %/m
  i_leak:          { notice: 10,  warning: 30 }     # mA
  phase_asymmetry: { notice: 5,   warning: 10 }     # %
critical:
  t_max_confirmed: 120           # °C, needs >= 2 valid sensors
  h2: 50                         # ppm
  warning_no_improvement_s: 120
  improvement_ratio: 0.9
overload:                        # duty_state == overload and symmetric phases
  t_max_offset: 15               # °C
  dT_dt_factor: 2.0
zone_indicators:
  co:    { notice: 5,   warning: 10 }
  h2:    { notice: 5,   warning: 10 }
  smoke: { notice: 0.5, warning: 2.0 }
calm: { ratio: 0.8, verdict_quiet_s: 30 }
hysteresis_s: 30
trace_period_s: 10
sources: { arc_recent_s: 10 }               # "electrical" confirmation source window
risk_score: { scale: 60, max_below_critical: 84, min_critical: 85 }
fire_origin_confidence_sources: 3          # confidence = min(1, active sources / 3)
memory_s: 600                              # AgentMemory window
zone:   { return_to_observation_s: 120, escalate_unresolved_critical_s: 60, derate_percent: 70 }
factory: { a4_countdown_s: 30, man_down_escalation_s: 30, ineffective_suppression_s: 60, emergency_period_s: 5 }
suppression: { ack_timeout_s: 5 }
fire_support: { brief_period_s: 10 }
guards: { suppress_requires_confirmation: false }   # G5, ablation only (PLAN §5.9)
diagnostics:
  heartbeat_period_s: 5
  dead_after_missed: 3
  sigma: { temperature: 2.0 }
  degraded_deviation_sigma: 1
  degraded_hold_s: 60
  quarantine_deviation_sigma: 3
  quarantine_hold_s: 5
  out_of_range_quarantine_count: 3
  rssi_min_dbm: -85
  packet_loss_max_pct: 10
  battery_min_pct: 15
  recovery_hold_s: 60
  dead_recovery_s: 10
  verdict_republish_s: 10
readers: { median_window_s: 3, slope_window_s: 60, slope_min_span_s: 20, stale_after_s: 5, arc_latch_s: 1, buffer_s: 120, out_of_range_window_s: 30 }
plausible_range:
  temperature: [-40, 1200]
  co: [0, 5000]
  co2: [0, 50000]
  o3: [0, 5000]
  h2: [0, 40000]
  smoke: [0, 100]
  i: [0, 2000]
  u: [0, 1000]
  i_leak: [0, 5000]
  v_air: [0, 30]
```

## 4. `config/simulator.yaml`
Simulator timing, noise and normal operating values (PLAN §6).

```yaml
dt_s: 0.5
raw_rate_hz: 2
clock_period_s: 1
heartbeat_period_s: 5
plc_delay_s: 0.5
noise_std: { temperature: 0.3, co: 0.3, co2: 5, o3: 2.0, h2: 0.3, smoke: 0.02, i: 0.05, u: 0.5, i_leak: 0.3, v_air: 0.05, direction: 2 }
sensor_offsets: { T1: 0.0, T2: -0.4, T3: 0.3 }
link_default: { rssi_dbm: -60, packet_loss_pct: 0.5, battery_pct: 90 }
workers: { evacuation_period_s: 5, evacuation_per_period: 2 }
hvac_containment: { v_air: 0.2, tau_s: 10 }
machine_defaults:
  cabinet:      { t_body: 38, load: 1.0, i_base: [15, 15, 15], u_base: [230, 230, 230], phase_imbalance_pct: 1.0, i_leak: 4, duty_state: running, co: 2, co2: 450, o3: 20, h2: 0, smoke: 0 }
  motor:        { t_body: 47, load: 1.0, i_base: [40, 40, 40], u_base: [400, 400, 400], phase_imbalance_pct: 1.0, i_leak: 3, duty_state: running, co: 2, co2: 450, o3: 15, h2: 0, smoke: 0 }
  battery_rack: { t_body: 25, load: 1.0, i_base: [10, 10, 10], u_base: [230, 230, 230], phase_imbalance_pct: 0.5, i_leak: 2, duty_state: running, co: 1, co2: 430, o3: 10, h2: 0, smoke: 0 }
zone_defaults: { co: 1, h2: 0, smoke: 0, v_air: 1.2, direction: 90, hvac_mode: normal }
```

## 5. Scenario Files (`scenarios/*.json`)
The scenario catalog and the expected behavior of each scenario are in PLAN §6.4. File names are free (`scenarios/s1_arc_fault.json`); the loader indexes all files in `SCENARIOS_DIR` by their `scenario_id` (baseline suite S0, S1, S2, S2-veto, S3, S4; challenge suite S5, S6, S7). Example (S1, baseline windows as in the file):

```json
{
  "scenario_id": "S1",
  "name": "Arc fault in control cabinet SZ-07",
  "duration_s": 360,
  "initial": { "machines": { "B1.SZ-07": { "t_body": 38.0 } }, "zones": {}, "occupancy": { "B1": 3, "B2": 1 } },
  "trajectories": [
    { "target": "B1.SZ-07", "param": "o3",     "keyframes": [[0, 20], [60, 85], [90, 125], [135, 205], [240, 260]] },
    { "target": "B1.SZ-07", "param": "co",     "keyframes": [[0, 3], [60, 8], [90, 15.5], [135, 38], [240, 50]] },
    { "target": "B1.SZ-07", "param": "t_body", "keyframes": [[0, 38], [90, 48], [135, 61], [240, 75]] },
    { "target": "B1.SZ-07", "param": "i_leak", "keyframes": [[0, 4], [110, 12], [135, 42], [240, 60]] },
    { "target": "B1.zone",  "param": "co",     "keyframes": [[0, 1], [90, 4], [135, 8], [240, 12]] }
  ],
  "events": [ { "t": 135, "target": "B1.SZ-07", "set": { "arc": true } } ],
  "faults": [],
  "operator": [],
  "effects": {
    "B1.SZ-07": {
      "on_derate":   [ { "param": "o3", "to": 160, "tau_s": 60 }, { "param": "co", "to": 20, "tau_s": 60 }, { "param": "t_body", "to": 52, "tau_s": 90 } ],
      "on_isolate":  [ { "param": "t_body", "to": 40, "tau_s": 120 } ],
      "on_suppress": [ { "param": "o3", "to": 25, "tau_s": 20 }, { "param": "co", "to": 4, "tau_s": 20 },
                       { "param": "t_body", "to": 35, "tau_s": 60 }, { "target": "B1.zone", "param": "co", "to": 1, "tau_s": 40 } ]
    }
  },
  "expected": {
    "must": [
      { "type": "zone_state", "block": "B1", "value": "PREVENTION", "within": [55, 130] },
      { "type": "command", "action": "derate",   "target": "B1.SZ-07", "within": [55, 130] },
      { "type": "command", "action": "isolate",  "target": "B1.SZ-07", "within": [134, 150] },
      { "type": "command", "action": "suppress", "target": "B1.SZ-07", "within": [134, 150] },
      { "type": "zone_state", "block": "B1", "value": "OBSERVATION", "within": [250, 340] }
    ],
    "must_not": [
      { "type": "zone_state", "value": "ESCALATION" },
      { "type": "command", "target": "B1.M1" },
      { "type": "command", "target": "B1.M3" },
      { "type": "evacuation_mode", "value": "partial" }
    ]
  }
}
```

### 5.1. Sections
| Section | Format | Semantics |
|---|---|---|
| `initial` | `machines: {"<block>.<machine>": {param: value}}`, `zones: {"<block>.zone": {...}}`, `occupancy: {block: n}` | Overrides of the class defaults (§4) at `t = 0`. |
| `trajectories` | `{target, param, keyframes: [[t, value], ...], interp?}` | Linear interpolation between keyframes; value held after the last keyframe; class default before the first one. `"interp": "step"` MAY be used for discrete params (e.g. `duty_state`, `load`). |
| `events` | `{t, target, set: {param: value}}` | At time `t`, set the params (persistent override). A man-down event is `"set": {"man_down": "W-B2-1"}` on target `"<block>.workers"`. |
| `effects` | `{target: {on_derate \| on_isolate \| on_suppress \| on_containment \| on_cutoff: [item, ...]}}` | When the mock PLC applies a command at `t_c`, each item overrides a param from then on: `{param, to, tau_s, target?}` gives `p(t) = to + (p(t_c) − to) · exp(−(t − t_c) / tau_s)`; `{set: {...}, target?}` applies immediately. `target` defaults to the commanded machine. The latest applied override per param wins. Without an item the scripted trajectory continues (e.g. `on_suppress` in S2). The built-in electrical effects (PLAN §6.2) always apply. |
| `faults` | `{t, until?, node, type, quantity?, ...params}` | Sensor faults, see §5.2. |
| `operator` | `{t \| after_request_s, action: "veto" \| "reset", target?}` | Scripted human operator. The simulator publishes it on `operator/*` at time `t`, or `after_request_s` seconds after each new pending A4 request (`factory/operator/request`); exactly one of the two is given. |
| `expected` | `must: [item]`, `must_not: [item]` | Ground truth for the benchmark (PLAN §9), see §5.3. |
| `suite` | `"baseline"` (default) \| `"challenge"` | Scenario suite (PLAN §6.3). Baseline scenarios are passed by the deterministic engine; challenge scenarios follow the physics only and may be failed by it. Reported in `runs.csv` and `summary.md`. |
| `amplitude_jitter_pct` | number, default 0 | Optional per-seed scaling of trajectories. Seeds otherwise change only the noise. The challenge scenarios with trajectories use 10. |

### 5.2. Fault Types
| `type` | Params | Effect |
|---|---|---|
| `drift` | `rate_per_min` | Adds a linearly growing offset from `t` until `until`; the offset then stays. |
| `spikes` | `low`, `high`, `probability` | Each sample is replaced with U(`low`, `high`) with the given probability. |
| `stuck` | `value` | The node reports a constant value. |
| `dead` | — | No samples and no heartbeat. |
| `link` | `rssi_dbm`, `packet_loss_pct`, `battery_pct` (each optional) | Overrides the reported link quality. |

`drift`, `spikes` and `stuck` change the value of a temperature node (no `quantity`) or one measured quantity of a gas node (`quantity`: `co`, `co2`, `o3`, `h2` or `smoke`) or zone gas node (`co`, `h2` or `smoke`), e.g. `{ "t": 60, "node": "B1.M1.G1", "type": "drift", "quantity": "co", "rate_per_min": 1.5 }`; scenario validation rejects them on other nodes and without a valid quantity. `dead` and `link` work on every node and take no `quantity`. `sim/control` with `action = inject_fault` uses the same structure; `t` is replaced by the current simulation time.

### 5.3. Expected Items
| `type` | Fields | Matches |
|---|---|---|
| `zone_state` | `block?`, `value` | `block/<b>/status.system_state` becomes `value` |
| `machine_level` | `target`, `at_least` | `MachineStatus.risk_level` ≥ `at_least` |
| `command` | `action?`, `target?` | a `cmd/` message (target `"<block>.<machine>"` or block id) |
| `verdict` | `node`, `value` | `health/<node>/verdict` becomes `value` |
| `evacuation_mode` | `value` | `factory/emergency.evacuation_mode` becomes `value` |
| `a4_request` | — | `factory/operator/request` with `state = pending` |
| `brief` | — | any `factory/brief/<incident_id>` message |

All items are edge-based: an occurrence is the moment the condition **becomes** true (a state or level change, a new command, a new verdict). A level item (`machine_level`) occurs when the level first reaches `at_least` from below. A `must` item has `within: [t_from, t_to]` and is satisfied (`OK`) when its **first** occurrence lies inside the window; a first occurrence before the window gives `EARLY`, after it `LATE`, none `MISSED`. How the windows are chosen: PLAN §6.3. A `must_not` item is violated (`VIOLATED`) by any occurrence, optionally limited by `within`.

## 6. `config/llm.yaml` (Stage 2)
LLM client settings (PLAN §7.7). `${VAR}` is replaced with the environment variable.

```yaml
provider: ollama                      # ollama, or oracle for tests (D36); LLM_PROVIDER overrides
agents: [machine, zone, factory, fire_support]   # agent types on the LLM; LLM_AGENTS overrides (D40)
base_url: ${OLLAMA_BASE_URL}          # host default http://localhost:11434
model: qwen2.5:7b-instruct-q4_K_M     # D35; override with LLM_MODEL for 3B
temperature: 0.0
seed: 42
num_ctx: 8192
num_predict: 512
keep_alive: 30m
timeout_s: 30
max_concurrency: 1
max_attempts: 2
tools: true                           # tool loop in the decider graph; false = ablation (PLAN §7.3)
max_tool_rounds: 3
recursion_limit: 20
target_sim_latency_s: 2              # used to choose SIM_SPEED (PLAN §7.8)
```

## 7. Infrastructure Files

### 7.1. `infra/mosquitto/mosquitto.conf`
The WebSocket listener is used by the dashboard (PLAN §8).

```text
listener 1883
protocol mqtt

listener 9001
protocol websockets

allow_anonymous true
persistence false
```
### 7.2. `infra/nodered/settings.js` (relevant part)
Serves the static dashboard from the mounted directory `/data/ui` at `http://localhost:1880/ui/` (PLAN §8).

```javascript
module.exports = {
    // ...defaults...
    flowFile: "flows.json",
    flowFilePretty: true,
    credentialSecret: false,   // the flows hold no credentials (anonymous broker)
    httpStatic: "/data/ui",
    httpStaticRoot: "/ui/",
};
```

The whole directory `infra/nodered` is mounted as `/data` (compose service `node-red`, profile `ui`). Files that Node-RED creates there at runtime (`.config.*.json`, `.flows.json.backup`, `package.json`, `lib/`, `node_modules/`) are ignored by git.