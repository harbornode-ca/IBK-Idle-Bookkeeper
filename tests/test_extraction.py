import json

import httpx
import pymupdf
import pytest

from ibk.services import extraction
from ibk.services.extraction import ExtractionError, OpenAICompatibleExtractor, Page


def make_pdf(path, pages=1, text="Statement line"):
    document = pymupdf.open()
    for number in range(pages):
        page = document.new_page()
        page.insert_text((72, 72), f"{text} {number + 1}")
    document.save(path)
    document.close()
    return path


def test_prepare_pdf_renders_one_page_each_with_its_text(tmp_path):
    pdf = make_pdf(tmp_path / "s.pdf", pages=2)
    pages = extraction.prepare_pages(pdf)
    assert len(pages) == 2
    assert all(page.mime == "image/png" and page.data[:4] == b"\x89PNG" for page in pages)
    assert "Statement line 1" in pages[0].text and "Statement line 2" in pages[1].text
    assert "Statement line 2" not in pages[0].text


def test_prepare_image_passes_through(tmp_path):
    image = tmp_path / "cheque.JPG"
    image.write_bytes(b"\xff\xd8\xff")
    [page] = extraction.prepare_pages(image)
    assert (page.mime, page.data, page.text) == ("image/jpeg", b"\xff\xd8\xff", "")


def test_prepare_rejects_bad_files(tmp_path):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    with pytest.raises(ExtractionError, match="could not be opened"):
        extraction.prepare_pages(broken)
    text = tmp_path / "notes.txt"
    text.write_text("x")
    with pytest.raises(ExtractionError, match="Only PDF"):
        extraction.prepare_pages(text)


def test_prepare_enforces_page_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(extraction, "MAX_PAGES", 1)
    with pytest.raises(ExtractionError, match="more than 1 pages"):
        extraction.prepare_pages(make_pdf(tmp_path / "long.pdf", pages=2))


def test_openai_request_shape_and_result():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        content = '```json\n{"transactions": []}\n```'
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client = OpenAICompatibleExtractor("https://example.test/v1/", "secret", "vision-x", transport=httpx.MockTransport(handler))
    result = client.extract(Page("image/png", b"abc", "text layer"), page_number=2, page_count=3, account_kind="credit", period_hint="2026-11-01 to 2026-11-30")
    assert result.data == {"transactions": []}
    assert (result.prompt_tokens, result.completion_tokens, result.cost_usd) == (0, 0, 0.0)
    assert seen["url"] == "https://example.test/v1/chat/completions"
    assert seen["auth"] == "Bearer secret"
    assert seen["body"]["model"] == "vision-x"
    parts = seen["body"]["messages"][1]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "page 2 of 3" in parts[0]["text"] and "a credit card" in parts[0]["text"]
    assert "2026-11-01 to 2026-11-30" in parts[0]["text"] and "text layer" in parts[0]["text"]


@pytest.mark.parametrize(
    "handler, message",
    [
        (lambda r: httpx.Response(500), "HTTP 500"),
        (lambda r: httpx.Response(200, json={"oops": 1}), "unexpected response"),
        (lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "no json"}}]}), "not valid JSON"),
    ],
)
def test_openai_errors_are_user_facing(handler, message):
    client = OpenAICompatibleExtractor("https://example.test/v1", "k", "m", transport=httpx.MockTransport(handler))
    with pytest.raises(ExtractionError, match=message):
        client.extract(Page("image/png", b"x", ""), page_number=1, page_count=1, account_kind="bank", period_hint="")


def test_connection_errors_are_user_facing():
    def handler(request):
        raise httpx.ConnectError("down", request=request)

    client = OpenAICompatibleExtractor("https://example.test/v1", "k", "m", transport=httpx.MockTransport(handler))
    with pytest.raises(ExtractionError, match="could not be reached"):
        client.extract(Page("image/png", b"x", ""), page_number=1, page_count=1, account_kind="bank", period_hint="")


def test_parse_extraction_cleans_values_and_flags_problems():
    data = {
        "period_start": "2026-11-01",
        "period_end": "2026-11-30",
        "transactions": [
            {"date": "2026-11-03", "description": "  Shop   ", "amount": "1,234.5"},
            {"date": "11/04", "description": "", "amount": -10, "year_inferred": True},
            {"date": "2026-11-05", "description": "Fee", "amount": None, "cheque_number": " 12 "},
            "not a dict",
        ],
        "warnings": ["blurred line"],
    }
    result = extraction.parse_extraction(data)
    first, second, third = result.transactions
    assert (first.description, first.amount_cents, first.flags) == ("Shop", 123450, [])
    assert second.txn_date == "" and "Date needs review" in second.flags and "Description is missing" in second.flags
    assert third.amount_cents is None and third.cheque_number == "12"
    assert result.warnings == ["blurred line"]
    assert (result.period_start, result.period_end) == ("2026-11-01", "2026-11-30")


def test_parse_extraction_requires_transactions_list():
    with pytest.raises(ExtractionError, match="no transactions list"):
        extraction.parse_extraction({"transactions": "nope"})


def test_usage_and_reported_cost_are_read_from_response():
    def handler(request):
        body = {"choices": [{"message": {"content": '{"transactions": []}'}}],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 300, "cost": 0.0051}}
        return httpx.Response(200, json=body)

    client = OpenAICompatibleExtractor("https://example.test/v1", "k", "m", 3.0, 15.0, transport=httpx.MockTransport(handler))
    result = client.extract(Page("image/png", b"x", ""), page_number=1, page_count=1, account_kind="bank", period_hint="")
    assert (result.prompt_tokens, result.completion_tokens) == (1200, 300)
    assert result.cost_usd == pytest.approx(0.0051)


def test_cost_is_priced_from_config_when_provider_reports_none():
    def handler(request):
        body = {"choices": [{"message": {"content": '{"transactions": []}'}}],
                "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 100_000}}
        return httpx.Response(200, json=body)

    client = OpenAICompatibleExtractor("https://example.test/v1", "k", "m", 3.0, 15.0, transport=httpx.MockTransport(handler))
    result = client.extract(Page("image/png", b"x", ""), page_number=1, page_count=1, account_kind="bank", period_hint="")
    assert result.cost_usd == pytest.approx(3.0 + 1.5)


def test_missing_usage_counts_as_zero():
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"transactions": []}'}}]})

    client = OpenAICompatibleExtractor("https://example.test/v1", "k", "m", 3.0, 15.0, transport=httpx.MockTransport(handler))
    result = client.extract(Page("image/png", b"x", ""), page_number=1, page_count=1, account_kind="bank", period_hint="")
    assert (result.prompt_tokens, result.completion_tokens, result.cost_usd) == (0, 0, 0.0)
