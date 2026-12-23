from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    pass


MATCHING_METHODS = ("decision", "chat", "none")


@dataclass(frozen=True)
class Config:
    database_dir: Path
    upload_dir: Path
    host: str
    port: int
    max_upload_mb: int
    openai_compatible: bool
    anthropic_compatible: bool
    api_endpoint: str
    api_key: str
    ocr_model: str
    input_price_per_million: float = 0.0
    output_price_per_million: float = 0.0
    log_file: Path | None = None
    secure_cookies: bool = False
    decision_model: str = ""
    match_threshold: int = 85
    matching_method: str = "decision"
    chat_model: str = ""
    chat_input_price_per_million: float | None = None
    chat_output_price_per_million: float | None = None

    @property
    def database_path(self) -> Path:
        return self.database_dir / "ibk.db"

    @property
    def decisions_url(self) -> str:
        """The Decisions API lives at the host root, not under the chat API path."""
        from urllib.parse import urlsplit

        parts = urlsplit(self.api_endpoint)
        return f"{parts.scheme}://{parts.netloc}/api/alpha/decisions"

    @property
    def log_path(self) -> Path:
        return self.log_file or self.database_dir / "ibk.log"


DEFAULTS = {
    "host": "127.0.0.1",
    "port": 8888,
    "max-upload-mb": 50,
    "openai-compatible": True,
    "anthropic-compatible": False,
    "api-endpoint": "https://openrouter.ai/api/v1",
    "api-key": "",
    "ocr-model": "",
    "input-price-per-million": 0.0,
    "output-price-per-million": 0.0,
    "log-file": "",
    "secure-cookies": False,
    "decision-model": "",
    "match-threshold": 85,
    "matching-method": "decision",
    "chat-model": "",
    "chat-input-price-per-million": None,
    "chat-output-price-per-million": None,
}


def load_config(path: Path) -> Config:
    try:
        with path.open("rb") as fh:
            raw = tomllib.load(fh)
    except FileNotFoundError as exc:
        raise ConfigError(f"Config file not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Config file is not valid TOML: {exc}") from exc

    general = raw.get("general")
    if not isinstance(general, dict):
        raise ConfigError("Config must contain a [general] table")

    unknown = set(general) - set(DEFAULTS) - {"database-dir", "upload-dir"}
    if unknown:
        raise ConfigError(f"Unknown config keys: {', '.join(sorted(unknown))}")

    if "database-dir" not in general:
        raise ConfigError("database-dir is required")
    database_dir = Path(general["database-dir"]).expanduser()
    upload_dir = Path(general.get("upload-dir", database_dir / "uploads")).expanduser()

    values = {**DEFAULTS, **general}
    port = values["port"]
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ConfigError("port must be an integer from 1 to 65535")
    max_upload = values["max-upload-mb"]
    if not isinstance(max_upload, int) or max_upload < 1:
        raise ConfigError("max-upload-mb must be a positive integer")
    for key in ("openai-compatible", "anthropic-compatible", "secure-cookies"):
        if not isinstance(values[key], bool):
            raise ConfigError(f"{key} must be true or false")
    host = str(values["host"])
    if host not in ("127.0.0.1", "localhost", "::1") and not values["secure-cookies"]:
        raise ConfigError("secure-cookies must be true when binding beyond localhost.")
    for key in ("input-price-per-million", "output-price-per-million"):
        value = values[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ConfigError(f"{key} must be a number of zero or more")
    for key in ("chat-input-price-per-million", "chat-output-price-per-million"):
        value = values[key]
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0):
            raise ConfigError(f"{key} must be a number of zero or more")
    threshold = values["match-threshold"]
    if isinstance(threshold, bool) or not isinstance(threshold, int) or not 1 <= threshold <= 100:
        raise ConfigError("match-threshold must be a whole number from 1 to 100")
    matching_method = str(values["matching-method"]).strip().lower()
    if matching_method not in MATCHING_METHODS:
        raise ConfigError(f"matching-method must be one of: {', '.join(MATCHING_METHODS)}")
    log_value = str(values["log-file"]).strip()

    return Config(
        database_dir=database_dir,
        upload_dir=upload_dir,
        host=host,
        port=port,
        max_upload_mb=max_upload,
        openai_compatible=values["openai-compatible"],
        anthropic_compatible=values["anthropic-compatible"],
        api_endpoint=str(values["api-endpoint"]),
        api_key=str(values["api-key"]),
        ocr_model=str(values["ocr-model"]),
        input_price_per_million=float(values["input-price-per-million"]),
        output_price_per_million=float(values["output-price-per-million"]),
        log_file=Path(log_value).expanduser() if log_value else None,
        secure_cookies=values["secure-cookies"],
        decision_model=str(values["decision-model"]),
        match_threshold=threshold,
        matching_method=matching_method,
        chat_model=str(values["chat-model"]),
        chat_input_price_per_million=(
            None if values["chat-input-price-per-million"] is None else float(values["chat-input-price-per-million"])
        ),
        chat_output_price_per_million=(
            None if values["chat-output-price-per-million"] is None else float(values["chat-output-price-per-million"])
        ),
    )
