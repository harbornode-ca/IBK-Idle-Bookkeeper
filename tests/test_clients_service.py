import pytest

from ibk.services import clients as service
from ibk.services.clients import ClientError, ClientNotFound


def test_clean_name_collapses_whitespace():
    assert service.clean_name("  Sample   Name ") == "Sample Name"


@pytest.mark.parametrize("raw", ["", "   "])
def test_clean_name_rejects_blank(raw):
    with pytest.raises(ClientError, match="Enter a client name"):
        service.clean_name(raw)


def test_clean_name_rejects_long_names():
    with pytest.raises(ClientError, match="120 characters"):
        service.clean_name("x" * 121)


def test_create_and_list(db):
    service.create_client(db, "Zeta Ltd")
    service.create_client(db, "alpha inc")
    names = [c.name for c in service.list_clients(db, include_archived=False)]
    assert names == ["alpha inc", "Zeta Ltd"]


def test_duplicate_names_are_refused_ignoring_case(db):
    service.create_client(db, "Sample Name")
    with pytest.raises(ClientError, match="already exists"):
        service.create_client(db, "sample   name")


def test_archive_hides_from_default_list_and_counts(db):
    client = service.create_client(db, "Sample Name")
    service.set_status(db, client.id, "archived")
    assert service.list_clients(db, include_archived=False) == []
    assert [c.name for c in service.list_clients(db, include_archived=True)] == ["Sample Name"]
    assert service.archived_count(db) == 1


def test_activate_restores_client(db):
    client = service.create_client(db, "Sample Name")
    service.set_status(db, client.id, "archived")
    restored = service.set_status(db, client.id, "active")
    assert restored.is_archived is False
    assert service.archived_count(db) == 0


def test_rename_keeps_identity_and_checks_duplicates(db):
    first = service.create_client(db, "First")
    service.create_client(db, "Second")
    renamed = service.rename_client(db, first.id, "first  renamed")
    assert renamed.id == first.id
    assert renamed.name == "first renamed"
    with pytest.raises(ClientError, match="already exists"):
        service.rename_client(db, first.id, "SECOND")


def test_rename_to_same_name_with_different_case_is_allowed(db):
    client = service.create_client(db, "sample")
    assert service.rename_client(db, client.id, "Sample").name == "Sample"


def test_unknown_client_raises(db):
    with pytest.raises(ClientNotFound):
        service.get_client(db, 999)
    with pytest.raises(ClientNotFound):
        service.set_status(db, 999, "archived")
