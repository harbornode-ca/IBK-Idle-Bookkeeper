"""Builds the statement analysis client from config.toml."""

from __future__ import annotations

from ibk.config import Config
from ibk.services.chat_matching import ChatMatchingClient
from ibk.services.decisions import DecisionClient
from ibk.services.extraction import Extractor, OpenAICompatibleExtractor
from ibk.services.matching import AIServices
from ibk.services.pricing import format_prices

PLACEHOLDER_PREFIX = "put-"


def _configured(value: str) -> bool:
    return bool(value.strip()) and not value.strip().startswith(PLACEHOLDER_PREFIX)


def unavailable_reason(config: Config) -> str:
    if not config.openai_compatible:
        if config.anthropic_compatible:
            return "Anthropic-compatible endpoints are not supported yet. Set openai-compatible = true in config.toml."
        return "No AI endpoint is enabled. Set openai-compatible = true in config.toml."
    missing = []
    if not _configured(config.api_key):
        missing.append("api-key")
    if not _configured(config.ocr_model):
        missing.append("ocr-model")
    if not config.api_endpoint.strip():
        missing.append("api-endpoint")
    if missing:
        return f"Statement analysis needs {', '.join(missing)} set in config.toml."
    return ""


def build_extractor(config: Config) -> Extractor | None:
    if unavailable_reason(config):
        return None
    return OpenAICompatibleExtractor(
        config.api_endpoint,
        config.api_key,
        config.ocr_model,
        input_price_per_million=config.input_price_per_million,
        output_price_per_million=config.output_price_per_million,
    )


def model_summary(config: Config) -> str:
    return f"AI model {config.ocr_model}: {format_prices(config.input_price_per_million, config.output_price_per_million)}"


def build_ai_services(config: Config) -> AIServices:
    """Builds only the configured AI matching method. The default is the decision model."""
    method = config.matching_method
    threshold = float(config.match_threshold)
    key_ok = config.openai_compatible and _configured(config.api_key) and bool(config.api_endpoint.strip())
    decider = None

    if method == "decision" and _configured(config.api_key) and _configured(config.decision_model) and config.api_endpoint.strip():
        decider = DecisionClient(config.decisions_url, config.api_key, config.decision_model)
    elif method == "chat" and key_ok:
        dedicated_chat_model = _configured(config.chat_model)
        chat_model = config.chat_model if dedicated_chat_model else config.ocr_model
        if _configured(chat_model):
            input_price = (
                config.chat_input_price_per_million
                if dedicated_chat_model and config.chat_input_price_per_million is not None
                else config.input_price_per_million
            )
            output_price = (
                config.chat_output_price_per_million
                if dedicated_chat_model and config.chat_output_price_per_million is not None
                else config.output_price_per_million
            )
            decider = ChatMatchingClient(
                config.api_endpoint,
                config.api_key,
                chat_model,
                input_price_per_million=input_price,
                output_price_per_million=output_price,
            )
    return AIServices(decider=decider, threshold=threshold, method=method)


def matching_summary(services: AIServices) -> str:
    if services.method == "chat" and services.decider is not None:
        detail = f"chat model {getattr(services.decider, 'model', '')}".rstrip()
    elif services.method == "decision" and services.decider is not None:
        detail = f"decision model {getattr(services.decider, 'model', '')} (Decisions API)".replace("  ", " ")
    elif services.method == "none":
        return "Matching: learned rules and name matches only (AI matching disabled)"
    else:
        return "Matching: learned rules and name matches only (selected AI matching method unavailable)"
    return f"Matching: {detail}, threshold {services.threshold:.0f}%"
