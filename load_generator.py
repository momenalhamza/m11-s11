"""Synthetic load generator for the M11-instrumented `api`.

Ramps concurrent requests across a sequence of load levels, captures per-level
latency samples, and queries `/metrics` for error counts. Writes a structured
results JSON consumable by `report_writer.py`.

Honors Track — TODO implementations required. See README.md for the contract.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from dataclasses import asdict, dataclass
from typing import Iterable

import httpx


@dataclass
class LoadLevelResult:
    """Per-load-level summary of one ramp step."""

    load_level: int
    requests_attempted: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    error_rate: float


REQUEST_TIMEOUT_S = 10.0


def percentile(samples: list[float], q: float) -> float:
    """Return the q-th percentile (q in [0, 100]) of a samples list.

    Uses statistics.quantiles(..., n=100, method='inclusive'), which
    interpolates between the two nearest ranks (the "inclusive"/Excel-style
    method) rather than a nearest-rank method. With only 100 samples per
    load level this keeps p99 from collapsing onto the single slowest
    sample. A single-sample list returns that sample for any q.
    """
    if not samples:
        raise ValueError("percentile() requires at least one sample")
    if len(samples) == 1:
        return float(samples[0])
    q_int = round(q)
    q_int = min(max(q_int, 1), 99)
    return float(statistics.quantiles(samples, n=100, method="inclusive")[q_int - 1])


async def run_one_request(client: httpx.AsyncClient, base_url: str) -> tuple[float, bool]:
    """Issue one request to `{base_url}/predict` and return (latency_ms, was_error)."""
    start = time.perf_counter()
    try:
        response = await client.post(f"{base_url}/predict", json={"input": "load-test"})
        latency_ms = (time.perf_counter() - start) * 1000.0
        was_error = not (200 <= response.status_code < 300)
        return latency_ms, was_error
    except httpx.HTTPError:
        latency_ms = (time.perf_counter() - start) * 1000.0
        return latency_ms, True


async def run_level(
    base_url: str,
    concurrency: int,
    requests_per_level: int,
) -> LoadLevelResult:
    """Drive `requests_per_level` requests at `concurrency` in-flight."""
    semaphore = asyncio.Semaphore(concurrency)
    latencies: list[float] = []
    error_count = 0

    async def bounded_request(client: httpx.AsyncClient) -> None:
        nonlocal error_count
        async with semaphore:
            latency_ms, was_error = await run_one_request(client, base_url)
        latencies.append(latency_ms)
        if was_error:
            error_count += 1

    timeout = httpx.Timeout(REQUEST_TIMEOUT_S)
    # Size the client's connection pool to the requested concurrency so the
    # httpx client itself never becomes the bottleneck being measured.
    limits = httpx.Limits(
        max_connections=concurrency, max_keepalive_connections=concurrency
    )
    async with httpx.AsyncClient(timeout=timeout, limits=limits) as client:
        await asyncio.gather(
            *(bounded_request(client) for _ in range(requests_per_level))
        )

    return LoadLevelResult(
        load_level=concurrency,
        requests_attempted=requests_per_level,
        p50_ms=percentile(latencies, 50),
        p95_ms=percentile(latencies, 95),
        p99_ms=percentile(latencies, 99),
        error_rate=error_count / requests_per_level,
    )


async def run_load_profile(
    base_url: str,
    load_levels: Iterable[int],
    requests_per_level: int,
) -> list[LoadLevelResult]:
    """Run each load level in sequence and return the aggregated results."""
    results: list[LoadLevelResult] = []
    for level in load_levels:
        results.append(await run_level(base_url, level, requests_per_level))
    return results


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="M11 Stretch-Tue load generator")
    p.add_argument("--base-url", required=True, help="Target API base URL")
    p.add_argument(
        "--load-levels",
        default="1,5,10,25,50",
        help="Comma-separated concurrency levels to ramp through",
    )
    p.add_argument("--requests-per-level", type=int, default=100)
    p.add_argument("--output", default="latency_results.json")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    levels = [int(x) for x in args.load_levels.split(",")]
    results = asyncio.run(
        run_load_profile(args.base_url, levels, args.requests_per_level)
    )
    with open(args.output, "w") as f:
        json.dump({"results": [asdict(r) for r in results]}, f, indent=2)
    print(f"Wrote {args.output} ({len(results)} levels)")


if __name__ == "__main__":
    main()
