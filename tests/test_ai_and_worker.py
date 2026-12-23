from ibk.ai import build_extractor, unavailable_reason
from ibk.app import create_app
from ibk.config import Config, load_config
from conftest import FakeExtractor, STATEMENT_PAYLOAD
from helpers import fixture_bytes, pdf_bytes


def config_with(tmp_path, **overrides):
    values = dict(
        database_dir=tmp_path, upload_dir=tmp_path / "uploads", host="127.0.0.1", port=8888, max_upload_mb=50,
        openai_compatible=True, anthropic_compatible=False, api_endpoint="https://example.test/v1",
        api_key="real-key", ocr_model="vision",
    )
    values.update(overrides)
    return Config(**values)


def test_unavailable_reasons(tmp_path):
    assert unavailable_reason(config_with(tmp_path)) == ""
    assert "api-key" in unavailable_reason(config_with(tmp_path, api_key="put-key-here"))
    assert "ocr-model" in unavailable_reason(config_with(tmp_path, ocr_model=""))
    assert "not supported yet" in unavailable_reason(config_with(tmp_path, openai_compatible=False, anthropic_compatible=True))
    assert "openai-compatible = true" in unavailable_reason(config_with(tmp_path, openai_compatible=False))


def test_build_extractor_only_when_configured(tmp_path):
    assert build_extractor(config_with(tmp_path, api_key="")) is None
    assert build_extractor(config_with(tmp_path)) is not None


def test_threaded_worker_analyses_in_background(write_config, tmp_path):
    from fastapi.testclient import TestClient
    import re
    import time as clock

    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    app = create_app(load_config(path), extractor=FakeExtractor(STATEMENT_PAYLOAD), inline_worker=False)
    with TestClient(app) as client:
        from conftest import prepare_authenticated_client

        prepare_authenticated_client(client, path)
        response = client.post("/clients", data={"name": "Threaded", "show_archived": "0"})
        cid = re.search(r'href="/clients/(\d+)">Threaded</a>', response.text).group(1)
        location = client.post(f"/clients/{cid}/quickbooks/import", data={"reference": "L"},
                               files={"file": ("a.iif", fixture_bytes())}, follow_redirects=False).headers["location"]
        client.post(f"{location}/apply")
        client.post(f"/clients/{cid}/statements/upload", data={"account": "Chequing", "reference": "BG"},
                    files=[("files", ("s.pdf", pdf_bytes(), "application/pdf"))], follow_redirects=False)
        deadline = clock.time() + 10
        while clock.time() < deadline:
            page = client.get(f"/clients/{cid}/statements").text
            if "Analyzed" in page and "/review" in page:
                break
            clock.sleep(0.1)
        assert re.search(rf'/clients/{cid}/statements/\d+/review', page)


def test_model_summary_has_prices(tmp_path):
    from ibk.ai import model_summary

    config = config_with(tmp_path, ocr_model="vision-x", input_price_per_million=3.0, output_price_per_million=15.0)
    assert model_summary(config) == (
        "AI model vision-x: $3.00 per 1M input tokens, $15.00 per 1M output tokens"
    )
