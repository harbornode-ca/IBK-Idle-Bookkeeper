from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

import uvicorn

from ibk.app import create_app
from ibk.config import ConfigError, load_config
from ibk.db import connect, init_db
from ibk.services import auth as auth_service
from ibk.services.auth import AuthError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ibk", description="Idle Bookkeeper web app")
    parser.add_argument("--config", type=Path, default=Path("config.toml"), help="Path to config.toml")
    parser.add_argument(
        "command",
        nargs="?",
        choices=("serve", "create-admin", "reset-password"),
        default="serve",
        help="Run the web app, create the initial platform admin, or reset an account password",
    )
    parser.add_argument("email", nargs="?", help="Email address for the account command")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"ibk: {exc}", file=sys.stderr)
        return 2

    if args.command in ("create-admin", "reset-password"):
        if not args.email:
            parser.error(f"{args.command} requires EMAIL")
        try:
            init_db(config.database_path, config.upload_dir)
            conn = connect(config.database_path)
            try:
                if args.command == "create-admin":
                    count = conn.execute(
                        "SELECT COUNT(*) FROM users WHERE is_platform_admin = 1"
                    ).fetchone()[0]
                    if count:
                        raise AuthError("A platform administrator already exists.")
                else:
                    account = auth_service.find_user_by_email(conn, args.email)
                    if account is None:
                        raise AuthError("Account not found.")
                password = getpass.getpass("New password (at least 12 characters): ")
                confirmation = getpass.getpass("Confirm password: ")
                if password != confirmation:
                    raise AuthError("Passwords do not match.")
                if args.command == "create-admin":
                    user = auth_service.create_user(
                        conn, args.email, password, is_platform_admin=True
                    )
                    print(f"Created platform administrator {user.email}.")
                else:
                    auth_service.set_password(conn, account["id"], password)
                    print(f"Updated password for {account['email']}.")
            finally:
                conn.close()
        except (AuthError, RuntimeError) as exc:
            print(f"ibk: {exc}", file=sys.stderr)
            return 2
        return 0

    app = create_app(config)
    uvicorn.run(app, host=config.host, port=config.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
