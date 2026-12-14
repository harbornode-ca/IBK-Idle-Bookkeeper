from __future__ import annotations

import argparse
import sys
from pathlib import Path

import uvicorn

from ibk.app import create_app
from ibk.config import ConfigError, load_config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ibk", description="Idle Bookkeeper web app")
    parser.add_argument("--config", type=Path, default=Path("config.toml"), help="Path to config.toml")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"ibk: {exc}", file=sys.stderr)
        return 2

    app = create_app(config)
    uvicorn.run(app, host=config.host, port=config.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
