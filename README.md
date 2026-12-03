# Industrial Fire Detection & Prevention MAS

Academic prototype of a multi-agent system (MAS) for early fire-precursor detection and autonomous prevention in an automated factory (Industry 5.0). The project compares two ways of designing the decision layer of the same system: classical rule-based agents (finite state machines) and LLM-based agents built with LangGraph.

> **Status:** planning. The implementation follows [docs/PLAN.md](docs/PLAN.md).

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

Setup and run instructions will be added with the first implementation phase (P0 in [docs/PLAN.md](docs/PLAN.md)). Planned entry points:

```text
docker compose up                                   # broker, simulator, agents, recorder, Node-RED
http://localhost:1880/ui/                           # dashboard
uv run python -m firesafety.bench run --scenarios S1 --seeds 1-10 --engine deterministic --speed 10
```