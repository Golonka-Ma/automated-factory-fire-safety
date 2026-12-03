"""Agent memory (PLAN §2.3, §7.4): numeric history and events of one decision agent.


The shell records every context metric and its own events; deciders of both engines get a read-only
`MemoryView` (the LLM tools in Stage 2 use the same functions).
"""

from collections import deque
from typing import Any

from firesafety.agents.perception.filters import slope_per_min


class AgentMemory:
    def __init__(self, keep_s: float) -> None:
        self._keep_s = keep_s
        self._series: dict[str, deque[tuple[float, float]]] = {}
        self._events: deque[dict[str, Any]] = deque()

    def record(self, t: float, metrics: dict[str, float | None]) -> None:
        """Store numeric metrics at time `t` (None values are skipped)."""
        for name, value in metrics.items():
            if value is None:
                continue
            series = self._series.setdefault(name, deque())
            series.append((t, float(value)))
            while series and series[0][0] < t - self._keep_s:
                series.popleft()

    def event(self, t: float, kind: str, detail: str) -> None:
        self._events.append({"t": t, "kind": kind, "detail": detail})
        while self._events and self._events[0]["t"] < t - self._keep_s:
            self._events.popleft()

    def view(self) -> "MemoryView":
        return MemoryView(self)


class MemoryView:
    """Read-only access to an `AgentMemory`; times are relative to the latest stored sample."""

    def __init__(self, memory: AgentMemory | None = None) -> None:
        self._memory = memory or AgentMemory(keep_s=0.0)

    def metrics(self) -> list[str]:
        return sorted(self._memory._series)

    def summary(self, metric: str, window_s: float) -> dict[str, Any]:
        """`{first, last, min, max, slope_per_min, n}` over the last `window_s`, or `{error}`."""
        series = self._memory._series.get(metric)
        if not series:
            return {"error": f"unknown metric {metric!r}; known: {', '.join(self.metrics())}"}
        end = series[-1][0]
        samples = [(t, v) for t, v in series if t > end - window_s]
        values = [v for _, v in samples]
        return {
            "first": values[0],
            "last": values[-1],
            "min": min(values),
            "max": max(values),
            "slope_per_min": slope_per_min(samples, min_span_s=0.0),
            "n": len(values),
        }

    def events(self, window_s: float) -> list[dict[str, Any]]:
        events = list(self._memory._events)
        if not events:
            return []
        end = events[-1]["t"]
        return [e for e in events if e["t"] > end - window_s]
