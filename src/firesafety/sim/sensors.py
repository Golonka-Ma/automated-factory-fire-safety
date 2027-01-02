"""Sensor model: raw samples of every node from the physical state (PLAN §6.2)."""

from typing import Any

import numpy as np

from firesafety.common.config import NodeRef, SimulatorConfig
from firesafety.common.enums import NodeKind
from firesafety.sim.faults import GAS_QUANTITIES, FaultBook
from firesafety.sim.physics import PhysicalModel, zone_target


class SensorModel:
    def __init__(self, sim: SimulatorConfig, rng: np.random.Generator) -> None:
        self._sim = sim
        self._rng = rng

    def _noisy(self, value: float, quantity: str, *, clip: bool = True) -> float:
        sigma = self._sim.noise_std.get(quantity, 0.0)
        result = value + float(self._rng.normal(0.0, sigma)) if sigma > 0 else value
        return max(result, 0.0) if clip else result

    def _gas(self, node: NodeRef, quantity: str, value: float, faults: FaultBook, t: float) -> float:
        return faults.apply_value(node.node_id, self._noisy(value, quantity), t, self._rng, quantity)

    def sample(self, node: NodeRef, model: PhysicalModel, faults: FaultBook, t: float) -> dict[str, Any]:
        """Raw values of `node` at `t` (fields of the matching `Raw*` message, without `kind`)."""
        if node.kind in (NodeKind.ZONE_GAS, NodeKind.AIRFLOW):
            target = zone_target(node.block)
        else:
            target = f"{node.block}.{node.owner}"
        num = model.numeric

        if node.kind == NodeKind.TEMPERATURE:
            offset = self._sim.sensor_offsets.get(node.sensor, 0.0)
            value = self._noisy(num(target, "t_body", t) + offset, "temperature", clip=False)
            return {"value": faults.apply_value(node.node_id, value, t, self._rng)}
        if node.kind == NodeKind.GAS:
            return {q: self._gas(node, q, num(target, q, t), faults, t) for q in GAS_QUANTITIES[node.kind]}
        if node.kind == NodeKind.ENERGY:
            currents = [self._noisy(i, "i") for i in model.currents(target, t)]
            voltages = [self._noisy(u, "u") for u in model.voltages(target)]
            return {
                "i": currents,
                "u": voltages,
                "i_leak": self._noisy(num(target, "i_leak", t), "i_leak"),
                "arc": bool(model.value(target, "arc", t)),
                "duty_state": model.value(target, "duty_state", t),
            }
        if node.kind == NodeKind.ZONE_GAS:
            return {q: self._gas(node, q, num(target, q, t), faults, t) for q in GAS_QUANTITIES[node.kind]}
        if node.kind == NodeKind.AIRFLOW:
            direction = self._noisy(num(target, "direction", t), "direction", clip=False) % 360.0
            return {
                "v_air": self._noisy(num(target, "v_air", t), "v_air"),
                "direction": direction,
                "hvac_mode": model.value(target, "hvac_mode", t),
            }
        raise ValueError(f"unknown node kind {node.kind}")

    def link(self, node: NodeRef, faults: FaultBook, t: float) -> dict[str, float]:
        """`rssi_dbm`, `packet_loss_pct`, `battery_pct` of a node (defaults + active `link` faults)."""
        values = self._sim.link_default.model_dump()
        values.update(faults.link_override(node.node_id, t))
        return values
