"""Entry point: ``python -m infraguard.api`` (uvicorn on port 8000).

``python -m infraguard.api new-key --name grafana`` prints a new key once, plus the
``INFRAGUARD_API_KEYS`` entry (name, hash, scopes) that the service is configured with.
"""

from __future__ import annotations

import argparse
import json
import sys

from infraguard.api.auth import SCOPES, hash_key, new_key


def serve() -> int:
    import uvicorn

    from infraguard.api.app import create_app
    from infraguard.common.db import make_pool
    from infraguard.common.logging import configure_logging
    from infraguard.common.settings import get_settings

    settings = get_settings()
    configure_logging(settings.log_level)
    app = create_app(settings, make_pool)
    uvicorn.run(app, host="0.0.0.0", port=8000, log_config=None)  # noqa: S104 - container
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m infraguard.api")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="run the API (default)")
    nk = sub.add_parser("new-key", help="create an API key and print its config entry")
    nk.add_argument("--name", required=True, help="client name, e.g. grafana or alice")
    nk.add_argument("--scopes", default="read", help=f"comma-separated: {sorted(SCOPES)}")
    args = parser.parse_args(argv)

    if args.cmd == "new-key":
        scopes = sorted({s.strip() for s in args.scopes.split(",") if s.strip()})
        if unknown := set(scopes) - SCOPES:
            parser.error(f"unknown scopes {sorted(unknown)}")
        key = new_key(args.name)
        entry = {"name": args.name, "hash": hash_key(key), "scopes": scopes}
        sys.stdout.write(f"key (shown once, give it to the client): {key}\n")
        sys.stdout.write(f"config entry for INFRAGUARD_API_KEYS: {json.dumps(entry)}\n")
        return 0
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())
