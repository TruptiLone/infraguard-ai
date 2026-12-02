"""The committed Grafana JSON must match its generator, and only use provisioned datasources."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).parents[2]
GRAFANA = ROOT / "monitoring" / "grafana"


def load_builder():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(
        "build_dashboards", GRAFANA / "build_dashboards.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_committed_dashboards_are_up_to_date() -> None:
    for name, text in load_builder().render().items():
        committed = (GRAFANA / "dashboards" / name).read_text()
        assert committed == text, f"{name} is stale: run `make dashboards`"


def test_panels_use_provisioned_datasources_and_do_not_overlap() -> None:
    for path in (GRAFANA / "dashboards").glob("*.json"):
        dash = json.loads(path.read_text())
        cells: set[tuple[int, int]] = set()
        for panel in dash["panels"]:
            assert panel["datasource"]["uid"] in {"prometheus", "timescaledb"}
            g = panel["gridPos"]
            assert g["x"] + g["w"] <= 24
            mine = {
                (x, y)
                for x in range(g["x"], g["x"] + g["w"])
                for y in range(g["y"], g["y"] + g["h"])
            }
            assert not cells & mine, f"{path.name}: panel {panel['title']} overlaps"
            cells |= mine
