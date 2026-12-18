import re


def first_client_id(ibk_client, path="/"):
    match = re.search(r'href="/clients/(\d+)"', ibk_client.get(path).text)
    return match.group(1)


def add_client(ibk_client, name, show_archived="0"):
    return ibk_client.post("/clients", data={"name": name, "show_archived": show_archived})


def test_main_page_empty_state(ibk_client):
    response = ibk_client.get("/")
    assert response.status_code == 200
    assert "No clients yet" in response.text
    assert "Show Archived (0)" in response.text
    assert 'href="/quickbooks-prep.IIF"' in response.text
    assert "Download IIF" in response.text
    assert 'aria-label="Download QuickBooks Prep IIF"' in response.text


def test_main_page_sticky_bar_control_order(ibk_client):
    page = ibk_client.get("/").text
    assert '<nav class="bottom-bar"' in page
    bar = page.split('<nav class="bottom-bar"', 1)[1].split("</nav>", 1)[0]
    left = bar.split('class="bottom-bar-left"', 1)[1].split("</div>", 1)[0]
    center = bar.split('class="bottom-bar-center"', 1)[1].split("</div>", 1)[0]
    right = bar.split('class="bottom-bar-right"', 1)[1].split("</div>", 1)[0]
    assert "Show Archived (0)" in left
    assert 'href="/quickbooks-prep.IIF"' in center and "Download IIF" in center
    assert "Add Client" in right
    assert bar.index("Show Archived") < bar.index("Download IIF") < bar.index("Add Client")


def test_quickbooks_prep_iif_download(ibk_client):
    response = ibk_client.get("/quickbooks-prep.IIF")
    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="QuickBooks-Prep.IIF"'
    assert response.content == (
        b"!ACCNT\tNAME\tACCNTTYPE\tOBAMOUNT\r\n"
        b"ACCNT\tTransfer Out\tBANK\t0.00\r\n"
        b"!VEND\tNAME\r\n"
        b"VEND\t00-Vendor\r\n"
        b"!CUST\tNAME\r\n"
        b"CUST\t00-Customer\r\n"
    )


def test_add_client_returns_refreshed_table_and_closes_dialog(ibk_client):
    response = add_client(ibk_client, "Sample Name")
    assert response.status_code == 200
    assert "Sample Name" in response.text
    assert 'id="clients-table"' in response.text
    assert '<dialog id="dialog" hx-swap-oob="true"' in response.text


def test_add_client_with_blank_name_keeps_dialog_open(ibk_client):
    response = add_client(ibk_client, "   ")
    assert response.status_code == 200
    assert response.headers["HX-Retarget"] == "#dialog"
    assert "Enter a client name." in response.text


def test_add_duplicate_name_shows_error(ibk_client):
    add_client(ibk_client, "Sample Name")
    response = add_client(ibk_client, "sample name")
    assert response.headers["HX-Retarget"] == "#dialog"
    assert 'already exists' in response.text


def test_new_client_form(ibk_client):
    response = ibk_client.get("/clients/new")
    assert response.status_code == 200
    assert 'hx-post="/clients"' in response.text


def test_archive_hides_client_by_default_and_activate_restores(ibk_client):
    add_client(ibk_client, "Sample Name")
    client_id = first_client_id(ibk_client)

    response = ibk_client.post(f"/clients/{client_id}/archive", data={"show_archived": "0"})
    assert "No clients yet." in response.text
    assert "Show Archived (1)" in response.text

    response = ibk_client.post(f"/clients/{client_id}/activate", data={"show_archived": "1"})
    assert "Sample Name" in response.text
    assert "Hide Archived" in response.text


def test_show_archived_lists_archived_clients(ibk_client):
    add_client(ibk_client, "Sample Name")
    client_id = first_client_id(ibk_client)
    ibk_client.post(f"/clients/{client_id}/archive", data={"show_archived": "0"})

    page = ibk_client.get("/?show_archived=1")
    assert "Sample Name" in page.text
    assert "badge-archived" in page.text
    assert "Hide Archived" in page.text


def test_clients_table_partial_updates_archived_toggle(ibk_client):
    add_client(ibk_client, "Sample Name")
    client_id = first_client_id(ibk_client)
    ibk_client.post(f"/clients/{client_id}/archive", data={"show_archived": "0"})
    response = ibk_client.get("/clients/table?show_archived=1")
    assert response.status_code == 200
    assert "Sample Name" in response.text
    assert "Hide Archived" in response.text
    assert '<nav class="bottom-bar"' in response.text


def test_archive_unknown_client_is_404(ibk_client):
    response = ibk_client.post("/clients/999/archive", data={"show_archived": "0"})
    assert response.status_code == 404


def test_client_page_shows_breadcrumb_and_disabled_boxes(ibk_client):
    add_client(ibk_client, "Sample Name")
    client_id = first_client_id(ibk_client)
    response = ibk_client.get(f"/clients/{client_id}")
    assert response.status_code == 200
    assert "&larr; Clients" in response.text
    assert "Sample Name" in response.text
    assert "Status: not imported yet" in response.text
    assert "is-disabled" in response.text


def test_client_page_missing_is_404(ibk_client):
    response = ibk_client.get("/clients/999")
    assert response.status_code == 404
    assert "Client not found." in response.text


def test_rename_form_and_rename(ibk_client):
    add_client(ibk_client, "Sample Name")
    client_id = first_client_id(ibk_client)

    form = ibk_client.get(f"/clients/{client_id}/rename")
    assert 'value="Sample Name"' in form.text

    response = ibk_client.post(f"/clients/{client_id}/rename", data={"name": "Renamed"})
    assert response.status_code == 204
    assert response.headers["HX-Refresh"] == "true"
    assert "Renamed" in ibk_client.get(f"/clients/{client_id}").text


def test_rename_duplicate_shows_error_in_dialog(ibk_client):
    add_client(ibk_client, "First")
    add_client(ibk_client, "Second")
    client_id = first_client_id(ibk_client)
    response = ibk_client.post(f"/clients/{client_id}/rename", data={"name": "second"})
    assert response.headers["HX-Retarget"] == "#dialog"
    assert "already exists" in response.text
