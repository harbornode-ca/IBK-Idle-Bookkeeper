"""Choice questions to a Decisions-API model (TypeSafe Jev). Fails closed: no clear answer means no match."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import httpx

from ibk.services.ai_errors import AIServiceError


@dataclass(frozen=True)
class Choice:
    name: str | None
    confidence: float  # 0..1, the probability of the winning option
    cost_usd: float = 0.0  # provider-reported cost of the call


class Chooser(Protocol):
    """Anything that can pick one option for a description, with a confidence."""

    def choose(self, state: str, instructions: str, options: list[str]) -> Choice: ...


class DecisionClient:
    def __init__(
        self,
        url: str,
        api_key: str,
        model: str,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 10.0,
    ):
        self.url = url
        self.model = model
        self.client = httpx.Client(timeout=httpx.Timeout(timeout), transport=transport, headers={"Authorization": f"Bearer {api_key}"})

    def choose(self, state: str, instructions: str, options: list[str]) -> Choice:
        """Picks one of options. Returns name=None when the model refuses, skips, or abstains."""
        keys = {f"o{i}": name for i, name in enumerate(options, start=1)}
        body = {
            "model": self.model,
            "state": state,
            "questions": {
                "match": {
                    "type": "choice",
                    "instructions": instructions,
                    "criteria": {key: name for key, name in keys.items()},
                }
            },
        }
        try:
            response = self.client.post(self.url, json=body)
        except httpx.HTTPError as exc:
            raise AIServiceError(f"decision service unreachable ({exc.__class__.__name__})") from exc
        if response.status_code >= 400:
            raise AIServiceError(f"decision service returned HTTP {response.status_code}")
        try:
            payload = response.json()
            answer = payload["answers"]["match"]
        except (KeyError, TypeError, ValueError) as exc:
            raise AIServiceError("decision service returned an unexpected response") from exc
        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        cost = usage.get("cost")
        cost = float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else 0.0
        if not isinstance(answer, dict) or answer.get("type") != "choice":
            return Choice(None, 0.0, cost)
        winner = keys.get(str(answer.get("choice")))
        confidence = answer.get("confidence")
        if winner is None or not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
            return Choice(None, 0.0, cost)
        return Choice(winner, float(confidence), cost)
