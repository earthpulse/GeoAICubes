# Set up a workstation

Use Python 3.12 or later and uv. Start in the repository root. The following commands use a POSIX shell. For the API and command line alone, omit `--extra notebooks`. The extra includes Jupyter and the scientific stack.

## Environment file (required)

Make, Docker Compose, pytest, and `make api` read **`config/.env`** (gitignored). The repository ships only a template:

```bash
cp config/.env.example config/.env
```

Edit `config/.env` for your storage mode (local disk vs remote S3), credentials, and API settings. Never commit `config/.env`. If it is missing, `make` exits with an error pointing at this copy step.

Optional: a root **`.env`** symlink or duplicate can satisfy `geoaicubes` when you run the CLI outside Make (`uv run geoaicubes …`), because the library also loads repo-root `.env` for some lookups. For one file, symlink `ln -s config/.env .env` or keep both in sync.

## Install and notebooks

```bash
uv sync --locked --extra notebooks
cp config/.env.example config/.env   # skip if you already created it
.venv/bin/geoaicubes --help
.venv/bin/jupyter lab notebooks
```

Keep the server in the foreground. In Jupyter select the project environment and check that the working directory is `notebooks/`. If imports fail, inspect `sys.executable` and `Path.cwd()`. A subsequent plain `uv sync` can remove optional packages. Use the environment executables throughout a notebook session. For U-Net follow [additional setup](ai.md) before launching Jupyter.

## Choose a storage context

| Consumer | Configuration source | Default location |
|---|---|---|
| Make, Compose, pytest, `make api` | **`config/.env`** | `data/optimised` with the template |
| Python / CLI without Make | exported vars or root `.env` | same keys as `config/.env` |
| Baseline vs optimised trees | edit `GEOAICUBES_LOCAL__ROOT` / `GEOAICUBES_S3__PREFIX` in `config/.env` | `data/updated` or `data/optimised` |
| Cloud Docker stack | `config/.env` with `GEOAICUBES_DISCOVERY_MODE=s3` | `make up-cloud-d` |
| AI notebook | exported environment, overridden by `notebooks/.env` when present | local tree for publication |

For direct commands, export both `GEOAICUBES_LOCAL__ROOT` and `GEOAICUBES_S3__PREFIX` even for local use. The shared storage configuration requires a prefix. Relative local roots resolve under the project. Set `GEOAICUBES_DISCOVERY_MODE=filesystem` or `s3`. Restart the kernel or stack after changing credentials.

For remote S3, set endpoint, region, TLS, bucket, prefix and credentials in `config/.env`. Use the [deployment guide](deployment.md) (`make up-cloud-d` vs `make up-d`). Template MinIO values in `.env.example` are for local development only.

Docker Compose v2 and Make are sufficient for the container stack. Native web development also requires Bun. For local builds budget space for the raw archive, normalised stores, overviews and temporary files. The [measured layout](optimised-zarr-build-report.md) used about 70 GB of base data. Copying across filesystems may duplicate that space.