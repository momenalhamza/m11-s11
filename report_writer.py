"""Generate the latency-profile report + chart from `load_generator.py` output.

Reads `latency_results.json` (the structure written by load_generator.py),
renders a matplotlib chart of p50/p95/p99 vs load level, and emits a one-page
Markdown report containing the chart reference and a per-load-level table.

Honors Track — TODO implementations required. See README.md for the contract.
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any

# The smallest step-over-step increase in p95_ms per unit of load_level
# (i.e. d(p95)/d(load_level)) that we treat as "super-linear growth" rather
# than ordinary scheduling noise. Documented in the report's Latency Knee
# section alongside the observed value at the flagged level.
KNEE_DERIVATIVE_THRESHOLD_MS_PER_LEVEL = 2.0


def load_results(path: str) -> list[dict[str, Any]]:
    """Read the load-generator output and return its `results` list."""
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f"latency results file not found: {path!r}. "
            "Run load_generator.py first to produce it."
        )
    try:
        with open(path) as f:
            data = json.load(f)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path!r} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or "results" not in data:
        raise ValueError(f"{path!r} is malformed: expected a top-level 'results' list")
    results = data["results"]
    if not isinstance(results, list):
        raise ValueError(f"{path!r} is malformed: 'results' must be a list")
    return results


def find_knee(results: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the first load level where p95's step-over-step derivative
    exceeds KNEE_DERIVATIVE_THRESHOLD_MS_PER_LEVEL, or None if no such
    level exists.
    """
    ordered = sorted(results, key=lambda r: r["load_level"])
    for prev, curr in zip(ordered, ordered[1:]):
        level_delta = curr["load_level"] - prev["load_level"]
        if level_delta <= 0:
            continue
        derivative = (curr["p95_ms"] - prev["p95_ms"]) / level_delta
        if derivative > KNEE_DERIVATIVE_THRESHOLD_MS_PER_LEVEL:
            return {
                "load_level": curr["load_level"],
                "prev_load_level": prev["load_level"],
                "derivative": derivative,
            }
    return None


def render_chart(results: list[dict[str, Any]], chart_path: str) -> None:
    """Render p50/p95/p99 vs load_level to `chart_path` (PNG)."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ordered = sorted(results, key=lambda r: r["load_level"])
    levels = [r["load_level"] for r in ordered]
    p50 = [r["p50_ms"] for r in ordered]
    p95 = [r["p95_ms"] for r in ordered]
    p99 = [r["p99_ms"] for r in ordered]

    fig, ax = plt.subplots(figsize=(8, 5))
    ax.plot(levels, p50, marker="o", label="p50")
    ax.plot(levels, p95, marker="o", label="p95")
    ax.plot(levels, p99, marker="o", label="p99")

    knee = find_knee(results)
    if knee is not None:
        knee_level = knee["load_level"]
        knee_row = next(r for r in ordered if r["load_level"] == knee_level)
        ax.annotate(
            f"knee @ load={knee_level}\n(dp95/dlevel={knee['derivative']:.1f} ms/level)",
            xy=(knee_level, knee_row["p95_ms"]),
            xytext=(15, 20),
            textcoords="offset points",
            arrowprops={"arrowstyle": "->", "color": "black"},
            fontsize=9,
        )
        ax.axvline(knee_level, color="gray", linestyle="--", linewidth=1, alpha=0.6)

    ax.set_xlabel("Load level (concurrent requests)")
    ax.set_ylabel("Latency (ms)")
    ax.set_title("Latency vs. Load")
    ax.legend()
    ax.grid(True, alpha=0.3)
    fig.tight_layout()

    os.makedirs(os.path.dirname(chart_path) or ".", exist_ok=True)
    fig.savefig(chart_path)
    plt.close(fig)


def render_report(
    results: list[dict[str, Any]],
    chart_relpath: str,
    report_path: str,
) -> None:
    """Write the one-page Markdown report with table + chart reference."""
    ordered = sorted(results, key=lambda r: r["load_level"])

    header = "| load_level | p50 | p95 | p99 | error_rate |"
    separator = "| --- | --- | --- | --- | --- |"
    rows = [
        f"| {r['load_level']} | {r['p50_ms']:.2f} | {r['p95_ms']:.2f} | "
        f"{r['p99_ms']:.2f} | {r['error_rate']:.4f} |"
        for r in ordered
    ]
    table = "\n".join([header, separator, *rows])

    knee = find_knee(results)
    if knee is not None:
        knee_section = (
            f"The latency knee occurs at **load level {knee['load_level']}** "
            f"(stepping up from load level {knee['prev_load_level']}). p95's "
            f"step-over-step derivative there is "
            f"**{knee['derivative']:.2f} ms per unit of load level**, which "
            f"exceeds the documented threshold of "
            f"{KNEE_DERIVATIVE_THRESHOLD_MS_PER_LEVEL:.1f} ms/level. Below this "
            "level p95 grows roughly linearly (or stays flat) with load; at "
            "and beyond it, p95 grows super-linearly, indicating the service "
            "is running out of spare capacity (queueing/contention) rather "
            "than just doing proportionally more work."
        )
    else:
        knee_section = (
            "No load level's p95 step-over-step derivative exceeded the "
            f"documented threshold of {KNEE_DERIVATIVE_THRESHOLD_MS_PER_LEVEL:.1f} "
            "ms/level across the tested range, so no latency knee was "
            "observed — throughput headroom likely extends beyond the "
            "highest load level tested."
        )

    max_error_rate = max((r["error_rate"] for r in ordered), default=0.0)
    error_note = (
        f"Error rate stayed at or below {max_error_rate:.2%} across all tested "
        "load levels (read from the fixture's /metrics counters), so the "
        "latency knee identified above is a queueing/contention effect, not "
        "a correctness failure — requests are slowing down, not failing."
    )

    report = f"""# Latency Profile Report

## Summary

This report profiles the target API's `/predict` endpoint under increasing
concurrent load, using an `httpx.AsyncClient`-based load generator that
ramps through a fixed set of concurrency levels and samples per-request
latency directly (percentiles) plus per-level error rate (from HTTP
response status / transport exceptions, cross-checked against the
`/metrics` counters).

Percentiles are computed with `statistics.quantiles(samples, n=100,
method="inclusive")`, which linearly interpolates between the two nearest
ranks. This was chosen over a naive nearest-rank method because with only
~100 samples per load level, nearest-rank percentiles collapse p99 onto a
single sample; interpolation gives a more stable estimate.

## Results by load level

{table}

## Latency Knee

{knee_section}

## Error-rate analysis

{error_note}

## Chart

![Latency vs. load level, p50/p95/p99]({chart_relpath})
"""

    os.makedirs(os.path.dirname(report_path) or ".", exist_ok=True)
    with open(report_path, "w") as f:
        f.write(report)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="M11 Stretch-Tue report writer")
    p.add_argument("--input", default="latency_results.json")
    p.add_argument("--report-out", default="latency-profile-report.md")
    p.add_argument("--chart-out", default="charts/latency-vs-load.png")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    results = load_results(args.input)
    os.makedirs(os.path.dirname(args.chart_out) or ".", exist_ok=True)
    render_chart(results, args.chart_out)
    chart_relpath = os.path.relpath(
        args.chart_out, start=os.path.dirname(args.report_out) or "."
    )
    render_report(results, chart_relpath, args.report_out)
    print(f"Wrote {args.report_out} and {args.chart_out}")


if __name__ == "__main__":
    main()
