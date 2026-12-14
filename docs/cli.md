# Command-line reference

Use the installed `.venv/bin/geoaicubes` from the root after [setup](setup.md). Append `--help` to a command for its arguments.

| Command after `geoaicubes` | Effect |
|---|---|
| `inventory-list` | Inspect configured stores |
| `inventory-export --help` | Check snapshot destination options before writing |
| `optimise list`, `optimise verify --levels 8,64` | Inspect and validate overview levels |
| `optimise build`, `optimise stats`, `optimise geozarr` | Write levels, statistics and metadata in the target tree |
| `perf env`, `perf workloads` | Inspect measurement environment and scenarios |
| `perf manifest --out runs/selection.json` | Generate a selection file from local data |
| `perf baseline --workload ai` | Measure model input reads and write a run directory |
| `perf compare` | Aggregate saved rows into Markdown |
| `stac inspect`, `stac validate` | Inspect a store or check catalogue documents |
| `stac build` | Generate static catalogue files |

Use [experiment recipes](reproducibility.md) for build order, comparison pairs and output locations. Run `make help` for the deployment shortcuts.
