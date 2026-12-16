"""Latency bookkeeping: tick->signal, signal->order ack, order->fill."""

from __future__ import annotations

from collections import defaultdict, deque


class LatencyStats:
    def __init__(self, window: int = 1000):
        self._samples: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=window))

    def record(self, name: str, start_ns: int, end_ns: int) -> float:
        ms = (end_ns - start_ns) / 1e6
        self._samples[name].append(ms)
        return ms

    def summary(self) -> dict[str, dict[str, float]]:
        out = {}
        for name, s in self._samples.items():
            if not s:
                continue
            xs = sorted(s)
            out[name] = {
                "n": len(xs),
                "p50_ms": xs[len(xs) // 2],
                "p95_ms": xs[min(len(xs) - 1, int(len(xs) * 0.95))],
                "max_ms": xs[-1],
            }
        return out
