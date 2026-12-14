import pytest

from ibk.services import qb_imports, qb_settings
from ibk.services.clients import create_client
from helpers import fixture_bytes


@pytest.fixture
def client_id(db, tmp_path):
    client = create_client(db, "Sample").id
    upload = qb_imports.analyze_upload(db, tmp_path, 50 * 1024 * 1024, client, "QB", "lists.iif", fixture_bytes())
    qb_imports.apply_import(db, client, upload)
    return client


def test_summary_counts_match_the_import(db, client_id):
    totals = {row.key: (row.total, row.active, row.archived) for row in qb_settings.summary(db, client_id)}
    assert totals == {
        "accounts": (4, 4, 0),
        "customers": (29, 29, 0),
        "expense_accounts": (26, 26, 0),
        "payment_methods": (11, 11, 0),
        "tax_codes": (14, 14, 0),
        "vendors": (26, 26, 0),
    }


def test_archive_and_activate_update_counts(db, client_id):
    item = next(i for i in qb_settings.items(db, client_id, "vendors") if i.name == "Accounting Cycle")
    qb_settings.set_active(db, client_id, item.id, False)
    row = next(r for r in qb_settings.summary(db, client_id) if r.key == "vendors")
    assert (row.active, row.archived) == (25, 1)
    assert qb_settings.section_of(db, client_id, item.id) == "vendors"
    qb_settings.set_active(db, client_id, item.id, True)
    assert next(r for r in qb_settings.summary(db, client_id) if r.key == "vendors").archived == 0


def test_add_item_requirements(db, client_id):
    with pytest.raises(qb_settings.SettingsError, match="Enter a name"):
        qb_settings.add_item(db, client_id, "vendors", "   ")
    with pytest.raises(qb_settings.SettingsError, match="bank or credit"):
        qb_settings.add_item(db, client_id, "accounts", "Savings", "")
    with pytest.raises(qb_settings.SettingsError, match="cannot be added"):
        qb_settings.add_item(db, client_id, "tax_rates", "X")
    with pytest.raises(qb_settings.SettingsError, match="already"):
        qb_settings.add_item(db, client_id, "vendors", "Accounting Cycle")


def test_added_account_and_tax_code(db, client_id):
    qb_settings.add_item(db, client_id, "accounts", "Savings", "bank")
    qb_settings.add_item(db, client_id, "tax_codes", "x", "Exempt test")
    accounts = {i.name: i for i in qb_settings.items(db, client_id, "accounts")}
    assert accounts["Savings"].kind_label == "Bank account"
    assert accounts["Savings"].imported_at
    codes = [i.name for i in qb_settings.items(db, client_id, "tax_codes")]
    assert "X" in codes


def test_set_active_rejects_other_clients_items(db, client_id):
    other = create_client(db, "Other").id
    item = qb_settings.items(db, client_id, "vendors")[0]
    with pytest.raises(LookupError):
        qb_settings.set_active(db, other, item.id, False)


def _vendor_defaults(db, client_id):
    from ibk.services.transactions import load_lists

    lists = load_lists(db, client_id)
    return (
        lists.active_names("expense_account")[0],
        lists.active_tax_codes()[0],
    )


def test_set_vendor_defaults_round_trip_and_clear(db, client_id):
    expense, tax = _vendor_defaults(db, client_id)
    item = next(i for i in qb_settings.items(db, client_id, "vendors") if i.name == "Accounting Cycle")
    assert (item.default_expense_account, item.default_tax_code) == ("", "")

    qb_settings.set_vendor_defaults(db, client_id, item.id, expense, tax)
    saved = next(i for i in qb_settings.items(db, client_id, "vendors") if i.id == item.id)
    assert (saved.default_expense_account, saved.default_tax_code) == (expense, tax)

    qb_settings.set_vendor_defaults(db, client_id, item.id, expense, "")
    saved = next(i for i in qb_settings.items(db, client_id, "vendors") if i.id == item.id)
    assert (saved.default_expense_account, saved.default_tax_code) == (expense, "")


def test_set_vendor_defaults_rejects_non_vendor_unknown_and_other_client(db, client_id):
    expense, tax = _vendor_defaults(db, client_id)
    account = qb_settings.items(db, client_id, "expense_accounts")[0]
    with pytest.raises(qb_settings.SettingsError, match="Defaults can only be set for vendors"):
        qb_settings.set_vendor_defaults(db, client_id, account.id, expense, tax)

    vendor = qb_settings.items(db, client_id, "vendors")[0]
    with pytest.raises(qb_settings.SettingsError, match="not in the default expense account list"):
        qb_settings.set_vendor_defaults(db, client_id, vendor.id, "No Such Account", tax)

    other = create_client(db, "Other").id
    with pytest.raises(LookupError):
        qb_settings.set_vendor_defaults(db, other, vendor.id, expense, tax)


def test_vendor_defaults_survive_reimport(db, client_id, tmp_path):
    expense, tax = _vendor_defaults(db, client_id)
    item = next(i for i in qb_settings.items(db, client_id, "vendors") if i.name == "Accounting Cycle")
    qb_settings.set_vendor_defaults(db, client_id, item.id, expense, tax)

    upload = qb_imports.analyze_upload(db, tmp_path, 50 * 1024 * 1024, client_id, "QB again", "lists.iif", fixture_bytes())
    qb_imports.apply_import(db, client_id, upload)

    saved = next(i for i in qb_settings.items(db, client_id, "vendors") if i.id == item.id)
    assert (saved.default_expense_account, saved.default_tax_code) == (expense, tax)


def test_set_vendor_default_if_blank_only_fills_blank_fields(db, client_id):
    expense, tax = _vendor_defaults(db, client_id)
    other_expense = next(i.name for i in qb_settings.items(db, client_id, "expense_accounts") if i.name != expense)

    applied, defaults = qb_settings.set_vendor_default_if_blank(db, client_id, "Accounting Cycle", "expense_account", expense)
    assert applied is True
    assert defaults == {"expense_account": expense, "tax_code": ""}

    applied, defaults = qb_settings.set_vendor_default_if_blank(db, client_id, "Accounting Cycle", "expense_account", other_expense)
    assert applied is False and defaults["expense_account"] == expense

    with pytest.raises(LookupError):
        qb_settings.set_vendor_default_if_blank(db, client_id, "No Such Vendor", "tax_code", tax)
    with pytest.raises(qb_settings.SettingsError, match="Unknown default field"):
        qb_settings.set_vendor_default_if_blank(db, client_id, "Accounting Cycle", "vendor", "x")
    with pytest.raises(qb_settings.SettingsError, match="Choose a value"):
        qb_settings.set_vendor_default_if_blank(db, client_id, "Accounting Cycle", "tax_code", "  ")
    with pytest.raises(qb_settings.SettingsError, match="not in the default tax code list"):
        qb_settings.set_vendor_default_if_blank(db, client_id, "Accounting Cycle", "tax_code", "No Such Tax")

    other = create_client(db, "Other").id
    with pytest.raises(LookupError):
        qb_settings.set_vendor_default_if_blank(db, other, "Accounting Cycle", "tax_code", tax)
