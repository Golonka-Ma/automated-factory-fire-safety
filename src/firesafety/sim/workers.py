"""Worker model: occupancy per block, assembly point, man-down, evacuation (PLAN §6.6)."""

from collections.abc import Iterable
from dataclasses import dataclass, field

from firesafety.common import ids
from firesafety.common.config import Topology, WorkersSim


@dataclass
class _BlockWorkers:
    in_block: list[str]
    at_assembly: list[str] = field(default_factory=list)
    evacuating_since: float | None = None
    last_move: float | None = None


class WorkerModel:
    def __init__(self, topology: Topology, occupancy: dict[str, int], cfg: WorkersSim) -> None:
        self._cfg = cfg
        self._man_down: set[str] = set()
        self._blocks: dict[str, _BlockWorkers] = {}
        for block_id, block in topology.blocks.items():
            count = occupancy.get(block_id, block.occupancy)
            self._blocks[block_id] = _BlockWorkers([ids.worker_id(block_id, n) for n in range(1, count + 1)])

    def set_man_down(self, worker_id: str) -> None:
        self._man_down.add(worker_id)

    def set_evacuating(self, blocks: Iterable[str], now: float) -> None:
        for block_id in blocks:
            state = self._blocks.get(block_id)
            if state is not None and state.evacuating_since is None:
                state.evacuating_since = now
                state.last_move = now

    def step(self, now: float) -> None:
        """Every `evacuation_period_s` move up to `evacuation_per_period` workers out of evacuated blocks."""
        for state in self._blocks.values():
            if state.evacuating_since is None or state.last_move is None:
                continue
            if now - state.last_move + 1e-9 < self._cfg.evacuation_period_s:
                continue
            state.last_move = now
            movable = [w for w in state.in_block if w not in self._man_down]
            for worker in movable[: self._cfg.evacuation_per_period]:
                state.in_block.remove(worker)
                state.at_assembly.append(worker)

    def status(self, block: str) -> tuple[int, int, list[str]]:
        """(occupancy, at_assembly, man_down_ids) of a block."""
        state = self._blocks[block]
        man_down = [w for w in state.in_block if w in self._man_down]
        return len(state.in_block), len(state.at_assembly), man_down
