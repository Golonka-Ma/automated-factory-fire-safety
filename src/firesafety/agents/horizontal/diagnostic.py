"""Diagnostic Agent: trust verdict of every sensor node (PLAN §5.2).


Priority DEAD > QUARANTINED > DEGRADED > TRUSTED.
* DEAD: no heartbeat for `heartbeat_period_s * dead_after_missed`; left when heartbeats are back for
  `dead_recovery_s`.
* QUARANTINED (sticky until `operator/reset` of the node): deviation from the group median above
  `quarantine_deviation_sigma * sigma` for `quarantine_hold_s`, or `out_of_range_30s` reaching
  `out_of_range_quarantine_count`.
* DEGRADED: bad link (RSSI, packet loss, battery) or deviation above `degraded_deviation_sigma * sigma` for
  `degraded_hold_s`; left when all conditions are clear for `recovery_hold_s`.


Deviation (neighbor groups, e.g. T1-T3 of a machine): |value - median of the valid values of the group|,
computed only when at least 3 group members are valid (TRUSTED or DEGRADED with a value). The median of
the whole group ignores a single outlier, so only the faulty sensor deviates.
"""

import logging
import statistics
from dataclasses import dataclass

from pydantic import ValidationError

from firesafety.agents.base import BaseAgent
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig, DiagnosticRules
from firesafety.common.enums import HealthVerdict, NodeKind
from firesafety.common.messages import (
    AirflowReading,
    EnergyReading,
    GasReading,
    Heartbeat,
    LinkQuality,
    OperatorReset,
    TemperatureReading,
    Verdict,
    ZoneGasReading,
)
from firesafety.common.mqtt import Bus, Payload
from firesafety.common.topics import TopicKind

log = logging.getLogger(__name__)


QUALITY = {
    HealthVerdict.TRUSTED: 1.0,
    HealthVerdict.DEGRADED: 0.5,
    HealthVerdict.QUARANTINED: 0.0,
    HealthVerdict.DEAD: 0.0,
}
VALID = (HealthVerdict.TRUSTED, HealthVerdict.DEGRADED)
MIN_GROUP_FOR_DEVIATION = 3


@dataclass
class HealthInputs:
    """Latest known inputs of one node at evaluation time."""

    last_heartbeat: float | None = None
    rssi_dbm: float | None = None
    packet_loss_pct: float | None = None
    battery_pct: float | None = None
    out_of_range_30s: int = 0
    deviation: float | None = None


class NodeHealth:
    """Verdict state machine of one node. `update()` is called once per simulated second."""

    def __init__(
        self, node_id: str, rules: DiagnosticRules, sigma: float | None, created_at: float = 0.0
    ) -> None:
        self.node_id = node_id
        self.rules = rules
        self.sigma = sigma
        self.verdict = HealthVerdict.TRUSTED
        self.reason = "ok"
        self._created_at = created_at
        self._quarantined = False
        self._quarantine_reason = ""
        self._degraded = False
        self._dead_since: float | None = None
        self._resumed_at: float | None = None
        self._high_since: float | None = None
        self._low_since: float | None = None
        self._clear_since: float | None = None

    def reset(self) -> None:
        """Operator reset (sensor serviced): back to TRUSTED."""
        self._quarantined = False
        self._degraded = False
        self._high_since = self._low_since = self._clear_since = None

    def update(self, now: float, inp: HealthInputs) -> HealthVerdict:
        r = self.rules

        # DEAD
        dead_after = r.heartbeat_period_s * r.dead_after_missed
        last = inp.last_heartbeat if inp.last_heartbeat is not None else self._created_at
        if self._dead_since is None:
            if now - last >= dead_after:
                self._dead_since = now
                self._resumed_at = None
        elif inp.last_heartbeat is not None and inp.last_heartbeat > self._dead_since:
            self._resumed_at = self._resumed_at if self._resumed_at is not None else inp.last_heartbeat
            if now - self._resumed_at >= r.dead_recovery_s:
                self._dead_since = None
                self._resumed_at = None

        # deviation timers
        dev = inp.deviation
        high = dev is not None and self.sigma is not None and dev > r.quarantine_deviation_sigma * self.sigma
        low = dev is not None and self.sigma is not None and dev > r.degraded_deviation_sigma * self.sigma
        self._high_since = (self._high_since if self._high_since is not None else now) if high else None
        self._low_since = (self._low_since if self._low_since is not None else now) if low else None

        # QUARANTINED (sticky)
        if not self._quarantined:
            if self._high_since is not None and now - self._high_since >= r.quarantine_hold_s:
                self._quarantined = True
                self._quarantine_reason = f"deviation {dev:.1f} from the group for {r.quarantine_hold_s:g} s"
            elif inp.out_of_range_30s >= r.out_of_range_quarantine_count:
                self._quarantined = True
                self._quarantine_reason = f"{inp.out_of_range_30s} out-of-range samples in 30 s"

        # DEGRADED
        link_bad = (
            (inp.rssi_dbm is not None and inp.rssi_dbm < r.rssi_min_dbm)
            or (inp.packet_loss_pct is not None and inp.packet_loss_pct > r.packet_loss_max_pct)
            or (inp.battery_pct is not None and inp.battery_pct < r.battery_min_pct)
        )
        drifting = self._low_since is not None and now - self._low_since >= r.degraded_hold_s
        if link_bad or drifting:
            self._degraded = True
            self._clear_since = None
        elif self._degraded:
            if link_bad or low:
                self._clear_since = None
            else:
                self._clear_since = self._clear_since if self._clear_since is not None else now
                if now - self._clear_since >= r.recovery_hold_s:
                    self._degraded = False
                    self._clear_since = None

        if self._dead_since is not None:
            self.verdict, self.reason = HealthVerdict.DEAD, f"no heartbeat for {dead_after:g} s"
        elif self._quarantined:
            self.verdict, self.reason = HealthVerdict.QUARANTINED, self._quarantine_reason
        elif self._degraded:
            self.verdict = HealthVerdict.DEGRADED
            self.reason = "poor link quality" if link_bad else f"deviation {dev or 0.0:.1f} from the group"
        else:
            self.verdict, self.reason = HealthVerdict.TRUSTED, "ok"
        return self.verdict


def group_deviations(values: dict[str, float | None], valid: dict[str, bool]) -> dict[str, float]:
    """|value − median of the valid group values| for every valid member (needs ≥ 3 valid members)."""
    members = {n: v for n, v in values.items() if v is not None and valid.get(n, False)}
    if len(members) < MIN_GROUP_FOR_DEVIATION:
        return {}
    median = statistics.median(members.values())
    return {n: abs(v - median) for n, v in members.items()}


class DiagnosticAgent(BaseAgent):
    def __init__(self, bus: Bus, clock: SimClock, config: AppConfig) -> None:
        super().__init__(ids.DIAGNOSTIC, bus, clock, config)
        self._rules = config.rules.diagnostics
        self._nodes = {n.node_id: n for n in config.topology.nodes()}
        self._groups = config.topology.neighbor_groups()
        self._group_of = {node: group for group in self._groups for node in group}
        sigma_temp = self._rules.sigma.get("temperature")
        self._health = {
            node_id: NodeHealth(node_id, self._rules, sigma_temp if n.kind == NodeKind.TEMPERATURE else None)
            for node_id, n in self._nodes.items()
        }
        self._inputs = {node_id: HealthInputs() for node_id in self._nodes}
        self._values: dict[str, float | None] = {}
        self._published: dict[str, tuple[HealthVerdict, float]] = {}

    async def setup(self) -> None:
        await self.subscribe(topics.HEALTH_HEARTBEAT_ALL, self._on_heartbeat)
        await self.subscribe(topics.HEALTH_LINK_ALL, self._on_link)
        await self.subscribe(topics.MACHINE_READINGS_ALL, self._on_machine_reading)
        await self.subscribe("block/+/zone/gases", self._on_zone_gases)
        await self.subscribe("block/+/airflow", self._on_airflow)
        await self.subscribe(topics.OPERATOR_RESET, self._on_reset)

    # Inputs

    async def _on_heartbeat(self, topic: str, payload: Payload) -> None:
        try:
            msg = Heartbeat.model_validate(payload)
        except ValidationError:
            return
        node = topics.parse(topic).node
        if node in self._inputs and msg.alive:
            self._inputs[node].last_heartbeat = msg.sim_time
            self._inputs[node].battery_pct = msg.battery_pct

    async def _on_link(self, topic: str, payload: Payload) -> None:
        try:
            msg = LinkQuality.model_validate(payload)
        except ValidationError:
            return
        node = topics.parse(topic).node
        if node in self._inputs:
            self._inputs[node].rssi_dbm = msg.rssi_dbm
            self._inputs[node].packet_loss_pct = msg.packet_loss_pct

    def _set_out_of_range(self, block: str, owner: str, sensor: str, count: int) -> None:
        node = ids.node_id(block, owner, sensor)
        if node in self._inputs:
            self._inputs[node].out_of_range_30s = count

    async def _on_machine_reading(self, topic: str, payload: Payload) -> None:
        info = topics.parse(topic)
        if info.kind != TopicKind.MACHINE_READING or info.block is None or info.machine is None:
            return
        block, machine = info.block, info.machine
        try:
            if info.aspect == "temperature":
                temp = TemperatureReading.model_validate(payload)
                for sensor, reading in temp.sensors.items():
                    self._values[ids.node_id(block, machine, sensor)] = reading.value
                    self._set_out_of_range(block, machine, sensor, reading.out_of_range_30s)
            elif info.aspect == "gases":
                for sensor, gas in GasReading.model_validate(payload).sensors.items():
                    self._set_out_of_range(block, machine, sensor, gas.out_of_range_30s)
            elif info.aspect == "energy":
                energy = EnergyReading.model_validate(payload)
                for sensor in self.config.topology.machine_sensors.energy:
                    self._set_out_of_range(block, machine, sensor, energy.out_of_range_30s)
        except ValidationError:
            log.debug("invalid reading on %s", topic)

    async def _on_zone_gases(self, topic: str, payload: Payload) -> None:
        block = topics.parse(topic).block
        try:
            reading = ZoneGasReading.model_validate(payload)
        except ValidationError:
            return
        for sensor, gas in reading.sensors.items():
            self._set_out_of_range(block or "", ids.ZONE, sensor, gas.out_of_range_30s)

    async def _on_airflow(self, topic: str, payload: Payload) -> None:
        block = topics.parse(topic).block
        try:
            reading = AirflowReading.model_validate(payload)
        except ValidationError:
            return
        for sensor, air in reading.sensors.items():
            self._set_out_of_range(block or "", ids.ZONE, sensor, air.out_of_range_30s)

    async def _on_reset(self, topic: str, payload: Payload) -> None:
        try:
            msg = OperatorReset.model_validate(payload)
        except ValidationError:
            return
        if msg.target in self._health:
            self._health[msg.target].reset()

    # Evaluation

    async def on_tick(self, now: float) -> None:
        for group in self._groups:
            values = {n: self._values.get(n) for n in group}
            valid = {n: self._health[n].verdict in VALID for n in group}
            deviations = group_deviations(values, valid)
            for node in group:
                self._inputs[node].deviation = deviations.get(node)
        for node_id, health in self._health.items():
            health.update(now, self._inputs[node_id])
        for node_id, health in self._health.items():
            previous = self._published.get(node_id)
            changed = previous is None or previous[0] != health.verdict
            due = previous is not None and now - previous[1] >= self._rules.verdict_republish_s
            if changed or due:
                await self._publish_verdict(node_id, health)
                self._published[node_id] = (health.verdict, now)

    def _substitute(self, node_id: str) -> tuple[float | None, list[str]]:
        group = self._group_of.get(node_id)
        if group is None:
            return None, []
        sources = [
            n
            for n in group
            if n != node_id and self._health[n].verdict in VALID and self._values.get(n) is not None
        ]
        if not sources:
            return None, []
        values = [self._values[n] for n in sources]
        return sum(v for v in values if v is not None) / len(sources), sources

    async def _publish_verdict(self, node_id: str, health: NodeHealth) -> None:
        substitute, sources = None, []
        if health.verdict in (HealthVerdict.QUARANTINED, HealthVerdict.DEAD):
            substitute, sources = self._substitute(node_id)
        await self.publish(
            topics.health_verdict(node_id),
            Verdict,
            verdict=health.verdict,
            reason=health.reason,
            quality=QUALITY[health.verdict],
            substitute_value=substitute,
            substitute_sources=sources,
        )
