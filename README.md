# Industrial Fire Detection & Prevention MAS

An Industry 5.0 multi-agent system (MAS) prototype for early fire precursor detection and autonomous mitigation in automated manufacturing environments.

## Overview

Instead of reacting to open flames, this system monitors early physical and chemical fire precursors—such as trace gases ($O_3, CO, H_2$), leakage currents, phase asymmetry, and thermal gradients ($\Delta T/\Delta t$).

Upon detecting anomalies, autonomous agents execute localized preventive actions (power derating, circuit isolation, micro-suppression, and HVAC containment) before threats escalate. Factory-wide evacuation and emergency services dispatch are triggered only if local containment fails.

### Key Features

* Dual Decision Engine: Switch between a pure-Python Finite State Machine (deterministic) engine and an LLM-powered agentic workflow (langgraph + Ollama) via the DECISION_ENGINE environment variable.
* Declarative Simulation: Driven by JSON trajectory files supporting Gaussian noise, discrete fault injections, and physical actuator feedback loops.
* Sensor Fault Tolerance: Horizontal diagnostic layer using $3\sigma$ neighbor statistics to quarantine drifting or failing sensors and provide substitute values.
* Live Control & Monitoring: Integrated Node-RED dashboard for real-time telemetry, time scaling (1x–10x), scenario triggering, and operator overrides (VETO A4).

### Tech Stack

* **Core**: Python 3.11+ (asyncio, Pydantic v2, NumPy)
* **Messaging**: Eclipse Mosquitto (MQTT & WebSockets)
* **Agentic AI**: LangGraph, LangChain, Ollama (qwen2.5:7b / llama3.1:8b)
* **UI & Infrastructure**: Node-RED, Docker Compose

## Project report

[Open the project report (PDF)](project-report.pdf.pdf)
