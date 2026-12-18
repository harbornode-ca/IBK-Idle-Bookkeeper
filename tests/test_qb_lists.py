from pathlib import Path

from ibk.services import qb_lists
from ibk.services.iif import parse
from ibk.services.qb_lists import ListItem

FIXTURE = Path(__file__).parent / "fixtures" / "full-sample-qb.IIF"
REFERENCE = Path(__file__).parent.parent / "testing" / "ReferenceQB.IIF"


def items_by_kind(items):
    counts = {}
    for item in items:
        counts[item.kind] = counts.get(item.kind, 0) + 1
    return counts


def test_fixture_maps_to_expected_kinds():
    items = qb_lists.extract_items(parse(FIXTURE.read_bytes()))
    assert items_by_kind(items) == {
        "bank_account": 1,
        "credit_account": 3,
        "expense_account": 26,
        "customer": 29,
        "payment_method": 11,
        "tax_code": 6,
        "tax_rate": 12,  # 8 COMPTAX items + 4 STAX groups
        "vendor": 26,
    }


def test_fixture_tax_rates_are_sales_and_purchase():
    items = qb_lists.extract_items(parse(FIXTURE.read_bytes()))
    rates = {(i.name, i.detail["rate"], i.detail["side"]) for i in items if i.kind == "tax_rate"}
    assert ("GST On Sales 5.0%", "5.0", "Sales") in rates
    assert ("PST On Purchase 8.0%", "8.0", "Purchase") in rates
    assert all(side in ("Sales", "Purchase") for _, _, side in rates)


def test_stax_groups_are_imported_with_member_rates():
    items = qb_lists.extract_items(parse(FIXTURE.read_bytes()))
    groups = {i.name: i.detail for i in items if i.kind == "tax_rate" and "members" in i.detail}
    group = groups["GST 5.0%, PST 8.0% Purchase"]
    assert group["side"] == "Purchase"
    assert group["rate"] == "13.0"
    assert group["members"] == ["GST On Purchase 5.0%", "PST On Purchase 8.0%"]
    assert groups["GST 5.0%, PST 8.0% Sales"]["side"] == "Sales"


def test_reference_file_resolves_purchase_items():
    items = qb_lists.extract_items(parse(REFERENCE.read_bytes()))
    rates = {i.name: i.detail for i in items if i.kind == "tax_rate"}
    codes = {i.name: i.detail for i in items if i.kind == "tax_code"}

    assert rates["PST (ON) on purchases"]["side"] == "Purchase"
    assert rates["PST (ON) on purchases"]["rate"] == "8.0"
    group = rates["Standard ON Purchases"]
    assert group["side"] == "Purchase"
    assert group["rate"] == "13.0"
    assert group["members"] == ["GST (ITC)", "PST (ON) on purchases"]

    assert codes["G"]["purchase_tax_item"] == "GST (ITC)"
    assert codes["H"]["purchase_tax_item"] == "HST (ON) (ITC)"
    assert codes["P"]["purchase_tax_item"] == "PST (ON) on purchases"
    assert codes["S"]["purchase_tax_item"] == "Standard ON Purchases"
    assert codes["Z"]["purchase_tax_item"] == "HST (ITC) Zero Rated"
    assert codes["E"]["purchase_tax_item"] == ""


def test_itc_items_are_purchase_rates():
    text = (
        b"!INVITEM\tNAME\tINVITEMTYPE\tPRICE\tACCNT\tTAXVEND\n"
        b"INVITEM\tHST (ON) (ITC)\tCOMPTAX\t13.0%\tGST/HST Payable\tMinister of Finance\n"
        b"INVITEM\tHST (ON)\tCOMPTAX\t13.0%\tGST/HST Payable\tMinister of Finance\n"
        b"INVITEM\tHST (ON)*\tCOMPTAX\t13.0%\tGST/HST Payable\tMinister of Finance\n"
        b"INVITEM\tGST (ITC) Adjustments\tCOMPTAX\t0.00\tGST/HST Payable\tReceiver General\n"
    )
    rates = {(i.name, i.detail["side"]) for i in qb_lists.extract_items(parse(text)) if i.kind == "tax_rate"}
    assert rates == {("HST (ON) (ITC)", "Purchase"), ("HST (ON)*", "Purchase")}


def test_fixture_pst_on_purchase_has_no_account():
    # In QuickBooks the PST purchase items carry no ACCNT (unlike GST/HST
    # Payable / PST Payable on the other tax items), so export must not
    # require an account for them.
    items = qb_lists.extract_items(parse(FIXTURE.read_bytes()))
    accounts = {i.name: i.detail.get("account", "") for i in items if i.kind == "tax_rate"}
    assert accounts["PST On Purchase 8.0%"] == ""
    assert accounts["PST On Purchase 0.0%"] == ""
    assert accounts["GST On Purchase 5.0%"] == "GST/HST Payable"
    assert accounts["PST On Sales 8.0%"] == "PST Payable"


def test_fixture_tax_codes_and_accounts():
    items = qb_lists.extract_items(parse(FIXTURE.read_bytes()))
    codes = {i.name for i in items if i.kind == "tax_code"}
    assert codes == {"S", "G", "P", "Z", "E", "."}
    credit = {i.name for i in items if i.kind == "credit_account"}
    assert credit == {"Credit Cards", "Credit Cards:MasterCard", "Credit Cards:Visa"}


def test_hidden_items_are_archived_and_delcount_is_ignored():
    text = (
        "!ACCNT\tNAME\tACCNTTYPE\tHIDDEN\tDELCOUNT\n"
        "ACCNT\tChequing\tBANK\tN\t0\n"
        "ACCNT\tOld Savings\tBANK\tY\t0\n"
        "ACCNT\tBank Fees\tEXP\tN\t1\n"
    ).encode("utf-8")
    items = {i.name: i.active for i in qb_lists.extract_items(parse(text))}
    assert items == {"Chequing": True, "Old Savings": False, "Bank Fees": True}


def test_compare_reports_new_changed_unchanged_and_missing():
    stored = [
        ListItem("vendor", "Keep", True, {"terms": "Net 30"}),
        ListItem("vendor", "Changed", True, {"terms": "Net 30"}),
        ListItem("vendor", "Gone", True, {}),
    ]
    new = [
        ListItem("vendor", "Keep", True, {"terms": "Net 30"}),
        ListItem("vendor", "Changed", False, {"terms": "Net 15"}),
        ListItem("vendor", "Added", True, {}),
    ]
    by_name = {c.name: c for c in qb_lists.compare(new, stored)}
    assert by_name["Keep"].state == "unchanged"
    assert by_name["Added"].state == "new"
    assert by_name["Gone"].state == "missing"
    assert by_name["Changed"].state == "changed"
    assert by_name["Changed"].fields == ("Status: Active → Archived", "Terms: Net 30 → Net 15")


def test_qb_version_number():
    assert qb_lists.qb_version_number("Version 34.0C") == 34
    assert qb_lists.qb_version_number("") is None
