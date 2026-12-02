"""Turn raw interface telemetry into one feature row per interface per 10 s step.

Detectors need every interface on the same clock, but devices sample each sensor path at its
own pace (about every 5.5 s on the Cisco data). So for each interface we:

1. compute counter rates, EWMA and z-scores with the same code the Spark stream job uses
   (:mod:`infraguard.features.series`), so offline evaluation and production agree;
2. keep the last value of each metric in every 10 s step (the *bucket*), except z-scores,
   where the most extreme value in the step is kept;
3. carry a value forward for at most :data:`MAX_FILL_STEPS` steps, so a short gap does not
   blank a row but a silent interface does not look healthy forever.

The function works on one interface's rows at a time, so the Spark batch scorer can call it
from ``applyInPandas`` exactly as the offline trainer does.
"""

from __future__ import annotations

import math
from datetime import datetime

import numpy as np
import pandas as pd

from infraguard.features.series import FeatureConfig, Sample, SeriesState, run

STEP = "10s"
MAX_FILL_STEPS = 3
Z_CLIP = 50.0
RATIO_CLIP = 10.0

STATE_METRIC = "interface_oper_up"
COUNTERS = {
    "interface_in_octets": "in",
    "interface_out_octets": "out",
    "interface_in_errors": "in_err",
    "interface_crc_errors": "crc",
}
INPUT_METRICS = frozenset({STATE_METRIC, *COUNTERS})

_DEFAULT_CFG = FeatureConfig()

KEY_COLUMNS = ["bucket", "device_id", "component_id"]
# What the Isolation Forest sees. The rule columns (went_down, in_ratio, in_z) are kept too.
MODEL_FEATURES = [
    "oper_up",
    "in_rate_log",
    "out_rate_log",
    "in_z",
    "out_z",
    "in_ratio",
    "out_ratio",
    "err_rate_log",
]
FRAME_COLUMNS = [*KEY_COLUMNS, *MODEL_FEATURES, "went_down", "in_ewma_prev"]


def _series_frame(rows: pd.DataFrame, cfg: FeatureConfig) -> pd.DataFrame:
    """Rates, previous EWMA and z-score for one counter series."""
    samples = [
        Sample(
            event_id=str(i),
            event_time=t.to_pydatetime() if isinstance(t, pd.Timestamp) else t,
            value=None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v),
            is_counter=True,
            boot_id=b if isinstance(b, str) else None,
        )
        for i, (t, v, b) in enumerate(
            zip(rows["event_time"], rows["value"], rows["boot_id"], strict=True)
        )
    ]
    _, out = run(SeriesState(), samples, cfg)
    frame = pd.DataFrame(
        {
            "event_time": [r.event_time for r in out],
            "rate": [r.value for r in out],
            "ewma": [r.ewma for r in out],
            "z": [r.zscore for r in out],
        },
        dtype=object,
    )
    frame["event_time"] = pd.to_datetime(frame["event_time"], utc=True)
    for col in ("rate", "ewma", "z"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame["ewma_prev"] = frame["ewma"].shift(1)
    return frame


def _last_per_bucket(frame: pd.DataFrame, columns: dict[str, str]) -> pd.DataFrame:
    frame = frame.assign(bucket=frame["event_time"].dt.floor(STEP))
    last = frame.groupby("bucket")[list(columns)].last()
    return last.rename(columns=columns)


def _extreme_per_bucket(frame: pd.DataFrame, column: str, name: str) -> pd.Series[float]:
    """The value furthest from zero in each step, so a spike is not hidden by the next sample."""
    frame = frame.assign(bucket=frame["event_time"].dt.floor(STEP)).dropna(subset=[column])
    if frame.empty:
        return pd.Series(dtype=float, name=name)
    idx = frame[column].abs().groupby(frame["bucket"]).idxmax()
    picked = frame.loc[idx.to_numpy(), ["bucket", column]].set_index("bucket")[column]
    return picked.rename(name)


def interface_frame(events: pd.DataFrame, cfg: FeatureConfig = _DEFAULT_CFG) -> pd.DataFrame:
    """Feature rows for ONE interface.

    ``events`` holds that interface's raw telemetry with columns ``event_time`` (UTC),
    ``device_id``, ``component_id``, ``metric_name``, ``value`` and ``boot_id``.
    """
    if events.empty:
        return pd.DataFrame(columns=FRAME_COLUMNS)
    device = str(events["device_id"].iloc[0])
    component = str(events["component_id"].iloc[0])
    events = events.assign(event_time=pd.to_datetime(events["event_time"], utc=True))
    events = events.sort_values("event_time", kind="stable")

    parts: list[pd.DataFrame] = []
    state = events[events["metric_name"] == STATE_METRIC]
    if not state.empty:
        parts.append(_last_per_bucket(state, {"value": "oper_up"}))
    for metric, short in COUNTERS.items():
        rows = events[events["metric_name"] == metric]
        if rows.empty:
            continue
        series = _series_frame(rows, cfg)
        if series.empty:
            continue
        parts.append(
            _last_per_bucket(series, {"rate": f"{short}_rate", "ewma_prev": f"{short}_ewma_prev"})
        )
        parts.append(_extreme_per_bucket(series, "z", f"{short}_z").to_frame())
    if not parts:
        return pd.DataFrame(columns=FRAME_COLUMNS)

    wide = pd.concat(parts, axis=1).sort_index()
    grid = pd.date_range(wide.index.min(), wide.index.max(), freq=STEP)
    wide = wide.reindex(grid).ffill(limit=MAX_FILL_STEPS)
    wide.index.name = "bucket"
    wide = wide.dropna(how="all")
    return _derive(wide.reset_index(), device, component)


def _col(df: pd.DataFrame, name: str) -> pd.Series[float]:
    return df[name] if name in df else pd.Series(np.nan, index=df.index)


def _derive(wide: pd.DataFrame, device: str, component: str) -> pd.DataFrame:
    out = pd.DataFrame({"bucket": wide["bucket"]})
    out["device_id"] = device
    out["component_id"] = component
    oper = _col(wide, "oper_up")
    out["went_down"] = ((oper.shift(1) == 1) & (oper == 0)).astype(float)
    # Unknown state counts as up: the Isolation Forest must not learn "missing = down".
    out["oper_up"] = oper.fillna(1.0)
    for short in ("in", "out"):
        rate = _col(wide, f"{short}_rate")
        prev = _col(wide, f"{short}_ewma_prev")
        out[f"{short}_rate_log"] = np.log10(1.0 + rate.clip(lower=0).fillna(0.0))
        out[f"{short}_z"] = _col(wide, f"{short}_z").clip(-Z_CLIP, Z_CLIP).fillna(0.0)
        ratio = (rate / prev.where(prev > 0)).clip(0.0, RATIO_CLIP)
        out[f"{short}_ratio"] = ratio.fillna(1.0)
    out["in_ewma_prev"] = _col(wide, "in_ewma_prev")
    errors = _col(wide, "in_err_rate").fillna(0.0) + _col(wide, "crc_rate").fillna(0.0)
    out["err_rate_log"] = np.log10(1.0 + errors.clip(lower=0))
    return out[FRAME_COLUMNS].reset_index(drop=True)


def fleet_frame(events: pd.DataFrame, cfg: FeatureConfig = _DEFAULT_CFG) -> pd.DataFrame:
    """Feature rows for every interface in ``events``."""
    events = events[events["metric_name"].isin(INPUT_METRICS)]
    frames = [
        interface_frame(group, cfg)
        for _, group in events.groupby(["device_id", "component_id"], sort=True)
    ]
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame(columns=FRAME_COLUMNS)
    return pd.concat(frames, ignore_index=True)


def events_to_frame(
    rows: list[tuple[datetime, str, str | None, str, float | None, str | None]],
) -> pd.DataFrame:
    """Raw tuples (event_time, device, component, metric, value, boot_id) as a DataFrame."""
    return pd.DataFrame(
        rows,
        columns=["event_time", "device_id", "component_id", "metric_name", "value", "boot_id"],
    )
