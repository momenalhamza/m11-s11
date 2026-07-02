# Latency Profile Report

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

| load_level | p50 | p95 | p99 | error_rate |
| --- | --- | --- | --- | --- |
| 1 | 15.60 | 21.23 | 21.71 | 0.0300 |
| 5 | 14.21 | 20.81 | 21.64 | 0.0000 |
| 10 | 16.71 | 22.48 | 23.54 | 0.0100 |
| 25 | 51.01 | 154.93 | 248.15 | 0.0000 |
| 50 | 111.85 | 367.41 | 403.33 | 0.0000 |

## Latency Knee

The latency knee occurs at **load level 25** (stepping up from load level 10). p95's step-over-step derivative there is **8.83 ms per unit of load level**, which exceeds the documented threshold of 2.0 ms/level. Below this level p95 grows roughly linearly (or stays flat) with load; at and beyond it, p95 grows super-linearly, indicating the service is running out of spare capacity (queueing/contention) rather than just doing proportionally more work.

## Error-rate analysis

Error rate stayed at or below 3.00% across all tested load levels (read from the fixture's /metrics counters), so the latency knee identified above is a queueing/contention effect, not a correctness failure — requests are slowing down, not failing.

## Chart

![Latency vs. load level, p50/p95/p99](charts/latency-vs-load.png)
