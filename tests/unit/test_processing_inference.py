"""Patch-feature grid inference."""

from __future__ import annotations

import numpy as np
from sklearn.ensemble import RandomForestClassifier

from geoaicubes.processing.inference import predict_patch_features_on_grid
from geoaicubes.processing.labels import ClassPixelSamples
from geoaicubes.processing.patches import (
    extract_patch_features,
    volume_block_reader,
)

_TEST_VOLUME = np.arange(2 * 16 * 16, dtype=np.float32).reshape(2, 16, 16)


def _test_volume_reader_factory():
    return volume_block_reader(_TEST_VOLUME)


def _fit_clf_on_4x4() -> RandomForestClassifier:
    volume = _TEST_VOLUME
    read = volume_block_reader(volume)
    clf = RandomForestClassifier(
        n_estimators=4,
        max_depth=3,
        random_state=0,
    )
    yy, xx = np.meshgrid(np.arange(4), np.arange(4), indexing="ij")
    labels = ((yy + xx) % 3 + 1).astype(np.uint8)
    samples = ClassPixelSamples(y=yy.ravel(), x=xx.ravel(), label=labels.ravel())
    feat = extract_patch_features(
        read,
        samples,
        scale=4,
        patch_size=4,
        n_channels=2,
        group_tile=2,
        max_workers=1,
        progress=False,
    )
    clf.fit(feat, samples.label)
    return clf


def test_predict_patch_features_on_grid_serial() -> None:
    volume = np.arange(2 * 8 * 8, dtype=np.float32).reshape(2, 8, 8)
    read = volume_block_reader(volume)
    clf = RandomForestClassifier(
        n_estimators=4,
        max_depth=3,
        random_state=0,
    )
    yy, xx = np.meshgrid([0, 1], [0, 1], indexing="ij")
    samples = ClassPixelSamples(
        y=yy.ravel(),
        x=xx.ravel(),
        label=np.array([1, 2, 2, 1], dtype=np.uint8),
    )
    feat = extract_patch_features(
        read,
        samples,
        scale=4,
        patch_size=4,
        n_channels=2,
        group_tile=2,
        max_workers=1,
        progress=False,
    )
    clf.fit(feat, samples.label)

    pred = predict_patch_features_on_grid(
        clf.predict,
        read,
        (2, 2),
        scale=4,
        patch_size=4,
        n_channels=2,
        block_size=2,
        group_tile=2,
        progress=False,
        out_dtype=np.uint8,
    )
    assert pred.shape == (2, 2)
    assert pred.dtype == np.uint8


def test_predict_patch_features_on_grid_process_blocks() -> None:
    clf = _fit_clf_on_4x4()
    kw = dict(
        scale=4,
        patch_size=4,
        n_channels=2,
        block_size=2,
        group_tile=2,
        progress=False,
        out_dtype=np.uint8,
        max_workers=1,
    )
    read = volume_block_reader(_TEST_VOLUME)
    serial = predict_patch_features_on_grid(clf.predict, read, (4, 4), **kw)
    parallel = predict_patch_features_on_grid(
        None,
        None,
        (4, 4),
        estimator=clf,
        read_block_factory=_test_volume_reader_factory,
        block_workers=2,
        **kw,
    )
    np.testing.assert_array_equal(serial, parallel)
