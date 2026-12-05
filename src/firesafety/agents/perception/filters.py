"""Signal processing helpers of the reader agents (PLAN §5.1). Pure functions and small buffers."""

import statistics
from collections import deque
from collections.abc import Mapping, Sequence


class SampleBuffer[T]:
    """Accepted samples `(sim_time, value)` of one sensor, kept for `keep_s` seconds."""

    def __init__(self, keep_s: float) -> None:
        self._keep_s = keep_s
        self._items: deque[tuple[float, T]] = deque()

    def add(self, t: float, value: T) -> None:
        self._items.append((t, value))
        while self._items and self._items[0][0] < t - self._keep_s:
            self._items.popleft()

    def recent(self, now: float, window_s: float) -> list[tuple[float, T]]:
        """Samples with `now - window_s < t <= now`."""
        return [(t, v) for t, v in self._items if now - window_s < t <= now]

    def last(self) -> tuple[float, T] | None:
        return self._items[-1] if self._items else None


class EventCounter:
    """Times of events (e.g. rejected samples), counted over a sliding window."""

    def __init__(self, keep_s: float) -> None:
        self._keep_s = keep_s
        self._times: deque[float] = deque()

    def add(self, t: float) -> None:
        self._times.append(t)
        while self._times and self._times[0] < t - self._keep_s:
            self._times.popleft()

    def count(self, now: float, window_s: float) -> int:
        return sum(1 for t in self._times if now - window_s < t <= now)


def median_value(
    buffer: SampleBuffer[float], now: float, window_s: float, stale_after_s: float
) -> float | None:
    """Median of the last `window_s`; else the last sample if at most `stale_after_s` old; else None."""
    values = [v for _, v in buffer.recent(now, window_s)]
    if values:
        return float(statistics.median(values))
    last = buffer.last()
    if last is not None and now - last[0] <= stale_after_s:
        return float(last[1])
    return None


def median_vector(
    buffer: SampleBuffer[list[float]], now: float, window_s: float, stale_after_s: float
) -> list[float] | None:
    """Component-wise `median_value` for vector samples (e.g. three phase currents)."""
    values = [v for _, v in buffer.recent(now, window_s)]
    if not values:
        last = buffer.last()
        if last is None or now - last[0] > stale_after_s:
            return None
        values = [last[1]]
    return [float(statistics.median(component)) for component in zip(*values, strict=True)]


def slope_per_min(samples: Sequence[tuple[float, float]], min_span_s: float) -> float | None:
    """Least-squares slope of `(t, value)` samples in units per minute; None if they span < `min_span_s`."""
    if len(samples) < 2:
        return None
    times = [t for t, _ in samples]
    if max(times) - min(times) < min_span_s:
        return None
    mean_t = sum(times) / len(times)
    mean_v = sum(v for _, v in samples) / len(samples)
    var_t = sum((t - mean_t) ** 2 for t in times)
    cov = sum((t - mean_t) * (v - mean_v) for t, v in samples)
    return cov / var_t * 60.0


def phase_asymmetry(currents: Sequence[float], min_mean_a: float = 1.0) -> float:
    """(max − min) / mean × 100 [%]; 0 when the mean current is below `min_mean_a`."""
    mean = sum(currents) / len(currents)
    if mean < min_mean_a:
        return 0.0
    return (max(currents) - min(currents)) / mean * 100.0


def in_range(plausible: Mapping[str, tuple[float, float]], quantity: str, value: float) -> bool:
    """True if `value` lies in the plausible range of `quantity` (unknown quantities are always plausible)."""
    bounds = plausible.get(quantity)
    if bounds is None:
        return True
    return bounds[0] <= value <= bounds[1]
