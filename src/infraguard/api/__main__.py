"""Entry point: ``python -m infraguard.api`` (uvicorn on port 8000)."""

from __future__ import annotations

import uvicorn

from infraguard.api.app import create_app
from infraguard.common.db import make_pool
from infraguard.common.logging import configure_logging
from infraguard.common.settings import get_settings


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    app = create_app(settings, make_pool)
    uvicorn.run(app, host="0.0.0.0", port=8000, log_config=None)  # noqa: S104 - container
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
