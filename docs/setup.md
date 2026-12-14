# Set up a workstation

Use Python 3.12 or later and uv. Start in the repository root. The following commands use a POSIX shell. For the API and command line alone, omit `--extra notebooks`. The extra includes Jupyter and the scientific stack.

```bash
uv sync --locked --extra notebooks
test -f .env || cp config/.env.example .env
.venv/bin/geoaicubes --help
.venv/bin/jupyter lab notebooks
```

Keep the server in the foreground. In Jupyter select the project environment and check that the working directory is `notebooks/`. If imports fail, inspect `sys.executable` and `Path.cwd()`. A subsequent plain `uv sync` can remove optional packages. Use the environment executables throughout a notebook session. For U-Net follow [additional setup](ai.md) before launching Jupyter.

## Choose a storage context

| Consumer | Configuration source | Default location |
|---|---|---|
| Python and CLI from root | exported variables or root `.env` | `data/optimised` with the template |
| Local Compose | `config/.env.example` and Compose substitutions | host `data/` mounted at `/data` |
| Baseline vs optimised trees | same template — change `GEOAICUBES_LOCAL__ROOT` / `GEOAICUBES_S3__PREFIX` | `data/updated` or `data/optimised` |
| Cloud Compose and timing notebook | private `config/.env` | remote bucket |
| AI notebook | exported environment, overridden by `notebooks/.env` when present | local tree for publication |

For direct commands, export both `GEOAICUBES_LOCAL__ROOT` and `GEOAICUBES_S3__PREFIX` even for local use. The shared storage configuration requires a prefix. Relative local roots resolve under the project. Set `GEOAICUBES_DISCOVERY_MODE=filesystem` or `s3`. Restart the kernel or stack after changing credentials.

For S3 copy the template to `config/.env` only if absent. Replace the endpoint, region, TLS setting, bucket, prefix and credentials. Use the [cloud checks](deployment.md) before startup. Never commit the private files. Template MinIO values are for local development only.

Docker Compose v2 and Make are sufficient for the container stack. Native web development also requires Bun. For local builds budget space for the raw archive, normalised stores, overviews and temporary files. The [measured layout](optimised-zarr-build-report.md) used about 70 GB of base data. Copying across filesystems may duplicate that space.
