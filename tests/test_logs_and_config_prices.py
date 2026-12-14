import logging

import pytest

from ibk.config import ConfigError, load_config
from ibk.services.logs import LOGGER_NAME, setup_logging


def test_price_and_log_settings_load(write_config, tmp_path):
    path = write_config(f'''[general]
database-dir = "{tmp_path}"
input-price-per-million = 3
output-price-per-million = 15.5
log-file = "{tmp_path / 'custom.log'}"
''')
    config = load_config(path)
    assert (config.input_price_per_million, config.output_price_per_million) == (3.0, 15.5)
    assert config.log_path == tmp_path / "custom.log"


def test_log_defaults_to_database_dir(write_config, tmp_path):
    config = load_config(write_config(f'[general]\ndatabase-dir = "{tmp_path}"\n'))
    assert config.log_path == tmp_path / "ibk.log"
    assert config.input_price_per_million == 0.0


@pytest.mark.parametrize("value", ["-1", '"three"', "true"])
def test_bad_prices_are_rejected(write_config, tmp_path, value):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path}"\ninput-price-per-million = {value}\n')
    with pytest.raises(ConfigError, match="input-price-per-million"):
        load_config(path)


def test_log_lines_go_to_the_file_once_per_setup(tmp_path, capsys):
    log_file = tmp_path / "logs" / "ibk.log"
    setup_logging(log_file)
    setup_logging(log_file)  # a second start must not duplicate lines
    logging.getLogger(f"{LOGGER_NAME}.test").info("hello log")
    for handler in logging.getLogger(LOGGER_NAME).handlers:
        handler.flush()
    text = log_file.read_text(encoding="utf-8")
    assert text.count("hello log") == 1
    assert "INFO hello log" in text
    assert "hello log" in capsys.readouterr().out
    setup_logging(tmp_path / "other.log")
    logging.getLogger(LOGGER_NAME).handlers  # keep the handler set valid for later tests


def test_matching_settings_load_and_default(write_config, tmp_path):
    config = load_config(write_config(f'[general]\ndatabase-dir = "{tmp_path}"\n'))
    assert config.match_threshold == 85 and config.decision_model == ""
    assert config.matching_method == "decision"
    assert config.chat_model == ""
    assert config.chat_input_price_per_million is None
    assert config.chat_output_price_per_million is None
    config = load_config(write_config(
        f'[general]\ndatabase-dir = "{tmp_path}"\ndecision-model = "typesafe/jev-1.14"\nmatch-threshold = 90\n'
        'chat-model = "text-model"\nchat-input-price-per-million = 1.5\nchat-output-price-per-million = 6\n'))
    assert config.decision_model == "typesafe/jev-1.14" and config.match_threshold == 90
    assert config.chat_model == "text-model"
    assert config.chat_input_price_per_million == pytest.approx(1.5)
    assert config.chat_output_price_per_million == pytest.approx(6.0)


@pytest.mark.parametrize("value", ["0", "101", "85.5", '"high"'])
def test_bad_match_threshold_is_rejected(write_config, tmp_path, value):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path}"\nmatch-threshold = {value}\n')
    with pytest.raises(ConfigError, match="match-threshold"):
        load_config(path)


def test_decisions_url_is_at_the_host_root(write_config, tmp_path):
    config = load_config(write_config(f'[general]\ndatabase-dir = "{tmp_path}"\napi-endpoint = "https://openrouter.ai/api/v1"\n'))
    assert config.decisions_url == "https://openrouter.ai/api/alpha/decisions"


def test_matching_services_stay_off_with_placeholders(write_config, tmp_path):
    from ibk.ai import build_ai_services, matching_summary

    config = load_config(write_config(
        f'[general]\ndatabase-dir = "{tmp_path}"\napi-key = "put-key-here"\n'
        'decision-model = "put-decision-model-here"\n'))
    services = build_ai_services(config)
    assert services.decider is None
    assert "learned rules and name matches only" in matching_summary(services)


def test_matching_services_default_to_decision_only(write_config, tmp_path):
    from ibk.ai import build_ai_services, matching_summary
    from ibk.services.decisions import DecisionClient

    config = load_config(write_config(
        f'[general]\ndatabase-dir = "{tmp_path}"\napi-key = "sk-real"\nocr-model = "vision-model"\n'
        'decision-model = "typesafe/jev-1.14"\nmatch-threshold = 85\n'))
    services = build_ai_services(config)
    assert config.matching_method == "decision"
    assert services.method == "decision"
    assert isinstance(services.decider, DecisionClient)
    assert services.decider.model == "typesafe/jev-1.14"
    assert services.decider.url == "https://openrouter.ai/api/alpha/decisions"
    assert "decision model typesafe/jev-1.14" in matching_summary(services)
    assert "threshold 85%" in matching_summary(services)


def test_matching_method_chat_selects_chat_only(write_config, tmp_path):
    from ibk.ai import build_ai_services, matching_summary
    from ibk.services.chat_matching import ChatMatchingClient

    config = load_config(write_config(
        f'[general]\ndatabase-dir = "{tmp_path}"\napi-key = "sk-real"\nocr-model = "vision-model"\n'
        'input-price-per-million = 3\noutput-price-per-million = 15\n'
        'decision-model = "typesafe/jev-1.14"\nmatching-method = "chat"\n'))
    services = build_ai_services(config)
    assert services.method == "chat"
    assert isinstance(services.decider, ChatMatchingClient)
    assert services.decider.model == "vision-model"  # blank chat-model falls back to ocr-model
    assert services.decider.input_price_per_million == 3.0
    assert services.decider.output_price_per_million == 15.0
    assert "chat model vision-model" in matching_summary(services)


def test_matching_method_chat_uses_dedicated_chat_model(write_config, tmp_path):
    from ibk.ai import build_ai_services, matching_summary
    from ibk.services.chat_matching import ChatMatchingClient

    config = load_config(write_config(
        f'[general]\ndatabase-dir = "{tmp_path}"\napi-key = "sk-real"\nocr-model = "vision-model"\n'
        'input-price-per-million = 3\noutput-price-per-million = 15\n'
        'chat-model = "text-model"\nchat-input-price-per-million = 1.5\nchat-output-price-per-million = 6\nmatching-method = "chat"\n'))
    services = build_ai_services(config)
    assert isinstance(services.decider, ChatMatchingClient)
    assert services.decider.model == "text-model"
    assert services.decider.input_price_per_million == pytest.approx(1.5)
    assert services.decider.output_price_per_million == pytest.approx(6.0)
    assert "chat model text-model" in matching_summary(services)


def test_matching_method_chat_placeholder_falls_back_to_ocr(write_config, tmp_path):
    from ibk.ai import build_ai_services
    from ibk.services.chat_matching import ChatMatchingClient

    config = load_config(write_config(
        f'[general]\ndatabase-dir = "{tmp_path}"\napi-key = "sk-real"\nocr-model = "vision-model"\n'
        'chat-model = "put-chat-model-here"\nmatching-method = "chat"\n'))
    services = build_ai_services(config)
    assert isinstance(services.decider, ChatMatchingClient)
    assert services.decider.model == "vision-model"


def test_matching_method_none_disables_ai_stages(write_config, tmp_path):
    from ibk.ai import build_ai_services, matching_summary

    config = load_config(write_config(
        f'[general]\ndatabase-dir = "{tmp_path}"\napi-key = "sk-real"\nocr-model = "vision-model"\n'
        'decision-model = "typesafe/jev-1.14"\nmatching-method = "none"\n'))
    services = build_ai_services(config)
    assert services.decider is None
    assert "AI matching disabled" in matching_summary(services)


@pytest.mark.parametrize("value", ['"hybrid"', '"embedding"', '"decisions"', '""', "true"])
def test_bad_matching_method_is_rejected(write_config, tmp_path, value):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path}"\nmatching-method = {value}\n')
    with pytest.raises(ConfigError, match="matching-method must be one of"):
        load_config(path)


@pytest.mark.parametrize(
    "key, value",
    [
        ("chat-input-price-per-million", "-1"),
        ("chat-output-price-per-million", '"six"'),
        ("chat-input-price-per-million", "true"),
    ],
)
def test_bad_chat_prices_are_rejected(write_config, tmp_path, key, value):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path}"\n{key} = {value}\n')
    with pytest.raises(ConfigError, match=key):
        load_config(path)
