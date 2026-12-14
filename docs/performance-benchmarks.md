# benchmarks — commands and how to read the results

Performance measurement for the GeoAICubes demo stores. Scenario definitions live in `src/geoaicubes/perf/scenarios/`.

Everything runs through `src/geoaicubes/perf/`. Runs are written to `runs/`, which is
gitignored — copy the artefacts you want to keep.

**Results for the current baseline:** see
[performance-report.md](performance-report.md) — four workloads (io, viz, ai, ndvi),
local vs cloud, 2026-11-30. That document reports findings; this one explains the tooling.

---

## 1. Setup

The CLI reads storage settings from the environment, so source the template first:

```bash
# From the repository root
set -a && . config/.env.example && set +a
export GEOAICUBES_LOCAL__ROOT=data/updated  # reference tree
```

Check the library can see the data and record what it is measuring:

```bash
uv run geoaicubes perf env
```

That prints JSON: git commit, package versions, CPU count, storage device, and RTT
(`null` for local runs, since there is no network hop). Nothing secret is included —
bucket and endpoint names only, never keys.

If `uv run` fails with a read-only `.venv` error in a sandboxed shell, call the module
directly:

```bash
PYTHONPATH=src .venv/bin/python -m geoaicubes.cli perf env
```

---

## 2. Running a baseline

Two presets. `quick` is the default and finishes in about 3 seconds.

```bash
# 84 measurements, ~3 s
uv run geoaicubes perf baseline

# same, with an explicit output directory
uv run geoaicubes perf baseline --preset quick --out runs/baseline-local

# 772 measurements, the full window matrix
uv run geoaicubes perf baseline --preset full --out runs/baseline-local-full
```

`quick` = one aligned 256² window per grid, one orto shard-crossing window for contrast,
one field, 4 dates, 3 repeats. `full` = every window kind × every size × 5 repeats.

### Narrowing the scope

```bash
# one store, one scenario, one reader
uv run geoaicubes perf baseline --stores s2 --scenarios I1 --readers numpy

# add the concurrency sweep (I2)
uv run geoaicubes perf baseline --preset full --scenarios I2

# cold page cache instead of warm (posix_fadvise; no root needed)
uv run geoaicubes perf baseline --cache cold

# more repeats for tighter medians
uv run geoaicubes perf baseline --repeats 10
```

`--stores` accepts `orto`, `s2`, `ndsm`, `cobertes`.
`--readers` accepts `numpy`, `dask-native`, `dask-storage`, `zarr-direct`.
`--scenarios` accepts `I0`, `I1`, `I2`, `I3`.

### Running against the bucket

The bucket run is the same benchmark with different storage: same stores, same
selections, same manifest hash. Only the backend changes.

```bash
# config/.env holds the GEOAICUBES_S3__* values (gitignored)
set -a && . config/.env && set +a
PYTHONPATH=src .venv/bin/python -m geoaicubes.cli perf baseline --backend s3 \
    --stores s2 --scenarios I1,I3 --readers numpy --out runs/cloud-s2
```

Or `make perf-baseline-s3` (it sources `config/.env`, and fails loudly if the file is
missing).

Start with one store and one reader; a full four-reader cloud sweep multiplies the
request count by four. Verify `rtt_ms` in `env.json` before believing the `floor ms`
column.

### Makefile shortcuts

```bash
make perf-env               # environment record
make perf-manifest          # write config/benchmarks/manifest-v1.json
make perf-baseline-local    # quick preset
make perf-baseline-full     # full preset
make perf-baseline-s3       # against the configured S3 endpoint
make perf-compare           # rebuild the markdown report from two runs
```

---

## 3. Workloads and run naming

Each named workload answers one question about the demo stack, and each is
measured identically against local disk and the object store.

```bash
uv run geoaicubes perf workloads   # list them
```

| Workload | Scenarios | Question |
|---|---|---|
| `io` | I0 I1 I2 I3 | raw read/process behaviour |
| `viz` | V1 V5 | can the viewer draw a screenful of tiles |
| `ai` | A1 A2 | can the storage feed an RF table and a U-Net loader |
| `ndvi` | I3 | field time series across dates |

### Directory naming

```
runs/<hypothesis>-<workload>-<local|cloud>/
```

`<hypothesis>` labels the storage variant under test. `baseline` means the
unmodified stores. A candidate — a different chunk shape, a reordered reader —
gets its own name, so experiments never overwrite each other:

```
runs/baseline-io-local/
runs/baseline-io-cloud/
runs/baseline-viz-local/
runs/baseline-viz-cloud/
runs/baseline-ai-local/
runs/baseline-ai-cloud/
runs/baseline-ndvi-local/
runs/baseline-ndvi-cloud/
runs/timechunk4-ai-cloud/          # a candidate hypothesis
```

The backend label is always `local` or `cloud`, not the endpoint name, so a
directory reads the same whatever bucket a hypothesis was tested against. The
endpoint, region and bucket are recorded in `env.json` inside the run.

```bash
uv run geoaicubes perf baseline --workload ai                      # -> baseline-ai-local
uv run geoaicubes perf baseline --workload ai --backend s3         # -> baseline-ai-cloud
uv run geoaicubes perf baseline --workload ai --hypothesis timechunk4 --backend s3
```

## 4. What lands on disk

Each run writes a directory:

| File | Contents |
|---|---|
| `runs.csv` | One row per measurement, 21 columns (see §4) |
| `summary.md` | Markdown tables, already aggregated |
| `manifest.json` | The exact frozen selection set |
| `env.json` | Commit, versions, device, RTT |

The **manifest hash** ties them together: it appears in the start log line, in
`env.json`, and in every CSV row. Two runs are only comparable if the hash matches.

---

## 5. Reading `runs.csv`

One row per repeat. Columns:

| Column | Meaning |
|---|---|
| `run_id` | Timestamped run identifier |
| `manifest_sha` | Hash of the frozen selection set |
| `scenario` | `I0`, `I1`, `I2` or `I3` |
| `case_id` | e.g. `aligned_single_256`, `shard_cross_rgb_1024`, `Field1_n22` |
| `store` | `orto`, `s2`, `ndsm`, `cobertes` |
| `reader_id` | Which reader strategy (see §5) |
| `cache` | `warm`, or `cold(fadvise)` when the page cache was dropped |
| `elapsed_ms` | Wall time for this repeat |
| `useful_bytes` | Logical bytes requested — what you asked for |
| `wire_bytes` | Bytes actually fetched from the store |
| `roundtrips` | Store-level fetches. **This is what dominates cloud latency** |
| `index_fetches` | Subset of roundtrips: shard-index reads |
| `range_fetches` | Subset of roundtrips: partial-range reads |
| `peak_rss_mb` | Cumulative process peak (only ever grows) |
| `peak_rss_delta_mb` | RSS added by *this* case — use this one |
| `status` | `ok` or `error` |
| `result_hash` | Hash of the returned array; equal hashes = identical results |

### The three derived quantities that matter

**Amplification** = `wire_bytes / useful_bytes`. How many bytes you paid for per byte
you wanted.

```
< 1x    compression is winning (typical for coarse categorical rasters)
~ 1x    honest
> 5x    you are decoding neighbours you did not ask for
```

**Latency floor** = `roundtrips × RTT`. Arithmetic, not a measurement. On OVH `gra`
(RTT ≈ 28.6 ms) a case with 88 round-trips cannot finish faster than ~2.5 s however
small the payload.

**Useful throughput** = `useful_bytes / elapsed`. Reported in MiB/s in `summary.md`.

### Quick recipes

```bash
# median latency by store, scenario and reader
.venv/bin/python - <<'EOF'
import csv, collections, statistics as st
rows = list(csv.DictReader(open("runs/baseline-local-full/runs.csv")))
g = collections.defaultdict(list)
for r in rows:
    if r["status"] == "ok":
        g[(r["store"], r["scenario"], r["reader_id"])].append(float(r["elapsed_ms"]))
for k, v in sorted(g.items()):
    print(f"{k[0]:9s} {k[1]:3s} {k[2]:13s} median {st.median(v):7.2f} ms  n={len(v)}")
EOF
```

```bash
# reader speed-up, matched on the same store + case
.venv/bin/python - <<'EOF'
import csv, collections, statistics as st
rows = [r for r in csv.DictReader(open("runs/baseline-local-full/runs.csv")) if r["scenario"] == "I1"]
g = collections.defaultdict(lambda: collections.defaultdict(list))
for r in rows:
    g[(r["store"], r["case_id"])][r["reader_id"]].append(float(r["elapsed_ms"]))
for (store, case), v in sorted(g.items()):
    if {"numpy", "dask-native"} <= v.keys():
        n, d = st.median(v["numpy"]), st.median(v["dask-native"])
        print(f"{store:9s} {case:28s} numpy {n:6.1f} ms  dask {d:6.1f} ms  = {d/n:.1f}x")
EOF
```

```bash
# round-trip cost: aligned vs shard-crossing, same pixel count
.venv/bin/python - <<'EOF'
import csv
rows = [r for r in csv.DictReader(open("runs/baseline-local-full/runs.csv"))
        if r["scenario"] == "I1" and r["reader_id"] == "numpy" and "single" in r["case_id"]]
for r in rows:
    print(f"{r['store']:9s} {r['case_id']:30s} RT={r['roundtrips']:>3s}  wire={int(r['wire_bytes'])/1e3:8.1f} kB")
EOF
```

---

## 6. Reading the live log

Numbers stream as each case completes:

```
baseline start run=... preset=quick stores=4 readers=2 windows=4 dates=4 repeats=3 manifest=33a7c39624b4479c
[3/8] store store=s2 reader=numpy grid=s2
  I1/aligned_single_256 | s2 | reader=numpy | 4.6 ms | useful=128.0 kB | wire=549.7 kB | RT=2 | idx=1 | amp=4.3x | rss+=2 MB
baseline done rows=84 seconds=2.0 out=runs/baseline-local
```

| Field | Meaning |
|---|---|
| `[3/8] store` | Progress: 4 stores × 2 readers = 8 units |
| `I1/aligned_single_256` | Scenario and case |
| `useful=` / `wire=` | Logical vs actually fetched |
| `RT=` | Round-trips |
| `idx=` | Of those, shard-index reads |
| `amp=` | Amplification. Shown as `n/a` below 1 kB useful — a 1-byte probe against a whole-chunk decode gives meaningless ratios |
| `rss+=` | Memory added by this case |

---

## 7. Reader strategies

Storage layout and reader configuration are **independent axes**, and they do not rank
the same way for every workload.

| Reader | `chunks=` | Behaviour |
|---|---|---|
| `numpy` | `None` | Dense in-memory array. Fastest for small windowed reads |
| `dask-native` | `{}` | What `xr.open_zarr` does by default today |
| `dask-storage` | inner chunk | Dask aligned to the decode unit, not the stored object |
| `zarr-direct` | — | zarr only; no xarray, no Dask. The I/O floor |

**Never average latency across readers.** On the local full baseline `numpy` was faster
than `dask-native` in 64/64 I1 cases (median **4.3×**, range 2.2–10.6×). But through the
viewer tile path the ordering *inverts*: orto z13 is ~3.4 s with Dask and ~56 s with
numpy, because a dense array forces materialising the clipped extent. Pick per workload,
and always report which reader produced a number.

---

## 8. Comparing two runs

```bash
uv run geoaicubes perf compare runs/baseline-local runs/baseline-s3
```

Rewrites `notebooks/REPORT_PERF.md` from both runs' `runs.csv`. The `floor ms` column
populates only when `env.json` has an `rtt_ms`, i.e. for the S3 run.

Check comparability before trusting a delta:

```bash
grep -o '"rtt_ms": [^,]*' runs/*/env.json
cut -d, -f2 runs/*/runs.csv | sort -u    # manifest hashes
cut -d, -f1 runs/*/runs.csv | sort -u    # run ids
```

Mismatched manifest hashes mean the selections differ and the comparison is invalid.

---

## 9. Known limitations

Recorded here so results are not over-read:

- **I2 is degenerate.** It selects windows by `kind == "aligned" and size == 256`, and the
  manifest holds only one such window per grid. `block` and `random` therefore iterate the
  same single request, and the 4-worker numbers measure thread overhead, not concurrency.
  Treat I2 as unimplemented.
- **`dask-native` does not chunk to storage for orto.** xarray rounds `chunks={}` up to the
  shard (4096), not the inner chunk (512), so each Dask task pulls a ~60 MB object. This is
  a property of the reader, not a bug in the harness — but it inflates every `dask-native`
  number on orto.
- **`peak_rss_mb` is cumulative.** Use `peak_rss_delta_mb` for per-case memory.
- **Cache state is `warm` or `cold(fadvise)`.** `drop_caches` needs root and is
  unavailable, so cold runs evict via `POSIX_FADV_DONTNEED` on the store's files. Label it
  as such; it is not a clean room.
- **Cloud numbers are single-endpoint, warm.** All remote measurements are against
  `s3.gra.perf.cloud.ovh.net`, from one client. RTT varied 27.8–28.3 ms across the
  baseline runs; read `rtt_ms` from each `env.json`.
- **`zarr-direct` and `dask-storage` are unmeasured remotely.** Only `numpy` and
  `dask-native` have cloud figures.
- **The ortho has no cloud viewer datapoint.** A z13 tile needs 1,800 round-trips there;
  the run did not finish inside a 4-minute ceiling. Viewer cloud runs cover `cobertes`
  and `s2` only.
- **Viewer tiles have a per-tile timeout** (`TILE_TIMEOUT_S`). A slow tile is recorded as
  `status=timeout` rather than hanging the run — the timeout itself is the measurement.
- **`make check` is red** on three pre-existing `E501`s in `src/geoaicubes/config.py`
  (lines 171, 193, 199), unrelated to this work.
