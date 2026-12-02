"""Train and compare detectors on the Cisco port-flap data; track everything in MLflow.

    uv run python -m infraguard.ml.train > docs/results/m5-detection-cisco.md

Steps: build 10 s interface features for the whole hour (features only look backwards, so
computing them before the split leaks nothing), split by time at ``--split``, fit the
Isolation Forest on the rows before the split, score every detector on the rows after it,
log one MLflow run per detector, register the forest, and print a Markdown report.
Every number in the report is measured by this run.
"""

from __future__ import annotations

import argparse
import os
import platform
import statistics
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from infraguard.ml.detectors import RULES, IForestConfig, TrainedIForest, train_iforest
from infraguard.ml.evaluate import Report, episodes, evaluate
from infraguard.ml.frames import INPUT_METRICS, MODEL_FEATURES, events_to_frame, fleet_frame
from infraguard.ml.labels import DEFAULT_TOLERANCE, LabelledEvent, load_labels

ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "data/raw/cisco-ie-portflap/portflaptypes.csv.gz"
LABELS = ROOT / "data/labels/cisco_portflap_events.csv"
CACHE = ROOT / "data/processed/cisco-interface-frame.parquet"
# 90 s before the first labelled event (17:15): the training data contains no labelled event,
# even allowing for minute-rounded labels.
DEFAULT_SPLIT = "2017-09-01T17:13:30Z"
EXPERIMENT = "infraguard-m5-detection"
MODEL_NAME = "infraguard-iforest"
# skops refuses to load types it does not know; this is the tree storage of our own model.
TRUSTED_TYPES = ["sklearn.tree._tree.Tree"]


def load_frame(data: Path, cache: Path) -> pd.DataFrame:
    if cache.exists():
        return pd.read_parquet(cache)
    from infraguard.collectors.cisco_ie import CiscoTelemetryReplay

    rows = [
        (e.event_time, e.device_id, e.component_id, e.metric_name, e.value, e.boot_id)
        for e in CiscoTelemetryReplay(data).events()
        if e.metric_name in INPUT_METRICS
    ]
    frame = fleet_frame(events_to_frame(rows))
    cache.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(cache, index=False)
    return frame


def _fmt_delay(seconds: float | None) -> str:
    return "missed" if seconds is None else f"{seconds:+.0f} s"


def log_run(report: Report, params: dict[str, Any]) -> None:
    import mlflow

    delays = list(report.detected.values())
    with mlflow.start_run(run_name=report.detector, nested=True):
        mlflow.log_params({"detector": report.detector, **params})
        mlflow.log_metrics(
            {
                "event_recall": report.recall,
                "episode_precision": report.precision,
                "false_episodes_per_device_day": report.false_per_device_day,
                "alert_episodes": report.episodes,
                "events_detected": len(report.detected),
                **({"median_delay_s": statistics.median(delays)} if delays else {}),
            }
        )


def register_model(forest: TrainedIForest, train: pd.DataFrame) -> str:
    import mlflow
    from mlflow.models import infer_signature

    x = train[MODEL_FEATURES].astype(float).head(5)
    info = mlflow.sklearn.log_model(
        forest.model,
        name="model",
        registered_model_name=MODEL_NAME,
        signature=infer_signature(x, forest.model.score_samples(x)),
        input_example=x,
        metadata={"threshold": forest.threshold, "features": MODEL_FEATURES},
        skops_trusted_types=TRUSTED_TYPES,
    )
    version = str(info.registered_model_version)
    mlflow.MlflowClient().set_registered_model_alias(MODEL_NAME, "champion", version)
    return version


def report_markdown(
    reports: list[Report],
    labels: list[LabelledEvent],
    *,
    split: datetime,
    train: pd.DataFrame,
    test: pd.DataFrame,
    cfg: IForestConfig,
    forest: TrainedIForest,
    fit_s: float,
    score_s: float,
    version: str,
    alerts: dict[str, pd.Series[bool]],
) -> str:
    out: list[str] = []
    w = out.append
    w("# M5 results: detectors on the Cisco port-flap data\n\n")
    w(
        f"Produced by `python -m infraguard.ml.train` on {datetime.now(UTC):%Y-%m-%d}. "
        f"Machine: {platform.machine()}, {os.cpu_count()} vCPUs, "
        f"Python {platform.python_version()}. "
        "Data: cisco-ie/telemetry scenario 4, interface state and byte/error counters of every "
        "interface, as one feature row per interface per 10 s.\n\n"
    )
    w("## Split and protocol\n\n")
    w("| | Train | Test |\n|---|---:|---:|\n")
    w(
        f"| Period (UTC) | {train['bucket'].min():%H:%M:%S} to {split:%H:%M:%S} "
        f"| {split:%H:%M:%S} to {test['bucket'].max():%H:%M:%S} |\n"
    )
    w(f"| Feature rows | {len(train):,} | {len(test):,} |\n")
    w(
        f"| Interfaces | {train.groupby(['device_id', 'component_id']).ngroups} "
        f"| {test.groupby(['device_id', 'component_id']).ngroups} |\n"
    )
    w(f"| Labelled events | 0 | {len(labels)} |\n\n")
    w(
        "The split is by time: the forest only sees data from before the first labelled event, "
        "and its threshold is the "
        f"{100 * (1 - cfg.train_alert_rate):.1f}th percentile of its training scores, fixed "
        "without labels. Rules have no training. All detectors are scored on the test period only. "
        f"An alert matches an event when it is on either end of the affected link and starts "
        f"within {DEFAULT_TOLERANCE.total_seconds():.0f} s of the labelled start-to-end "
        "window (labels are rounded to the minute). Alerts on one interface less than 60 s apart "
        "count as one episode.\n\n"
    )
    w("## Results on the test period\n\n")
    w(
        "| Detector | Events detected | Episode precision | Alert episodes | "
        "False episodes | False per device-day | Median delay |\n"
        "|---|---:|---:|---:|---:|---:|---:|\n"
    )
    for r in reports:
        delays = list(r.detected.values())
        med = f"{statistics.median(delays):+.0f} s" if delays else "n/a"
        w(
            f"| {r.detector} | {len(r.detected)} of {r.events} | {r.precision:.2f} | {r.episodes} "
            f"| {r.false_episodes} | {r.false_per_device_day:.1f} | {med} |\n"
        )
    days = reports[0].device_days
    w(
        f"\nDevice-days evaluated: {days:.3f} ({test['device_id'].nunique()} devices over "
        f"{(test['bucket'].max() - test['bucket'].min()).total_seconds() / 60:.0f} minutes), so "
        "one false episode is "
        f"{1 / days:.1f} per device-day. Rates from under an hour of one lab are not a "
        "fleet false-alarm rate.\n\n"
    )
    w("## Detection delay per event\n\n")
    w("| Event | Kind | Labelled start | " + " | ".join(r.detector for r in reports) + " |\n")
    w("|---|---|---|" + "---:|" * len(reports) + "\n")
    for ev in labels:
        cells = " | ".join(_fmt_delay(r.detected.get(ev.event_id)) for r in reports)
        w(f"| {ev.event_id} | {ev.kind} | {ev.start:%H:%M} | {cells} |\n")
    w("\n## Where the alert episodes are\n\n")
    w(
        "Management ports (`MgmtEth...`) carry the routers' own management and telemetry "
        "traffic, not the data-plane links the labels are about.\n\n"
    )
    w(
        "| Detector | Episodes on management ports | Interfaces with any episode |\n"
        "|---|---:|---:|\n"
    )
    for r in reports:
        eps = episodes(test, alerts[r.detector])
        mgmt = sum(e.component_id.startswith("Mgmt") for e in eps)
        ports = len({(e.device_id, e.component_id) for e in eps})
        w(f"| {r.detector} | {mgmt} of {len(eps)} | {ports} |\n")
    down_share = float((train["oper_up"] == 0).mean())
    went_down = test["went_down"] == 1
    w(
        f"\nIn the training rows, {100 * down_share:.0f}% show a port that is down (unused ports "
        "are down all the time), so to an unsupervised model a down port is not unusual. Of the "
        f"{int(went_down.sum())} test rows where a port went from up to down, the forest flagged "
        f"{int(alerts['iforest'][went_down].sum())}.\n"
    )
    w("\n## Isolation Forest\n\n")
    w("| Setting | Value |\n|---|---|\n")
    for k, v in asdict(cfg).items():
        w(f"| {k} | {v} |\n")
    w(f"| features | {', '.join(MODEL_FEATURES)} |\n")
    w(f"| score threshold | {forest.threshold:.4f} |\n")
    w(f"| fit time | {fit_s * 1000:.0f} ms on {len(train):,} rows |\n")
    w(f"| scoring time | {score_s * 1000:.0f} ms on {len(test):,} rows |\n")
    w(f"| MLflow registered model | `{MODEL_NAME}` version {version}, alias `champion` |\n")
    return "".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="Train and compare M5 detectors.")
    ap.add_argument("--data", type=Path, default=DATA)
    ap.add_argument("--labels", type=Path, default=LABELS)
    ap.add_argument("--cache", type=Path, default=CACHE)
    ap.add_argument("--split", default=DEFAULT_SPLIT)
    ap.add_argument(
        "--tracking-uri",
        default=os.environ.get("MLFLOW_TRACKING_URI", f"sqlite:///{ROOT / 'mlflow.db'}"),
    )
    args = ap.parse_args()

    import mlflow

    split = datetime.fromisoformat(args.split.replace("Z", "+00:00"))
    frame = load_frame(args.data, args.cache)
    frame["bucket"] = pd.to_datetime(frame["bucket"], utc=True)
    train = frame[frame["bucket"] < split].reset_index(drop=True)
    test = frame[frame["bucket"] >= split].reset_index(drop=True)
    labels = load_labels(args.labels)
    if any(ev.window()[0] < split for ev in labels):
        raise SystemExit("a labelled event (with tolerance) overlaps the training period")

    cfg = IForestConfig()
    mlflow.set_tracking_uri(args.tracking_uri)
    mlflow.set_experiment(EXPERIMENT)
    common = {"split": args.split, "tolerance_s": DEFAULT_TOLERANCE.total_seconds()}
    with mlflow.start_run(run_name="cisco-portflap"):
        alerts = {name: rule(test) for name, rule in RULES.items()}
        reports = [evaluate(name, test, alerts[name], labels) for name in RULES]
        for r in reports:
            log_run(r, common)

        t0 = time.perf_counter()
        forest = train_iforest(train, cfg)
        fit_s = time.perf_counter() - t0
        t0 = time.perf_counter()
        alerts["iforest"] = forest.alerts(test)
        score_s = time.perf_counter() - t0
        forest_report = evaluate("iforest", test, alerts["iforest"], labels)
        reports.append(forest_report)
        with mlflow.start_run(run_name="iforest", nested=True):
            mlflow.log_params({"detector": "iforest", **common, **asdict(cfg)})
            mlflow.log_metrics(
                {
                    "event_recall": forest_report.recall,
                    "episode_precision": forest_report.precision,
                    "false_episodes_per_device_day": forest_report.false_per_device_day,
                    "alert_episodes": forest_report.episodes,
                    "threshold": forest.threshold,
                    "fit_seconds": fit_s,
                }
            )
            version = register_model(forest, train)

    sys.stdout.write(
        report_markdown(
            reports,
            labels,
            split=split,
            train=train,
            test=test,
            cfg=cfg,
            forest=forest,
            fit_s=fit_s,
            score_s=score_s,
            version=version,
            alerts=alerts,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
