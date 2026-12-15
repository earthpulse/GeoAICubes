"""Load storage env from ``config/.env`` before tests import geoaicubes."""

from __future__ import annotations

import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_ENV = _ROOT / "config" / ".env"


def _load_env() -> None:
    if not _ENV.is_file():
        msg = (
            f"config/.env is missing. Create it: cp config/.env.example config/.env\n"
            f"(CI copies the template before make check.)"
        )
        print(msg, file=sys.stderr)
        raise SystemExit(1)
    try:
        from dotenv import dotenv_values
    except ImportError:
        return
    for key, value in dotenv_values(_ENV).items():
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


_load_env()
_clear_config_caches()