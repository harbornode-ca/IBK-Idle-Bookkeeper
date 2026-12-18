from pathlib import Path

from ibk.services.iif import decode, parse

FIXTURE = Path(__file__).parent / "fixtures" / "full-sample-qb.IIF"


def test_decode_falls_back_to_windows_1252():
    assert decode("Ministère".encode("cp1252")) == "Ministère"
    assert decode("Ministère".encode("utf-8")) == "Ministère"


def test_header_is_read():
    iif = parse(FIXTURE.read_bytes())
    assert iif.header["PROD"] == "QuickBooks Premier"
    assert iif.header["VER"] == "Version 34.0C"


def test_fixture_record_counts():
    iif = parse(FIXTURE.read_bytes())
    assert len(iif.rows("ACCNT")) == 54
    assert len(iif.rows("CUST")) == 29
    assert len(iif.rows("VEND")) == 26
    assert len(iif.rows("PAYMETH")) == 11
    assert len(iif.rows("SALESTAXCODE")) == 6


def test_quoted_names_keep_commas_and_quotes():
    iif = parse(FIXTURE.read_bytes())
    names = [row["NAME"] for row in iif.rows("CUST")]
    assert "Cioran,Jason" in names
    assert "Kitchener Blades:Ho, Gorman" in names


def test_headers_redeclared_mid_file_apply_to_following_rows():
    text = (
        "!ACCNT\tNAME\tACCNTTYPE\tHIDDEN\n"
        "ACCNT\tChequing\tBANK\tN\n"
        "!ACCNT\tACCNTTYPE\tNAME\n"
        "ACCNT\tEXP\tTravel\n"
    ).encode("utf-8")
    rows = parse(text).rows("ACCNT")
    assert rows[0] == {"NAME": "Chequing", "ACCNTTYPE": "BANK", "HIDDEN": "N"}
    assert rows[1] == {"ACCNTTYPE": "EXP", "NAME": "Travel"}


def test_rows_without_header_are_ignored():
    iif = parse(b"ACCNT\tOrphan\tBANK\n")
    assert iif.rows("ACCNT") == []


def test_ordered_rows_keep_stax_group_boundaries():
    text = (
        "!INVITEM\tNAME\tINVITEMTYPE\tDESC\tHIDDEN\n"
        "INVITEM\tGST on purchases\tCOMPTAX\tGST on purchases\tN\n"
        "!INVITEM\tNAME\tINVITEMTYPE\tDESC\tHIDDEN\n"
        "INVITEM\tStandard ON Purchases\tSTAX\tGST and PST on purchases\tN\n"
        "INVITEM\tGST on purchases\tCOMPTAX\t\tN\n"
        "ENDTAX\n"
    ).encode("utf-8")
    iif = parse(text)
    ordered = [(tag, row.get("NAME", "")) for tag, row in iif.ordered if tag in ("INVITEM", "ENDTAX")]
    assert ordered == [
        ("INVITEM", "GST on purchases"),
        ("INVITEM", "Standard ON Purchases"),
        ("INVITEM", "GST on purchases"),
        ("ENDTAX", ""),
    ]
    assert iif.rows("ENDTAX") == [{}]
