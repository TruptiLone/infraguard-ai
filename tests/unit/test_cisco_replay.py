import gzip
import itertools
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from infraguard.collectors.__main__ import main
from infraguard.collectors.cisco_ie import CiscoTelemetryReplay, ns_to_utc
from infraguard.schemas import MetricType

FIXTURE = Path(__file__).parents[1] / "fixtures" / "cisco_portflap_sample.csv"


@pytest.fixture
def events() -> list:  # type: ignore[type-arg]
    return list(CiscoTelemetryReplay(FIXTURE).events())


def by(events: list, metric: str, device: str = "spine2") -> list:  # type: ignore[type-arg]
    return [e for e in events if e.metric_name == metric and e.device_id == device]


def test_nanosecond_timestamps_become_utc() -> None:
    assert ns_to_utc(1504285737595000000) == datetime(2017, 9, 1, 17, 8, 57, 595000, tzinfo=UTC)


def test_every_row_is_understood(events: list) -> None:  # type: ignore[type-arg]
    replay = CiscoTelemetryReplay(FIXTURE)
    list(replay.events())
    assert replay.stats.rows == 32
    assert not replay.stats.rows_unknown_path
    assert not replay.stats.values_unparseable
    assert replay.stats.events == len(events)


def test_interface_counters_mapped(events: list) -> None:  # type: ignore[type-arg]
    crc = by(events, "interface_crc_errors")
    assert len(crc) == 2
    assert crc[0].metric_type is MetricType.COUNTER
    assert crc[0].component_id == "HundredGigE0/0/0/8"
    octets = by(events, "interface_in_octets")
    assert octets[0].value == pytest.approx(3.92966214751054e14)
    assert octets[1].value > octets[0].value


def test_interface_state_becomes_boolean_gauge(events: list) -> None:  # type: ignore[type-arg]
    up = by(events, "interface_oper_up")
    assert [e.value for e in up] == [1.0, 1.0]
    assert up[0].unit == "bool"


def test_node_and_bgp_components(events: list) -> None:  # type: ignore[type-arg]
    assert by(events, "cpu_utilization")[0].component_id == "0/RP0/CPU0"
    bgp = by(events, "bgp_established_neighbors")
    assert bgp[0].component_id == "bgp/default"
    assert bgp[0].value == 64


def test_ids_are_unique_and_replay_is_deterministic(events: list) -> None:  # type: ignore[type-arg]
    assert len({e.event_id for e in events}) == len(events)
    again = list(CiscoTelemetryReplay(FIXTURE).events())
    assert [e.event_id for e in again] == [e.event_id for e in events]


def test_unknown_path_is_counted_not_dropped_silently(tmp_path: Path) -> None:
    lines = FIXTURE.read_text().splitlines()
    header, first = lines[0], lines[1]
    weird = first.replace("Cisco-IOS-XR-fib-common-oper:fib-statistics/nodes/node/drops", "x:y", 2)
    f = tmp_path / "weird.csv"
    f.write_text(f"{header}\n{weird}\n")
    replay = CiscoTelemetryReplay(f)
    assert list(replay.events()) == []
    assert replay.stats.rows_unknown_path == {"x:y": 1}


def test_unparseable_value_is_counted(tmp_path: Path) -> None:
    lines = FIXTURE.read_text().splitlines()
    header = lines[0].split(",")
    row = lines[1].split(",")
    row[header.index("no-route-packets")] = "garbage"
    f = tmp_path / "bad.csv"
    f.write_text(",".join(header) + "\n" + ",".join(row) + "\n")
    replay = CiscoTelemetryReplay(f)
    events = list(replay.events())
    assert replay.stats.values_unparseable == {"no-route-packets": 1}
    assert {e.metric_name for e in events} == {"fib_drops"}


def test_reads_gzip_and_limits_rows(tmp_path: Path) -> None:
    gz = tmp_path / "sample.csv.gz"
    with FIXTURE.open("rb") as src, gzip.open(gz, "wb") as dst:
        shutil.copyfileobj(src, dst)
    replay = CiscoTelemetryReplay(gz)
    list(replay.events(limit_rows=5))
    assert replay.stats.rows == 5


def test_cli_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["cisco-ie", str(FIXTURE), "--limit-rows", "2"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 4  # 2 fib rows x 2 metrics


def test_time_ordered_replay_is_sorted_and_complete() -> None:
    file_order = list(CiscoTelemetryReplay(FIXTURE).events())
    ordered = list(CiscoTelemetryReplay(FIXTURE).time_ordered_events())
    # The fixture, like the real file, is grouped by path, so file order goes backwards.
    assert any(b.event_time < a.event_time for a, b in itertools.pairwise(file_order))
    assert all(a.event_time <= b.event_time for a, b in itertools.pairwise(ordered))
    assert sorted(e.event_id for e in ordered) == sorted(e.event_id for e in file_order)
