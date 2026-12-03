"""Replay a dataset into Kafka or stdout.

python -m infraguard.collectors cisco-ie data/raw/cisco-ie-portflap/portflaptypes.csv.gz --kafka
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from infraguard.collectors.cisco_ie import CiscoTelemetryReplay


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay a telemetry dataset")
    parser.add_argument("dataset", choices=["cisco-ie"])
    parser.add_argument("path", type=Path)
    parser.add_argument("--source", default="cisco-ie-portflap")
    parser.add_argument("--limit-rows", type=int)
    parser.add_argument("--kafka", action="store_true", help="publish to Kafka instead of stdout")
    parser.add_argument(
        "--file-order",
        action="store_true",
        help="emit in CSV order (grouped by sensor path) instead of event-time order",
    )
    args = parser.parse_args(argv)

    replay = CiscoTelemetryReplay(args.path, source=args.source)
    if args.file_order or args.limit_rows is not None:
        events = replay.events(limit_rows=args.limit_rows)
    else:
        events = replay.time_ordered_events()
    if args.kafka:
        from infraguard.common.kafka import client_config
        from infraguard.common.settings import get_settings
        from infraguard.simulator.__main__ import publish_to_kafka

        settings = get_settings()
        sent = publish_to_kafka(events, client_config(settings), settings.topic_telemetry_raw)
        print(f"published {sent:,} events from {replay.stats.rows:,} rows", file=sys.stderr)
    else:
        for e in events:
            sys.stdout.write(e.model_dump_json() + "\n")
    s = replay.stats
    if s.rows_unknown_path or s.values_unparseable or s.rows_missing_component:
        print(
            f"skipped: unknown paths {sum(s.rows_unknown_path.values()):,} rows, "
            f"unparseable values {sum(s.values_unparseable.values()):,}, "
            f"rows without component {s.rows_missing_component:,}",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
