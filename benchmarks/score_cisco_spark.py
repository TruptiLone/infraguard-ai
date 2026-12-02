"""Batch-score the Cisco hour with Spark and check it agrees with the offline trainer.

Prerequisites: `make data` and `make train` (registers the champion model in ./mlflow.db).

    uv run python benchmarks/score_cisco_spark.py > docs/results/m5-spark-scoring-cisco.md

Writes the interface telemetry as Parquet (the same columns as the stream job's archive),
scores it with `infraguard.ml.score.score_dataframe`, and compares every row's verdict with
the offline frame scored by the same model. Every number is measured on the machine that runs
it. Nothing is written to the database.
"""

from __future__ import annotations

import os
import platform
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from infraguard.collectors.cisco_ie import CiscoTelemetryReplay
from infraguard.ml.frames import INPUT_METRICS, MODEL_FEATURES
from infraguard.ml.score import MODEL_URI, resolve_model, score_dataframe
from infraguard.streaming.features_job import build_spark

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/raw/cisco-ie-portflap/portflaptypes.csv.gz"
RAW = ROOT / "data/processed/cisco-interface-events.parquet"
FRAME = ROOT / "data/processed/cisco-interface-frame.parquet"
MASTER = "local[4]"


def raw_events() -> pd.DataFrame:
    if not RAW.exists():
        rows = [
            (e.event_time, e.device_id, e.component_id, e.metric_name, e.value, e.boot_id)
            for e in CiscoTelemetryReplay(DATA).events()
            if e.metric_name in INPUT_METRICS
        ]
        df = pd.DataFrame(
            rows,
            columns=["event_time", "device_id", "component_id", "metric_name", "value", "boot_id"],
        )
        df["event_time"] = pd.to_datetime(df["event_time"], utc=True).dt.tz_localize(None)
        RAW.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(RAW, index=False, coerce_timestamps="us")  # Spark reads micro, not nano
    return pd.read_parquet(RAW)


def main() -> None:
    import mlflow.sklearn

    tracking = f"sqlite:///{ROOT / 'mlflow.db'}"
    raw = raw_events()
    model = resolve_model(MODEL_URI, tracking)
    if model is None:
        sys.exit("no champion model: run `make train` first")

    spark = build_spark("infraguard-score-bench", master=MASTER)
    spark.sparkContext.setLogLevel("ERROR")
    events = spark.read.parquet(str(RAW))
    t0 = time.perf_counter()
    scored = score_dataframe(events, model).toPandas()
    elapsed = time.perf_counter() - t0
    spark.stop()

    # Offline: the trainer's cached frame scored by the same registered model.
    frame = pd.read_parquet(FRAME)
    est = mlflow.sklearn.load_model(model.local_dir)
    frame["offline"] = -est.score_samples(frame[MODEL_FEATURES].astype(float)) > model.threshold
    frame["bucket"] = pd.to_datetime(frame["bucket"], utc=True).dt.tz_localize(None)
    scored["bucket"] = pd.to_datetime(scored["bucket"])
    both = frame.merge(
        scored, on=["bucket", "device_id", "component_id"], how="outer", indicator=True
    )
    same = (both["offline"] == both["is_anomaly"]).sum()

    w = sys.stdout.write
    w("# M5 results: Spark batch scoring on the Cisco port-flap data\n\n")
    w(
        f"Produced by `benchmarks/score_cisco_spark.py` on {datetime.now(UTC):%Y-%m-%d}. "
        f"Machine: {platform.machine()}, {os.cpu_count()} vCPUs; Spark `{MASTER}`; model "
        f"`infraguard-iforest` version {model.version}. Input: the interface metrics of the "
        "hour as Parquet; output collected to the driver instead of written to the database.\n\n"
    )
    w("| Measure | Value |\n|---|---:|\n")
    w(f"| Raw interface events in | {len(raw):,} |\n")
    w(f"| Interfaces | {raw.groupby(['device_id', 'component_id']).ngroups:,} |\n")
    w(f"| Score rows out (interface x 10 s) | {len(scored):,} |\n")
    w(f"| Wall time, read to collected scores | {elapsed:.1f} s |\n")
    w(f"| Throughput | {len(raw) / elapsed:,.0f} raw events/s |\n")
    w(f"| Rows flagged | {int(scored['is_anomaly'].sum()):,} |\n")
    w(f"| Detector used | {', '.join(sorted(scored['detector'].unique()))} |\n")
    w(
        f"| Rows present in both offline frame and Spark output | {int((both['_merge'] == 'both').sum()):,} of {len(both):,} |\n"
    )
    w(f"| Rows with the same verdict offline and in Spark | {same:,} of {len(both):,} |\n")


if __name__ == "__main__":
    main()
