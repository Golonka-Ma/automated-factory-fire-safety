"""Mock Safety PLC (PLAN §6.5): applies commands to the physical model after a delay and acknowledges them.


Handles `cmd/.../machine/<m>/{derate,isolate,reset}`, `cmd/block/<b>/hvac/mode`,
`cmd/block/<b>/utilities/cutoff` and `act/.../machine/<m>/discharge`. `cmd/.../suppress` is handled by the
SuppressionAgent, not by the PLC.
"""

from dataclasses import dataclass

from firesafety.common import topics
from firesafety.common.enums import AckResult, HvacMode
from firesafety.common.messages import Command
from firesafety.common.topics import TopicInfo, TopicKind
from firesafety.sim.physics import PhysicalModel

# Subscription patterns of the PLC.
PLC_PATTERNS = (
    "cmd/block/+/machine/+/derate",
    "cmd/block/+/machine/+/isolate",
    "cmd/block/+/machine/+/reset",
    "cmd/block/+/hvac/mode",
    "cmd/block/+/utilities/cutoff",
    "act/block/+/machine/+/discharge",
)


@dataclass
class PendingCommand:
    apply_at: float
    topic: str
    info: TopicInfo
    command: Command


class MockPlc:
    def __init__(self, model: PhysicalModel, delay_s: float) -> None:
        self._model = model
        self._delay_s = delay_s
        self._queue: list[PendingCommand] = []

    def submit(self, topic: str, command: Command, now: float) -> None:
        self._queue.append(PendingCommand(now + self._delay_s, topic, topics.parse(topic), command))

    def due(self, now: float) -> list[PendingCommand]:
        ready = [p for p in self._queue if p.apply_at <= now + 1e-9]
        self._queue = [p for p in self._queue if p.apply_at > now + 1e-9]
        return ready

    def apply(self, pending: PendingCommand, now: float) -> tuple[AckResult, str]:
        info, params = pending.info, pending.command.params
        model = self._model
        block = info.block
        if block is None or block not in model.topology.blocks:
            return AckResult.REJECTED, f"unknown block {block!r}"

        if info.subject == "machine":
            target = f"{block}.{info.machine}"
            if target not in model.electrical:
                return AckResult.REJECTED, f"unknown machine {target!r}"
            el = model.electrical[target]
            match (info.kind, info.action):
                case (TopicKind.CMD, "derate"):
                    percent = params.get("percent")
                    if not isinstance(percent, int | float) or not 0 < percent <= 100:
                        return AckResult.REJECTED, f"invalid percent {percent!r}"
                    if el.isolated:
                        return AckResult.REJECTED, "machine is isolated"
                    model.derate(target, int(percent), now)
                    return AckResult.DONE, f"derated to {int(percent)} %"
                case (TopicKind.CMD, "isolate"):
                    model.isolate(target, now)
                    return AckResult.DONE, "isolated"
                case (TopicKind.CMD, "reset"):
                    model.reset(target)
                    return AckResult.DONE, "reset"
                case (TopicKind.ACT, "discharge"):
                    if not model.discharge(target, now):
                        return AckResult.REJECTED, "agent_depleted"
                    return AckResult.DONE, f"discharged, {el.discharges_left} left"
            return AckResult.REJECTED, f"unsupported action {info.action!r}"

        if info.subject == "hvac" and info.action == "mode":
            try:
                mode = HvacMode(params.get("mode"))
            except ValueError:
                return AckResult.REJECTED, f"invalid mode {params.get('mode')!r}"
            model.set_hvac(block, mode, now)
            return AckResult.DONE, f"hvac {mode.value}"

        if info.subject == "utilities" and info.action == "cutoff":
            model.cutoff(block, now)
            return AckResult.DONE, "utilities cut off"

        return AckResult.REJECTED, f"unsupported command {pending.topic!r}"
