"""Groups from the identity provider: admins by group, collections shared with a group.

What matters here is the refusals. A group is only as good as its source,
so these cover a list nobody signed, a membership borrowed for someone
else, a restricted collection, a token whose owner has not signed in for
too long, and a deployment that names admin groups it could never read.
"""

import asyncio
import hashlib
import hmac
import importlib
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

import config
from config import settings as _import_time_settings
from middleware.user_context import (
    get_request_groups,
    reset_request_groups,
    set_request_groups,
)
from services import admins, groups, mcp_tokens
from services import identity as identity_service
from services.app_database import SQLiteBackend, app_db
from services.collection_service import collection_service
from services.identity import OIDCIdentity, TrustedHeaderIdentity
from services.sharing_service import sharing_service
from tests.identity_helpers import as_user

ALICE = "alice@example.com"
BOB = "bob@example.com"
CAROL = "carol@example.com"


def _settings_objects():
    objs = {id(_import_time_settings): _import_time_settings}
    objs.setdefault(id(config.settings), config.settings)
    return list(objs.values())


@pytest.fixture()
def setting(monkeypatch):
    """Set a setting on every Settings object a module might hold."""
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
    yield app_db
    app_db.db_path = old_db_path
    collection_service.base_dir = old_base_dir
    groups.forget_stored_cache()


@pytest.fixture()
def client(fresh_db, monkeypatch, setting):
    """The app in private-collections mode with a fake sign-in that lists groups."""
    import main
    from tests import identity_helpers

    setting(private_collections=True, trusted_header_groups_name="X-Forwarded-Groups")
    identity_helpers.install(monkeypatch)
    reloaded = importlib.reload(main)
    yield TestClient(reloaded.app)
    monkeypatch.undo()
    importlib.reload(main)


def _collection(client, owner, name="Research notes"):
    r = client.post("/api/collections", json={"name": name}, headers=as_user(owner))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _visible(client, who, in_groups=None):
    listed = client.get("/api/collections", headers=as_user(who, in_groups)).json()["collections"]
    return {c["id"]: c for c in listed}


# ── Names ───────────────────────────────────────────────────────────────────


def test_names_are_trimmed_case_folded_and_unique():
    assert groups.normalize([" Research ", "research", "STAFF", "", None, 7]) == ("7", "research", "staff")
    assert groups.normalize("Research, Staff ,research") == ("research", "staff")


def test_a_name_with_a_comma_survives_in_a_list_only():
    dn = "CN=Clio Admins,OU=Groups,DC=corp"
    assert groups.normalize([dn]) == (dn.casefold(),)
    assert len(groups.normalize(dn)) == 3


def test_anything_that_is_not_a_list_of_names_is_no_groups():
    assert groups.normalize(None) == ()
    assert groups.normalize({"research": True}) == ()
    assert groups.normalize([True, {"a": 1}, ["nested"]]) == ()
    assert groups.normalize(["x" * 300]) == ()


def test_a_very_long_list_is_cut_the_same_way_every_time():
    names = [f"g{i:04d}" for i in range(groups.MAX_GROUPS + 50)]
    cut = groups.normalize(list(reversed(names)))
    assert len(cut) == groups.MAX_GROUPS
    assert cut == tuple(names[:groups.MAX_GROUPS])


def test_admin_groups_split_on_semicolons_when_a_name_holds_a_comma(setting):
    setting(admin_groups="clio-admins, Platform")
    assert groups.admin_groups() == ("clio-admins", "platform")
    setting(admin_groups="CN=Clio Admins,OU=Groups; platform")
    assert groups.admin_groups() == ("cn=clio admins,ou=groups", "platform")


def test_the_wider_of_two_permissions_holds():
    assert groups.stronger(None, None) is None
    assert groups.stronger("read", None) == "read"
    assert groups.stronger(None, "readwrite") == "readwrite"
    assert groups.stronger("readwrite", "read") == "readwrite"


# ── Groups are only read back for the person they were issued to ────────────


def test_groups_belong_to_the_identity_they_came_with():
    token = set_request_groups(ALICE, ("research",))
    try:
        assert get_request_groups(ALICE) == ("research",)
        assert get_request_groups(BOB) == ()
        assert get_request_groups(None) == ()
    finally:
        reset_request_groups(token)
    assert get_request_groups(ALICE) == ()


# ── OIDC: the groups claim ──────────────────────────────────────────────────


def test_oidc_reads_the_groups_claim_as_a_list_or_a_string():
    v = OIDCIdentity(issuer="https://sso.test", audiences=["clio"], groups_claim="groups")
    assert v.groups_from_claims({"groups": ["Research", "/staff"]}) == ("/staff", "research")
    assert v.groups_from_claims({"groups": "research,staff"}) == ("research", "staff")
    assert v.groups_from_claims({"email": "a@x.test"}) == ()
    assert v.groups_from_claims({"groups": {"not": "a list"}}) == ()


def test_oidc_reads_no_groups_when_the_claim_is_not_named():
    v = OIDCIdentity(issuer="https://sso.test", audiences=["clio"], groups_claim="")
    assert v.groups_from_claims({"groups": ["research"]}) == ()


def test_oidc_reads_a_differently_named_claim():
    v = OIDCIdentity(issuer="https://sso.test", audiences=["clio"], groups_claim="roles")
    assert v.groups_from_claims({"roles": ["Clio.Admin"], "groups": ["other"]}) == ("clio.admin",)


def test_a_token_that_points_elsewhere_for_its_groups_has_none(caplog, monkeypatch):
    """Entra ID past 200 groups: a pointer to Graph, not a list. Said once."""
    monkeypatch.setattr(identity_service, "_groups_overage_noted", False)
    v = OIDCIdentity(issuer="https://sso.test", audiences=["clio"], groups_claim="groups")
    claims = {"_claim_names": {"groups": "src1"}, "_claim_sources": {"src1": {"endpoint": "https://graph"}}}
    with caplog.at_level("WARNING"):
        assert v.groups_from_claims(claims) == ()
        assert v.groups_from_claims(claims) == ()
    assert sum("points elsewhere" in r.getMessage() for r in caplog.records) == 1


def test_oidc_groups_come_from_the_same_verified_token(monkeypatch):
    v = OIDCIdentity(issuer="https://sso.test", audiences=["clio"], groups_claim="groups")
    monkeypatch.setattr(v, "verified_claims", lambda token: {"email": ALICE, "groups": ["Research"]})
    headers = {"authorization": "Bearer a.b.c"}
    assert v.verify_detailed(headers, None) == (ALICE, ("research",))
    assert v.verify_request(headers, None) == ALICE

    monkeypatch.setattr(v, "verified_claims", lambda token: None)
    assert v.verify_detailed(headers, None) == (None, ())


# ── Trusted header: groups count only when the proxy vouched for them ───────


SECRET = "s3cret"


def _sign(message: str) -> str:
    return hmac.new(SECRET.encode(), message.encode(), hashlib.sha256).hexdigest()


def _signed_verifier(**overrides):
    options = dict(
        shared_secret=SECRET,
        signature_header="X-Forwarded-User-Signature",
        timestamp_header="X-Forwarded-User-Timestamp",
        groups_header="X-Forwarded-Groups",
    )
    options.update(overrides)
    return TrustedHeaderIdentity("X-Forwarded-User", **options)


def test_behind_a_loopback_bind_the_groups_header_is_taken_as_sent():
    v = TrustedHeaderIdentity("X-Forwarded-User", groups_header="X-Forwarded-Groups")
    headers = {"x-forwarded-user": ALICE, "x-forwarded-groups": "Research, staff"}
    assert v.verify_detailed(headers, "127.0.0.1") == (ALICE, ("research", "staff"))
    assert v.verify_detailed({"x-forwarded-user": ALICE}, "127.0.0.1") == (ALICE, ())


def test_no_groups_are_read_without_a_groups_header_named():
    v = TrustedHeaderIdentity("X-Forwarded-User")
    headers = {"x-forwarded-user": ALICE, "x-forwarded-groups": "admins"}
    assert v.verify_detailed(headers, "127.0.0.1") == (ALICE, ())


def test_signed_groups_are_accepted():
    v = _signed_verifier()
    stamp = str(int(time.time()))
    listed = "Research,staff"
    headers = {
        "x-forwarded-user": ALICE,
        "x-forwarded-user-timestamp": stamp,
        "x-forwarded-groups": listed,
        "x-forwarded-user-signature": _sign(f"{ALICE}|{stamp}|{listed}"),
    }
    assert v.verify_detailed(headers, None) == (ALICE, ("research", "staff"))
    assert v.verify_request(headers, None) == ALICE


def test_groups_added_to_a_signed_request_are_refused():
    """The signature covers the list the proxy sent; a different list does not verify."""
    v = _signed_verifier()
    stamp = str(int(time.time()))
    headers = {
        "x-forwarded-user": ALICE,
        "x-forwarded-user-timestamp": stamp,
        "x-forwarded-groups": "staff,clio-admins",
        "x-forwarded-user-signature": _sign(f"{ALICE}|{stamp}|staff"),
    }
    assert v.verify_detailed(headers, None) == (None, ())


def test_groups_the_signature_does_not_cover_are_ignored_not_trusted(caplog, monkeypatch):
    """A proxy that still signs identity|time only: the person gets in, with no groups."""
    monkeypatch.setattr(identity_service, "_unsigned_groups_noted", False)
    v = _signed_verifier()
    stamp = str(int(time.time()))
    headers = {
        "x-forwarded-user": ALICE,
        "x-forwarded-user-timestamp": stamp,
        "x-forwarded-groups": "clio-admins",
        "x-forwarded-user-signature": _sign(f"{ALICE}|{stamp}"),
    }
    with caplog.at_level("WARNING"):
        assert v.verify_detailed(headers, None) == (ALICE, ())
    assert any("signature covers the identity and time only" in r.getMessage() for r in caplog.records)


def test_a_stale_signed_request_is_refused_with_its_groups():
    v = _signed_verifier(max_skew_seconds=60)
    stamp = str(int(time.time()) - 3600)
    headers = {
        "x-forwarded-user": ALICE,
        "x-forwarded-user-timestamp": stamp,
        "x-forwarded-groups": "staff",
        "x-forwarded-user-signature": _sign(f"{ALICE}|{stamp}|staff"),
    }
    assert v.verify_detailed(headers, None) == (None, ())


def test_the_legacy_signature_never_carries_groups():
    v = _signed_verifier()
    headers = {
        "x-forwarded-user": ALICE,
        "x-forwarded-groups": "clio-admins",
        "x-forwarded-user-signature": _sign(ALICE),
    }
    assert v.verify_detailed(headers, None) == (ALICE, ())


def test_an_identity_holding_a_bar_is_refused_once_groups_are_signed():
    """ "a|T" as an identity could otherwise be read as "a" at time T."""
    v = _signed_verifier()
    stamp = str(int(time.time()))
    who = f"alice|{stamp}"
    headers = {
        "x-forwarded-user": who,
        "x-forwarded-user-timestamp": stamp,
        "x-forwarded-user-signature": _sign(f"{who}|{stamp}"),
    }
    assert v.verify_detailed(headers, None) == (None, ())


def test_a_verifier_that_knows_nothing_of_groups_answers_with_none():
    class Plain:
        via = "plain"

        def verify_request(self, headers, client_ip):
            return ALICE

    assert identity_service.verify_caller(Plain(), {}, None) == (ALICE, ())


# ── Startup: a list that could never match refuses to start ─────────────────


@pytest.fixture()
def oidc_settings(setting):
    setting(identity_provider="oidc", oidc_issuer="https://sso.agency.test/realms/main",
            oidc_audience="clio", admin_groups="", oidc_groups_claim="groups",
            mcp_oauth_issuer="", mcp_oauth_scope="", mcp_public_url="")
    return setting


def test_admin_groups_with_no_groups_claim_refuses_to_start(oidc_settings):
    oidc_settings(admin_groups="clio-admins", oidc_groups_claim="")
    with pytest.raises(RuntimeError, match="ADMIN_GROUPS.*OIDC_GROUPS_CLAIM"):
        identity_service.validate_config()
    oidc_settings(oidc_groups_claim="groups")
    identity_service.validate_config()


def test_admin_groups_behind_a_proxy_that_sends_none_refuses_to_start(setting):
    setting(identity_provider="trusted_header", host="127.0.0.1", trusted_header_secret="",
            trusted_header_groups_name="", admin_groups="clio-admins",
            mcp_oauth_issuer="", mcp_oauth_scope="", mcp_public_url="")
    with pytest.raises(RuntimeError, match="TRUSTED_HEADER_GROUPS_NAME"):
        identity_service.validate_config()
    setting(trusted_header_groups_name="X-Forwarded-Groups")
    identity_service.validate_config()


def test_signed_groups_need_a_timestamp_header(setting):
    setting(identity_provider="trusted_header", host="0.0.0.0", trusted_header_secret=SECRET,
            trusted_header_groups_name="X-Forwarded-Groups", trusted_header_timestamp_name="",
            admin_groups="", mcp_oauth_issuer="", mcp_oauth_scope="", mcp_public_url="")
    with pytest.raises(RuntimeError, match="identity\\|unix_time\\|groups"):
        identity_service.validate_config()


def test_the_groups_header_cannot_be_the_identity_header(setting):
    setting(identity_provider="trusted_header", host="127.0.0.1", trusted_header_secret="",
            trusted_header_groups_name="x-forwarded-user", admin_groups="",
            mcp_oauth_issuer="", mcp_oauth_scope="", mcp_public_url="")
    with pytest.raises(RuntimeError, match="same header"):
        identity_service.validate_config()


# ── Admins by group ─────────────────────────────────────────────────────────


def test_a_member_of_an_admin_group_is_an_admin(setting):
    setting(admin_groups="Clio-Admins", admin_emails="")
    assert admins.is_admin(ALICE, ("clio-admins", "staff")) is True
    assert admins.is_admin(ALICE, ("staff",)) is False
    assert admins.is_admin(None, ("clio-admins",)) is False


def test_either_list_makes_an_admin(setting):
    setting(admin_groups="clio-admins", admin_emails=BOB)
    assert admins.is_admin(BOB, ()) is True
    assert admins.is_admin(ALICE, ("clio-admins",)) is True
    assert admins.is_admin(CAROL, ()) is False


def test_asking_about_someone_else_never_uses_the_callers_groups(setting):
    setting(admin_groups="clio-admins", admin_emails="")
    token = set_request_groups(ALICE, ("clio-admins",))
    try:
        assert admins.is_admin(ALICE) is True
        assert admins.is_admin(BOB) is False
    finally:
        reset_request_groups(token)


def test_admin_groups_alone_switch_the_admin_gate_on(setting, monkeypatch):
    monkeypatch.setattr(identity_service, "active_provider", lambda: "oidc")
    setting(admin_groups="", admin_emails="")
    assert admins.admin_gate_active() is False
    setting(admin_groups="clio-admins")
    assert admins.admin_gate_active() is True


def test_admin_endpoints_open_for_the_group_and_nobody_else(client, setting):
    setting(admin_groups="clio-admins", admin_emails="")
    assert client.get("/api/admin/usage", headers=as_user(ALICE, ["Clio-Admins"])).status_code == 200
    refused = client.get("/api/admin/usage", headers=as_user(BOB, ["staff"]))
    assert refused.status_code == 403
    assert "ADMIN_GROUPS" in refused.json()["detail"]
    assert client.get("/api/admin/usage", headers=as_user(CAROL)).status_code == 403

    me = client.get("/api/user/me", headers=as_user(ALICE, ["Clio-Admins"])).json()
    assert (me["is_admin"], me["groups"], me["groups_available"]) == (True, ["clio-admins"], True)
    assert client.get("/api/user/me", headers=as_user(BOB, ["staff"])).json()["is_admin"] is False


def test_with_no_admin_named_the_refusal_says_how_to_name_one(client, setting):
    setting(admin_groups="", admin_emails="")
    refused = client.get("/api/admin/usage", headers=as_user(ALICE, ["clio-admins"]))
    assert refused.status_code == 403
    assert "ADMIN_GROUPS" in refused.json()["detail"] and "ADMIN_EMAILS" in refused.json()["detail"]


# ── A collection shared with a group ────────────────────────────────────────


def test_a_group_share_reaches_members_and_only_members(client):
    cid = _collection(client, ALICE)
    r = client.put(f"/api/collections/{cid}/groups", json={"group": " Research "}, headers=as_user(ALICE))
    assert r.status_code == 200, r.text
    assert (r.json()["group_name"], r.json()["permission"]) == ("research", "read")

    # Bob is in the group: he sees it, reads it, and cannot change it.
    mine = _visible(client, BOB, ["research", "staff"])
    assert (mine[cid]["permission"], mine[cid]["shared"], mine[cid]["shared_with_group"]) == ("read", True, "research")
    assert client.get(f"/api/collections/{cid}", headers=as_user(BOB, ["research"])).status_code == 200
    assert client.patch(f"/api/collections/{cid}", json={"name": "Mine now"},
                        headers=as_user(BOB, ["research"])).status_code in (403, 404, 405)

    # The same Bob on a request that lists no such group, and Carol: nothing.
    assert cid not in _visible(client, BOB, ["staff"])
    assert client.get(f"/api/collections/{cid}", headers=as_user(BOB)).status_code == 404
    assert client.get(f"/api/collections/{cid}", headers=as_user(CAROL, ["researchers"])).status_code == 404


def test_leaving_the_group_takes_the_access_away_at_once(client):
    cid = _collection(client, ALICE)
    client.put(f"/api/collections/{cid}/groups", json={"group": "research"}, headers=as_user(ALICE))
    assert client.get(f"/api/collections/{cid}", headers=as_user(BOB, ["research"])).status_code == 200
    assert client.get(f"/api/collections/{cid}", headers=as_user(BOB, [])).status_code == 404


def test_a_group_share_can_carry_write_and_be_changed(client):
    cid = _collection(client, ALICE)
    client.put(f"/api/collections/{cid}/groups", json={"group": "research", "permission": "readwrite"},
               headers=as_user(ALICE))
    assert _visible(client, BOB, ["research"])[cid]["permission"] == "readwrite"
    client.put(f"/api/collections/{cid}/groups", json={"group": "research", "permission": "read"},
               headers=as_user(ALICE))
    assert _visible(client, BOB, ["research"])[cid]["permission"] == "read"
    listed = client.get(f"/api/collections/{cid}/groups", headers=as_user(ALICE, ["staff"])).json()
    assert [(g["group_name"], g["permission"]) for g in listed["groups"]] == [("research", "read")]
    assert (listed["your_groups"], listed["available"]) == (["staff"], True)


def test_the_wider_of_a_share_and_a_group_share_holds(client):
    cid = _collection(client, ALICE)
    link = client.post(f"/api/collections/{cid}/share", json={"permission": "read"},
                       headers=as_user(ALICE)).json()["share_id"]
    assert client.post(f"/api/shares/{link}/accept", headers=as_user(BOB)).status_code == 200
    client.put(f"/api/collections/{cid}/groups", json={"group": "research", "permission": "readwrite"},
               headers=as_user(ALICE))
    assert _visible(client, BOB)[cid]["permission"] == "read"
    assert _visible(client, BOB, ["research"])[cid]["permission"] == "readwrite"


def test_a_published_collection_gains_write_for_the_group_only(client, setting):
    cid = _collection(client, ALICE)
    app_db.update_collection(cid, published=True)
    client.put(f"/api/collections/{cid}/groups", json={"group": "editors", "permission": "readwrite"},
               headers=as_user(ALICE))
    assert _visible(client, CAROL)[cid]["permission"] == "read"
    assert _visible(client, BOB, ["editors"])[cid]["permission"] == "readwrite"


def test_only_the_owner_shares_with_a_group(client):
    cid = _collection(client, ALICE)
    client.put(f"/api/collections/{cid}/groups", json={"group": "research", "permission": "readwrite"},
               headers=as_user(ALICE))
    member = as_user(BOB, ["research"])
    assert client.put(f"/api/collections/{cid}/groups", json={"group": "everyone"}, headers=member).status_code == 403
    assert client.get(f"/api/collections/{cid}/groups", headers=member).status_code == 403
    assert client.delete(f"/api/collections/{cid}/groups", params={"group": "research"}, headers=member).status_code == 403
    assert client.put("/api/collections/nope1234/groups", json={"group": "research"},
                      headers=as_user(ALICE)).status_code == 404
    # A team collection has no single owner to decide, and everyone reaches it anyway.
    assert client.put("/api/collections/default/groups", json={"group": "research"},
                      headers=as_user(ALICE)).status_code == 403


def test_removing_a_group_share(client):
    cid = _collection(client, ALICE)
    client.put(f"/api/collections/{cid}/groups", json={"group": "/Dept/Research"}, headers=as_user(ALICE))
    assert cid in _visible(client, BOB, ["/dept/research"])
    gone = client.delete(f"/api/collections/{cid}/groups", params={"group": "/Dept/Research"}, headers=as_user(ALICE))
    assert gone.status_code == 200
    assert cid not in _visible(client, BOB, ["/dept/research"])
    again = client.delete(f"/api/collections/{cid}/groups", params={"group": "/Dept/Research"}, headers=as_user(ALICE))
    assert again.status_code == 404


def test_a_blank_or_wrong_request_is_refused(client):
    cid = _collection(client, ALICE)
    assert client.put(f"/api/collections/{cid}/groups", json={"group": "   "}, headers=as_user(ALICE)).status_code == 422
    assert client.put(f"/api/collections/{cid}/groups", json={"group": "research", "permission": "owner"},
                      headers=as_user(ALICE)).status_code == 422


def test_a_restricted_collection_is_never_shared_with_a_group(client):
    cid = _collection(client, ALICE)
    client.put(f"/api/collections/{cid}/groups", json={"group": "research"}, headers=as_user(ALICE))
    assert cid in _visible(client, BOB, ["research"])

    relabel = client.put(f"/api/collections/{cid}", json={"sensitivity": "restricted"}, headers=as_user(ALICE))
    assert relabel.status_code == 200, relabel.text
    # The label ends the access, and the grant is gone, so a later relabel does not bring it back.
    assert cid not in _visible(client, BOB, ["research"])
    assert client.get(f"/api/collections/{cid}", headers=as_user(BOB, ["research"])).status_code == 404
    assert app_db.list_collection_group_grants(cid) == []
    refused = client.put(f"/api/collections/{cid}/groups", json={"group": "research"}, headers=as_user(ALICE))
    assert refused.status_code == 403 and "restricted" in refused.json()["detail"]


def test_sharing_with_a_group_is_refused_where_no_groups_are_read(client, setting):
    setting(trusted_header_groups_name="")
    cid = _collection(client, ALICE)
    refused = client.put(f"/api/collections/{cid}/groups", json={"group": "research"}, headers=as_user(ALICE))
    assert refused.status_code == 409
    assert "TRUSTED_HEADER_GROUPS_NAME" in refused.json()["detail"]
    assert client.get(f"/api/collections/{cid}/groups", headers=as_user(ALICE)).json()["available"] is False


def test_group_shares_are_written_to_the_audit_trail(client):
    cid = _collection(client, ALICE)
    client.put(f"/api/collections/{cid}/groups", json={"group": "Research"}, headers=as_user(ALICE))
    client.delete(f"/api/collections/{cid}/groups", params={"group": "Research"}, headers=as_user(ALICE))
    rows = [(r["action"], r["actor"], r["target"]) for r in app_db.list_audit_events(collection_id=cid)]
    assert ("share.group_grant", ALICE, "research") in rows
    assert ("share.group_revoke", ALICE, "research") in rows


def test_deleting_a_collection_leaves_no_group_share_behind(client):
    cid = _collection(client, ALICE)
    client.put(f"/api/collections/{cid}/groups", json={"group": "research"}, headers=as_user(ALICE))
    assert client.delete(f"/api/collections/{cid}", headers=as_user(ALICE)).status_code in (200, 204)
    assert app_db.list_group_grants(["research"]) == []


def test_the_access_check_does_not_lend_groups_to_another_identity(fresh_db, setting):
    """The service rule on its own: Bob's groups open nothing for Carol."""
    setting(private_collections=True)
    cid = app_db.create_collection(name="Notes", owner_id=ALICE)
    app_db.set_collection_group_grant(cid, "research", "readwrite", ALICE)
    token = set_request_groups(BOB, ("research",))
    try:
        assert sharing_service.check_collection_access(cid, BOB) == "readwrite"
        assert sharing_service.check_collection_access(cid, CAROL) is None
        assert sharing_service.check_collection_access(cid, None) is None
        assert sharing_service.check_collection_access(cid, ALICE) == "owner"
        assert cid in {c["id"] for c in collection_service.get_all_collections(user_id=BOB)}
        assert cid not in {c["id"] for c in collection_service.get_all_collections(user_id=CAROL)}
    finally:
        reset_request_groups(token)


# ── Personal MCP tokens: the groups seen at the owner's last sign-in ────────


def test_signing_in_records_the_groups_and_a_token_inherits_them(client, setting):
    client.get("/api/user/me", headers=as_user(BOB, ["Research"]))
    assert app_db.get_identity_groups(BOB)["group_names"] == ["research"]
    assert groups.remembered(BOB) == ("research",)
    assert groups.remembered(CAROL) == ()


def test_a_changed_membership_replaces_the_record_at_the_next_request(client):
    client.get("/api/user/me", headers=as_user(BOB, ["research"]))
    client.get("/api/user/me", headers=as_user(BOB, ["staff"]))
    assert groups.remembered(BOB) == ("staff",)
    client.get("/api/user/me", headers=as_user(BOB))
    assert groups.remembered(BOB) == ()


def test_an_unchanged_membership_is_not_written_on_every_request(client, monkeypatch):
    writes = []
    real = app_db.set_identity_groups
    monkeypatch.setattr(app_db, "set_identity_groups", lambda who, names: (writes.append(who), real(who, names)))
    for _ in range(5):
        client.get("/api/user/me", headers=as_user(BOB, ["research"]))
    assert writes == [BOB]


def test_groups_seen_too_long_ago_no_longer_count_for_a_token(fresh_db, setting, monkeypatch):
    from services import clock

    app_db.set_identity_groups(BOB, ["research"])
    setting(group_membership_max_age_hours=24)
    assert groups.remembered(BOB) == ("research",)
    later = clock.utcnow() + timedelta(hours=25)
    monkeypatch.setattr(clock, "utcnow", lambda: later)
    assert groups.remembered(BOB) == ()


def test_zero_means_a_token_never_inherits_groups(fresh_db, setting):
    app_db.set_identity_groups(BOB, ["research"])
    setting(group_membership_max_age_hours=0)
    assert groups.remembered(BOB) == ()


def _token_request(token: str) -> Request:
    return Request({
        "type": "http", "method": "POST", "path": "/mcp/",
        "headers": [(b"authorization", f"Bearer {token}".encode())], "query_string": b"",
    })


def test_a_token_reaches_a_group_shared_collection_through_its_owner(client, setting):
    import main

    cid = _collection(client, ALICE)
    client.put(f"/api/collections/{cid}/groups", json={"group": "research"}, headers=as_user(ALICE))
    client.get("/api/user/me", headers=as_user(BOB, ["research"]))
    bobs = mcp_tokens.generate_token(BOB, "Bob's agent")["token"]
    carols = mcp_tokens.generate_token(CAROL, "Carol's agent")["token"]

    async def what_it_reaches(request):
        who = request.state.auth_identity
        return sharing_service.check_collection_access(cid, who), get_request_groups(who)

    assert asyncio.run(main.require_auth(_token_request(bobs), what_it_reaches)) == ("read", ("research",))
    assert asyncio.run(main.require_auth(_token_request(carols), what_it_reaches)) == (None, ())

    # Bob's groups age out: the same token stops reaching it.
    setting(group_membership_max_age_hours=0)
    assert asyncio.run(main.require_auth(_token_request(bobs), what_it_reaches)) == (None, ())


def test_group_shares_need_private_collections(fresh_db, setting, monkeypatch):
    """Where everyone reaches everything, a group share would record a boundary that is not there."""
    from services.sharing_service import GroupsUnavailable

    monkeypatch.setattr(identity_service, "active_provider", lambda: "oidc")
    setting(private_collections=False, oidc_groups_claim="groups")
    with pytest.raises(GroupsUnavailable, match="PRIVATE_COLLECTIONS"):
        sharing_service.set_group_grant("default", "default", "research", "read")
    assert app_db.list_collection_group_grants("default") == []


def test_the_sign_in_row_in_the_audit_trail_names_the_groups(client):
    import json

    many = [f"g{i:02d}" for i in range(30)]
    client.get("/api/user/me", headers=as_user(BOB, many))
    rows = [r for r in app_db.list_audit_events(action="auth.sign_in") if r["actor"] == BOB]
    assert len(rows) == 1
    detail = rows[0]["detail"]
    detail = json.loads(detail) if isinstance(detail, str) else detail
    assert detail["group_count"] == 30
    assert detail["groups"] == many[:25]

    client.get("/api/user/me", headers=as_user(CAROL))
    carol = [r for r in app_db.list_audit_events(action="auth.sign_in") if r["actor"] == CAROL][0]["detail"]
    carol = json.loads(carol) if isinstance(carol, str) else carol
    assert "groups" not in carol
