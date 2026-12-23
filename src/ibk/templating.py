from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.templating import Jinja2Templates

PACKAGE_DIR = Path(__file__).parent
templates = Jinja2Templates(directory=PACKAGE_DIR / "templates")


def _static_version() -> str:
    """Changes when app assets change, so browsers do not keep stale copies."""
    digest = hashlib.sha256()
    for name in ("css/app.css", "js/app.js", "favicon.png"):
        path = PACKAGE_DIR / "static" / name
        digest.update(name.encode("utf-8"))
        digest.update(str(path.stat().st_mtime_ns).encode("utf-8"))
        digest.update(str(path.stat().st_size).encode("utf-8"))
    return digest.hexdigest()[:12]


templates.env.globals["static_version"] = _static_version()
