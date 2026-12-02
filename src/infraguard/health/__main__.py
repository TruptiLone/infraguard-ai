"""Entry point: ``python -m infraguard.health``."""

from __future__ import annotations

import signal
from datetime import timedelta
from types import FrameType

from prometheus_client import start_http_server

from infraguard.common.db import connect
from infraguard.common.logging import configure_logging
from infraguard.common.settings import get_settings
from infraguard.health.service import HealthService
from infraguard.health.state import HealthConfig


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    start_http_server(settings.metrics_port)
    cfg = HealthConfig(
        heartbeat_timeout=timedelta(seconds=settings.health_heartbeat_timeout_s),
        window=timedelta(seconds=settings.health_window_s),
        lookback=timedelta(seconds=settings.health_lookback_s),
        recovery_evaluations=settings.health_recovery_evaluations,
    )
    with connect(settings) as conn:
        service = HealthService(conn, cfg, clock_mode=settings.health_clock)

        def _shutdown(signum: int, frame: FrameType | None) -> None:
            service.stop()

        signal.signal(signal.SIGTERM, _shutdown)
        signal.signal(signal.SIGINT, _shutdown)
        service.run(settings.health_interval_s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
