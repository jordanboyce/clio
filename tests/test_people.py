"""People in the Admin tab, and what becomes of a leaver's collections.

With private collections nobody but its owner reaches a private collection,
so one whose owner has left is out of everyone's reach. These cover the way
out, and what keeps it narrow: an admin moves a collection only away from
someone who is suspended, only to someone who has signed in and still can,
and a mistyped address changes nothing.
"""

import importlib
import json

import pytest
from fastapi.testclient import TestClient

import config
from config import settings as _import_time_settings
from middleware import user_context
from services import audit, governance, groups, mcp_tokens, people
from services.app_database import SQLiteBackend, app_db
from services.collection_service import collection_service
from services.sharing_service import sharing_service
from tests.identity_helpers import as_user

ADMIN = "admin@example.com"
ALICE = "alice@example.com"
BOB = "bob@example.com"
CAROL = "carol@example.com"


def _settings_objects():
    objs = {id(_import_time_settings): _import_time_settings}
    objs.setdefault(id(config.settings), config.settings)
    return list(objs.values())


@pytest.fixture()
def setting(monkeypatch):
    def apply(**values):
        for s in _settings_objects():
            for name, value in values.items():
                monkeypatch.setattr(s, name, value)
    return apply


@pytest.fixture()
def fresh_db(tmp_path):
    old_db_path = app_db.db_path
    old_base_dir = collection_service.base_dir
    app_db.db_path = tmp_path / "app.db"
    if isinstance(app_db, SQLiteBackend):
        app_db._init_db()
    collection_service.base_dir = tmp_path / "collections"
    groups.forget_stored_cache()
    user_context._provisioned_users.clear()
    yield app_db
    app_db.db_path = old_db_path
    collection_service.base_dir = old_base_dir
    groups.forget_stored_cache()
    user_context._provisioned_users.clear()


@pytest.fixture()
def client(fresh_db, monkeypatch, setting):
    """Private collections, a fake sign-in that lists groups, one named admin."""
    import main
    from tests import identity_helpers

    setting(private_collections=True, admin_emails=ADMIN, trusted_header_groups_name="X-Forwarded-Groups")
    identity_helpers.install(monkeypatch)
    reloaded = importlib.reload(main)
    yield TestClient(reloaded.app)
    monkeypatch.undo()
    importlib.reload(main)


def _collection(client, owner, name="Research notes"):
    r = client.post("/api/collections", json={"name": name}, headers=as_user(owner))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _sign_in(client, who, in_groups=None):
    r = client.get("/api/collections", headers=as_user(who, in_groups))
    assert r.status_code == 200, r.text
    return {c["id"]: c for c in r.json()["collections"]}


def _people(client):
    r = client.get("/api/admin/people", headers=as_user(ADMIN))
    assert r.status_code == 200, r.text
    return {p["identity"]: p for p in r.json()["people"]}


def _owner(collection_id):
    return app_db.get_collection(collection_id)["owner_id"]


def _transfers():
    rows = []
    for row in app_db.list_audit_events(action="collection.transfer"):
        detail = row["detail"]
        detail = json.loads(detail) if isinstance(detail, str) else (detail or {})
        rows.append((row["actor"], row["collection_id"], detail.get("from"), detail.get("to")))
    return rows


# ── The list ────────────────────────────────────────────────────────────────


def test_the_list_is_for_admins(client):
    assert client.get("/api/admin/people", headers=as_user(ALICE)).status_code == 403
    for path, body in (
        (f"/api/admin/people/{BOB}/offboard", {}),
        (f"/api/admin/people/{BOB}/transfer", {"to": ALICE}),
        ("/api/admin/collections/default/transfer", {"to": ALICE}),
    ):
        assert client.post(path, json=body, headers=as_user(ALICE)).status_code == 403, path
    assert governance.is_suspended(BOB) is False


def test_the_list_shows_what_each_person_holds(client, monkeypatch):
    from services import app_database

    small = _collection(client, ALICE, "Small")
    big = _collection(client, ALICE, "Big")
    sizes = {small: 10, big: 5_000}
    monkeypatch.setattr(app_database, "_get_storage_bytes_from_metadata", lambda cid: sizes.get(cid, 0))
    mcp_tokens.generate_token(ALICE, "laptop")
    mcp_tokens.generate_token(ALICE, "agent")
    gone = mcp_tokens.generate_token(ALICE, "old")
    mcp_tokens.revoke_token(gone["id"], ALICE)
    _sign_in(client, BOB, ["Research", "staff"])
    governance.suspend_user(CAROL, actor=ADMIN, reason="left in March")

    body = client.get("/api/admin/people", headers=as_user(ADMIN)).json()
    assert body["can_transfer"] is True
    listed = {p["identity"]: p for p in body["people"]}
    assert set(listed) == {ADMIN, ALICE, BOB, CAROL}
    assert "default" not in listed

    alice = listed[ALICE]
    assert [c["name"] for c in alice["collections"]] == ["Big", "Small"]
    assert (alice["collection_count"], alice["storage_bytes"], alice["token_count"]) == (2, 5_010, 2)
    assert alice["last_seen_at"] and alice["first_seen_at"]
    assert (alice["suspended"], alice["admin"]) == (False, False)

    assert listed[BOB]["groups"] == ["research", "staff"]
    assert listed[BOB]["collection_count"] == 0
    assert listed[ADMIN]["admin"] is True

    carol = listed[CAROL]
    assert (carol["suspended"], carol["suspended_by"], carol["suspended_reason"]) == (True, ADMIN, "left in March")
    # Never signed in, so never seen: listed only because of the suspension.
    assert carol["last_seen_at"] is None
    assert body["people"][-1]["identity"] == CAROL


def test_an_admin_by_group_is_marked_from_their_last_sign_in(client, setting):
    setting(admin_groups="clio-admins")
    _sign_in(client, BOB, ["Clio-Admins"])
    _sign_in(client, CAROL, ["staff"])
    listed = _people(client)
    assert (listed[BOB]["admin"], listed[CAROL]["admin"]) == (True, False)


def test_a_team_collection_belongs_to_nobody_in_the_list(client):
    _sign_in(client, ALICE)
    assert app_db.get_collection("default") is not None
    assert all(c["id"] != "default" for p in _people(client).values() for c in p["collections"])


def test_last_seen_moves_on_after_the_interval(client, monkeypatch):
    _sign_in(client, ALICE)
    first = app_db.get_user(ALICE)["last_seen_at"]
    _sign_in(client, ALICE)
    assert app_db.get_user(ALICE)["last_seen_at"] == first
    monkeypatch.setattr(user_context, "_PROVISION_EVERY_SECONDS", 0.0)
    _sign_in(client, ALICE)
    assert app_db.get_user(ALICE)["last_seen_at"] > first


# ── Moving one collection ───────────────────────────────────────────────────


def test_a_collection_is_not_taken_from_someone_who_can_sign_in(client):
    cid = _collection(client, ALICE)
    _sign_in(client, BOB)
    r = client.post(f"/api/admin/collections/{cid}/transfer", json={"to": BOB}, headers=as_user(ADMIN))
    assert r.status_code == 409
    assert "Suspend them first" in r.json()["detail"]
    assert _owner(cid) == ALICE
    assert _transfers() == []


def test_a_suspended_persons_collection_moves_and_the_move_is_audited(client):
    cid = _collection(client, ALICE)
    _sign_in(client, BOB)
    assert cid not in _sign_in(client, BOB)
    governance.suspend_user(ALICE, actor=ADMIN)

    r = client.post(f"/api/admin/collections/{cid}/transfer", json={"to": "Bob@Example.com"}, headers=as_user(ADMIN))
    assert r.status_code == 200, r.text
    assert (r.json()["from"], r.json()["to"]) == (ALICE, BOB)
    assert _owner(cid) == BOB
    assert _sign_in(client, BOB)[cid]["permission"] == "owner"
    assert sharing_service.check_collection_access(cid, ALICE) is None
    assert _transfers() == [(ADMIN, cid, ALICE, BOB)]
    assert {"collection.transfer", "share.group_grant", "share.group_revoke"} <= set(audit.ACTIONS)


def test_the_new_owner_must_have_signed_in_and_still_be_able_to(client):
    cid = _collection(client, ALICE)
    _sign_in(client, CAROL)
    governance.suspend_user(ALICE, actor=ADMIN)
    governance.suspend_user(CAROL, actor=ADMIN)

    def move(to):
        return client.post(f"/api/admin/collections/{cid}/transfer", json={"to": to}, headers=as_user(ADMIN))

    typo = move("bbo@example.com")
    assert typo.status_code == 422 and "has signed in here" in typo.json()["detail"]
    assert move(CAROL).status_code == 409
    assert move(ALICE).status_code == 409
    assert move("  ").status_code in (400, 422)
    assert _owner(cid) == ALICE
    assert client.post("/api/admin/collections/nope/transfer", json={"to": ADMIN},
                       headers=as_user(ADMIN)).status_code == 404


def test_a_team_collection_has_no_owner_to_replace(client):
    _sign_in(client, BOB)
    r = client.post("/api/admin/collections/default/transfer", json={"to": BOB}, headers=as_user(ADMIN))
    assert r.status_code == 409 and "team collection" in r.json()["detail"]
    assert _owner("default") in ("", "default")


def test_share_links_go_with_the_collection(client):
    cid = _collection(client, ALICE)
    _sign_in(client, BOB)
    for_bob = sharing_service.create_share(cid, ALICE, permission="read")["share_id"]
    for_carol = sharing_service.create_share(cid, ALICE, permission="readwrite")["share_id"]
    sharing_service.accept_share(for_bob, BOB)
    sharing_service.accept_share(for_carol, CAROL)
    governance.suspend_user(ALICE, actor=ADMIN)

    assert client.post(f"/api/admin/collections/{cid}/transfer", json={"to": BOB},
                       headers=as_user(ADMIN)).status_code == 200

    # Bob owns it now, so the share he had accepted is gone; Carol's holds.
    assert sharing_service.check_collection_access(cid, BOB) == "owner"
    assert app_db.check_share_access(cid, BOB) is None
    assert sharing_service.check_collection_access(cid, CAROL) == "readwrite"
    # And the links are his to see and revoke.
    listed = sharing_service.get_shares_for_collection(cid, BOB)
    assert {s["id"] for s in listed} == {for_bob, for_carol}
    sharing_service.revoke_share(for_carol, BOB)
    assert sharing_service.check_collection_access(cid, CAROL) is None


def test_a_restricted_collection_moves_and_stays_restricted(client):
    cid = _collection(client, ALICE)
    app_db.update_collection(cid, sensitivity="restricted")
    _sign_in(client, BOB)
    governance.suspend_user(ALICE, actor=ADMIN)

    assert client.post(f"/api/admin/collections/{cid}/transfer", json={"to": BOB},
                       headers=as_user(ADMIN)).status_code == 200
    assert governance.is_restricted(app_db.get_collection(cid)) is True
    assert sharing_service.check_collection_access(cid, BOB) == "owner"
    assert sharing_service.check_collection_access(cid, ADMIN) is None


def test_a_group_share_outlives_the_move(client):
    cid = _collection(client, ALICE)
    sharing_service.set_group_grant(cid, ALICE, "research", "read")
    _sign_in(client, BOB)
    governance.suspend_user(ALICE, actor=ADMIN)
    client.post(f"/api/admin/collections/{cid}/transfer", json={"to": BOB}, headers=as_user(ADMIN))

    assert _sign_in(client, CAROL, ["research"])[cid]["permission"] == "read"
    assert [g["group_name"] for g in sharing_service.get_group_grants(cid, BOB)] == ["research"]


# ── Offboarding ─────────────────────────────────────────────────────────────


def test_offboarding_suspends_revokes_and_hands_everything_over(client):
    first = _collection(client, ALICE, "One")
    second = _collection(client, ALICE, "Two")
    bobs = _collection(client, BOB, "Bob's own")
    token = mcp_tokens.generate_token(ALICE, "laptop")

    r = client.post(f"/api/admin/people/{ALICE}/offboard", json={"transfer_to": BOB, "reason": "left"},
                    headers=as_user(ADMIN))
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["suspended"], body["already_suspended"], body["tokens_revoked"]) == (True, False, 1)
    assert body["transferred_to"] == BOB
    assert sorted(c["id"] for c in body["transferred"]) == sorted([first, second])
    assert body["collections_left"] == []

    assert governance.is_suspended(ALICE) is True
    assert mcp_tokens.verify_token(token["token"]) is None
    assert client.get("/api/collections", headers=as_user(ALICE)).status_code == 403
    mine = _sign_in(client, BOB)
    assert {first, second, bobs} <= set(mine)
    assert all(mine[c]["permission"] == "owner" for c in (first, second, bobs))
    assert sorted(_transfers()) == sorted([(ADMIN, first, ALICE, BOB), (ADMIN, second, ALICE, BOB)])

    listed = _people(client)
    assert (listed[ALICE]["suspended"], listed[ALICE]["collection_count"], listed[ALICE]["token_count"]) == (True, 0, 0)
    assert listed[BOB]["collection_count"] == 3


def test_a_mistyped_new_owner_changes_nothing(client):
    cid = _collection(client, ALICE)
    token = mcp_tokens.generate_token(ALICE, "laptop")

    r = client.post(f"/api/admin/people/{ALICE}/offboard", json={"transfer_to": "bbo@example.com"},
                    headers=as_user(ADMIN))
    assert r.status_code == 422
    assert governance.is_suspended(ALICE) is False
    assert mcp_tokens.verify_token(token["token"]) is not None
    assert _owner(cid) == ALICE


def test_offboarding_without_a_new_owner_leaves_the_collections_to_move_later(client):
    cid = _collection(client, ALICE)
    _sign_in(client, BOB)

    left = client.post(f"/api/admin/people/{ALICE}/offboard", json={}, headers=as_user(ADMIN)).json()
    assert left["transferred"] == [] and [c["id"] for c in left["collections_left"]] == [cid]
    assert _owner(cid) == ALICE
    assert _people(client)[ALICE]["collection_count"] == 1

    moved = client.post(f"/api/admin/people/{ALICE}/transfer", json={"to": BOB}, headers=as_user(ADMIN))
    assert moved.status_code == 200, moved.text
    assert [c["id"] for c in moved.json()["transferred"]] == [cid]
    assert _owner(cid) == BOB


def test_offboarding_someone_already_suspended_only_moves_their_collections(client):
    cid = _collection(client, ALICE)
    _sign_in(client, BOB)
    governance.suspend_user(ALICE, actor=ADMIN, reason="first")
    before = app_db.list_suspended_identities()[0]

    body = client.post(f"/api/admin/people/{ALICE}/offboard", json={"transfer_to": BOB, "reason": "second"},
                       headers=as_user(ADMIN)).json()
    assert (body["already_suspended"], body["tokens_revoked"]) == (True, 0)
    assert _owner(cid) == BOB
    assert app_db.list_suspended_identities()[0] == before


def test_moving_everything_needs_the_person_suspended(client):
    cid = _collection(client, ALICE)
    _sign_in(client, BOB)
    r = client.post(f"/api/admin/people/{ALICE}/transfer", json={"to": BOB}, headers=as_user(ADMIN))
    assert r.status_code == 409
    assert _owner(cid) == ALICE


def test_an_admin_cannot_offboard_themselves(client):
    r = client.post(f"/api/admin/people/{ADMIN.upper()}/offboard", json={}, headers=as_user(ADMIN))
    assert r.status_code == 409
    assert governance.is_suspended(ADMIN) is False


def test_an_identity_spelled_with_capitals_is_one_person(client):
    """An identity provider may send Mixed.Case@Example.com; suspension matches without case."""
    spelled = "Dana.Lee@Example.com"
    app_db.upsert_user(spelled)
    cid = app_db.create_collection(name="Dana's", owner_id=spelled)
    token = mcp_tokens.generate_token(spelled, "laptop")
    _sign_in(client, BOB)

    assert _people(client)[spelled]["collection_count"] == 1
    body = client.post("/api/admin/people/dana.lee@example.com/offboard", json={"transfer_to": BOB},
                       headers=as_user(ADMIN)).json()
    assert body["tokens_revoked"] == 1
    assert [c["id"] for c in body["transferred"]] == [cid]
    assert _owner(cid) == BOB
    assert mcp_tokens.verify_token(token["token"]) is None
    assert app_db.list_all_mcp_tokens() == []


# ── Where collections have no owners ────────────────────────────────────────


def test_without_private_collections_there_is_nothing_to_move(fresh_db):
    import main

    client = TestClient(main.app)
    body = client.get("/api/admin/people").json()
    assert body["can_transfer"] is False
    with pytest.raises(people.Refused):
        people.transfer_collection("default", "anyone@example.com", actor=None)
    with pytest.raises(people.Refused):
        people.offboard("someone@example.com", transfer_to="anyone@example.com", actor=None)
    assert governance.is_suspended("someone@example.com") is False


# ── The database ────────────────────────────────────────────────────────────


def test_moving_a_collection_that_is_not_there(fresh_db):
    assert app_db.transfer_collection("no-such", ALICE) is None
