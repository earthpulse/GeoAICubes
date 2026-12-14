# performance report — baseline across four workloads

> Historical baseline. For matched comparisons use the [paired measurements](performance-optimised-report.md).

Measured behaviour of the unmodified demo stores in `data/updated/`, read from local
NVMe and from the OVH object store. Same stores, same selections, same manifest hash —
only the storage backend differs.

This is the **baseline**. Everything here describes the current data as delivered; no
optimisation has been applied yet. Its purpose is to identify which changes are worth
making and to provide the numbers each candidate must beat.

| | |
|---|---|
| Date | 2026-11-30 |
| Local | `nvme0n1p2`, 48 CPU, warm page cache |
| Cloud | `s3.gra.perf.cloud.ovh.net` (`gra`), measured RTT **27.8–28.3 ms** |
| Software | xarray 2026.9.0 · zarr 3.4.2 · dask 2026.11.0 · s3fs 2026.9.0 · rio-tiler 9.4.13 |
| Manifest | `33a7c39624b4479c` (quick) — identical across all paired runs |
| Runs | `runs/baseline-{io,ai,viz,ndvi}-{local,cloud}` |

Scenarios follow `docs/performance-benchmarks.md`. Commands and column
definitions: `docs/performance-benchmarks.md`.

> **Confidence.** 3 repeats per case. p95 over 3 samples is not a p95. Cloud figures come
> from one client on one network path; read `rtt_ms` from each run's `env.json` rather
> than assuming. Treat every ratio as indicative of direction, not a precise constant.

---

## 1. Headline

| Finding | Evidence |
|---|---|
| Cloud costs **~37× local** at the median | 37.2× (13.8–130.5×) over 28 paired IO cases |
| **Round-trips** dominate; **bytes are irrelevant** | corr(time, RT) = **0.86** vs corr(time, MB) = **0.07** |
| Only **26%** of cloud time is network latency | `RT × RTT` accounts for a median quarter of wall time |
| Per-request overhead is **~98 ms** against a 28 ms RTT | implied from small-payload cases |
| The local **reader** advantage does **not** transfer | `numpy` 4.3× faster locally, 1.1–2.4× in cloud, worse for NDVI |
| **Batching** is the difference between viable and not | RF extraction 488 → 8 round-trips, **39× faster** |
| **The ortho cannot be served as-is** | 4.1 s/tile at z13 locally; did not complete in cloud |

**The single conclusion:** every problem below traces to *request count*, not to bytes,
chunk size, or bandwidth. Layout work that reduces bytes without reducing requests will
not help. This shifts the emphasis of the original performance review, which anticipated
chunk-shape tuning as the main lever.

---

## 2. Workload 1 — AI data path (A1, A2)

*Can the storage feed an RF feature table and a U-Net chip loader?*

No model is trained here. A1 builds the feature matrix and stops; A2 replays a fixed chip
list. That isolates the storage contribution from CPU work.

### Results

| Case | Local | Cloud | Ratio | Round-trips |
|---|---:|---:|---:|---:|
| A1 `point` — one read per sample | 1,398 ms | **56,753 ms** | 40.6× | **488** |
| A1 `batched` — group by date, read slabs | 81 ms | **1,447 ms** | 18.0× | **8** |
| A2 `chips_w1` — 2-band 256² chips, serial | 403 ms | 3,678 ms | 9.1× | 48 |
| A2 `chips_w4` — same, 4 workers | 50 ms | 661 ms | 13.3× | 48 |

Both A1 paths return **byte-identical feature rows** (`result_hash` matches), and the
spatial split is held out by block (`train=97, valid=23`).

### Conclusions

1. **Point-by-point extraction is unusable remotely.** 57 seconds for 97 rows — 4.3
   rows/s. Any training job doing per-sample reads cannot run against the bucket.
2. **Batching gives 39× with no storage change.** Round-trips fall 488 → 8 because
   samples sharing a date are fetched as contiguous slabs. This is a code change in the
   feature-extraction path and the highest-value item in this report.
3. **The chip loader is viable.** 36 chips/s at 4 workers after batching. A 16-chip batch
   arrives every ~0.44 s, a workable cadence for a small model.
4. **Worker parallelism works here** (6.5 → 36 chips/s, 5.6×) — unlike the viewer, where
   it does not (§4.3).

### What the improvement must beat

`A1/batched` at **1,447 ms** cloud for 97 rows; `A2/chips_w4` at **661 ms** for 24 chips.

---

## 3. Workload 2 — NDVI time series (I3)

*Can a user get a field's NDVI history?*

### Results

| Case | Reader | Local | Cloud | Ratio | RT |
|---|---|---:|---:|---:|---:|
| `Field1_n1` | `numpy` | 7.9 ms | **768 ms** | **97.4×** | 4 |
| `Field1_n1` | `dask-native` | 29.8 ms | **585 ms** | 19.6× | 6 |
| `Field1_n4` | `numpy` | 14.1 ms | 670 ms | 47.7× | 16 |
| `Field1_n4` | `dask-native` | 42.9 ms | 827 ms | 19.3× | 18 |

The full local matrix extends this to 22 dates: `Field1_n22` runs **88 round-trips**,
fetches **25.5 MB**, and returns **46.5 kB** — **548× amplification**, the worst in the
benchmark.

### Conclusions

1. **Cost scales linearly with dates.** `time` chunk = 1 means one stored object per date,
   each costing an index fetch plus a range fetch. Four dates is 16 round-trips; 22 dates
   is 88.
2. **This is the worst cloud case in the benchmark** — 97× degradation, because 4 requests
   at ~190 ms each dwarf 8 ms of local work.
3. **The reader ranking inverts.** `numpy` is 3.8× faster locally but **1.3× slower** in
   the cloud (768 vs 585 ms). A single global reader setting cannot serve both.
4. **One layout change addresses it directly:** grouping several dates per chunk collapses
   88 round-trips toward ~22. This is the only structural change the baseline justifies on
   request-count grounds.

### What the improvement must beat

`Field1_n4` cloud at **670 ms** (`numpy`) / **827 ms** (`dask`); `Field1_n22` at
**88 round-trips**.

---

## 4. Workload 3 — Viewer (V1, V5)

*Can the map draw a screenful of tiles?*

Two tile sizes (256 px Leaflet default, 512 px high-DPI) and a sampled screen replay.

### 4.1 Single tiles

| Zoom | Store | Local 256 | Cloud 256 | Ratio | RT |
|---|---|---:|---:|---:|---:|
| z13 | cobertes | 350 ms | 1,210 ms | 3.5× | 144 |
| z13 | s2 | 113 ms | 888 ms | 7.9× | 12 |
| z13 | **orto** | **4,059 ms** | *not completed* | — | **1,800** |
| z16 | cobertes | 64 ms | 433 ms | 6.8× | 8 |
| z16 | s2 | 67 ms | 254 ms | 3.8× | 2 |
| z16 | orto | 181 ms | — | — | 40 |

### 4.2 Screens (sampled, 2 tiles)

| Case | Local | Cloud | Ratio |
|---|---:|---:|---:|
| cobertes z13 256 w1 | 578 ms | 2,418 ms | 4.2× |
| s2 z13 256 w1 | 164 ms | 905 ms | 5.5× |
| s2 z13 256 w4 | 177 ms | 742 ms | 4.2× |

### 4.3 Conclusions

1. **The ortho is not servable.** 1,800 round-trips for one z13 tile. No overview levels
   exist, so rio-tiler reprojects the whole extent to render one coarse tile. Locally 4.1 s;
   remotely it exceeded a 4-minute ceiling and the run was abandoned rather than reported.
   **This is a viewer blocker**, and the fix is a pyramid — not chunk tuning.
2. **Parallelism buys almost nothing.** cobertes cloud: 2,418 ms at 1 worker vs 1,972 ms
   at 4 — 1.2× for 4× the workers. The AI loader achieved 5.6× on the same network. The
   difference points at per-call connection state: the benchmark client sets
   `skip_instance_cache=True`, so requests may renegotiate instead of reusing a pool.
   **Test this before any layout work.**
3. **Tile size barely changes per-tile latency** but cuts request count ~4× for the same
   ground area (40 tiles at 256 px vs 12 at 512 px). Given requests dominate, 512 px is the
   better default for remote serving.
4. **z13 is the expensive zoom for cobertes** (144 RT) — the window straddles many shard
   objects. z16 needs 8.

### What the improvement must beat

s2 z13 tile at **888 ms** cloud / **113 ms** local; cobertes screen at **1,972 ms** cloud.
For the ortho the target is simply "completes".

---

## 5. Workload 4 — Raw I/O (I0–I3)

The full local matrix (772 measurements) characterises the stores themselves.

### 5.1 Amplification by store (I1, `numpy`)

| Store | Median | Max |
|---|---:|---:|
| cobertes | 0.1× | 3.9× |
| ndsm | 1.0× | 10.0× |
| orto | 4.2× | **56.9×** |
| s2 | 4.2× | 16.5× |

`cobertes` sits below 1× because its class raster compresses so well that fewer bytes come
back than the logical selection implies.

### 5.2 The sharding tax, measured

Identical pixel count, only the alignment differs:

| Store | Aligned | Shard-crossing | Ratio |
|---|---:|---:|---:|
| orto | 2 RT | 8 RT | 4.0× |
| s2 | 2 RT | 8 RT | 4.0× |
| ndsm | 2 RT | 8 RT | 4.0× |
| cobertes | 2 RT | 4 RT | 2.0× |

Every sharded read pays an index fetch plus a range fetch. Locally that is microseconds;
at 28 ms RTT it becomes the dominant term, which is why §1's correlation matters.

### 5.3 The reader axis locally

Across 64 I1 cases, `numpy` beat `dask-native` in **64/64**: median **4.3×**, range
2.2–10.6×. Dask spends ~15 ms building a task graph over wide chunk tuples.

**But this does not survive the network** — see §3 and §6.

---

## 6. Cross-cutting conclusions

1. **Optimise requests, not bytes.** corr(time, MB) = 0.07 makes compression tuning, chunk
   sizing on byte grounds, and codec changes poor investments. Judge every candidate on
   round-trip count first.
2. **Per-request cost is the binding constraint.** ~98 ms per request against a 28 ms RTT
   implies ~70 ms of overhead beyond the network. Before re-engineering storage, measure
   whether connection reuse removes it — that experiment could halve every number here.
3. **Reader choice is backend-dependent.** `numpy` wins locally by 4.3× and loses in the
   cloud for NDVI. guidance must be qualified by backend, and the library should not
   adopt a single global reader.
4. **Only two structural changes are justified:**
   - **Multi-date chunking for S2** — the only change that reduces *requests* (88 → ~22).
   - **Overview levels for the ortho** — the only change that makes it servable at all.
5. **Three of four workloads are viable after batching or with 512 px tiles.** The ortho is
   the exception and needs architectural work, not tuning.

---

## 7. Recommended next steps, in order

| # | Action | Why first | Expected |
|---|---|---|---|
| 1 | **Test connection reuse** — one `s3fs` instance across requests | If ~98 ms/request falls toward ~30 ms, every conclusion shifts | unknown; highest leverage |
| 2 | **Batch the RF extraction path** in the library | 39× measured, no storage change | 57 s → 1.4 s for 97 rows |
| 3 | **Build one S2 candidate with `time` chunk ≥ 4** | Only request-count win available from layout | 88 → ~22 RT; target <300 ms |
| 4 | **Add overview levels to the ortho** | Sole blocker for the viewer | completes; target z13 <500 ms |
| 5 | **Re-run cloud baseline with 5 repeats, no I0** | Current p95 is from 3 samples; I0 adds variance without information | tighter intervals |
| 6 | **Fix I2** before any concurrency claim | It selects one window per grid, so `block` and `random` are identical | — |

Each candidate should be recorded as its own hypothesis directory, e.g.
`runs/timechunk4-ndvi-cloud`, and compared against the baseline of the same workload.

---

## 8. Limits of this baseline

- **3 repeats.** Not enough for a meaningful p95.
- **One endpoint, one client, one network path.** RTT varied 27.8–28.3 ms across runs.
- **Ortho has no cloud datapoint.** The run did not complete within 4 minutes; excluded
  rather than fabricated.
- **V5 samples 2 tiles**, not a full 40-tile screen. A faithful replay takes minutes
  because of the ortho; the sampled version answers "does parallelism help" without the
  cost.
- **Connection reuse is deliberately disabled** in the benchmark client, so ~98 ms per
  request is an upper bound.
- **I2 is degenerate** — one window per grid, so `block` and `random` iterate the same
  request. Concurrency is therefore unmeasured; A2 and V5 are the only parallelism
  evidence.
- **`dask-storage` and `zarr-direct` were not measured remotely.** Only `numpy` and
  `dask-native` have cloud figures.

---

## Appendix — reproducing

```bash
# From the repository root

# local
set -a && . config/.env.example && set +a
for w in io viz ai ndvi; do
  PYTHONPATH=src .venv/bin/python -m geoaicubes.cli perf baseline \
      --backend local --workload $w
done

# cloud (config/.env holds GEOAICUBES_S3__*)
set -a && . config/.env && set +a
for w in io viz ai ndvi; do
  PYTHONPATH=src .venv/bin/python -m geoaicubes.cli perf baseline \
      --backend s3 --workload $w
done
```

Output lands in `runs/baseline-<workload>-<local|cloud>/`, containing `runs.csv`,
`summary.md`, `manifest.json` and `env.json`.

Check comparability before trusting a delta:

```bash
cut -d, -f2 runs/baseline-ndvi-local/runs.csv | sort -u
cut -d, -f2 runs/baseline-ndvi-cloud/runs.csv | sort -u
```
