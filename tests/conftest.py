import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ibk.app import create_app
from ibk.config import load_config
from ibk.db import connect, init_db


@pytest.fixture
def write_config(tmp_path: Path):
    def _write(body: str) -> Path:
        path = tmp_path / "config.toml"
        path.write_text(body, encoding="utf-8")
        return path

    return _write


@pytest.fixture
def ibk_client(write_config, tmp_path: Path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    app = create_app(load_config(path))
    with TestClient(app) as client:
        yield client


@pytest.fixture
def db(tmp_path: Path) -> sqlite3.Connection:
    path = tmp_path / "service.db"
    init_db(path)
    conn = connect(path)
    yield conn
    conn.close()


class FakeExtractor:
    """Stands in for the AI service. Returns the payload it was given."""

    def __init__(self, payload: dict, prompt_tokens: int = 1000, completion_tokens: int = 500, cost_usd: float = 0.0):
        self.payload = payload
        self.usage = (prompt_tokens, completion_tokens, cost_usd)
        self.calls: list[tuple[int, str]] = []

    def extract(self, page, *, page_number, page_count, account_kind, period_hint):
        from ibk.services.extraction import ExtractionResult

        self.calls.append((page_number, account_kind))
        prompt_tokens, completion_tokens, cost = self.usage
        return ExtractionResult(self.payload, prompt_tokens, completion_tokens, cost)


STATEMENT_PAYLOAD = {
    "account_last4": "1234",
    "currency": "CAD",
    "period_start": "2026-11-01",
    "period_end": "2026-11-30",
    "transactions": [
        {"date": "2026-11-03", "description": "POS RICKS OFFICE SUPERSTORE 55", "amount": -120.00},
        {"date": "2026-11-05", "description": "E-TRANSFER KITCHENER BLADES 556", "amount": 300.00},
        {"date": "2026-11-08", "description": "PAYMENT THANK YOU 9981", "amount": -500.00},
        {"date": "2026-11-10", "description": "DEPOSIT CASH 77", "amount": 40.00},
        {"date": "2026-11-12", "description": "CHEQUE 1234 DANS AUTO EMPORIUM", "amount": -75.50,
         "cheque_number": "1234", "notes": "Brake repair"},
    ],
    "warnings": [],
}


@pytest.fixture
def fake_extractor() -> FakeExtractor:
    import copy

    return FakeExtractor(copy.deepcopy(STATEMENT_PAYLOAD))


@pytest.fixture
def ai_client(write_config, tmp_path: Path, fake_extractor):
    from ibk.app import create_app

    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    app = create_app(load_config(path), extractor=fake_extractor, inline_worker=True)
    with TestClient(app) as client:
        yield client



class FakeDecider:
    """Answers with (name, confidence) for the first key found in the state text."""

    model = "fake-decider"

    def __init__(self, answers: dict[str, tuple[str | None, float]], fail: bool = False):
        self.answers = answers
        self.fail = fail
        self.calls: list[str] = []

    def choose(self, state, instructions, options):
        from ibk.services.ai_errors import AIServiceError
        from ibk.services.decisions import Choice

        self.calls.append(state)
        if self.fail:
            raise AIServiceError("decision service unreachable")
        for key, (name, confidence) in self.answers.items():
            if key in state:
                return Choice(name, confidence)
        return Choice(None, 0.0)
