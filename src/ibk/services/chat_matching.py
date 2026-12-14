"""Chat-model choices for matching. Uses the OpenAI-compatible chat endpoint."""

from __future__ import annotations

import httpx

from ibk.services.decisions import Choice
from ibk.services.ai_errors import AIServiceError
from ibk.services.extraction import ExtractionError, parse_json_object
from ibk.services.pricing import cost_for

SYSTEM_PROMPT = (
    "You match bank and credit card descriptions to one option from a supplied list. "
    'Reply with only a JSON object: {"choice": <one option copied exactly>, "confidence": <integer 0-100>}. '
    "No other text."
)


class ChatMatchingClient:
    """Asks a chat model to choose. Confidence is the model's self-reported 0-100 value."""

    kind = "chat"

    def __init__(
        self,
        endpoint: str,
        api_key: str,
        model: str,
        input_price_per_million: float = 0.0,
        output_price_per_million: float = 0.0,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 10.0,
    ):
        self.url = endpoint.rstrip("/") + "/chat/completions"
        self.model = model
        self.input_price_per_million = input_price_per_million
        self.output_price_per_million = output_price_per_million
        self.client = httpx.Client(
            timeout=httpx.Timeout(timeout),
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"},
        )

    def choose(self, state: str, instructions: str, options: list[str]) -> Choice:
        prompt = (
            f"{instructions}\n\n{state}\n\nOptions:\n"
            + "\n".join(f"- {option}" for option in options)
        )
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        }
        try:
            response = self.client.post(self.url, json=body)
        except httpx.HTTPError as exc:
            raise AIServiceError(f"chat service unreachable ({exc.__class__.__name__})") from exc
        if response.status_code >= 400:
            raise AIServiceError(f"chat service returned HTTP {response.status_code}")
        try:
            payload = response.json()
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise AIServiceError("chat service returned an unexpected response") from exc

        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        reported = usage.get("cost")
        if isinstance(reported, (int, float)) and not isinstance(reported, bool):
            cost = float(reported)
        else:
            prompt_tokens = usage.get("prompt_tokens")
            completion_tokens = usage.get("completion_tokens")
            cost = cost_for(
                int(prompt_tokens) if isinstance(prompt_tokens, (int, float)) and not isinstance(prompt_tokens, bool) else 0,
                int(completion_tokens) if isinstance(completion_tokens, (int, float)) and not isinstance(completion_tokens, bool) else 0,
                self.input_price_per_million,
                self.output_price_per_million,
            )
        if not isinstance(content, str):
            return Choice(None, 0.0, cost)
        try:
            answer = parse_json_object(content)
        except ExtractionError:
            return Choice(None, 0.0, cost)
        choice = str(answer.get("choice", "")).strip()
        if choice.lower() == "none" and any(option.lower().endswith("no matching option") for option in options):
            choice = next(option for option in options if option.lower().endswith("no matching option"))
        confidence = answer.get("confidence")
        if (
            choice not in options
            or isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not 0 <= float(confidence) <= 100
        ):
            return Choice(None, 0.0, cost)
        return Choice(choice, float(confidence) / 100, cost)
