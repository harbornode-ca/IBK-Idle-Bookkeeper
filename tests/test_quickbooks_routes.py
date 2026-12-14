import re
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "full-sample-qb.IIF"


def make_client(ibk_client, name="Sample Name"):
    response = ibk_client.post("/clients", data={"name": name, "show_archived": "0"})
    return re.search(rf'href="/clients/(\d+)">{re.escape(name)}</a>', response.text).group(1)


def upload(ibk_client, client_id, data=None, reference="QB lists", filename="full-sample-qb.IIF"):
    content = FIXTURE.read_bytes() if data is None else data
    return ibk_client.post(
        f"/clients/{client_id}/quickbooks/import",
        data={"reference": reference},
        files={"file": (filename, content, "application/octet-stream")},
        follow_redirects=False,
    )


def import_id_from(location):
    return location.rsplit("/", 1)[1]


def test_import_page_renders_form(ibk_client):
    client_id = make_client(ibk_client)
    response = ibk_client.get(f"/clients/{client_id}/quickbooks/import")
    assert response.status_code == 200
    assert 'name="file"' in response.text
    assert "Reference name" in response.text


def test_upload_redirects_to_review(ibk_client):
    client_id = make_client(ibk_client)
    response = upload(ibk_client, client_id)
    assert response.status_code == 303
    assert response.headers["location"].startswith(f"/clients/{client_id}/quickbooks/imports/")


def test_review_lists_sections_and_apply_button(ibk_client):
    client_id = make_client(ibk_client)
    location = upload(ibk_client, client_id).headers["location"]
    page = ibk_client.get(location)
    assert page.status_code == 200
    for title in ("Accounts", "Customers", "Expense Accounts", "Payment Methods", "Tax Codes", "Vendors"):
        assert f"<h2 class=\"section-title\">{title}</h2>" in page.text
    assert "Apply Import" in page.text
    assert "QB lists" in page.text


def test_apply_updates_client_page(ibk_client):
    client_id = make_client(ibk_client)
    location = upload(ibk_client, client_id).headers["location"]
    response = ibk_client.post(f"{location}/apply", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/clients/{client_id}"

    client_page = ibk_client.get(f"/clients/{client_id}").text
    assert re.search(r"Last imported [A-Z][a-z]{2} \d{1,2}, \d{4}", client_page)
    assert "is-disabled" not in client_page
    assert "waiting for review" not in client_page


def test_review_after_apply_is_read_only(ibk_client):
    client_id = make_client(ibk_client)
    location = upload(ibk_client, client_id).headers["location"]
    ibk_client.post(f"{location}/apply")
    page = ibk_client.get(location).text
    assert "no longer pending" in page
    assert "Apply Import" not in page


def test_discard_clears_pending_and_blocks_apply(ibk_client):
    client_id = make_client(ibk_client)
    location = upload(ibk_client, client_id).headers["location"]
    client_page = ibk_client.get(f"/clients/{client_id}").text
    assert "waiting for review" in client_page

    ibk_client.post(f"{location}/discard")
    assert "waiting for review" not in ibk_client.get(f"/clients/{client_id}").text

    ibk_client.post(f"{location}/apply")
    assert "Last imported" not in ibk_client.get(f"/clients/{client_id}").text


def test_missing_reference_shows_error(ibk_client):
    client_id = make_client(ibk_client)
    response = upload(ibk_client, client_id, reference="   ")
    assert response.status_code == 400
    assert "Enter a reference name" in response.text


def test_non_iif_file_shows_error(ibk_client):
    client_id = make_client(ibk_client)
    response = upload(ibk_client, client_id, data=b"not a list", filename="notes.txt")
    assert response.status_code == 400
    assert "does not look like a QuickBooks lists export" in response.text


def test_upload_to_unknown_client_is_404(ibk_client):
    response = upload(ibk_client, 999)
    assert response.status_code == 404


def test_review_of_another_clients_import_is_404(ibk_client):
    first = make_client(ibk_client, "First")
    second = make_client(ibk_client, "Second")
    location = upload(ibk_client, first).headers["location"]
    assert ibk_client.get(location.replace(f"/clients/{first}/", f"/clients/{second}/")).status_code == 404


def test_client_page_links_to_import(ibk_client):
    client_id = make_client(ibk_client)
    page = ibk_client.get(f"/clients/{client_id}").text
    assert f'href="/clients/{client_id}/quickbooks/import"' in page
    assert "Status: not imported yet" in page
