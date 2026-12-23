from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import string
from dataclasses import dataclass


PASSWORD_MIN_LENGTH = 8
PASSWORD_RULE_MESSAGE = (
    "Password must be at least 8 characters and include an uppercase letter, "
    "a lowercase letter, and a special character."
)
SPECIAL_CHARACTERS = "!@#$%^&*-_=+"
SESSION_HOURS = 12
LOGIN_ATTEMPT_LIMIT = 10
LOGIN_WINDOW_MINUTES = 15


class AuthError(ValueError):
    pass


@dataclass(frozen=True)
class User:
    id: int
    email: str
    is_platform_admin: bool
    is_org_admin: bool
    organization_id: int | None
    active: bool
    must_change_password: bool = False


_DUMMY_PASSWORD_HASH = "scrypt$16384$8$1$00000000000000000000000000000000$" + "00" * 32


def normalize_email(email: str) -> str:
    value = email.strip().lower()
    if len(value) > 254 or value.count("@") != 1 or any(char.isspace() for char in value):
        raise AuthError("Enter a valid email address.")
    local, domain = value.split("@", 1)
    if not local or not domain or "." not in domain:
        raise AuthError("Enter a valid email address.")
    return value


def _has_special_character(value: str) -> bool:
    return any(not char.isalnum() and not char.isspace() for char in value)


def validate_password(password: str) -> None:
    if len(password) < PASSWORD_MIN_LENGTH:
        raise AuthError(PASSWORD_RULE_MESSAGE)
    if len(password) > 1024:
        raise AuthError("Password must be 1024 characters or fewer.")
    if (
        not any(char.isupper() for char in password)
        or not any(char.islower() for char in password)
        or not _has_special_character(password)
    ):
        raise AuthError(PASSWORD_RULE_MESSAGE)


def hash_password(password: str) -> str:
    validate_password(password)
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt_hex, digest_hex = encoded.split("$")
        if algorithm != "scrypt":
            return False
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError, MemoryError):
        return False
    return hmac.compare_digest(actual, expected)


def _clean_name(raw: str, *, label: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise AuthError(f"Enter a {label} name.")
    if len(name) > 120:
        raise AuthError(f"{label.capitalize()} names must be 120 characters or fewer.")
    return name


def create_organization(conn: sqlite3.Connection, name: str) -> int:
    cleaned = _clean_name(name, label="organization")
    try:
        cursor = conn.execute("INSERT INTO organizations (name) VALUES (?)", (cleaned,))
    except sqlite3.IntegrityError as exc:
        raise AuthError("An organization with that name already exists.") from exc
    conn.commit()
    return cursor.lastrowid


def get_organization(conn: sqlite3.Connection, organization_id: int):
    return conn.execute(
        "SELECT id, name, created_at FROM organizations WHERE id = ?", (organization_id,)
    ).fetchone()


def list_organizations(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT id, name, created_at FROM organizations ORDER BY name COLLATE NOCASE"
        )
    )


def create_user(
    conn: sqlite3.Connection,
    email: str,
    password: str,
    *,
    organization_id: int | None = None,
    is_platform_admin: bool = False,
    is_org_admin: bool = False,
    must_change_password: bool = False,
) -> User:
    address = normalize_email(email)
    if is_platform_admin:
        if organization_id is not None or is_org_admin:
            raise AuthError("The platform administrator cannot belong to an organization.")
    else:
        if organization_id is None:
            raise AuthError("Choose an organization for the account.")
        if get_organization(conn, organization_id) is None:
            raise AuthError("Choose an existing organization.")
    if is_org_admin and is_platform_admin:
        raise AuthError("The platform administrator cannot also be an organization admin.")
    password_hash = hash_password(password)
    try:
        cursor = conn.execute(
            "INSERT INTO users "
            "(email, password_hash, organization_id, is_platform_admin, is_org_admin, must_change_password) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                address,
                password_hash,
                organization_id,
                int(is_platform_admin),
                int(is_org_admin),
                int(must_change_password),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise AuthError("An account with that email already exists.") from exc
    conn.commit()
    return get_user(conn, cursor.lastrowid)


def generate_temporary_password() -> str:
    alphabet = string.ascii_letters + string.digits + SPECIAL_CHARACTERS
    characters = [
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.ascii_uppercase),
        secrets.choice(SPECIAL_CHARACTERS),
        *(secrets.choice(alphabet) for _ in range(17)),
    ]
    secrets.SystemRandom().shuffle(characters)
    return "".join(characters)


def bootstrap_platform_admin(conn: sqlite3.Connection, email: str) -> tuple[User, str]:
    address = normalize_email(email)
    if conn.execute("SELECT 1 FROM users WHERE is_platform_admin = 1").fetchone():
        raise AuthError("A platform administrator already exists.")
    password = generate_temporary_password()
    user = create_user(
        conn,
        address,
        password,
        is_platform_admin=True,
        must_change_password=True,
    )
    return user, password


def get_user(conn: sqlite3.Connection, user_id: int) -> User:
    row = conn.execute(
        "SELECT id, email, is_platform_admin, is_org_admin, organization_id, active, "
        "must_change_password FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        raise LookupError("Account not found.")
    return User(
        row["id"],
        row["email"],
        bool(row["is_platform_admin"]),
        bool(row["is_org_admin"]),
        row["organization_id"],
        bool(row["active"]),
        bool(row["must_change_password"]),
    )


def find_user_by_email(conn: sqlite3.Connection, email: str):
    return conn.execute(
        "SELECT id, email, password_hash, organization_id, is_platform_admin, is_org_admin, "
        "active, must_change_password FROM users WHERE email = ? COLLATE NOCASE",
        (email.strip(),),
    ).fetchone()


def authenticate(conn: sqlite3.Connection, email: str, password: str) -> User | None:
    row = find_user_by_email(conn, email)
    if row is None:
        verify_password(password, _DUMMY_PASSWORD_HASH)
        return None
    password_matches = verify_password(password, row["password_hash"])
    if not row["active"] or not password_matches:
        return None
    return User(
        row["id"],
        row["email"],
        bool(row["is_platform_admin"]),
        bool(row["is_org_admin"]),
        row["organization_id"],
        True,
        bool(row["must_change_password"]),
    )


def set_password(conn: sqlite3.Connection, user_id: int, password: str) -> None:
    encoded = hash_password(password)
    conn.execute(
        "UPDATE users SET password_hash = ?, must_change_password = 0, "
        "updated_at = datetime('now') WHERE id = ?",
        (encoded, user_id),
    )
    conn.execute("DELETE FROM auth_sessions WHERE user_id = ?", (user_id,))
    conn.commit()


def set_user_active(conn: sqlite3.Connection, user_id: int, active: bool) -> None:
    row = conn.execute(
        "SELECT is_platform_admin, organization_id FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if row is None:
        raise LookupError("Account not found.")
    if row["is_platform_admin"]:
        raise AuthError("The platform administrator cannot be managed from this screen.")
    conn.execute(
        "UPDATE users SET active = ?, updated_at = datetime('now') WHERE id = ?",
        (int(active), user_id),
    )
    if not active:
        conn.execute("DELETE FROM auth_sessions WHERE user_id = ?", (user_id,))
    conn.commit()


def set_org_admin(conn: sqlite3.Connection, user_id: int, is_org_admin: bool) -> None:
    row = conn.execute(
        "SELECT is_platform_admin, organization_id FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if row is None:
        raise LookupError("Account not found.")
    if row["is_platform_admin"]:
        raise AuthError("The platform administrator cannot be an organization admin.")
    if row["organization_id"] is None:
        raise AuthError("Choose an organization for the account.")
    conn.execute(
        "UPDATE users SET is_org_admin = ?, updated_at = datetime('now') WHERE id = ?",
        (int(is_org_admin), user_id),
    )
    conn.commit()


def create_workspace(conn: sqlite3.Connection, name: str, organization_id: int) -> int:
    cleaned = _clean_name(name, label="workspace")
    if get_organization(conn, organization_id) is None:
        raise AuthError("Choose an existing organization.")
    try:
        cursor = conn.execute(
            "INSERT INTO workspaces (organization_id, name) VALUES (?, ?)",
            (organization_id, cleaned),
        )
    except sqlite3.IntegrityError as exc:
        raise AuthError("A workspace with that name already exists in this organization.") from exc
    conn.commit()
    return cursor.lastrowid


def add_member(conn: sqlite3.Connection, workspace_id: int, user_id: int) -> None:
    row = conn.execute(
        "SELECT is_platform_admin, organization_id FROM users WHERE id = ? AND active = 1",
        (user_id,),
    ).fetchone()
    if row is None:
        raise AuthError("Choose an active account.")
    if row["is_platform_admin"]:
        raise AuthError("The platform administrator cannot be assigned to a workspace.")
    workspace = conn.execute(
        "SELECT organization_id FROM workspaces WHERE id = ?", (workspace_id,)
    ).fetchone()
    if workspace is None:
        raise LookupError("Workspace not found.")
    if workspace["organization_id"] != row["organization_id"]:
        raise AuthError("Accounts and workspaces must belong to the same organization.")
    try:
        conn.execute(
            "INSERT INTO workspace_memberships (user_id, workspace_id) VALUES (?, ?)",
            (user_id, workspace_id),
        )
    except sqlite3.IntegrityError as exc:
        raise AuthError("That account is already assigned to this workspace.") from exc
    conn.commit()


def remove_member(conn: sqlite3.Connection, workspace_id: int, user_id: int) -> None:
    conn.execute(
        "DELETE FROM workspace_memberships WHERE workspace_id = ? AND user_id = ?",
        (workspace_id, user_id),
    )
    conn.commit()


def workspace_ids(conn: sqlite3.Connection, user_id: int) -> list[int]:
    return [
        row["workspace_id"]
        for row in conn.execute(
            "SELECT workspace_id FROM workspace_memberships WHERE user_id = ? ORDER BY workspace_id",
            (user_id,),
        )
    ]


def workspaces_for_user(conn: sqlite3.Connection, user_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT w.id, w.name FROM workspaces w "
            "JOIN workspace_memberships m ON m.workspace_id = w.id "
            "WHERE m.user_id = ? ORDER BY w.name COLLATE NOCASE",
            (user_id,),
        )
    )


def organization_workspaces(conn: sqlite3.Connection, organization_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT id, name, created_at FROM workspaces WHERE organization_id = ? "
            "ORDER BY name COLLATE NOCASE",
            (organization_id,),
        )
    )


def organization_users(conn: sqlite3.Connection, organization_id: int) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT id, email, active, is_org_admin, created_at FROM users "
            "WHERE organization_id = ? ORDER BY is_org_admin DESC, email COLLATE NOCASE",
            (organization_id,),
        )
    )


def issue_session(conn: sqlite3.Connection, user_id: int) -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM auth_sessions WHERE expires_at <= datetime('now')")
    conn.execute(
        "INSERT INTO auth_sessions (token_hash, csrf_hash, user_id, expires_at) "
        "VALUES (?, ?, ?, datetime('now', ?))",
        (
            hashlib.sha256(token.encode("ascii")).hexdigest(),
            hashlib.sha256(csrf_token.encode("ascii")).hexdigest(),
            user_id,
            f"+{SESSION_HOURS} hours",
        ),
    )
    conn.commit()
    return token, csrf_token


def _login_hash(value: str) -> str:
    return hashlib.sha256(value.strip().lower().encode("utf-8")).hexdigest()


def login_is_limited(conn: sqlite3.Connection, email: str, ip_address: str) -> bool:
    email_hash = _login_hash(email)
    ip_hash = _login_hash(ip_address or "unknown")
    row = conn.execute(
        "SELECT COUNT(*) FROM auth_login_attempts "
        "WHERE attempted_at > datetime('now', ?) AND (email_hash = ? OR ip_hash = ?)",
        (f"-{LOGIN_WINDOW_MINUTES} minutes", email_hash, ip_hash),
    ).fetchone()
    return row[0] >= LOGIN_ATTEMPT_LIMIT


def record_failed_login(conn: sqlite3.Connection, email: str, ip_address: str) -> None:
    conn.execute(
        "INSERT INTO auth_login_attempts (email_hash, ip_hash) VALUES (?, ?)",
        (_login_hash(email), _login_hash(ip_address or "unknown")),
    )
    conn.execute(
        "DELETE FROM auth_login_attempts WHERE attempted_at <= datetime('now', '-1 day')"
    )
    conn.commit()


def clear_login_attempts(conn: sqlite3.Connection, email: str, ip_address: str) -> None:
    conn.execute(
        "DELETE FROM auth_login_attempts WHERE email_hash = ? OR ip_hash = ?",
        (_login_hash(email), _login_hash(ip_address or "unknown")),
    )
    conn.commit()


def session_user(conn: sqlite3.Connection, token: str | None):
    if not token:
        return None
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row = conn.execute(
        "SELECT u.id, u.email, u.is_platform_admin, u.is_org_admin, u.organization_id, "
        "o.name AS organization_name, u.active, u.must_change_password, s.csrf_hash "
        "FROM auth_sessions s JOIN users u ON u.id = s.user_id "
        "LEFT JOIN organizations o ON o.id = u.organization_id "
        "WHERE s.token_hash = ? AND s.expires_at > datetime('now') AND u.active = 1",
        (digest,),
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"],
        "email": row["email"],
        "is_platform_admin": bool(row["is_platform_admin"]),
        "is_org_admin": bool(row["is_org_admin"]),
        "organization_id": row["organization_id"],
        "organization_name": row["organization_name"],
        "must_change_password": bool(row["must_change_password"]),
        "csrf_hash": row["csrf_hash"],
    }


def delete_session(conn: sqlite3.Connection, token: str | None) -> None:
    if token:
        conn.execute(
            "DELETE FROM auth_sessions WHERE token_hash = ?",
            (hashlib.sha256(token.encode("utf-8")).hexdigest(),),
        )
        conn.commit()


def verify_csrf(user: dict, cookie_token: str | None, submitted: str | None) -> bool:
    if not cookie_token or not submitted:
        return False
    if not hmac.compare_digest(cookie_token.encode("utf-8"), submitted.encode("utf-8")):
        return False
    digest = hashlib.sha256(submitted.encode("utf-8")).hexdigest()
    return hmac.compare_digest(digest, user["csrf_hash"])
