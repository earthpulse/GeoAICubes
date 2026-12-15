# GeoAICubes

Explore ICGC orthophotos, Sentinel-2 imagery, surface heights and land cover as Xarray datasets. The same Zarr stores support a map viewer, tile API, storage benchmarks, land-cover classification and a STAC/openEO workflow.

**Start with the [six notebooks](notebooks/README.md)** for a hands-on tour. With prepared stores, go straight to [reading a cube](notebooks/02_data_access.ipynb). Without data, browse the [recorded results](docs/reports/README.md) and [static catalogue](catalog/).

| Goal | Start here |
|---|---|
| Set up a workstation | [Installation and configuration](docs/setup.md) |
| Prepare original stores | [Data guide](docs/data.md) |
| Integrate the library | [Python](docs/python.md) · [CLI](docs/cli.md) |
| Run a demonstration | [Deployment](docs/deployment.md) · [Viewer](docs/viewer.md) · [API](docs/api.md) |
| Repeat an experiment | [Reproduction guide](docs/reproducibility.md) |
| Navigate the implementation | [Architecture](docs/architecture.md) · [All guides](docs/README.md) |

## First session

From the repository root with Python 3.12+ and [uv](https://docs.astral.sh/uv/):

```bash
uv sync --locked --extra notebooks
cp config/.env.example config/.env   # required for make, Compose, and tests
uv run --no-sync geoaicubes --help
.venv/bin/jupyter lab notebooks
```

With local stores under `data/optimised/`, try this in a notebook:

```python
from geoaicubes import list_cubes, load_cube
from geoaicubes.config import StoreAccess

access = StoreAccess.filesystem("data/optimised")
stores = list_cubes(access=access)
print(stores)
if stores:
    with load_cube(stores[0], access=access) as cube:
        print(cube.sizes)
```

To explore the same stores with Docker Compose, create `config/.env` (see [setup](docs/setup.md)), then run `make up-d`. Check [health](http://localhost:8000/health), open the [viewer](http://localhost:5173) and select a layer and date. Run `make down` when finished. For a remote bucket use `make up-cloud-d` / `make down-cloud`.

## How the components fit together

```mermaid
flowchart TD
    A["Source Zarr"] --> B["Preparation scripts"]
    B --> C["Normalised stores"]
    C --> D["Optimised stores"]
    C --> E["Python library"]
    D --> E
    E --> F["Notebooks and CLI"]
    E --> G["API"]
    G --> H["Map viewer"]
    F --> I["Static STAC catalogue"]
    I --> G
```

The Python package lives in [src/geoaicubes](src/geoaicubes/), the web client in [apps/viewer](apps/viewer/) and deployment files in [deploy](deploy/). See [config](config/), [scripts](scripts/README.md) and [tests](tests/README.md) for environment templates, operational tools and checks.

Data, credentials, raw runs, predictions and trained weights are supplied separately. U-Net needs an [additional dependency](docs/ai.md). The example classifiers illustrate the processing chain. Assess their accuracy independently before using predictions for mapping decisions.