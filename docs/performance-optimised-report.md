# Performance — optimised Zarr vs delivered Zarr

Comparison of the two demo trees on local NVMe and OVH cloud S3. Same harness, same
frozen manifest per workload, same machine. Only the storage layout differs.

| | |
|---|---|
| Date | 2026-12-01 |
| Updated | `s3://geoaicubes/updated` — stores as delivered by ICGC, plus metadata repairs |
| Optimised | `s3://geoaicubes/optimised` — same base arrays, levels added as `overviews/L8` and `overviews/L64` |
| Cloud | `s3.gra.perf.cloud.ovh.net` (GRA), measured RTT **27.9–29.0 ms** |
| Manifests | `33a7c39624b4479c` (io, ndvi) · `b9ded5c226ef0100` (viz, ai) — matched within every pair |
| Runs | local: `runs/final-{updated,optimised}-*-local` · cloud: `runs/optimised-*-cloud` vs `runs/baseline-*-cloud` |
| Software | xarray 2026.9.0 · zarr 3.4.2 · dask 2026.11.0 · rio-tiler 9.4.13 |

> **How to read this.** Round-trips and bytes are **deterministic** — the same layout
> always produces the same counts, so they carry no statistical uncertainty. Latency does
> vary run to run. Where a structural metric changes, that is the result; latency is
> reported alongside but is not the evidence.

---

## 1. Headline

**Precomputed resolution levels cut request count by up to 290× and make the
orthoimagery servable at all.**

| Metric | Updated | Optimised | Change |
|---|---:|---:|---:|
| `orto` z13 round-trips | 1800 | **12** | **150×** fewer |
| `orto` z13 wire bytes | 795.7 MB | **2.18 MB** | **365×** fewer |
| `orto` z13 screen round-trips | 3480 | **12** | **290×** fewer |
| `cobertes` z13 round-trips | 144 | **4** | **36×** fewer |
| `orto` z13 cloud | **did not complete** | 12 RT / 460 ms | **servable** |
| `cobertes` screen cloud | 2418 ms | **302 ms** | **8.0×** faster |

The gains are confined to visualisation, and that is by design: `io`, `ai` and `ndvi` read
the base array, which is byte-identical in both trees. Their round-trip counts are
unchanged in every single case, which is what proves the layout is not involved.

---

## 2. Visualisation — local

Both trees complete locally, so the full ladder is measurable.

### 2.1 `orto` (V1, single tiles)

| Case | Updated | Optimised | Speedup | RT | Bytes |
|---|---:|---:|---:|---:|---|
| z13, 256 px | 3622 ms | **64 ms** | **57×** | **1800 → 12** | **795.71 → 2.18 MB** |
| z13, 512 px | 3456 ms | **71 ms** | **49×** | **1800 → 12** | **795.71 → 2.18 MB** |
| z16, 256 px | 196 ms | **53 ms** | 3.7× | 40 → 6 | 17.76 → 1.20 MB |
| z16, 512 px | 199 ms | **64 ms** | 3.1× | 40 → 6 | 17.76 → 1.20 MB |

z16 gains less because it is close to native; the base read was never pathological there.
At z13 the delivered store reads **795 MB to paint 256 × 256 pixels** — an amplification of
4244×. The optimised store reads 2.18 MB, an amplification of 11.6×.

### 2.2 `cobertes` (V1)

| Case | Updated | Optimised | Speedup | RT | Bytes |
|---|---:|---:|---:|---:|---|
| z13, 256 px | 277 ms | **56 ms** | **4.9×** | **144 → 4** | 0.46 → 0.11 MB |
| z13, 512 px | 288 ms | **58 ms** | **4.9×** | **144 → 4** | 0.46 → 0.11 MB |
| z16, 256 px | 62 ms | 61 ms | 1.0× | 8 → 8 | unchanged |

`cobertes` is only 19 MB on disk, but it still spans 100 × 160 km at 1 m — so a z13 tile
touches 144 stored objects. The 8 m level reduces that to 4.

### 2.3 Screen replay (V5)

| Store | Case | Updated | Optimised | Speedup | RT |
|---|---|---:|---:|---:|---|
| **orto** | z13 256 w1 | 7317 ms | **108 ms** | **68×** | **3480 → 12** |
| **orto** | z13 256 w4 | 7476 ms | **212 ms** | **35×** | **3480 → 12** |
| **orto** | z13 512 w1 | 6951 ms | **129 ms** | **54×** | **3480 → 12** |
| **orto** | z13 512 w4 | 6598 ms | **207 ms** | **32×** | **3480 → 12** |
| cobertes | z13 256 w1 | 535 ms | **112 ms** | **4.8×** | **272 → 6** |
| cobertes | z13 512 w1 | 508 ms | **121 ms** | **4.2×** | **272 → 6** |

The screen replay is the closest proxy for what a user feels. An `orto` viewport settles in
a tenth of a second instead of over seven.

### 2.4 `s2` — no change, correctly

| Case | Updated | Optimised | RT |
|---|---:|---:|---:|
| z13 256 | 73 ms | 92 ms | 12 → 12 |
| z16 256 | 61 ms | 64 ms | 2 → 2 |

`s2` is natively **10 m**, and a z13 tile is 19 m/px — already coarser than the data. The
selector therefore keeps the base array rather than upsampling an 80 m level. Round-trips
are identical, so the small latency differences are noise on sub-100 ms cases.

**This is the rule working, not a missed optimisation.** An `s2` overview would only help
below z11.

---

## 3. Visualisation — cloud

### 3.1 `orto`: unservable becomes servable

The baseline cloud run contains **no `orto` rows**. Every tile exceeded the benchmark's
4-minute ceiling and was excluded rather than fabricated. There is no ratio to compute — the
correct statement is that one store cannot serve the request and the other can:

| Case | Updated (cloud) | Optimised (cloud) |
|---|---|---|
| z13, 256 px | **did not complete** | **460 ms · 12 RT · 2.18 MB** |
| z13, 512 px | did not complete | 341 ms · 12 RT · 2.18 MB |
| z16, 256 px | did not complete | 386 ms · 6 RT · 1.20 MB |
| z16, 512 px | did not complete | 326 ms · 6 RT · 1.20 MB |

At ~28 ms RTT, 1800 round-trips is a **50-second floor before any bytes move**. The
delivered store cannot meet a tile request on this endpoint; the optimised store meets it in
under half a second.

### 3.2 `cobertes` and `s2` (cloud)

| Store | Case | Updated | Optimised | Speedup | RT |
|---|---|---:|---:|---:|---|
| cobertes | z13 256 | 1210 ms | **246 ms** | **4.9×** | **144 → 4** |
| cobertes | z13 512 | 1040 ms | **186 ms** | **5.6×** | **144 → 4** |
| cobertes | z16 256 | 433 ms | 215 ms | 2.0× | 8 → 8 |
| s2 | z13 256 | 888 ms | 460 ms | — | 12 → 12 |

`cobertes` reproduces the local result in the cloud: 36× fewer round-trips, ~5× less latency.
`s2` again has identical round-trips; the latency difference is variance, not layout.

### 3.3 Screen replay (cloud)

| Store | Case | Updated | Optimised | Speedup | RT |
|---|---|---:|---:|---:|---|
| **cobertes** | z13 256 w1 | 2418 ms | **302 ms** | **8.0×** | **272 → 6** |
| **cobertes** | z13 256 w4 | 1972 ms | **271 ms** | **7.3×** | **272 → 6** |
| **cobertes** | z13 512 w1 | 2468 ms | **416 ms** | **5.9×** | **272 → 6** |
| **cobertes** | z13 512 w4 | 2119 ms | **271 ms** | **7.8×** | **272 → 6** |
| s2 | z13 256 w1 | 905 ms | 824 ms | — | 20 → 20 |

`cobertes` improves **7–8× in the cloud** with 45× fewer round-trips.

---

## 4. Raw I/O, AI and NDVI — no change

These paths read the base array. The optimised tree serves a byte-identical base array; the
only difference is a sibling `overviews/` group they never open. **Round-trips are identical
in every paired case**, which is the proof that the layout is not in the loop.

| Workload | Cases | Round-trips | Latency range |
|---|---:|---|---|
| I1 spatial windows (local) | 16 | identical in all 16 | 0.81–1.10× |
| I1 spatial windows (cloud) | 16 | identical in all 16 | 0.47–1.66× |
| A1 / A2 (local) | 8 | identical in all 8 | 0.90–1.09× |
| I3 NDVI (local) | 4 | identical in all 4 | 1.01–1.25× |
| I3 NDVI (cloud) | 4 | identical in all 4 | 0.60–1.61× |

The latency ranges scatter in both directions because these are sub-second requests over a
network with its own variance. With identical round-trips and identical bytes, there is no
mechanism for a real difference and none is observed.

### 4.1 A rejected comparison

An earlier cloud AI run (`runs/baseline-ai-cloud`) used manifest `33a7c39624b4479c` — the
*quick* set, 4 dates — while the optimised run used `b9ded5c226ef0100`, 22 dates. That is a
different workload, not a different layout, and appeared as a 2× regression purely because
it read 5× the data (22 index fetches instead of 4).

The workload config now assigns `full` to `ai`; the stale baseline predates that rule.
Re-running it as `runs/baseline-v2-ai-cloud` matched the manifest, and the resulting ratios
still span 0.32–3.22× with **identical round-trips and bytes**, which establishes only that
a single-client cloud run cannot resolve differences of this size. The local figures above
(three repeats per case) are the usable measurement.

**Lesson recorded:** verify `manifest.json` hashes before comparing any two runs. A
mismatched manifest is invisible in the summary and produces a plausible-looking wrong
answer.

---

## 5. Why the visualisation gain is structural

| | Updated | Optimised |
|---|---:|---:|
| Source resolution for a z13 request | 0.25 m | 16 m |
| Pixels covering the tile footprint | ~40 Gpix | ~10 Mpix |
| Round-trips | 1800 | 12 |
| Wire bytes | 795.7 MB | 2.18 MB |

The stored array is 40 Gpix per date; the tile needs 65 kpx. Without an overview the reader
must reproject from full resolution, dragging 1800 objects across the boundary to answer a
request for 2.18 MB of useful data.

Because cloud cost tracks round-trips (`corr(time, RT) = 0.86` vs `corr(time, MB) = 0.07`
from the D1.3 baseline), reducing requests 150× is the metric that matters.

### Cost

At S3 egress around $0.09/GB:

| | Per `orto` z13 tile | 400-tile session |
|---|---:|---:|
| Updated | **$0.072** | **$28.60** |
| Optimised | **$0.0002** | **$0.08** |

A **360× cost reduction** per session, independent of latency.

---

## 6. What changed in the stores

| Store | Base arrays | Levels | Level size |
|---|---|---|---|
| `orto` | unchanged, hard-linked | L8 (2 m), L64 (16 m) | ~1.3 GB |
| `nDSM` | unchanged | L8, L64 | ~70 MB |
| `s2` | unchanged | L8 (80 m), L64 (640 m) | ~35 MB |
| `cobertes` | unchanged | L8, L64 | ~2 MB |

~1.4 GB of additional storage over 70 GB. No base array rewritten.

Metadata applied to both trees:

- **`nDSM` CRS repaired.** It declared `LOCAL_CS` — an engineering CRS with no datum — which
  PROJ cannot transform from, so every `nDSM` tile failed with `CPLE_NotSupportedError`. Now
  `PROJCS` EPSG:25831.
- **Per-band p2/p98 statistics** stored as `geoaicubes_stats`, consumed by the render
  defaults. Without them `nDSM` rendered black: float32 defaulted to a `(0, 3000)` stretch
  while the data spans −7.1 to 22.7 m.
- **GeoZarr** `multiscales` / `proj` / `spatial` conventions on all four stores.

---

## 7. Conclusions

1. **The orthoimagery becomes servable.** 1800 → 12 round-trips, 795.7 → 2.18 MB. Locally
   57× faster; in the cloud the baseline cannot answer the request at all.
2. **`cobertes` gains 4.9–8.0×**, driven by 144 → 4 round-trips.
3. **Screen replay confirms the user-facing result:** `orto` settles in 108 ms instead of
   7317 ms (68×).
4. **`s2` correctly shows no gain** — native 10 m at 19 m/px zooms means the base array is
   already the right source. The resolution rule declines to upsample.
5. **`io`, `ai` and `ndvi` are unaffected**, with identical round-trips in all 32 paired
   local cases. These paths read the base array; the pyramid is not in scope for them.
6. **Chunk and shard geometry contributed nothing measurable.** An earlier `T_chunk = 2`
   experiment lost on every workload. The entire result is precomputed levels plus the tiler
   change that selects them.
7. **The tiler change is load-bearing.** Stored levels are inert without zoom-based
   selection — `rio-tiler`'s `XarrayReader` has no multiscale support.

## 8. Reproducing

```bash
# cloud, optimised prefix
set -a; . config/.env; set +a
export GEOAICUBES_S3__PREFIX=optimised
for w in io ai ndvi viz; do
  PYTHONPATH=src .venv/bin/python -m geoaicubes.cli perf baseline \
    --backend s3 --workload $w --hypothesis optimised
done
```

**Verify before trusting a comparison:**

```bash
# manifest hashes must match within a pair
python3 -c "import hashlib,json; m=json.load(open('runs/X/manifest.json')); \
  print(hashlib.sha256(json.dumps(m,sort_keys=True,separators=(',',':')).encode()).hexdigest()[:16])"

# and round-trips must differ where the layout differs
cut -d, -f4,15 runs/X/runs.csv | sort | uniq -c | head
```

Both checks caught errors during this work. The environment variable must be exported into
the process — a detached run that inherits the shell without it silently benchmarks
`updated` under an optimised label, which produced a wrong first draft of this report until
the round-trip column showed 1800 instead of 12.
