# baseline — measured read/process behaviour

> Saved aggregates from a baseline run. See the [results index](../docs/reports/README.md) for context.

Reference numbers for the **unmodified** demo stores in `data/updated/`.
Every layout candidate is compared against these. Scenario ids follow
`docs/performance-benchmarks.md`.

## Reader axis is not optional

Storage layout and reader configuration are independent. On the orto store
a 256^2 single-band window costs ~4.8 ms with `chunks=None` and ~18.5 ms
with Dask, because Dask spends ~15 ms building a graph over 4096-wide
chunk tuples. Through the viewer tile path the ranking **inverts**
(z13 ~3.4 s dask vs ~56 s numpy). Latency is therefore never averaged
across readers.

## Baseline — backend `local`

RTT: n/a (local — no network RTT)

| Scenario | Case | Store | Reader | median ms | p95 ms | n | amp | RT | floor ms | MiB/s |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| I0 | open+first_pixel | cobertes | `dask-native` | 24.3 | 32.1 | 3 | n/a | 12 | — | 0.0 |
| I0 | open+first_pixel | cobertes | `numpy` | 12.9 | 143.6 | 3 | n/a | 10 | — | 0.0 |
| I0 | open+first_pixel | ndsm | `dask-native` | 34.8 | 42.8 | 3 | n/a | 15 | — | 0.0 |
| I0 | open+first_pixel | ndsm | `numpy` | 20.1 | 23.9 | 3 | n/a | 13 | — | 0.0 |
| I0 | open+first_pixel | orto | `dask-native` | 109.5 | 135.5 | 3 | n/a | 21 | — | 0.0 |
| I0 | open+first_pixel | orto | `numpy` | 39.8 | 40.8 | 3 | n/a | 19 | — | 0.0 |
| I0 | open+first_pixel | s2 | `dask-native` | 57.8 | 130.5 | 3 | n/a | 18 | — | 0.0 |
| I0 | open+first_pixel | s2 | `numpy` | 19.7 | 25.2 | 3 | n/a | 16 | — | 0.0 |
| I1 | aligned_rgb_256 | orto | `dask-native` | 22.8 | 23.2 | 3 | 4.8x | 3 | — | 8.2 |
| I1 | aligned_rgb_256 | orto | `numpy` | 7.3 | 7.3 | 3 | 4.8x | 2 | — | 25.9 |
| I1 | aligned_rgb_256 | s2 | `dask-native` | 18.3 | 20.7 | 3 | 1.4x | 3 | — | 20.5 |
| I1 | aligned_rgb_256 | s2 | `numpy` | 4.1 | 5.2 | 3 | 1.4x | 2 | — | 92.1 |
| I1 | aligned_single_256 | cobertes | `dask-native` | 4.5 | 5.1 | 3 | 0.1x | 3 | — | 13.9 |
| I1 | aligned_single_256 | cobertes | `numpy` | 3.0 | 3.4 | 3 | 0.1x | 2 | — | 20.7 |
| I1 | aligned_single_256 | ndsm | `dask-native` | 13.3 | 14.0 | 3 | 2.6x | 3 | — | 18.9 |
| I1 | aligned_single_256 | ndsm | `numpy` | 5.3 | 6.3 | 3 | 2.6x | 2 | — | 47.2 |
| I1 | aligned_single_256 | orto | `dask-native` | 24.3 | 32.5 | 3 | 14.3x | 3 | — | 2.6 |
| I1 | aligned_single_256 | orto | `numpy` | 6.5 | 6.8 | 3 | 14.3x | 2 | — | 9.6 |
| I1 | aligned_single_256 | s2 | `dask-native` | 18.4 | 21.0 | 3 | 4.3x | 3 | — | 6.8 |
| I1 | aligned_single_256 | s2 | `numpy` | 3.7 | 3.9 | 3 | 4.3x | 2 | — | 34.2 |
| I1 | shard_cross_rgb_256 | orto | `dask-native` | 31.6 | 33.1 | 3 | 18.9x | 9 | — | 5.9 |
| I1 | shard_cross_rgb_256 | orto | `numpy` | 11.2 | 12.2 | 3 | 18.9x | 8 | — | 16.8 |
| I1 | shard_cross_single_256 | orto | `dask-native` | 28.3 | 30.2 | 3 | 56.7x | 9 | — | 2.2 |
| I1 | shard_cross_single_256 | orto | `numpy` | 12.1 | 12.3 | 3 | 56.7x | 8 | — | 5.2 |
| I3 | Field1_n1 | s2 | `dask-native` | 42.7 | 43.0 | 3 | 549.4x | 6 | — | 0.0 |
| I3 | Field1_n1 | s2 | `numpy` | 10.5 | 13.2 | 3 | 549.4x | 4 | — | 0.2 |
| I3 | Field1_n4 | s2 | `dask-native` | 44.6 | 52.2 | 3 | 547.5x | 18 | — | 0.2 |
| I3 | Field1_n4 | s2 | `numpy` | 19.8 | 22.4 | 3 | 547.5x | 16 | — | 0.4 |

## Baseline — backend `s3`

RTT: 28.3 ms

| Scenario | Case | Store | Reader | median ms | p95 ms | n | amp | RT | floor ms | MiB/s |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| I0 | open+first_pixel | cobertes | `dask-native` | 1223.6 | 2500.9 | 3 | n/a | 12 | 340 | 0.0 |
| I0 | open+first_pixel | cobertes | `numpy` | 938.8 | 998.1 | 3 | n/a | 10 | 283 | 0.0 |
| I0 | open+first_pixel | ndsm | `dask-native` | 1941.8 | 2216.1 | 3 | n/a | 15 | 425 | 0.0 |
| I0 | open+first_pixel | ndsm | `numpy` | 1438.9 | 3048.9 | 3 | n/a | 13 | 368 | 0.0 |
| I0 | open+first_pixel | orto | `dask-native` | 2638.9 | 2673.3 | 3 | n/a | 21 | 595 | 0.0 |
| I0 | open+first_pixel | orto | `numpy` | 1999.2 | 2775.1 | 3 | n/a | 19 | 538 | 0.0 |
| I0 | open+first_pixel | s2 | `dask-native` | 1937.3 | 3061.5 | 3 | n/a | 18 | 510 | 0.0 |
| I0 | open+first_pixel | s2 | `numpy` | 2572.4 | 3774.6 | 3 | n/a | 16 | 453 | 0.0 |
| I1 | aligned_rgb_256 | orto | `dask-native` | 432.3 | 717.9 | 3 | 4.8x | 3 | 85 | 0.4 |
| I1 | aligned_rgb_256 | orto | `numpy` | 191.1 | 461.4 | 3 | 4.8x | 2 | 57 | 1.0 |
| I1 | aligned_rgb_256 | s2 | `dask-native` | 403.7 | 474.4 | 3 | 1.4x | 3 | 85 | 0.9 |
| I1 | aligned_rgb_256 | s2 | `numpy` | 189.6 | 243.9 | 3 | 1.4x | 2 | 57 | 2.0 |
| I1 | aligned_single_256 | cobertes | `dask-native` | 195.7 | 470.3 | 3 | 0.1x | 3 | 85 | 0.3 |
| I1 | aligned_single_256 | cobertes | `numpy` | 87.8 | 92.4 | 3 | 0.1x | 2 | 57 | 0.7 |
| I1 | aligned_single_256 | ndsm | `dask-native` | 543.8 | 818.7 | 3 | 2.6x | 3 | 85 | 0.5 |
| I1 | aligned_single_256 | ndsm | `numpy` | 228.5 | 338.3 | 3 | 2.6x | 2 | 57 | 1.1 |
| I1 | aligned_single_256 | orto | `dask-native` | 346.4 | 645.9 | 3 | 14.3x | 3 | 85 | 0.2 |
| I1 | aligned_single_256 | orto | `numpy` | 299.9 | 380.9 | 3 | 14.3x | 2 | 57 | 0.2 |
| I1 | aligned_single_256 | s2 | `dask-native` | 321.1 | 375.0 | 3 | 4.3x | 3 | 85 | 0.4 |
| I1 | aligned_single_256 | s2 | `numpy` | 236.2 | 241.1 | 3 | 4.3x | 2 | 57 | 0.5 |
| I1 | shard_cross_rgb_256 | orto | `dask-native` | 470.5 | 698.6 | 3 | 18.9x | 9 | 255 | 0.4 |
| I1 | shard_cross_rgb_256 | orto | `numpy` | 160.2 | 307.7 | 3 | 18.9x | 8 | 227 | 1.2 |
| I1 | shard_cross_single_256 | orto | `dask-native` | 390.8 | 528.8 | 3 | 56.7x | 9 | 255 | 0.2 |
| I1 | shard_cross_single_256 | orto | `numpy` | 370.5 | 475.6 | 3 | 56.7x | 8 | 227 | 0.2 |
| I3 | Field1_n1 | s2 | `dask-native` | 677.7 | 679.4 | 3 | 549.4x | 6 | 170 | 0.0 |
| I3 | Field1_n1 | s2 | `numpy` | 534.5 | 696.3 | 3 | 549.4x | 4 | 113 | 0.0 |
| I3 | Field1_n4 | s2 | `dask-native` | 832.6 | 1135.9 | 3 | 547.5x | 18 | 510 | 0.0 |
| I3 | Field1_n4 | s2 | `numpy` | 917.8 | 1470.3 | 3 | 547.5x | 16 | 453 | 0.0 |

`floor ms` is round-trips x measured RTT — arithmetic, not a measurement. A layout needing 44 round-trips cannot serve that read faster on that endpoint regardless of bytes.
