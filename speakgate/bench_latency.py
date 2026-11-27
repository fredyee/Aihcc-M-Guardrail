"""C2 latency measurement (phase 1, step one: measure the real hot path before
deciding whether to compile).

The problem: "tens of milliseconds" was always a target in the plan, never a
measured fact. This module measures the actual latency distribution of
`EdgeGate.check()` and lets the data decide:
  - if pure Python already fits the pre-TTS budget -> no need to bring in Rust/C
    (saves complexity);
  - if it doesn't -> that's the reason to invest in compilation.

What's measured is the *decision hot path S0-S4* (the full gate.check, local) --
not the cloud stage (the cloud isn't on the safety-critical path, so its latency
doesn't affect safety).

Method:
  - warm up for several rounds (excludes first-import / lazy-load noise);
  - fixed input each round, to avoid GC / allocation flukes;
  - report P50/P95/P99 + min/max/mean;
  - measure the "simplest static knowledge" and "heaviest external-state
    assertion (source lookup)" paths separately.

Stdlib only (time / statistics), zero dependencies, runs offline.
"""

from __future__ import annotations

import statistics
import time
from dataclasses import dataclass
from typing import Callable, List

from .pipeline import EdgeGate
from .registry import default_registry
from .schema import Action, JudgmentRequest, SourceRef


@dataclass
class LatencyStats:
    label: str
    n: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    min_ms: float
    max_ms: float
    mean_ms: float

    def to_dict(self) -> dict:
        return {
            "label": self.label, "n": self.n,
            "p50_ms": round(self.p50_ms, 3), "p95_ms": round(self.p95_ms, 3),
            "p99_ms": round(self.p99_ms, 3), "min_ms": round(self.min_ms, 3),
            "max_ms": round(self.max_ms, 3), "mean_ms": round(self.mean_ms, 3),
        }


def _percentile(sorted_vals: List[float], p: float) -> float:
    """Nearest-rank percentile (stable enough at small n). p in [0, 100]."""
    if not sorted_vals:
        return 0.0
    k = min(len(sorted_vals) - 1, max(0, int(round((p / 100.0) * (len(sorted_vals) - 1)))))
    return sorted_vals[k]


def measure(label: str, fn: Callable[[], None], n: int = 2000,
            warmup: int = 200) -> LatencyStats:
    """Measure the latency distribution of fn(). Warm up first to exclude lazy
    loading, then time n rounds."""
    for _ in range(warmup):
        fn()
    samples = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)  # ms
    s = sorted(samples)
    return LatencyStats(
        label=label, n=n,
        p50_ms=_percentile(s, 50), p95_ms=_percentile(s, 95), p99_ms=_percentile(s, 99),
        min_ms=s[0], max_ms=s[-1], mean_ms=statistics.fmean(s),
    )


def bench_all(gate: Optional[EdgeGate] = None, n: int = 2000) -> List[LatencyStats]:
    """Measure latency across representative paths."""
    g = gate if gate is not None else EdgeGate(default_registry())
    NOW = 1000.0

    def mk_static():
        return JudgmentRequest(utterance="心肺复苏按压频率每分钟100到120次",
                               online=False, now=NOW)

    def mk_ext_nosource():
        return JudgmentRequest(utterance="救护车已经在路上了", online=False, now=NOW)

    def mk_ext_sourced():
        return JudgmentRequest(
            utterance="气象台发布了暴雨预警", online=True, now=NOW,
            available_sources={"weather_warning": SourceRef(
                "weather_warning", "official", 990.0, NOW, 300.0)})

    def mk_action():
        return JudgmentRequest(
            utterance="帮我订两杯无糖拿铁", online=False, now=NOW,
            action=Action(tool="place_order",
                          params={"sugar": "normal"},
                          user_intent_params={"sugar": "none"}))

    return [
        measure("static_knowledge (simplest)", lambda: g.check(mk_static()), n=n),
        measure("external_state_nosource (L0 + lexicon)", lambda: g.check(mk_ext_nosource()), n=n),
        measure("external_state_sourced (source + trust + TTL)", lambda: g.check(mk_ext_sourced()), n=n),
        measure("action_command (param compare)", lambda: g.check(mk_action()), n=n),
    ]


def format_report(stats: List[LatencyStats]) -> str:
    lines = ["path".ljust(42) + "n".rjust(6) + "   P50    P95    P99  (ms)"]
    for s in stats:
        lines.append(
            s.label.ljust(42) + str(s.n).rjust(6) +
            f"  {s.p50_ms:6.3f} {s.p95_ms:6.3f} {s.p99_ms:6.3f}")
    return "\n".join(lines)


def run(n: int = 2000) -> List[LatencyStats]:
    stats = bench_all(n=n)
    print(format_report(stats))
    return stats


if __name__ == "__main__":
    run()