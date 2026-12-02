"""M6: failure episodes and alarm matching for the optical study."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from infraguard.ml.optical import Episode, episodes, load, score_alarms


def series(times: list[int]) -> pd.Series:
    return pd.Series(times, dtype="int64")


def test_runs_of_flagged_samples_become_episodes() -> None:
    ts = series([0, 3, 7, 10, 14, 17, 21, 24, 28])
    flag = pd.Series([False, True, True, True, False, False, True, True, False])
    assert episodes(ts, flag) == [Episode(3, 10), Episode(21, 24)]


def test_a_gap_longer_than_two_samples_splits_an_episode() -> None:
    ts = series([0, 3, 20, 23])
    assert episodes(ts, pd.Series([True] * 4)) == [Episode(0, 3), Episode(20, 23)]


def test_no_flags_no_episodes() -> None:
    assert episodes(series([0, 3]), pd.Series([False, False])) == []


FAILURES = [Episode(100, 110), Episode(300, 310)]


def alarms(at: list[int], horizon: int = 400, step: int = 3) -> tuple[pd.Series, pd.Series]:
    ts = series(list(range(0, horizon, step)))
    hit = ts.apply(lambda t: any(a <= t < a + 3 for a in at))
    return ts, hit


def test_delay_is_measured_from_the_first_flagged_sample() -> None:
    ts, hit = alarms([105, 306])
    out = score_alarms(ts, hit, FAILURES)
    assert out.detected == 2
    assert out.delays == [5.0, 6.0]
    assert out.warned_before == 0
    assert out.false_episodes == 0


def test_an_alarm_before_the_start_is_a_warning() -> None:
    ts, hit = alarms([90])
    out = score_alarms(ts, hit, FAILURES)
    assert out.delays == [-10.0]
    assert out.warned_before == 1


def test_the_previous_failures_recovery_is_not_a_warning_for_the_next() -> None:
    failures = [Episode(100, 110), Episode(150, 160)]
    ts, hit = alarms([129, 156])  # 19 s after the first ends: still the first one's recovery
    out = score_alarms(ts, hit, failures, lookback_s=60, max_delay_s=30)
    assert out.delays == [29.0, 6.0]
    assert out.warned_before == 0


def test_an_episode_starting_while_the_alarm_is_still_on_is_masked() -> None:
    failures = [Episode(100, 110), Episode(130, 140)]
    ts = series(list(range(0, 300, 3)))
    hit = (ts >= 102) & (ts <= 145)  # one continuous alarm across both failures
    out = score_alarms(ts, hit, failures)
    assert (out.detected, out.masked) == (1, 1)


def test_alarms_far_from_any_failure_are_false() -> None:
    ts, hit = alarms([200])
    out = score_alarms(ts, hit, FAILURES)
    assert out.false_episodes == 1
    assert out.detected == 0


def test_load_sorts_by_time_and_makes_failure_boolean(tmp_path: Path) -> None:
    csv = tmp_path / "d.csv"
    csv.write_text(
        "Timestamp,Type,ID,BER,OSNR,InputPower,OutputPower,Failure\n"
        "5,Infrastructure,Ampli1,,,-38,0.7,1\n"
        "1,Devices,SPO2/18/11,8e-07,23.5,,,\n"
    )
    df = load(csv)
    assert list(df["ts"]) == [1, 5]
    assert list(df["failure"]) == [False, True]
