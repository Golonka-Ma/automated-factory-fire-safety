"""Machine Agent shell (PLAN §5.3.1): features, calm shortcut, hysteresis, sources, status publishing.

The decider (deterministic or LangGraph) only proposes the risk level, the fire class hint and the groups.
"""

import logging
import math
import time
from dataclasses import dataclass

from pydantic import ValidationError

from firesafety.agents.decision.contracts import (
    DecisionError,
    MachineContext,
    MachineDecider,
    MachineProposal,
    NodeTrust,
)
from firesafety.agents.decision.shell import DecisionAgent
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig, MachineRef
from firesafety.common.enums import (
    AckResult,
    DecisionEngine,
    HealthVerdict,
    IsolationState,
    RiskLevel,
    SuppressionState,
    at_least,
    rank,
)
from firesafety.common.messages import (
    Ack,
    Command,
    EnergyReading,
    GasReading,
    MachineFeatures,
    MachineStatus,
    SuppressionReport,
    TemperatureReading,
    Verdict,
)
from firesafety.common.mqtt import Bus, Payload
from firesafety.common.rules import exceedance_with

log = logging.getLogger(__name__)


VALID = (HealthVerdict.TRUSTED, HealthVerdict.DEGRADED)
STATUS_PERIOD_S = 1.0


@dataclass
class _Trust:
    verdict: HealthVerdict = HealthVerdict.TRUSTED
    quality: float = 1.0
    substitute: float | None = None


def _second_highest(values: list[float]) -> float | None:
    return sorted(values, reverse=True)[1] if len(values) >= 2 else None


class MachineAgent(DecisionAgent):
    def __init__(
        self,
        ref: MachineRef,
        decider: MachineDecider,
        bus: Bus,
        clock: SimClock,
        config: AppConfig,
        engine: DecisionEngine,
    ) -> None:
        super().__init__(ids.machine_agent_id(ref.block, ref.machine), bus, clock, config, engine)
        self.ref = ref
        self.decider = decider
        sensors = config.topology.machine_sensors
        self._temp_nodes = {s: ids.node_id(ref.block, ref.machine, s) for s in sensors.temperature}
        self._gas_node = ids.node_id(ref.block, ref.machine, sensors.gas[0]) if sensors.gas else None
        self._energy_node = ids.node_id(ref.block, ref.machine, sensors.energy[0]) if sensors.energy else None
        self._nodes = [n for n in (*self._temp_nodes.values(), self._gas_node, self._energy_node) if n]
        self._trust = {node: _Trust() for node in self._nodes}
        self._verdict_changed_at = -math.inf
        self._temperature: TemperatureReading | None = None
        self._gas: GasReading | None = None
        self._energy: EnergyReading | None = None
        self._last_arc_at: float | None = None
        self._commands: dict[str, Command] = {}
        self.isolation_state = IsolationState.ENERGIZED
        self.derate_percent = 100
        self.discharges_left = config.topology.suppression_units[ref.suppression].discharges
        self.suppression_state = SuppressionState.READY
        self.level = RiskLevel.NORMAL
        self.level_since = 0.0
        self._lower_since: float | None = None
        self._episode_start: float | None = None
        self._episode_e_max = 0.0
        self._proposal = MachineProposal(risk_level=RiskLevel.NORMAL, reason="NORMAL: no data yet")
        self._last_status_key: tuple | None = None
        self._last_status_time = -math.inf

    # Subscriptions

    async def setup(self) -> None:
        b, m = self.ref.block, self.ref.machine
        for domain in topics.MACHINE_DOMAINS:
            await self.subscribe(topics.machine_reading(b, m, domain), self._on_reading)
        for node in self._nodes:
            await self.subscribe(topics.health_verdict(node), self._on_verdict)
        await self.subscribe(topics.machine_commands(b, m), self._on_command)
        await self.subscribe(topics.machine_acks(b, m), self._on_ack)
        await self.subscribe(topics.ack_for(topics.cmd_utilities_cutoff(b)), self._on_cutoff_ack)
        await self.subscribe(topics.EMERGENCY_SUPPRESSION, self._on_suppression)

    async def _on_reading(self, topic: str, payload: Payload) -> None:
        aspect = topics.parse(topic).aspect
        try:
            if aspect == "temperature":
                self._temperature = TemperatureReading.model_validate(payload)
            elif aspect == "gases":
                self._gas = GasReading.model_validate(payload)
            elif aspect == "energy":
                self._energy = EnergyReading.model_validate(payload)
                if self._energy.arc_flag:
                    self._last_arc_at = self._energy.sim_time
        except ValidationError:
            log.warning("%s: invalid reading on %s", self.agent_id, topic)
            return
        await self.decide_and_apply(f"reading:{aspect}")

    async def _on_verdict(self, topic: str, payload: Payload) -> None:
        try:
            verdict = Verdict.model_validate(payload)
        except ValidationError:
            return
        node = topics.parse(topic).node or ""
        trust = self._trust[node]
        changed = trust.verdict != verdict.verdict
        trust.verdict, trust.quality = verdict.verdict, verdict.quality
        trust.substitute = verdict.substitute_value
        if changed:
            self._verdict_changed_at = self.clock.now
            self.memory.event(self.clock.now, "verdict", f"{node} {verdict.verdict}")
            await self.decide_and_apply("verdict")

    async def _on_command(self, topic: str, payload: Payload) -> None:
        try:
            command = Command.model_validate(payload)
        except ValidationError:
            return
        self._commands[command.msg_id] = command

    async def _on_ack(self, topic: str, payload: Payload) -> None:
        try:
            ack = Ack.model_validate(payload)
        except ValidationError:
            return
        info = topics.parse(topic)
        self.memory.event(self.clock.now, "ack", f"{info.action} {ack.result}")
        if ack.result != AckResult.DONE:
            return
        if info.action == "isolate":
            self.isolation_state = IsolationState.ISOLATED
        elif info.action == "reset":
            self.isolation_state = IsolationState.ENERGIZED
            self.derate_percent = 100
        elif info.action == "derate":
            command = self._commands.get(ack.cmd_msg_id)
            percent = command.params.get("percent") if command else None
            if isinstance(percent, int | float):
                self.derate_percent = int(percent)
            if self.isolation_state != IsolationState.ISOLATED:
                self.isolation_state = IsolationState.DERATED
        await self._publish_status(force=True)

    async def _on_cutoff_ack(self, topic: str, payload: Payload) -> None:
        try:
            ack = Ack.model_validate(payload)
        except ValidationError:
            return
        if ack.result == AckResult.DONE:
            self.isolation_state = IsolationState.ISOLATED
            await self._publish_status(force=True)

    async def _on_suppression(self, topic: str, payload: Payload) -> None:
        try:
            report = SuppressionReport.model_validate(payload)
        except ValidationError:
            return
        if report.target != self.ref.ref:
            return
        self.discharges_left = report.discharges_left
        if report.suppression_state == SuppressionState.FAULT:
            self.suppression_state = SuppressionState.FAULT
        else:
            ready = self.discharges_left > 0
            self.suppression_state = SuppressionState.READY if ready else SuppressionState.DISCHARGED
        await self._publish_status(force=True)

    # Features

    def features(self) -> tuple[MachineFeatures, list[str], float]:
        """(features, degraded_inputs, quality) from the latest readings and verdicts (PLAN §5.3.1)."""
        valid_t: list[float] = []
        all_t: list[float] = []
        valid_dt: list[float] = []
        qualities: list[float] = []
        for sensor, node in self._temp_nodes.items():
            trust = self._trust[node]
            reading = self._temperature.sensors.get(sensor) if self._temperature else None
            if trust.verdict in VALID and reading is not None and reading.value is not None:
                valid_t.append(reading.value)
                all_t.append(reading.value)
                qualities.append(trust.quality)
                if reading.dT_dt is not None:
                    valid_dt.append(reading.dT_dt)
            elif trust.verdict not in VALID and trust.substitute is not None:
                all_t.append(trust.substitute)
        f = MachineFeatures(
            t_max=max(all_t) if all_t else None,
            t_max_confirmed=_second_highest(valid_t),
            dT_dt_max=max(valid_dt) if valid_dt else None,
            dT_dt_confirmed=_second_highest(valid_dt),
        )
        if self._gas_node and self._gas and self._trust[self._gas_node].verdict in VALID:
            gas = self._gas.sensors.get(self._gas_node.rsplit(".", 1)[1])
            if gas is not None:
                f.co, f.o3, f.h2, f.smoke = gas.co, gas.o3, gas.h2, gas.smoke
                qualities.append(self._trust[self._gas_node].quality)
        if self._energy_node and self._energy and self._trust[self._energy_node].verdict in VALID:
            e = self._energy
            f.i_leak, f.phase_asymmetry = e.i_leak, e.phase_asymmetry
            f.arc_flag, f.duty_state = e.arc_flag, e.duty_state
            qualities.append(self._trust[self._energy_node].quality)
        degraded = [node for node in self._nodes if self._trust[node].verdict != HealthVerdict.TRUSTED]
        return f, degraded, min(qualities, default=1.0)

    def _calm(self, f: MachineFeatures) -> bool:
        r = self.config.rules
        if self.level != RiskLevel.NORMAL or f.arc_flag:
            return False
        if self.clock.now - self._verdict_changed_at < r.calm.verdict_quiet_s:
            return False
        ind, t_notice = r.machine_indicators, r.machine_classes[self.ref.machine_class].t_max.notice
        pairs = [
            (f.t_max, t_notice),
            (f.dT_dt_max, ind.dT_dt.notice),
            (f.o3, ind.o3.notice),
            (f.co, ind.co.notice),
            (f.h2, ind.h2.notice),
            (f.smoke, ind.smoke.notice),
            (f.i_leak, ind.i_leak.notice),
            (f.phase_asymmetry, ind.phase_asymmetry.notice),
        ]
        return all(value is None or value < r.calm.ratio * notice for value, notice in pairs)

    def sources(self, f: MachineFeatures) -> list[str]:
        """Machine confirmation sources (PLAN §3.2), base class thresholds."""
        r = self.config.rules
        ind, cls = r.machine_indicators, r.machine_classes[self.ref.machine_class]
        now = self.clock.now

        def above(value: float | None, threshold: float | None) -> bool:
            return value is not None and threshold is not None and value >= threshold

        result: list[str] = []
        recent_arc = self._last_arc_at is not None and now - self._last_arc_at <= r.sources.arc_recent_s
        if recent_arc or above(f.i_leak, ind.i_leak.warning):
            result.append("electrical")
        gas_warning = ((f.co, ind.co.warning), (f.o3, ind.o3.warning), (f.smoke, ind.smoke.warning))
        if any(above(v, t) for v, t in gas_warning):
            result.append("machine_gas")
        elif above(f.h2, ind.h2.notice):
            result.append("machine_gas")
        if above(f.t_max_confirmed, cls.t_max.warning) or above(f.dT_dt_confirmed, ind.dT_dt.warning):
            result.append("machine_thermal")
        return result

    def _risk_score(self, f: MachineFeatures) -> int:
        r = self.config.rules
        e = exceedance_with(f, r.machine_classes[self.ref.machine_class], r.machine_indicators, r.critical)
        score = round(r.risk_score.scale * e)
        if self.level == RiskLevel.CRITICAL:
            score = max(score, r.risk_score.min_critical)
        else:
            score = min(score, r.risk_score.max_below_critical)
        return max(0, min(100, score))

    # Decision

    def context(self, f: MachineFeatures) -> MachineContext:
        r = self.config.rules
        return MachineContext(
            block_id=self.ref.block,
            machine_id=self.ref.machine,
            machine_class=self.ref.machine_class,
            sim_time=self.clock.now,
            features=f,
            class_rules=r.machine_classes[self.ref.machine_class],
            indicators=r.machine_indicators,
            critical=r.critical,
            overload=r.overload,
            nodes={n: NodeTrust(verdict=t.verdict, quality=t.quality) for n, t in self._trust.items()},
            published_level=self.level,
            level_since=self.level_since,
            warning_episode_start=self._episode_start,
            warning_episode_e_max=self._episode_e_max,
            isolation_state=self.isolation_state,
            derate_percent=self.derate_percent,
            suppression_state=self.suppression_state,
        )

    async def run_decision(self, trigger: str) -> None:
        now = self.clock.now
        f, degraded, quality = self.features()
        if self._calm(f):
            calm = MachineProposal(risk_level=RiskLevel.NORMAL, reason="NORMAL: calm (decider skipped)")
            self._proposal = calm
        else:
            ctx = self.context(f)
            started = time.perf_counter()
            proposal: MachineProposal | None = None
            error: str | None = None
            meta: dict = {}
            try:
                result = await self.decider.decide(ctx, self.memory.view())
                proposal, meta = result.proposal, result.meta
            except DecisionError as exc:
                error = str(exc)
            wall_ms = (time.perf_counter() - started) * 1000.0
            if self.stopped:
                return  # a slow (LLM) decision outlived its run
            if proposal is not None:
                groups = proposal.critical_reasons or proposal.warning_groups
                summary, reason = f"{proposal.risk_level.value} {groups}", proposal.reason
            else:
                summary, reason = "no proposal", ""
            self.log_decision(trigger, now, summary, wall_ms, meta, error, reason)
            key = (
                None
                if proposal is None
                else (
                    proposal.risk_level,
                    proposal.fire_class_hint,
                    tuple(proposal.notice_groups),
                    tuple(proposal.warning_groups),
                    tuple(proposal.critical_reasons),
                )
            )
            await self.publish_trace(
                trigger=trigger,
                triggered_at=now,
                context=ctx,
                proposal=proposal,
                wall_ms=wall_ms,
                key=key,
                error=error,
                meta=meta,
            )
            if proposal is None:
                return
            self._proposal = proposal
        # Applied when the decision returns (equal to `now` for deterministic decisions).
        applied = self.clock.now
        self._apply_level(self._proposal.risk_level, applied)
        self._update_episode(f, applied)
        numeric = f.model_dump(exclude={"arc_flag", "duty_state"})
        self.memory.record(now, {**numeric, "level": rank(self.level)})
        await self._publish_status(features=f, degraded=degraded, quality=quality)

    def _apply_level(self, proposed: RiskLevel, now: float) -> None:
        """Hysteresis: increases immediately, decreases after `hysteresis_s` of lower proposals."""
        if rank(proposed) >= rank(self.level):
            if proposed != self.level:
                self.memory.event(now, "level", f"{self.level} -> {proposed}")
                self.level, self.level_since = proposed, now
            self._lower_since = None
            return
        if self._lower_since is None:
            self._lower_since = now
        if now - self._lower_since >= self.config.rules.hysteresis_s:
            self.memory.event(now, "level", f"{self.level} -> {proposed}")
            self.level, self.level_since = proposed, now
            self._lower_since = None

    def _update_episode(self, f: MachineFeatures, now: float) -> None:
        if not at_least(self.level, RiskLevel.WARNING):
            self._episode_start, self._episode_e_max = None, 0.0
            return
        r = self.config.rules
        e = exceedance_with(f, r.machine_classes[self.ref.machine_class], r.machine_indicators, r.critical)
        if self._episode_start is None:
            self._episode_start, self._episode_e_max = now, e
        else:
            self._episode_e_max = max(self._episode_e_max, e)

    async def _publish_status(
        self,
        *,
        features: MachineFeatures | None = None,
        degraded: list[str] | None = None,
        quality: float | None = None,
        force: bool = False,
    ) -> None:
        if features is None or degraded is None or quality is None:
            features, degraded, quality = self.features()
        p = self._proposal
        held = p.risk_level != self.level
        sources = self.sources(features)
        key = (
            self.level,
            p.fire_class_hint,
            tuple(p.warning_groups),
            tuple(p.critical_reasons),
            tuple(sources),
            self.isolation_state,
            self.derate_percent,
            self.suppression_state,
            self.discharges_left,
        )
        now = self.clock.now
        if not force and key == self._last_status_key and now - self._last_status_time < STATUS_PERIOD_S:
            return
        self._last_status_key, self._last_status_time = key, now
        await self.publish(
            topics.machine_status(self.ref.block, self.ref.machine),
            MachineStatus,
            risk_level=self.level,
            fire_class_hint=p.fire_class_hint,
            reason=f"{p.reason} (level held for hysteresis)" if held else p.reason,
            risk_score=self._risk_score(features),
            level_since=self.level_since,
            notice_groups=p.notice_groups,
            warning_groups=p.warning_groups,
            critical_reasons=p.critical_reasons,
            machine_sources=sources,
            features=features,
            isolation_state=self.isolation_state,
            derate_percent=self.derate_percent,
            suppression_state=self.suppression_state,
            discharges_left=self.discharges_left,
            degraded_inputs=degraded,
            quality=quality,
        )

    async def on_tick(self, now: float) -> None:
        # Keep the 1 Hz status alive even when no reading arrives (e.g. dead sensors).
        if now - self._last_status_time >= STATUS_PERIOD_S:
            await self._publish_status()
