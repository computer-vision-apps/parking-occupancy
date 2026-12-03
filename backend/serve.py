"""HTTP server entry point; binds only to this computer unless demo mode is switched on."""

from __future__ import annotations

import argparse
import os
import sys

import uvicorn

from backend.demo_guard import is_demo_mode, validate_bind_host


def main(argv: list[str] | None = None) -> int:
    demo = is_demo_mode()
    default_host = "0.0.0.0" if demo else "127.0.0.1"
    default_port = int(os.getenv("PORT", "8040"))

    parser = argparse.ArgumentParser(description="Start the Parking Occupancy web service.")
    parser.add_argument("--host", default=os.getenv("PARKING_HOST", default_host))
    parser.add_argument("--port", type=int, default=default_port)
    args = parser.parse_args(argv)

    try:
        host = validate_bind_host(args.host, demo=demo)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    uvicorn.run("backend.app:app", host=host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
