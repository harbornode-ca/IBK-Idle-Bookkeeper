from pathlib import Path

import pytest

from ibk.services import qb_imports
from ibk.services.clients import create_client
from ibk.services.qb_imports import QbImportError

FIXTURE = Path(__file__).parent / "fixtures" / "full-sample-qb.IIF"


@pytest.fixture
def client_id(db):
    return create_client(db, "Sample Name").id


@pytest.fixture
def upload_dir(tmp_path):
    return tmp_path / "uploads"


def analyze(db, upload_dir, client_id, data, reference="QB lists", max_bytes=50 * 1024 * 1024):
    return qb_imports.analyze_upload(db, upload_dir, max_bytes, client_id, reference, "list.iif", data)


def fixture_bytes():
    return FIXTURE.read_bytes()


def edited(data: bytes, drop_line_prefix=None, replace=None) -> bytes:
    lines = data.decode("cp1252").split("\r\n")
    out = []
    for line in lines:
        if drop_line_prefix and line.startswith(drop_line_prefix):
            continue
        if replace and line.startswith(replace[0]):
            line = line.replace(replace[1], replace[2])
        out.append(line)
    return "\r\n".join(out).encode("cp1252")


def test_first_import_is_all_new_and_stores_file(db, client_id, upload_dir):
    import_id = analyze(db, upload_dir, client_id, fixture_bytes())
    review = qb_imports.review(db, client_id, import_id)
    totals = {s.key: (s.total, s.new, s.changed, s.missing) for s in review.sections}
    assert totals == {
        "accounts": (4, 4, 0, 0),
        "customers": (29, 29, 0, 0),
        "expense_accounts": (26, 26, 0, 0),
        "payment_methods": (11, 11, 0, 0),
        "tax_codes": (18, 18, 0, 0),
        "vendors": (26, 26, 0, 0),
    }
    assert review.warning is None
    stored = list(upload_dir.glob("quickbooks/*.iif"))
    assert len(stored) == 1 and stored[0].read_bytes() == fixture_bytes()


def test_nothing_changes_until_applied(db, client_id, upload_dir):
    analyze(db, upload_dir, client_id, fixture_bytes())
    assert qb_imports.stored_items(db, client_id) == []
    assert qb_imports.latest_applied_date(db, client_id) is None


def test_apply_then_reimport_shows_changes(db, client_id, upload_dir):
    first = analyze(db, upload_dir, client_id, fixture_bytes())
    qb_imports.apply_import(db, client_id, first)
    assert qb_imports.latest_applied_date(db, client_id)

    data = edited(
        fixture_bytes(),
        drop_line_prefix="VEND\tUtility Corp\t",
        replace=("VEND\tThe Phone Co\t", "Net 15", "Net 45"),
    )
    second = analyze(db, upload_dir, client_id, data, reference="Second")
    review = qb_imports.review(db, client_id, second)
    vendors = next(s for s in review.sections if s.key == "vendors")
    assert (vendors.changed, vendors.missing, vendors.new) == (1, 1, 0)
    changed = next(r for r in vendors.rows if r.name == "The Phone Co")
    assert changed.state == "changed"
    assert changed.fields == ("Terms: Net 15 → Net 45",)
    missing = next(r for r in vendors.rows if r.name == "Utility Corp")
    assert missing.state == "missing"


def test_missing_items_are_kept_on_apply(db, client_id, upload_dir):
    first = analyze(db, upload_dir, client_id, fixture_bytes())
    qb_imports.apply_import(db, client_id, first)
    second = analyze(db, upload_dir, client_id, edited(fixture_bytes(), drop_line_prefix="VEND\tUtility Corp\t"))
    qb_imports.apply_import(db, client_id, second)
    names = {item.name for item in qb_imports.stored_items(db, client_id) if item.kind == "vendor"}
    assert "Utility Corp" in names


def test_new_upload_discards_previous_pending(db, client_id, upload_dir):
    first = analyze(db, upload_dir, client_id, fixture_bytes())
    second = analyze(db, upload_dir, client_id, fixture_bytes())
    assert qb_imports.pending_import_id(db, client_id) == second
    assert db.execute("SELECT status FROM qb_imports WHERE id = ?", (first,)).fetchone()[0] == "discarded"


def test_discarded_import_cannot_be_applied(db, client_id, upload_dir):
    import_id = analyze(db, upload_dir, client_id, fixture_bytes())
    qb_imports.discard_import(db, client_id, import_id)
    with pytest.raises(QbImportError, match="already been applied or discarded"):
        qb_imports.apply_import(db, client_id, import_id)
    assert qb_imports.stored_items(db, client_id) == []


def test_other_clients_imports_are_not_visible(db, client_id, upload_dir):
    import_id = analyze(db, upload_dir, client_id, fixture_bytes())
    other = create_client(db, "Other").id
    with pytest.raises(LookupError):
        qb_imports.review(db, other, import_id)


@pytest.mark.parametrize(
    "data, message",
    [
        (b"", "empty"),
        (b"hello world\r\n", "does not look like a QuickBooks lists export"),
        (b"HDR\tPROD\tVER\r\n!TRNS\tTRNSTYPE\r\nTRNS\tBILL\r\n", "transaction export"),
    ],
)
def test_rejects_unusable_files(db, client_id, upload_dir, data, message):
    with pytest.raises(QbImportError, match=message):
        analyze(db, upload_dir, client_id, data)


def test_rejects_oversized_file(db, client_id, upload_dir):
    with pytest.raises(QbImportError, match="larger than"):
        analyze(db, upload_dir, client_id, fixture_bytes(), max_bytes=1000)


def test_reference_is_required(db, client_id, upload_dir):
    with pytest.raises(QbImportError, match="reference name"):
        analyze(db, upload_dir, client_id, fixture_bytes(), reference="   ")


def test_old_version_gets_warning(db, client_id, upload_dir):
    data = fixture_bytes().replace(b"Version 34.0C", b"Version 33.0R")
    import_id = analyze(db, upload_dir, client_id, data)
    assert "version 34" in qb_imports.review(db, client_id, import_id).warning
