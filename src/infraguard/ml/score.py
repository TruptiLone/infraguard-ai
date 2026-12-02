"""Batch scoring in Spark with a rule fallback (ADR-012).

    uv run python -m infraguard.ml.score --parquet /data/raw-parquet

Reads raw telemetry from the Parquet archive the stream job writes (ADR-008), builds the same
10 s interface features as the trainer (``applyInPandas`` per interface), scores them with the
registered Isolation Forest, and upserts one row per interface per step into
``anomaly_scores``. Rows are keyed on (device, interface, detector, step), so re-running a
period overwrites instead of duplicating.

If the model cannot be loaded (no registry, no ``champion`` alias, a broken artifact), the job
does not fail: it scores with the up-to-down state rule and marks each row
``detector = 'state_rule'``. A missing model must never mean "no detection".
"""

from __future__ import annotations

import argparse
import logging
import os
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from infraguard.ml.frames import INPUT_METRICS, MODEL_FEATURES, interface_frame

if TYPE_CHECKING:
    from pyspark.sql import DataFrame

log = logging.getLogger(__name__)

MODEL_URI = "models:/infraguard-iforest@champion"
OUTPUT_COLUMNS = [
    "bucket",
    "device_id",
    "component_id",
    "detector",
    "model_version",
    "score",
    "is_anomaly",
]
OUTPUT_SCHEMA = (
    "bucket timestamp, device_id string, component_id string, detector string, "
    "model_version string, score double, is_anomaly boolean"
)

_UPSERT = """
INSERT INTO anomaly_scores (bucket, device_id, component_id, detector, model_version,
                            score, is_anomaly)
VALUES (%s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (device_id, component_id, detector, bucket) DO UPDATE SET
    model_version = EXCLUDED.model_version, score = EXCLUDED.score,
    is_anomaly = EXCLUDED.is_anomaly, scored_at = now()
"""


@dataclass(frozen=True, slots=True)
class LoadedModel:
    local_dir: str  # downloaded MLflow model directory, shipped to executors by path
    version: str
    threshold: float


def resolve_model(model_uri: str, tracking_uri: str | None) -> LoadedModel | None:
    """Download the registered model on the driver. ``None`` means: use the rule fallback."""
    try:
        import mlflow
        from mlflow.models import Model

        if tracking_uri:
            mlflow.set_tracking_uri(tracking_uri)
        local_dir = mlflow.artifacts.download_artifacts(artifact_uri=model_uri)
        meta = Model.load(local_dir).metadata or {}
        version = "unknown"
        if model_uri.startswith("models:/") and "@" in model_uri:
            name, alias = model_uri.removeprefix("models:/").split("@", 1)
            version = str(mlflow.MlflowClient().get_model_version_by_alias(name, alias).version)
        if list(meta.get("features", [])) != MODEL_FEATURES:
            log.warning("model features %s do not match this code; using the rule", meta)
            return None
        return LoadedModel(local_dir, version, float(meta["threshold"]))
    except Exception:  # any failure to get a model falls back to the rule, never crashes
        log.exception("could not load %s; scoring with the state rule", model_uri)
        return None


_MODEL_CACHE: dict[str, Any] = {}


def _load_sklearn(local_dir: str) -> Any:
    if local_dir not in _MODEL_CACHE:
        import mlflow.sklearn

        _MODEL_CACHE[local_dir] = mlflow.sklearn.load_model(local_dir)
    return _MODEL_CACHE[local_dir]


def score_interface(events: pd.DataFrame, model: LoadedModel | None) -> pd.DataFrame:
    """Features and scores for ONE interface's raw events (pure pandas, unit-testable)."""
    frame = interface_frame(events)
    if frame.empty:
        return pd.DataFrame(columns=OUTPUT_COLUMNS)
    out = frame[["bucket", "device_id", "component_id"]].copy()
    if model is not None:
        try:
            est = _load_sklearn(model.local_dir)
            scores = -est.score_samples(frame[MODEL_FEATURES].astype(float))
            out["detector"] = "iforest"
            out["model_version"] = model.version
            out["score"] = scores
            out["is_anomaly"] = scores > model.threshold
            return out[OUTPUT_COLUMNS]
        except Exception:
            log.exception("scoring with %s failed; using the state rule", model.local_dir)
    out["detector"] = "state_rule"
    out["model_version"] = None
    out["score"] = frame["went_down"].astype(float)
    out["is_anomaly"] = frame["went_down"] == 1
    return out[OUTPUT_COLUMNS]


def score_dataframe(events: DataFrame, model: LoadedModel | None) -> DataFrame:
    """Spark: raw telemetry rows -> one score row per interface per 10 s step."""
    from pyspark.sql import functions as F  # noqa: N812 - Spark convention

    def fn(pdf: pd.DataFrame) -> pd.DataFrame:
        result = score_interface(pdf, model)
        result["bucket"] = pd.to_datetime(result["bucket"], utc=True).dt.tz_localize(None)
        return result

    return (
        events.where(F.col("metric_name").isin(sorted(INPUT_METRICS)))
        .where(F.col("component_id").isNotNull())
        .select(
            F.to_timestamp("event_time").alias("event_time"),
            "device_id",
            "component_id",
            "metric_name",
            "value",
            "boot_id",
        )
        .groupBy("device_id", "component_id")
        .applyInPandas(fn, schema=OUTPUT_SCHEMA)
    )


def _rows(it: Iterator[Any]) -> Iterator[tuple[Any, ...]]:
    for r in it:
        score = None if r.score is None or np.isnan(r.score) else float(r.score)
        yield (
            r.bucket,
            r.device_id,
            r.component_id,
            r.detector,
            r.model_version,
            score,
            bool(r.is_anomaly),
        )


def write_scores(scores: DataFrame, conninfo: str, password: str | None) -> None:
    from infraguard.streaming.sinks import write_rows

    def write_partition(it: Iterator[Any]) -> None:
        write_rows(conninfo, password, _UPSERT, _rows(it))

    scores.foreachPartition(write_partition)


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    ap = argparse.ArgumentParser(description="Score interface telemetry with the M5 model.")
    ap.add_argument("--parquet", required=True, help="raw telemetry Parquet directory")
    ap.add_argument("--model-uri", default=MODEL_URI)
    ap.add_argument("--tracking-uri", default=os.environ.get("MLFLOW_TRACKING_URI"))
    ap.add_argument("--master", default=os.environ.get("SPARK_MASTER", "local[*]"))
    args = ap.parse_args()

    from infraguard.common.settings import Settings
    from infraguard.streaming.features_job import build_spark

    settings = Settings()
    spark = build_spark("infraguard-score", master=args.master)
    model = resolve_model(args.model_uri, args.tracking_uri)
    log.info("scoring with %s", f"model version {model.version}" if model else "state rule")
    scores = score_dataframe(spark.read.parquet(args.parquet), model)
    password = settings.database_password.get_secret_value() or None
    write_scores(scores, settings.database_url, password)
    spark.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
