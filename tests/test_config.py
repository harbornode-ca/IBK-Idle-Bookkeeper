import pytest

from ibk.config import ConfigError, load_config


def test_loads_full_config(write_config, tmp_path):
    path = write_config(
        f"""
[general]
database-dir = "{tmp_path / 'db'}"
upload-dir = "{tmp_path / 'up'}"
host = "0.0.0.0"
secure-cookies = true
port = 9000
max-upload-mb = 10
openai-compatible = true
anthropic-compatible = false
api-endpoint = "https://example.test/v1"
api-key = "k"
ocr-model = "vision"
"""
    )
    config = load_config(path)
    assert config.database_path == tmp_path / "db" / "ibk.db"
    assert config.upload_dir == tmp_path / "up"
    assert config.host == "0.0.0.0"
    assert config.secure_cookies is True
    assert config.port == 9000
    assert config.max_upload_mb == 10


def test_defaults_apply(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path}"\n')
    config = load_config(path)
    assert config.host == "127.0.0.1"
    assert config.port == 8888
    assert config.max_upload_mb == 50
    assert config.upload_dir == tmp_path / "uploads"
    assert config.secure_cookies is False


def test_allows_plain_http_lan_bind_without_secure_cookies(write_config, tmp_path):
    # Configs written for 0.4+ (auth) carry secure-cookies; 0.3 accepts and ignores it.
    path = write_config(
        f'[general]\ndatabase-dir = "{tmp_path}"\nhost = "0.0.0.0"\nsecure-cookies = false\n'
    )
    config = load_config(path)
    assert config.host == "0.0.0.0"
    assert config.secure_cookies is False


@pytest.mark.parametrize(
    "body, message",
    [
        ("", "[general]"),
        ('[general]\nhost = "x"\n', "database-dir is required"),
        ('[general]\ndatabase-dir = "/x"\nport = 0\n', "port"),
        ('[general]\ndatabase-dir = "/x"\nmax-upload-mb = 0\n', "max-upload-mb"),
        ('[general]\ndatabase-dir = "/x"\nopenai-compatible = "yes"\n', "openai-compatible"),
        ('[general]\ndatabase-dir = "/x"\nsecure-cookies = "yes"\n', "secure-cookies"),
        ('[general]\ndatabase-dir = "/x"\nbogus = 1\n', "Unknown config keys: bogus"),
    ],
)
def test_rejects_invalid(write_config, body, message):
    with pytest.raises(ConfigError, match=message):
        load_config(write_config(body))


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml")
