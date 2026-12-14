from pathlib import Path

import pymupdf

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_bytes() -> bytes:
    return (FIXTURES / "full-sample-qb.IIF").read_bytes()


def pdf_bytes(text: str = "Statement") -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    data = document.tobytes()
    document.close()
    return data
