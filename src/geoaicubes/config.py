"""Storage and demo path settings."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DiscoveryMode = Literal["filesystem", "s3"]


class StorageConfigError(RuntimeError):
    """Missing storage environment — create ``config/.env`` from ``config/.env.example``."""


def project_root() -> Path:
    """Repo root (directory containing pyproject.toml)."""
    here = Path(__file__).resolve().parent
    for parent in (here, *here.parents):
        if (parent / "pyproject.toml").is_file():
            return parent
    return Path.cwd()


def _coerce_path(v: object) -> Path:
    if isinstance(v, Path):
        return v
    return Path(str(v))


def _resolve_under_project(root: Path) -> Path:
    if not root.is_absolute():
        root = project_root() / root
    return root.resolve()


_LOCAL_ROOT_ENV_KEYS = ("GEOAICUBES_LOCAL__ROOT", "GEOAICUBES_STORAGE__LOCAL_ROOT")
_S3_PREFIX_ENV_KEYS = ("GEOAICUBES_S3__PREFIX", "GEOAICUBES_STORAGE__PREFIX")


def lookup_env(key: str) -> str | None:
    """Environment variable, else repo ``.env`` (no defaults)."""
    raw = os.environ.get(key) or _dotenv_lookup(key)
    return str(raw).strip() if raw else None


def _dotenv_lookup(*keys: str) -> str | None:
    env_path = project_root() / ".env"
    if not env_path.is_file():
        return None
    try:
        from dotenv import dotenv_values
    except ImportError:
        return None
    vals = dotenv_values(env_path)
    for key in keys:
        raw = vals.get(key)
        if raw:
            return str(raw)
    return None


def _require_non_empty_env(*keys: str, purpose: str) -> str:
    for key in keys:
        raw = os.environ.get(key) or _dotenv_lookup(key)
        if raw and str(raw).strip():
            return str(raw).strip()
    listed = ", ".join(keys)
    msg = (
        f"Storage not configured: set {listed} in the environment or `config/.env` "
        f"({purpose}). Copy config/.env.example to config/.env."
    )
    raise StorageConfigError(msg)


def _resolve_local_root_from_env() -> Path:
    raw = _require_non_empty_env(
        *_LOCAL_ROOT_ENV_KEYS,
        purpose="on-disk Zarr root (filesystem discovery)",
    )
    return _coerce_path(raw)


class LocalDataSettings(BaseModel):
    """On-disk Zarr tree — always constructed with an explicit ``root`` path."""

    root: Path

    @field_validator("root", mode="before")
    @classmethod
    def _coerce_root(cls, v: object) -> Path:
        return _coerce_path(v)

    @classmethod
    def at(cls, root: Path | str) -> LocalDataSettings:
        """Explicit Zarr parent directory (notebooks, scripts)."""
        return cls(root=root)

    def local_zarr_root(self) -> Path:
        """Absolute host path to the Zarr tree."""
        return _resolve_under_project(self.root)

    def store_host_path(self, store_id: str) -> str:
        """Repo-relative path for inventory ``path`` in filesystem mode."""
        return f"{self.root.as_posix().rstrip('/')}/{store_id}/"

    def store_path(self, store_id: str) -> Path:
        return self.local_zarr_root() / store_id


class S3Settings(BaseSettings):
    """MinIO / S3 layout shared by inventory, TiTiler, and GDAL readers."""

    model_config = SettingsConfigDict(
        env_prefix="GEOAICUBES_S3__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    endpoint_url: str = Field(default="http://localhost:9000")
    bucket: str = Field(default="data")
    prefix: str = Field(default="")
    access_key_id: str = Field(default="")
    secret_access_key: str = Field(default="")
    region: str = Field(default="us-east-1")
    use_ssl: bool = Field(default=False)

    @field_validator("access_key_id", mode="before")
    @classmethod
    def _default_access_key(cls, v: object) -> str:
        if v:
            return str(v)
        return os.environ.get("MINIO_ROOT_USER", "geoaicubes")

    @field_validator("secret_access_key", mode="before")
    @classmethod
    def _default_secret(cls, v: object) -> str:
        if v:
            return str(v)
        return os.environ.get("MINIO_ROOT_PASSWORD", "geoaicubes-dev-only")

    @field_validator("prefix", mode="after")
    @classmethod
    def _strip_prefix(cls, v: str) -> str:
        return v.strip("/")

    @field_validator("endpoint_url", mode="after")
    @classmethod
    def _normalise_endpoint(cls, v: str) -> str:
        """Tolerate `https:/host` and bare hosts; never leave a bad scheme."""
        raw = v.strip()
        if not raw:
            return raw
        if raw.startswith(("http://", "https://")):
            return raw
        cleaned = raw.replace("https:/", "https://").replace("http:/", "http://")
        if cleaned.startswith(("http://", "https://")):
            return cleaned
        return f"https://{raw.lstrip('/')}"

    @field_validator("use_ssl", mode="after")
    @classmethod
    def _ssl_matches_scheme(cls, v: bool) -> bool:
        return v

    def store_s3_uri(self, store_id: str) -> str:
        """Canonical s3:// URI (Compose + TiTiler query ?url=)."""
        return f"s3://{self.bucket}/{self.prefix}/{store_id}/"

    def listing_prefix(self) -> str:
        """``bucket/prefix/`` path for s3fs discovery."""
        return f"{self.bucket}/{self.prefix}/"


@dataclass(frozen=True, slots=True)
class StoreAccess:
    """How the library lists and opens Zarr stores (local disk vs object store)."""

    mode: DiscoveryMode
    local: LocalDataSettings | None
    s3: S3Settings

    @classmethod
    def filesystem(
        cls, local_root: Path | str, s3: S3Settings | None = None
    ) -> StoreAccess:
        return cls(
            mode="filesystem",
            local=LocalDataSettings.at(local_root),
            s3=s3 or get_s3_settings(),
        )

    @classmethod
    def object_store(cls, s3: S3Settings | None = None) -> StoreAccess:
        return cls(mode="s3", local=None, s3=s3 or get_s3_settings())

    def store_s3_uri(self, store_id: str) -> str:
        return self.s3.store_s3_uri(store_id)

    def store_open_target(self, store_id: str) -> str | Path:
        if self.mode == "s3":
            return self.s3.store_s3_uri(store_id)
        assert self.local is not None
        return self.local.store_path(store_id)


def get_local_data_settings(root: Path | str) -> LocalDataSettings:
    """On-disk Zarr root — ``root`` is required.

    Use ``load_local_data_from_env()`` for API/Compose defaults.
    """
    return LocalDataSettings.at(root)


# Default output tree for optimised stores (overviews, rebuilt layouts). Kept under
# the repo so a run is reproducible, and separate from the read-only source tree so an
# optimisation can never damage the delivered data.
DEFAULT_OPTIMISED_SUBDIR = "data/optimised"


def optimised_root_from_env() -> Path:
    """Where ``geoaicubes optimise`` writes.

    ``GEOAICUBES_OPTIMISED__ROOT`` overrides; the default is ``data/optimised``.
    Always separate from ``GEOAICUBES_LOCAL__ROOT`` so the source stays read-only.
    """
    raw = lookup_env("GEOAICUBES_OPTIMISED__ROOT") or DEFAULT_OPTIMISED_SUBDIR
    return _resolve_under_project(_coerce_path(raw))


def source_root_from_env() -> Path:
    """Where optimise reads from: the delivered tree, never the optimised one.

    Independent of ``GEOAICUBES_LOCAL__ROOT``, which may point at ``data/optimised``
    for the API and Compose stacks.
    """
    raw = (
        lookup_env("GEOAICUBES_SOURCE__ROOT")
        or lookup_env("GEOAICUBES_STORAGE__LOCAL_ROOT")
        or "data/updated"
    )
    return _resolve_under_project(_coerce_path(raw))


@lru_cache(maxsize=1)
def load_local_data_from_env() -> LocalDataSettings:
    """API / Compose root from ``GEOAICUBES_LOCAL__ROOT``.

    The legacy ``GEOAICUBES_STORAGE__LOCAL_ROOT`` key is also accepted.
    """
    return LocalDataSettings.at(_resolve_local_root_from_env())


_LEGACY_S3_KEYS: tuple[tuple[str, str], ...] = (
    ("endpoint_url", "GEOAICUBES_STORAGE__ENDPOINT_URL"),
    ("bucket", "GEOAICUBES_STORAGE__BUCKET"),
    ("prefix", "GEOAICUBES_STORAGE__PREFIX"),
    ("access_key_id", "GEOAICUBES_STORAGE__ACCESS_KEY_ID"),
    ("secret_access_key", "GEOAICUBES_STORAGE__SECRET_ACCESS_KEY"),
    ("region", "GEOAICUBES_STORAGE__REGION"),
    ("use_ssl", "GEOAICUBES_STORAGE__USE_SSL"),
)


@lru_cache(maxsize=1)
def get_s3_settings() -> S3Settings:
    cfg = S3Settings()
    updates: dict[str, object] = {}
    for field, env_key in _LEGACY_S3_KEYS:
        if os.environ.get(f"GEOAICUBES_S3__{field.upper()}", ""):
            continue
        legacy = os.environ.get(env_key) or _dotenv_lookup(env_key)
        if legacy is not None and legacy != "":
            if field == "use_ssl":
                updates[field] = legacy.strip().lower() in ("1", "true", "yes")
            else:
                updates[field] = legacy
    if updates:
        cfg = cfg.model_copy(update=updates)
    if not cfg.prefix.strip():
        raw = _require_non_empty_env(
            *_S3_PREFIX_ENV_KEYS,
            purpose="S3 object key prefix for Zarr URIs and discovery",
        )
        cfg = cfg.model_copy(update={"prefix": raw.strip("/")})
    return cfg


def _env_first(*keys: str, default: str = "") -> str:
    for key in keys:
        val = os.environ.get(key) or _dotenv_lookup(key)
        if val is not None and val != "":
            return val
    return default


def _discovery_mode_from_env() -> DiscoveryMode:
    raw = (
        _env_first(
            "GEOAICUBES_DISCOVERY_MODE",
            "GEOAICUBES_STORAGE__DISCOVERY_MODE",
            default="filesystem",
        )
        .strip()
        .lower()
    )
    if raw not in ("filesystem", "s3"):
        msg = f"Invalid GEOAICUBES_DISCOVERY_MODE: {raw!r}"
        raise ValueError(msg)
    return raw  # type: ignore[return-value]


DEFAULT_STAC_SUBDIR = "catalog"
DEFAULT_STAC_ROUTE = "/api/v1/stac"
#: Where the API serves the Zarr tree read-only, so assets have an HTTP URL.
DATA_MOUNT_PATH = "/data"


def stac_root_from_env() -> Path:
    """Where the generated static STAC catalog lives.

    ``GEOAICUBES_STAC__ROOT`` overrides; the default is ``catalog/`` at the repo root.
    Committed on purpose: the catalog is a versioned resource, not a build artefact.
    """
    raw = lookup_env("GEOAICUBES_STAC__ROOT") or DEFAULT_STAC_SUBDIR
    return _resolve_under_project(_coerce_path(raw))


def stac_origin_from_env() -> str | None:
    """Public origin the catalog is served from, e.g. ``https://cubes.example.org``.

    ``None`` means **relative links**: the catalog then resolves against whatever host
    serves it, so the same committed files work on localhost, a staging box and the
    public deployment without a rebuild. That is the default, because a catalog with
    ``http://localhost:8000`` baked into it is only useful on one machine.

    Set ``GEOAICUBES_STAC__BASE_URL`` only when the catalog is served from somewhere
    *other* than the host that serves the documents - the ``xyz`` map links need an
    absolute target, and this is what they use.
    """
    raw = lookup_env("GEOAICUBES_STAC__BASE_URL")
    if not raw:
        return None
    return raw.rstrip("/").removesuffix(DEFAULT_STAC_ROUTE)


def stac_base_url_from_env() -> str | None:
    """Public URL of the catalog directory, or ``None`` for relative links."""
    origin = stac_origin_from_env()
    return f"{origin}{DEFAULT_STAC_ROUTE}" if origin else None


def data_base_url_from_env() -> str | None:
    """Public prefix under which Zarr stores are reachable, or ``None`` if not served.

    ``GEOAICUBES_STAC__DATA_BASE_URL`` states it outright, which is the case once the
    cubes are published (EOTDL/S3). Otherwise, when an absolute catalog is configured,
    the API serves the same tree read-only at ``/data`` and that URL is used.
    Without either, assets carry the ``s3://`` URI from ``GEOAICUBES_S3__*``: a Zarr
    store is not a single file, so there is no honest relative form for it.
    """
    raw = lookup_env("GEOAICUBES_STAC__DATA_BASE_URL")
    if raw:
        return raw.rstrip("/")
    origin = stac_origin_from_env()
    if origin:
        return f"{origin}{DATA_MOUNT_PATH}"
    return None


def data_s3_uri_for_env(store: str) -> str:
    """``s3://bucket/prefix/store/`` from ``GEOAICUBES_S3__*``."""
    settings = get_s3_settings()
    return settings.store_s3_uri(store)


@lru_cache(maxsize=1)
def get_store_access_from_env(mode: DiscoveryMode | None = None) -> StoreAccess:
    """Process defaults from ``.env`` / Compose (API and tests).

    ``mode`` overrides ``GEOAICUBES_DISCOVERY_MODE`` for callers that must pin
    the backend, e.g. a benchmark run comparing local and remote storage.
    """
    resolved = mode or _discovery_mode_from_env()
    s3 = get_s3_settings()
    if resolved == "s3":
        return StoreAccess.object_store(s3)
    local = load_local_data_from_env()
    return StoreAccess(mode="filesystem", local=local, s3=s3)
