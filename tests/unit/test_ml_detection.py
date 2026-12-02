"""M5: interface feature frames, detectors and event-level evaluation."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

pytest.importorskip("sklearn")

from infraguard.ml.detectors import IForestConfig, level, state_rule, train_iforest, zscore
from infraguard.ml.evaluate import episodes, evaluate
from infraguard.ml.frames import MODEL_FEATURES, events_to_frame, fleet_frame, interface_frame
from infraguard.ml.labels import LabelledEvent, load_labels

T0 = datetime(2017, 9, 1, 17, 0, tzinfo=UTC)
PORT = ("spine2", "Hu0/0/0/8")
PEER = ("leaf3", "Hu0/0/0/8")


def link_events(
    port: tuple[str, str] = PORT,
    minutes: int = 10,
    down: tuple[int, int] | None = None,
    rate: float = 1e6,
    jitter: float = 0.0,
) -> pd.DataFrame:
    """One interface sampled every 5 s; traffic stops and the state is 0 inside ``down``."""
    rows = []
    octets = 0.0
    for i in range(minutes * 12):
        t = T0 + timedelta(seconds=5 * i)
        is_down = down is not None and down[0] <= i * 5 < down[1]
        octets += 0 if is_down else rate * 5 * (1 + jitter * math.sin(i))
        rows.append((t, *port, "interface_oper_up", 0.0 if is_down else 1.0, "b1"))
        rows.append((t, *port, "interface_in_octets", octets, "b1"))
        rows.append((t, *port, "interface_out_octets", octets, "b1"))
    return events_to_frame(rows)


def test_frame_has_one_row_per_10_s_and_counter_rates() -> None:
    frame = interface_frame(link_events(minutes=2))
    assert len(frame) == 12
    assert frame["bucket"].diff().dropna().eq(pd.Timedelta(seconds=10)).all()
    assert frame["in_rate_log"].iloc[-1] == pytest.approx(6.0, abs=0.01)  # log10(1 + 1e6)
    assert set(MODEL_FEATURES) <= set(frame.columns)


def test_frame_marks_the_step_where_the_port_goes_down() -> None:
    frame = interface_frame(link_events(down=(300, 400)))
    down_rows = frame[frame["went_down"] == 1]
    assert list(down_rows["bucket"]) == [T0 + timedelta(seconds=300)]
    assert frame.loc[frame["bucket"] == T0 + timedelta(seconds=310), "oper_up"].item() == 0


def test_silent_interface_is_not_carried_forward_forever() -> None:
    events = link_events(minutes=2)
    late = link_events(minutes=1).assign(
        event_time=lambda d: d["event_time"] + timedelta(minutes=5)
    )
    frame = interface_frame(pd.concat([events, late]))
    last_data = T0 + timedelta(seconds=110)  # bucket of the last sample at 115 s
    gap = frame[(frame["bucket"] > last_data) & (frame["bucket"] < T0 + timedelta(minutes=5))]
    assert len(gap) == 3  # filled for 30 s, then no rows until data returns


def test_fleet_frame_keeps_interfaces_apart() -> None:
    frame = fleet_frame(pd.concat([link_events(PORT), link_events(PEER, down=(300, 400))]))
    assert frame.groupby(["device_id", "component_id"]).ngroups == 2
    assert frame.loc[frame["device_id"] == "spine2", "went_down"].sum() == 0
    assert frame.loc[frame["device_id"] == "leaf3", "went_down"].sum() == 1


def test_rules_fire_when_traffic_and_state_drop() -> None:
    frame = interface_frame(link_events(down=(300, 400), jitter=0.05))
    at = frame["bucket"] == T0 + timedelta(seconds=300)
    assert state_rule(frame).sum() == 1
    assert level(frame)[at].item()
    assert zscore(frame)[at].item()  # the first zero-traffic sample is far below the EWMA


def event(
    start_s: int, end_s: int, ports: frozenset[tuple[str, str]] | None = None
) -> LabelledEvent:
    return LabelledEvent(
        "e1",
        "test",
        T0 + timedelta(seconds=start_s),
        T0 + timedelta(seconds=end_s),
        ports or frozenset({PORT, PEER}),
    )


def test_alerts_close_together_are_one_episode() -> None:
    frame = interface_frame(link_events(down=(300, 400)))
    alerts = frame["bucket"].isin([T0 + timedelta(seconds=s) for s in (300, 310, 320, 500)])
    eps = episodes(frame, alerts)
    assert [(e.start - T0).total_seconds() for e in eps] == [300, 500]


def test_evaluation_counts_recall_delay_and_false_episodes() -> None:
    frame = interface_frame(link_events(down=(300, 400)))
    alerts = frame["bucket"].isin([T0 + timedelta(seconds=s) for s in (310, 520)])
    report = evaluate("x", frame, alerts, [event(300, 360)])
    assert report.detected == {"e1": 10.0}
    assert report.recall == 1.0
    assert (report.episodes, report.matched_episodes, report.false_episodes) == (2, 1, 1)
    assert report.precision == 0.5
    assert report.device_days == pytest.approx(600 / 86400)


def test_alert_on_another_port_does_not_count() -> None:
    other = ("leaf9", "Hu0/0/0/1")
    frame = interface_frame(link_events(other, down=(300, 400)))
    report = evaluate("x", frame, state_rule(frame), [event(300, 360)])
    assert report.detected == {}
    assert report.false_episodes == 1


def test_alert_outside_the_tolerance_window_does_not_count() -> None:
    frame = interface_frame(link_events(down=(300, 400)))
    alerts = frame["bucket"] == T0 + timedelta(seconds=300)
    report = evaluate("x", frame, alerts, [event(500, 560)], tolerance=timedelta(seconds=90))
    assert report.recall == 0.0


def test_iforest_threshold_comes_from_training_rows() -> None:
    train = interface_frame(link_events(minutes=10, jitter=0.05))
    forest = train_iforest(train, IForestConfig(train_alert_rate=0.05, n_estimators=50))
    assert forest.alerts(train).mean() <= 0.06
    test = interface_frame(link_events(down=(300, 400), jitter=0.05))
    at = test["bucket"] == T0 + timedelta(seconds=310)
    assert forest.alerts(test)[at].item()


def test_labels_file_names_both_link_ports() -> None:
    labels = load_labels(Path(__file__).parents[2] / "data/labels/cisco_portflap_events.csv")
    assert len(labels) == 6
    assert all(len(ev.ports) == 2 for ev in labels)
    pf6 = next(ev for ev in labels if ev.event_id == "pf-6")
    assert ("leaf3", "HundredGigE0/0/0/30") in pf6.ports
