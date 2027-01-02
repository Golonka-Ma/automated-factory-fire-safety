"""Sensor faults (docs/CONFIG_REFERENCE.md §5.2).

`drift`, `spikes` and `stuck` change the value of a temperature node or one quantity of a gas or zone gas
node; `dead` silences any node (no samples, no heartbeat); `link` overrides the reported link quality of any
node.
"""

from dataclasses import dataclass, field

import numpy as np

from firesafety.common.enums import FaultType, NodeKind
from firesafety.common.messages import FaultSpec

# Quantities reported by gas nodes; value faults on these nodes name one of them.
GAS_QUANTITIES: dict[NodeKind, tuple[str, ...]] = {
    NodeKind.GAS: ("co", "co2", "o3", "h2", "smoke"),
    NodeKind.ZONE_GAS: ("co", "h2", "smoke"),
}


def _active(fault: FaultSpec, t: float) -> bool:
    return t >= fault.t and (fault.until is None or t < fault.until)


@dataclass
class FaultBook:
    faults: list[FaultSpec] = field(default_factory=list)

    def add(self, fault: FaultSpec) -> None:
        self.faults.append(fault)

    def _for(self, node: str) -> list[FaultSpec]:
        return [f for f in self.faults if f.node == node]

    def is_dead(self, node: str, t: float) -> bool:
        return any(f.type == FaultType.DEAD and _active(f, t) for f in self._for(node))

    def link_override(self, node: str, t: float) -> dict[str, float]:
        """Link fields overridden by active `link` faults (later faults win)."""
        result: dict[str, float] = {}
        for f in self._for(node):
            if f.type == FaultType.LINK and _active(f, t):
                for name in ("rssi_dbm", "packet_loss_pct", "battery_pct"):
                    value = getattr(f, name)
                    if value is not None:
                        result[name] = value
        return result

    def apply_value(
        self, node: str, value: float, t: float, rng: np.random.Generator, quantity: str | None = None
    ) -> float:
        """Apply drift, stuck and spikes faults (in that order) to a sample: a temperature value
        (`quantity` None) or one quantity of a gas node."""
        faults = [f for f in self._for(node) if f.quantity == quantity]
        for f in faults:
            if f.type == FaultType.DRIFT and t >= f.t:
                assert f.rate_per_min is not None
                end = t if f.until is None else min(t, f.until)
                value += f.rate_per_min * (end - f.t) / 60.0
        for f in faults:
            if f.type == FaultType.STUCK and _active(f, t):
                assert f.value is not None
                value = f.value
        for f in faults:
            if f.type == FaultType.SPIKES and _active(f, t):
                assert f.low is not None and f.high is not None and f.probability is not None
                # Always draw both numbers so the random stream does not depend on the outcome.
                hit = rng.random() < f.probability
                spike = float(rng.uniform(f.low, f.high))
                if hit:
                    value = spike
        return value

    def activated_between(self, t_prev: float, t: float) -> list[FaultSpec]:
        """Faults whose start time lies in (t_prev, t] — used for ground-truth markers."""
        return [f for f in self.faults if t_prev < f.t <= t]
