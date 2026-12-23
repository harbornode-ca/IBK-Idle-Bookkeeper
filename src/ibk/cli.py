from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

import uvicorn

from ibk.app import create_app
from ibk.config import ConfigError, load_config
from ibk.db import connect, init_db
from ibk.services import auth as auth_service
from ibk.services.auth import AuthError


def _print_bootstrap_credentials(email: str, password: str) -> None:
    print(
        f"Created platform administrator {email}.\n"
        f"Temporary password: {password}\n"
        "You must change this password at first sign-in.",
        flush=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ibk", description="Idle Bookkeeper web app")
    parser.add_argument("--config", type=Path, default=Path("config.toml"), help="Path to config.toml")
    parser.add_argument(
        "--admin-email",
        help="Create the platform administrator on first run when no administrator exists",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=("serve", "reset-password"),
        default="serve",
        help="Run the web app or reset an account password",
    )
    parser.add_argument("email", nargs="?", help="Email address for reset-password")
    args = parser.parse_args(argv)

    if args.admin_email is not None and args.command != "serve":
        parser.error("--admin-email can only be used when serving")

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"ibk: {exc}", file=sys.stderr)
        return 2

    if args.command == "reset-password":
        if not args.email:
            parser.error("reset-password requires EMAIL")
        try:
            init_db(config.database_path, config.upload_dir)
            conn = connect(config.database_path)
            try:
                account = auth_service.find_user_by_email(conn, args.email)
                if account is None:
                    raise AuthError("Account not found.")
                password = getpass.getpass(
                    "New password (at least 8 characters, with uppercase, lowercase, and a special character): "
                )
                confirmation = getpass.getpass("Confirm password: ")
                if password != confirmation:
                    raise AuthError("Passwords do not match.")
                auth_service.set_password(conn, account["id"], password)
                print(f"Updated password for {account['email']}.")
            finally:
                conn.close()
        except (AuthError, RuntimeError) as exc:
            print(f"ibk: {exc}", file=sys.stderr)
            return 2
        return 0

    flag_email = args.admin_email.strip() if args.admin_email is not None else None
    env_email = os.environ.get("IBK_ADMIN_EMAIL", "").strip()
    if flag_email is not None:
        admin_email = flag_email
    elif env_email:
        admin_email = env_email
    else:
        admin_email = None
    if admin_email is not None:
        try:
            init_db(config.database_path, config.upload_dir)
            conn = connect(config.database_path)
            try:
                has_admin = bool(
                    conn.execute(
                        "SELECT 1 FROM users WHERE is_platform_admin = 1 LIMIT 1"
                    ).fetchone()
                )
                if has_admin:
                    if flag_email is not None:
                        print(
                            "ibk: A platform administrator already exists; "
                            "--admin-email only works on initial setup.",
                            file=sys.stderr,
                        )
                        return 2
                    print("Platform administrator already exists; ignoring IBK_ADMIN_EMAIL.")
                else:
                    try:
                        user, password = auth_service.bootstrap_platform_admin(conn, admin_email)
                    except AuthError as exc:
                        print(f"ibk: {exc}", file=sys.stderr)
                        return 2
                    _print_bootstrap_credentials(user.email, password)
            finally:
                conn.close()
        except RuntimeError as exc:
            print(f"ibk: {exc}", file=sys.stderr)
            return 2

    app = create_app(config)
    uvicorn.run(app, host=config.host, port=config.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
