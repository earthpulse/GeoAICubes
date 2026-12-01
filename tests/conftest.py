"""Load storage env from ``config/.env.example`` before tests import geoaicubes."""

from __future__ import annotations

import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_ENV_EXAMPLE = _ROOT / "config" / ".env.example"


def _load_env_example() -> None:
    if not _ENV_EXAMPLE.is_file():
        return
    try:
        from dotenv import dotenv_values
    except ImportError:
        return
    for key, value in dotenv_values(_ENV_EXAMPLE).items():
        if value and key not in os.environ:
            os.environ[key] = value


def _clear_config_caches() -> None:
    from geoaicubes.config import (
        get_s3_settings,
        get_store_access_from_env,
        load_local_data_from_env,
    )

    load_local_data_from_env.cache_clear()
    get_s3_settings.cache_clear()
    get_store_access_from_env.cache_clear()


_load_env_example()
_clear_config_caches()
