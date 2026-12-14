# Repeat an experiment

Choose the earliest stage for which you have inputs. The [results index](reports/README.md)
requires no runtime. To audit a saved run obtain its original directory. To
generate new measurements record the Git revision, data versions, package
versions, hardware, storage endpoint region and cache conditions. Keep credentials
out of the run archive.

| Starting point | First action | Success check |
|---|---|---|
| Original data | [Inspect and merge](data.md) | Four prepared stores with the expected axes and legends |
| Prepared data | Build the viewer tree below | Verified overview levels and visible map tiles |
| Both layouts | Run paired benchmarks | Same selection hashes within each pair |
| Trained weights | [Inference](ai.md#inference-on-2025) | Two complete categorical outputs on the label grid |
| Local Sentinel-2 and STAC | [NDVI comparison](interoperability.md#repeat-the-sentinel-2-analysis) | Local graph compared with Xarray on the same subset |

## Prepare a viewer tree

Use a fresh destination after [setup](setup.md). From the repository root:

```bash
export GEOAICUBES_LOCAL__ROOT=data/optimised
export GEOAICUBES_S3__PREFIX=optimised
export GEOAICUBES_OPTIMISED__ROOT=data/optimised
.venv/bin/geoaicubes optimise build --source data/updated --target data/optimised --all --levels 8,64
.venv/bin/geoaicubes optimise stats --all
.venv/bin/geoaicubes optimise geozarr --all
.venv/bin/geoaicubes optimise verify --levels 8,64
```

Check the [construction record](optimised-zarr-build-report.md) for expected
geometry. Base chunks may be hard-linked. Keep them immutable. For a visual
check use [comparison stacks](deployment.md#side-by-side-compare-stacks-updated-vs-optimised)
with the same layer, date, location and zoom. Stop them before recording timings.

## Measure both layouts

The [interactive notebook](../notebooks/03_performance.ipynb) illustrates read
patterns. The CLI produces the comparable rows. Use Bash from the root.
The loop below writes eight local runs. For S3 first replicate both trees to
matching prefixes and supply a trusted, shell-compatible `config/.env`.
The optional remote run can incur transfer and request charges.

```bash
measure_pair() (
    set -eu
    backend="$1"
    case "$backend" in
        local) set -a; . config/.env.example; set +a ;;
        s3) set -a; . config/.env; set +a ;;
        *) exit 2 ;;
    esac
    for tree in updated optimised; do
        export GEOAICUBES_LOCAL__ROOT="data/$tree"
        export GEOAICUBES_S3__PREFIX="$tree"
        for workload in io ai ndvi viz; do
            out="runs/repeat-$tree-$workload-$backend"
            if [ -e "$out" ]; then echo "Already exists: $out"; exit 1; fi
            .venv/bin/geoaicubes perf baseline --backend "$backend" \
                --workload "$workload" --hypothesis "$tree" --out "$out"
        done
    done
)
measure_pair local
# Optional after configuring cloud storage
# measure_pair s3
```

The root and prefix choose the data. The hypothesis only labels the run.
Named workloads select their own manifest mode and default to three repeats.
Keep each directory together with its `manifest.json`, `env.json`, `runs.csv`
and `summary.md`. A successful command alone does not establish complete coverage.

| Workload | What to compare | Historical manifest SHA prefix |
|---|---|---|
| io | Metadata, windows and derived reads by store and reader | `33a7c39624b4479c` |
| ai | Sentinel-2 point and chip access, fixed worker count | `b9ded5c226ef0100` |
| ndvi | Same Sentinel-2 field and valid dates | `33a7c39624b4479c` |
| viz | Single tile and viewport cases at the same zoom and concurrency | `b9ded5c226ef0100` |

## Check selections and coverage

Run this from the root after collecting local results. Change the backend to
`s3` for the remote pair. If a pair differs, compare its dates and window
coordinates before calculating ratios. A match within a pair can still differ
from a historical run if the underlying dates changed.

```python
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

backend = "local"
for workload in ("io", "ai", "ndvi", "viz"):
    hashes = set()
    for tree in ("updated", "optimised"):
        folder = Path(f"runs/repeat-{tree}-{workload}-{backend}")
        selection = json.loads((folder / "manifest.json").read_text())
        blob = json.dumps(selection, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(blob.encode()).hexdigest()[:16]
        hashes.add(digest)
        with (folder / "runs.csv").open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        if not rows or any(r["manifest_sha"] != digest for r in rows):
            raise ValueError(folder)
        print(folder, digest, Counter((r["store"], r["status"]) for r in rows))
    if len(hashes) != 1:
        raise ValueError(f"Unmatched selections for {workload}")
```

- Match store, scenario, case, reader, cache state and workers. Check missing
  cases and errors before comparing successful repeats. Use the same statistic
  on both sides. Speedup equals reference latency divided by optimised latency.
- Report absent or timed-out rows explicitly. The historical S3 orthophoto
  baseline lacked completed tile rows. Do not assign zero latency or infer an
  exact speedup. The corrected cloud AI reference is `baseline-v2-ai-cloud`.
- For a transfer estimate multiply measured wire bytes per request by the
  assumed number of uncached requests, then divide by 1,048,576 for MiB.
  Keep client PNG size, object-store bytes and billable request counts separate.
  Record rates and cache assumptions for any monetary estimate.
- Use the [benchmark guide](performance-benchmarks.md) to interpret counters
  and the [paired study](performance-optimised-report.md) for previous observations.
  Network latency, hardware and cache state affect wall-clock results.

## Recheck models and interoperability

For RF keep the split seed, class distribution and ordered features. For
U-Net retain the validation bounds, environment, training log and selected
checkpoint. Random sampling and GPU operations can change the best epoch.
Use the same weights to repeat inference. Compare [metrics](reports/ai.md)
only on matching data and splits.

For openEO preserve the Item, field bounds, date interval, graph and backend
selection. The [local graph](../notebooks/reports/interop_local_ndvi_graph.json),
[remote graph](../notebooks/reports/interop_cdse_ndvi_graph.json) and
[remote raster](../notebooks/reports/interop_cdse_ndvi.tif) are saved examples.
Copy these before rerunning if you need to retain the original files unchanged.
Compare local numerical agreement separately from remote product differences.
