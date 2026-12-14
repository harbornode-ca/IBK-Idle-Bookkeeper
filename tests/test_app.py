from ibk import __version__


def test_health_reports_version(ibk_client):
    response = ibk_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_main_page_loads_htmx_and_assets(ibk_client):
    response = ibk_client.get("/")
    static = ibk_client.get("/static/js/htmx.min.js")
    assert response.status_code == 200
    assert "htmx.min.js" in response.text
    assert static.status_code == 200


def test_startup_creates_database_and_upload_dir(ibk_client, tmp_path):
    assert (tmp_path / "data" / "ibk.db").exists()
    assert (tmp_path / "data" / "uploads").is_dir()


def test_unknown_page_shows_error_page(ibk_client):
    response = ibk_client.get("/no-such-page")
    assert response.status_code == 404
    assert "Back to clients" in response.text
