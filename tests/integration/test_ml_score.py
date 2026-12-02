"""M5 batch scorer: Spark applyInPandas with the registered model, and the rule fallback."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pandas as pd
import psycopg
import pytest

pytest.importorskip("pyspark")
pytest.importorskip("mlflow")

import mlflow
from pyspark.sql import SparkSession

from infraguard.common.settings import Settings
from infraguard.ml.detectors import IForestConfig, train_iforest
from infraguard.ml.frames import MODEL_FEATURES, interface_frame
from infraguard.ml.score import LoadedModel, resolve_model, score_dataframe, write_scores
from infraguard.ml.train import TRUSTED_TYPES
from infraguard.streaming.features_job import build_spark
from tests.unit.test_ml_detection import PEER, PORT, T0, link_events

pytestmark = [pytest.mark.integration, pytest.mark.spark]


@pytest.fixture(scope="module")
def spark() -> Iterator[SparkSession]:
    session = build_spark("infraguard-score-tests", master="local[2]")
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()


@pytest.fixture
def events(spark: SparkSession) -> Any:
    raw = pd.concat(
        [link_events(PORT, jitter=0.05), link_events(PEER, down=(300, 400), jitter=0.05)]
    )
    raw["event_time"] = raw["event_time"].dt.tz_convert("UTC").dt.tz_localize(None)
    return spark.createDataFrame(raw)


@pytest.fixture
def registered(tmp_path: Path) -> tuple[str, str]:
    """A forest registered in a throwaway MLflow store, aliased champion like the trainer does."""
    tracking = f"sqlite:///{tmp_path / 'mlflow.db'}"
    mlflow.set_tracking_uri(tracking)
    mlflow.set_experiment("score-test")
    train = interface_frame(link_events(PORT, jitter=0.05))
    forest = train_iforest(train, IForestConfig(n_estimators=50, train_alert_rate=0.05))
    with mlflow.start_run():
        info = mlflow.sklearn.log_model(
            forest.model,
            name="model",
            registered_model_name="infraguard-iforest",
            metadata={"threshold": forest.threshold, "features": MODEL_FEATURES},
            skops_trusted_types=TRUSTED_TYPES,
        )
    mlflow.MlflowClient().set_registered_model_alias(
        "infraguard-iforest", "champion", str(info.registered_model_version)
    )
    return tracking, "models:/infraguard-iforest@champion"


def test_scores_with_the_registered_model(
    spark: SparkSession, events: Any, registered: tuple[str, str]
) -> None:
    tracking, uri = registered
    model = resolve_model(uri, tracking)
    assert model is not None
    assert model.version == "1"

    rows = score_dataframe(events, model).toPandas()

    assert set(rows["detector"]) == {"iforest"}
    assert rows.groupby(["device_id", "component_id"]).ngroups == 2
    down = rows[
        (rows["device_id"] == PEER[0])
        & (rows["bucket"] == pd.Timestamp(T0).tz_localize(None) + pd.Timedelta(seconds=310))
    ]
    assert down["is_anomaly"].item()


def test_missing_model_falls_back_to_the_state_rule(
    spark: SparkSession, events: Any, tmp_path: Path
) -> None:
    model = resolve_model("models:/no-such-model@champion", f"sqlite:///{tmp_path / 'empty.db'}")
    assert model is None

    rows = score_dataframe(events, model).toPandas()

    assert set(rows["detector"]) == {"state_rule"}
    alerts = rows[rows["is_anomaly"]]
    assert list(zip(alerts["device_id"], alerts["component_id"], strict=True)) == [PEER]


def test_broken_model_artifact_falls_back_instead_of_failing(
    spark: SparkSession, events: Any, tmp_path: Path
) -> None:
    broken = LoadedModel(local_dir=str(tmp_path / "missing"), version="9", threshold=0.5)
    rows = score_dataframe(events, broken).toPandas()
    assert set(rows["detector"]) == {"state_rule"}


def test_rescoring_a_period_does_not_duplicate_rows(
    spark: SparkSession, events: Any, migrated: Settings, conn: psycopg.Connection[Any]
) -> None:
    scores = score_dataframe(events, None)
    write_scores(scores, migrated.database_url, "test")
    write_scores(scores, migrated.database_url, "test")

    row = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE is_anomaly) FROM anomaly_scores"
    ).fetchone()
    assert row is not None
    assert row[0] == scores.count()
    assert row[1] == 1
