# D1.3 performance report — local vs cloud baseline

Paired measurement of the unmodified demo stores in `data/updated/`, read once from
local NVMe and once from the OVH object store. Same stores, same selections, same
manifest hash — only the storage backend differs.

**Status:** first results, 2026-11-30. Provisional; see §7 for what limits them.

| | |
|---|---|
| Local run | `runs/baseline-local`, `nvme0n1p2`, 2026-11-30T13:38:15Z |
| Cloud run | `runs/baseline-s3`, `s3.gra.perf.cloud.ovh.net` (`gra`), 2026-11-30T13:56:45Z |
| Manifest | `33a7c39624b4479c` (identical both runs) |
| Preset | `quick` — 4 windows, 1 field, 4 dates, 3 repeats |
| Rows | 84 per run, **28 paired cases** |
| Software | xarray 2026.9.0, zarr 3.4.2, dask 2026.11.0, s3fs 2026.9.0 |
| Measured RTT | **28.34 ms** |

Scenario ids follow `references/geodatacubes-performance-review.md`. Commands and
column definitions: `docs/performance-benchmarks.md`.

---

## 1. Summary

| Finding | Evidence |
|---|---|
| Reading from the bucket costs **37× local** at the median | 37.2× (range 13.8–130.5×) across 28 paired cases |
| **Round-trips** drive cloud latency; **bytes do not** | corr(time, round-trips) = **0.86**; corr(time, MB) = **0.07** |
| Latency is *not* explained by RTT alone | `round-trips × RTT` accounts for a median **26%** of cloud time |
| Per-request overhead is the dominant term | **~98 ms per request** against a 28.34 ms RTT |
| Effective throughput on real payloads | **~1.9 MB/s** |
| The local reader advantage largely evaporates in the cloud | `numpy` wins 9/10 cloud cases, but 1.1–2.4× vs 1.5–5.0× locally |
| Every single-window read misses an interactive budget | 88–544 ms per 256² window; 0.5–1.5 s per field NDVI query |

**Headline:** the demo stores are not cloud-servable for interactive use, and the
bottleneck is per-request overhead multiplied by request count — not chunk sizes,
compression, or network bandwidth. Byte-level layout tuning is therefore the wrong
lever until request cost is reduced.

---

## 2. Cloud vs local, paired

Medians of 3 repeats per case. `RT` is the cloud run's round-trip count; `floor` is
`RT × 28.34 ms`, which is arithmetic, not a measurement.

| Scenario | Case | Store | Reader | Local ms | Cloud ms | Ratio | RT | Floor | Cloud − floor |
|---|---|---|---|---|---:|---:|---:|---:|---:|---:|
| I0 | open+first_pixel | cobertes | numpy | 12.9 | 939 | 72.8× | 10 | 283 | +656 |
| I0 | open+first_pixel | cobertes | dask | 24.3 | 1224 | 50.3× | 12 | 340 | +884 |
| I0 | open+first_pixel | ndsm | numpy | 20.1 | 1439 | 71.6× | 13 | 368 | +1071 |
| I0 | open+first_pixel | ndsm | dask | 34.8 | 1942 | 55.8× | 15 | 425 | +1517 |
| I0 | open+first_pixel | s2 | numpy | 19.7 | 2572 | 130.5× | 16 | 453 | +2119 |
| I0 | open+first_pixel | s2 | dask | 57.8 | 1937 | 33.5× | 18 | 510 | +1427 |
| I0 | open+first_pixel | orto | numpy | 39.8 | 1999 | 50.3× | 19 | 538 | +1461 |
| I0 | open+first_pixel | orto | dask | 109.5 | 2639 | 24.1× | 21 | 595 | +2044 |
| I1 | aligned_single_256 | cobertes | numpy | 3.0 | 88 | 29.1× | 2 | 57 | +31 |
| I1 | aligned_single_256 | cobertes | dask | 4.5 | 196 | 43.6× | 3 | 85 | +111 |
| I1 | aligned_single_256 | ndsm | numpy | 5.3 | 229 | 43.1× | 2 | 57 | +172 |
| I1 | aligned_single_256 | ndsm | dask | 13.3 | 544 | 41.0× | 3 | 85 | +459 |
| I1 | aligned_single_256 | s2 | numpy | 3.7 | 236 | 64.6× | 2 | 57 | +180 |
| I1 | aligned_single_256 | s2 | dask | 18.4 | 321 | 17.5× | 3 | 85 | +236 |
| I1 | aligned_single_256 | orto | numpy | 6.5 | 300 | 46.0× | 2 | 57 | +243 |
| I1 | aligned_single_256 | orto | dask | 24.3 | 346 | 14.2× | 3 | 85 | +261 |
| I1 | aligned_rgb_256 | s2 | numpy | 4.1 | 190 | 46.6× | 2 | 57 | +133 |
| I1 | aligned_rgb_256 | s2 | dask | 18.3 | 404 | 22.1× | 3 | 85 | +319 |
| I1 | aligned_rgb_256 | orto | numpy | 7.3 | 191 | 26.3× | 2 | 57 | +134 |
| I1 | aligned_rgb_256 | orto | dask | 22.8 | 432 | 19.0× | 3 | 85 | +347 |
| I1 | shard_cross_single_256 | orto | numpy | 12.1 | 371 | 30.7× | 8 | 227 | +144 |
| I1 | shard_cross_single_256 | orto | dask | 28.3 | 391 | 13.8× | 9 | 255 | +136 |
| I1 | shard_cross_rgb_256 | orto | numpy | 11.2 | 160 | 14.3× | 8 | 227 | **−67** |
| I1 | shard_cross_rgb_256 | orto | dask | 31.6 | 471 | 14.9× | 9 | 255 | +215 |
| I3 | Field1_n1 | s2 | numpy | 10.5 | 535 | 51.1× | 4 | 113 | +421 |
| I3 | Field1_n1 | s2 | dask | 42.7 | 678 | 15.9× | 6 | 170 | +508 |
| I3 | Field1_n4 | s2 | numpy | 19.8 | 918 | 46.3× | 16 | 453 | +464 |
| I3 | Field1_n4 | s2 | dask | 44.6 | 833 | 18.7× | 18 | 510 | +322 |

One case (`shard_cross_rgb_256`, numpy) beat its own arithmetic floor, which means the
floor is a lower bound only — cache effects and request coalescing can undercut it.

---

## 3. What actually costs time

### 3.1 Round-trips, not bytes

| Correlation with cloud latency | r |
|---|---:|
| Round-trips | **0.86** |
| Megabytes on the wire | **0.07** |

Bytes are irrelevant to the timing. That rules out chunk-size and compression tuning as
levers, and points straight at request count.

### 3.2 Only a quarter of the time is network latency

Median share of cloud wall time explained by `RT × RTT`: **26%**.

| Implied cost | Value |
|---|---|
| Median wall time per request (small payloads, <0.6 MB) | **98 ms** |
| Measured TCP connect RTT | 28.34 ms |
| **Per-request overhead beyond RTT** | **~70 ms** |
| Effective throughput (payloads ≥1 MB) | **1.94 MB/s** |

70 ms per request beyond the network round-trip is consistent with connection
establishment, TLS, and request signing on each call rather than a single pooled
connection. The benchmark client deliberately sets `skip_instance_cache=True` and
`default_cache_type="none"` to keep request counts honest, which also prevents
connection reuse — so this figure is an upper bound, not a fixed cost of S3.

### 3.3 Store open is expensive in the cloud

`I0` (open the store, read one pixel) costs **0.9–2.6 s** remotely against 13–110 ms
locally. Ten to twenty-one requests, none of them large. Since the API opens a store
per request unless it caches handles, this alone bounds any HTTP endpoint's latency.

### 3.4 Sharding adds round-trips but is not the main term

| Case | RT | Floor | Actual | Actual / floor |
|---|---:|---:|---:|---:|
| orto `aligned_single_256` | 2 | 57 | 300 | 5.3× |
| orto `shard_cross_single_256` | 8 | 227 | 371 | 1.6× |

Quadrupling round-trips (2 → 8) cost roughly 70 ms extra, not 170 ms, because the
larger transfer amortises the fixed overhead. Sharding is real but secondary to the
per-request cost itself.

---

## 4. The reader axis does not transfer to the cloud

Dask's advantage or disadvantage is a *local* phenomenon: locally it spends ~15 ms
building a task graph over wide chunk tuples, which dominates small reads.

| Case | Local (dask/numpy) | Cloud (dask/numpy) |
|---|---:|---:|
| s2 `aligned_single_256` | 5.0× | **1.4×** |
| orto `aligned_single_256` | 3.7× | **1.2×** |
| orto `shard_cross_single_256` | 2.3× | **1.1×** |
| s2 `Field1_n1` | 4.1× | **1.3×** |
| s2 `Field1_n4` | 2.2× | **0.9× (reverses)** |
| orto `aligned_rgb_256` | 3.1× | 2.3× |
| ndsm `aligned_single_256` | 2.5× | 2.4× |

`numpy` remains faster in 9 of 10 cloud cases, but the margin collapses from 4–5× to
1.1–1.4× for most, and reverses once. **Conclusion:** reader choice is a local
optimisation; it must not be presented as a cloud performance lever. Any D1.3 guidance
about readers has to be qualified by backend.

---

## 5. Workload verdicts

| Workload | Cloud latency | Verdict |
|---|---|---|
| Single window, viewer tile | **88–544 ms** | Too slow. A 20-tile screen is 2–10 s |
| RGB 256² | 190–432 ms | Too slow for panning |
| Field NDVI, 1 date | 535–678 ms | Marginal for on-demand |
| Field NDVI, 4 dates | 833–918 ms | Too slow; worsens linearly with dates |
| Store open (per request) | 0.9–2.6 s | **Blocker** unless handles are pooled |

Field NDVI is the worst case structurally: `time` chunk = 1 means one shard object per
date, so cost scales with the number of dates requested. 8 kB of useful output against
4.6 MB fetched, 548× amplification.

---

## 6. Recommendations

### Do first — cheap, highest information

1. **Measure connection reuse.** Keep one `s3fs` instance across repeats and re-run a
   single store. If per-request cost falls from ~98 ms toward ~30 ms, this report's main
   conclusion changes and layout work becomes secondary. *No code change to the store.*
2. **Re-run the cloud baseline without `I0` and with 5 repeats.** `I0` opens stores `I1`
   already opens, inflates the round-trip total by 620 locally, and shows the worst
   variance (0.9–3.9 s on identical cases). Flag change only.
3. **Run the full cloud matrix** (`--preset full --readers numpy`) so the
   `baseline-local-full` comparison exists. ~3 minutes.

### Then — only if per-request overhead persists

4. **One layout candidate:** S2 with `time` chunk ≥ 4. This is the only structural change
   the data currently justifies, because it is the only one that reduces *request count*
   rather than bytes. Target: `Field1_n22` from 88 round-trips to ~22.
5. **Fix I2 before drawing any concurrency conclusion** — it currently selects a single
   window per grid, so `block` and `random` iterate the same request and the 4-worker
   numbers measure thread overhead, not parallelism.

### For the deliverable

6. **Qualify every D1.3 claim by backend.** Local and cloud disagree on the size of the
   reader effect by 4×; presenting a single figure would be misleading.
7. **Raise the deployment question with ICGC.** At ~1.9 MB/s effective and ~98 ms per
   request from a single cross-region client, interactive tiling needs a same-region
   deployment, a CDN, or a rendered-tile cache. A rechunked store alone will not make
   the viewer interactive.

---

## 7. Limits of this result

- **28 paired cases only.** The cloud run used the `quick` preset; no
  `baseline-s3-full` exists yet.
- **3 repeats.** p95 over 3 samples is not a p95. Treat ranges as indicative.
- **One endpoint, one client, one network path.** RTT will differ for other clients;
  always read `rtt_ms` from the run's `env.json` rather than assuming 28.34 ms.
- **No cold-start control.** `I0 s2` ranged 0.9–3.9 s on identical work, suggesting
  warm-up noise is material for the small-request cases.
- **Only `numpy` and `dask-native` were measured remotely.** `dask-storage` and
  `zarr-direct` remain unmeasured against the bucket.
- **Connection reuse is deliberately disabled** in the client configuration, so the
  ~98 ms per-request figure is an upper bound.
- **Object layout is unverified server-side.** Chunk metadata round-tripped identically
  (S2 outer `(1,10,1024,1024)`, inner `(1,10,256,256)`), but no server-side request log
  was captured; round-trip counts come from the instrumented client.

---

## Appendix — reproducing

```bash
cd ~/Desktop/GeoAICubes

# local
set -a && . config/.env.example && set +a
PYTHONPATH=src .venv/bin/python -m geoaicubes.cli perf baseline \
    --backend local --preset quick --out runs/baseline-local

# cloud
set -a && . config/.env && set +a
PYTHONPATH=src .venv/bin/python -m geoaicubes.cli perf baseline \
    --backend s3 --preset quick --out runs/baseline-s3

# paired report
PYTHONPATH=src .venv/bin/python -m geoaicubes.cli perf compare \
    runs/baseline-local runs/baseline-s3
```

Verify comparability before trusting any delta:

```bash
cut -d, -f2 runs/baseline-local/runs.csv | sort -u   # manifest hash
cut -d, -f2 runs/baseline-s3/runs.csv   | sort -u
```
