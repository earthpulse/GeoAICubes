"""Notebook helpers — thin wrappers around the geoaicubes library where possible."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import joblib

import matplotlib.colors as mcolors
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.metrics import confusion_matrix

from geoaicubes.perf.zarr_inventory import zarr_perf_inventory

__all__ = [
    "PatchClassifierArtifact",
    "balanced_sampling_summary",
    "class_histogram_df",
    "flatten_zarr_dict",
    "legend_color_to_mpl",
    "legend_cmap_from_df",
    "legend_df_from_data_array",
    "load_patch_classifier_artifact",
    "plot_confusion_matrix",
    "plot_legend_histogram",
    "write_updated_report_md",
    "zarr_perf_inventory",
]


@dataclass(frozen=True)
class PatchClassifierArtifact:
    """Demo notebook joblib bundle (sklearn + patch feature meta)."""

    estimator: Any
    feature_columns: tuple[str, ...]
    patch_size: int
    n_channels: int


def load_patch_classifier_artifact(path: Path | str) -> PatchClassifierArtifact:
    raw = joblib.load(path)
    if not isinstance(raw, dict) or "model" not in raw:
        msg = f"expected joblib dict with 'model', got {type(raw).__name__}"
        raise TypeError(msg)
    return PatchClassifierArtifact(
        estimator=raw["model"],
        feature_columns=tuple(raw["feature_columns"]),
        patch_size=int(raw["patch_size"]),
        n_channels=int(raw["n_channels"]),
    )


def flatten_zarr_dict(
    zarr_dict: dict[str, Any], prefix: str = ""
) -> list[tuple[str, str]]:
    """Turn nested ``zarr_dict`` keys into ``(label, path)`` pairs."""
    out: list[tuple[str, str]] = []
    for key, val in zarr_dict.items():
        label = f"{prefix}{key}" if not prefix else f"{prefix} {key}"
        if isinstance(val, dict):
            out.extend(flatten_zarr_dict(val, prefix=label))
        elif isinstance(val, str):
            out.append((label, val))
    return out


def write_updated_report_md(
    report_paths: list[Path],
    *,
    out_path: Path,
    title: str = "Derived GeoDataCube Zarr inventory",
    intro: str | None = None,
) -> Path:
    """Synthesize ``REPORT_UPDATED.md`` from ``zarr_perf_inventory`` JSON files."""
    rows: list[dict[str, Any]] = []
    for path in sorted(report_paths):
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        logical = data.get("logical") or {}
        on_disk = data.get("on_disk") or {}
        vars_ = data.get("variables") or []
        primary = logical.get("primary_variable") or (
            vars_[0]["name"] if vars_ else "?"
        )
        primary_info = next(
            (v for v in vars_ if v["name"] == primary), vars_[0] if vars_ else {}
        )
        time_info = logical.get("time")
        px = logical.get("pixel_size_m") or {}
        res = px.get("x") or px.get("y")
        rows.append(
            {
                "label": data.get("label", path.stem),
                "store": Path(data.get("store", "")).name,
                "crs": logical.get("crs"),
                "res_m": res,
                "dims": logical.get("dims"),
                "time_steps": time_info.get("count") if time_info else None,
                "encoded_mib": on_disk.get("encoded_mib"),
                "files": on_disk.get("file_count"),
                "primary": primary,
                "primary_dtype": primary_info.get("dtype"),
                "open_ms": data.get("open_ms"),
            }
        )

    lines = [
        f"# {title}",
        "",
        intro
        or (
            "**Sources:** derived stores under `data/updated/`, built by "
            "`scripts/build_data_updates.py`. JSON: "
            "`notebooks/reports_updated/*.json`."
        ),
        "",
        "| Label | Store | CRS | Res (m) | Dims | Time | On disk (MiB) | Files | Open (ms) |",
        "|-------|-------|-----|---------|------|------|---------------|-------|-----------|",
    ]
    for r in rows:
        dims = r["dims"]
        dims_s = " × ".join(f"{k}={v}" for k, v in dims.items()) if dims else "—"
        time_s = str(r["time_steps"]) if r["time_steps"] is not None else "—"
        lines.append(
            f"| {r['label']} | `{r['store']}` | {r['crs'] or '—'} | "
            f"{r['res_m'] or '—'} | {dims_s} | {time_s} | "
            f"{r['encoded_mib'] or '—'} | {r['files'] or '—'} | {r['open_ms'] or '—'} |"
        )
    lines.extend(
        [
            "",
            "## Per-store JSON",
            "",
        ]
    )
    for path in sorted(report_paths):
        if path.is_file():
            lines.append(f"- [{path.name}]({path.as_posix()})")
    lines.append("")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path


def legend_color_to_mpl(css: str) -> tuple[float, float, float, float]:
    """Parse GeoAICubes ``rgba(r,g,b,a)`` legend CSS for matplotlib."""
    m = re.fullmatch(r"rgba\((\d+),(\d+),(\d+),([\d.]+)\)", css.strip())
    if not m:
        return mcolors.to_rgba(css)
    r, g, b, a = m.groups()
    return int(r) / 255, int(g) / 255, int(b) / 255, float(a)


def legend_df_from_data_array(da: Any) -> pd.DataFrame:
    """Build a sorted legend table (with matplotlib colors) from cube ``data`` attrs."""
    legend = json.loads(da.attrs.get("geoaicubes_legend", "[]"))
    legend_df = pd.DataFrame(legend)[["value", "label", "color"]].astype({"value": int})
    legend_df = legend_df.sort_values("value").reset_index(drop=True)
    legend_df["mpl_rgba"] = legend_df["color"].map(legend_color_to_mpl)
    return legend_df


def legend_cmap_from_df(
    legend_df: pd.DataFrame,
    *,
    num_bins: int | None = None,
    missing_color: tuple[float, float, float, float] = (0.5, 0.5, 0.5, 1.0),
) -> tuple[mcolors.ListedColormap, mcolors.BoundaryNorm]:
    """Listed colormap + norm for discrete ``geoaicubes_legend`` class codes."""
    if num_bins is None:
        num_bins = int(legend_df["value"].max()) + 1
    colors: list[tuple[float, float, float, float]] = [missing_color] * num_bins
    for row in legend_df.itertuples(index=False):
        v = int(row.value)
        if 0 <= v < num_bins:
            colors[v] = row.mpl_rgba
    cmap = mcolors.ListedColormap(colors, name="cobertes_geoaicubes")
    bounds = np.arange(num_bins + 1) - 0.5
    norm = mcolors.BoundaryNorm(bounds, cmap.N)
    return cmap, norm


def class_histogram_df(
    legend_df: pd.DataFrame,
    counts: np.ndarray,
    *,
    num_bins: int | None = None,
) -> pd.DataFrame:
    """Merge per-class pixel counts with legend rows (includes background code 0)."""
    if num_bins is None:
        num_bins = len(counts)
    hist_df = legend_df.merge(
        pd.DataFrame({"value": np.arange(num_bins), "pixels": counts}),
        on="value",
        how="left",
    )
    hist_df["pixels"] = hist_df["pixels"].fillna(0).astype(np.int64)
    total = hist_df["pixels"].sum()
    if total:
        hist_df["fraction_of_legend_classes"] = hist_df["pixels"] / total
    return hist_df


def plot_confusion_matrix(
    y_true: np.ndarray | pd.Series,
    y_pred: np.ndarray | pd.Series,
    *,
    legend_df: pd.DataFrame | None = None,
    normalize: str | None = "true",
    title: str = "Confusion matrix (rows = true class, cols = predicted)",
    cmap: str = "Blues",
) -> plt.Figure:
    """Heatmap of sklearn ``confusion_matrix`` with optional ``geoaicubes_legend`` tick labels."""
    y_true = np.asarray(y_true)
    y_pred = np.asarray(y_pred)
    labels = np.sort(np.unique(np.concatenate([y_true, y_pred])))
    if normalize:
        cm = confusion_matrix(y_true, y_pred, labels=labels, normalize=normalize)
    else:
        cm = confusion_matrix(y_true, y_pred, labels=labels)

    n = len(labels)
    side = max(8.0, min(0.22 * n + 4, 24.0))
    fig, ax = plt.subplots(figsize=(side, side))
    im = ax.imshow(cm, interpolation="nearest", cmap=cmap, vmin=0, vmax=1 if normalize else None)
    fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)

    if legend_df is not None:
        lut = legend_df.set_index("value")["label"].to_dict()
        tick_labels = [
            f"{int(v)}\n{lut.get(int(v), '?')[:20]}" for v in labels
        ]
    else:
        tick_labels = [str(int(v)) for v in labels]

    ax.set(
        xticks=np.arange(n),
        yticks=np.arange(n),
        xticklabels=tick_labels,
        yticklabels=tick_labels,
        ylabel="True class",
        xlabel="Predicted class",
        title=title,
    )
    plt.setp(ax.get_xticklabels(), rotation=90, ha="center", fontsize=max(5, 10 - n // 25))
    plt.setp(ax.get_yticklabels(), fontsize=max(5, 10 - n // 25))
    fig.tight_layout()
    return fig


def plot_legend_histogram(
    df: pd.DataFrame,
    *,
    title: str,
    log_y: bool = True,
    samples_per_class: int | None = None,
) -> plt.Figure:
    """Bar chart of class pixel counts using legend matplotlib colors."""
    df = df.sort_values("pixels", ascending=False).reset_index(drop=True)
    fig, ax = plt.subplots(figsize=(14, 5))
    x = np.arange(len(df))
    colors = [row.mpl_rgba for row in df.itertuples()]
    ax.bar(x, df["pixels"], color=colors, edgecolor="0.3", linewidth=0.5)
    if samples_per_class is not None:
        ax.axhline(
            samples_per_class,
            color="crimson",
            linestyle="--",
            linewidth=1.5,
            label=f"{samples_per_class:,} px / class (target)",
        )
        ax.legend(loc="upper right")
    tick_labels = [
        f"{int(v)}\n{lab[:22]}" for v, lab in zip(df["value"], df["label"], strict=True)
    ]
    ax.set_xticks(x)
    ax.set_xticklabels(tick_labels, rotation=45, ha="right", fontsize=8)
    if samples_per_class is not None:
        for tick, px in zip(ax.get_xticklabels(), df["pixels"], strict=True):
            if int(px) < samples_per_class:
                tick.set_color("crimson")
    ax.set_ylabel("pixel count")
    ax.set_xlabel("class (geoaicubes_legend)")
    if log_y:
        ax.set_yscale("log")
    ax.set_title(title)
    fig.tight_layout()
    return fig


def balanced_sampling_summary(
    hist_df: pd.DataFrame,
    pixels_per_class: int,
) -> pd.DataFrame | None:
    """Print training-set balance estimates; return shortfall rows for ``display()``."""
    represented = hist_df[hist_df["pixels"] > 0]
    n_classes = len(represented)
    reachable = int(represented["pixels"].min()) if n_classes else 0
    effective_per_class = min(pixels_per_class, reachable) if n_classes else 0
    shortfall = hist_df[hist_df["pixels"] < pixels_per_class].sort_values("pixels")

    target_total = n_classes * pixels_per_class
    balanced_total = n_classes * effective_per_class
    actual_total = int(hist_df["pixels"].clip(upper=pixels_per_class).sum())

    print(f"Classes represented in extent (pixels > 0): {n_classes}")
    print(
        f"Training set at target: {n_classes} × {pixels_per_class:,} px/class "
        f"= {target_total:,} pixels"
    )
    print(
        f"Balanced cap: min(PIXELS_PER_CLASS, rarest class) = "
        f"{effective_per_class:,} px/class "
        f"(rarest represented class has {reachable:,} px)"
    )
    print(
        f"Training set at balanced cap: {n_classes} × {effective_per_class:,} px/class "
        f"= {balanced_total:,} pixels"
    )
    print(
        f"Training set (per-class min(available, target)): {actual_total:,} pixels"
    )
    if shortfall.empty:
        print(
            f"All classes have ≥ {pixels_per_class:,} px — target is reachable for every class."
        )
        return None
    print(
        f"{len(shortfall)} class(es) below target (will get < {pixels_per_class:,} px each):"
    )
    return shortfall[["value", "label", "pixels"]]
