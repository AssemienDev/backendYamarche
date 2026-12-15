"""Liste d'attente (Postgres) + aperçus de partage /api/share.

Même patron que test_postgres_endpoints : vraie base de test
(`pg_factory`/`pg_session`), session surchargée pour les appels HTTP,
auth Firebase simulée sur le module endpoint.
"""

from __future__ import annotations

import httpx
import pytest
from app.core.db import get_session
from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.main import app
from app.repositories.commerce import AllowedEmailRepository, WaitlistRepository
from app.repositories.community import RecipeRepository
from app.repositories.users import UserRepository
from app.services.waitlist import approve, check, claim, email_key, join, renotify, revoke

JOIN_BODY = {
    "email": "Aya@Example.com",
    "name": "Aya Koné",
    "phone": "+225 07 07 07 07 07",
    "profession": "Commerçante",
    "channel": "email",
    "answers": {"q1": "Non"},
}


@pytest.fixture(autouse=True)
def _no_mail_env(monkeypatch):
    # Resend/Twilio absents : notify_entry doit rapporter « failed » sans réseau.
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.delenv("TWILIO_ACCOUNT_SID", raising=False)
    monkeypatch.delenv("TWILIO_AUTH_TOKEN", raising=False)


async def test_join_check_duplicates_and_validation(pg_session):
    assert await join(pg_session, dict(JOIN_BODY)) == {"ok": True}
    assert await join(pg_session, dict(JOIN_BODY)) == {"ok": True, "already": True}

    entry = await WaitlistRepository(pg_session).get_dict(email_key("aya@example.com"))
    assert entry is not None
    assert entry["status"] == "pending"
    assert entry["profession"] == "Commerçante"  # conservé via `extra`
    assert entry["channel"] == "email"
    assert entry["answers"] == {"q1": "Non"}

    assert await check(pg_session, {"email": "aya@example.com"}) == {"allowed": False, "requested": True}
    assert await check(pg_session, {"email": "personne@example.com"}) == {"allowed": False, "requested": False}

    # honeypot : rien n'est écrit
    assert await join(pg_session, {"website": "http://spam"}) == {"ok": True}
    assert (await check(pg_session, {"email": "spam@example.com"}))["requested"] is False

    with pytest.raises(AppError) as exc:
        await join(pg_session, {**JOIN_BODY, "email": "pas-un-email"})
    assert exc.value.status_code == 400
    with pytest.raises(AppError):
        await join(pg_session, {**JOIN_BODY, "email": "b@example.com", "channel": "pigeon"})


async def test_approve_claim_then_revoke(pg_session):
    wid = email_key("aya@example.com")
    await join(pg_session, dict(JOIN_BODY))
    await UserRepository(pg_session).create_dict(
        {"id": "u1", "email": "aya@example.com", "role": "client", "status": "active"}
    )
    await pg_session.flush()

    # claim avant approbation : pas ouvert, aucun effet de bord
    assert await claim(pg_session, AuthUser(uid="u1", email="aya@example.com")) == {"opened": False}

    results = await approve(pg_session, [wid, "0" * 32], "staff1")
    assert results[1] == {"id": "0" * 32, "error": "Demande introuvable."}
    assert results[0]["id"] == wid
    assert results[0]["notifyEmail"] == "failed"  # RESEND_API_KEY manquant
    assert "RESEND_API_KEY manquant" in results[0]["notifyError"]
    assert results[0]["notifyChannelStatus"] == "none"

    allowed = await AllowedEmailRepository(pg_session).get_dict(wid)
    assert allowed is not None and allowed["approvedBy"] == "staff1"
    entry = await WaitlistRepository(pg_session).get_dict(wid)
    assert entry["status"] == "approved" and entry["approvedBy"] == "staff1"
    assert await check(pg_session, {"email": "aya@example.com"}) == {"allowed": True, "requested": True}

    # renotify sur une demande approuvée : OK ; sur pending : erreur
    assert (await renotify(pg_session, [wid]))[0]["id"] == wid
    assert (await renotify(pg_session, ["1" * 32]))[0]["error"] == "Demande non autorisée."

    # claim : whitelist + claimedBy + statut joined
    assert await claim(pg_session, AuthUser(uid="u1", email="aya@example.com")) == {"opened": True}
    user = await UserRepository(pg_session).get_dict("u1")
    assert user["whitelisted"] is True and user["whitelistedBy"] == "waitlist"
    allowed = await AllowedEmailRepository(pg_session).get_dict(wid)
    assert allowed["claimedBy"] == "u1"
    entry = await WaitlistRepository(pg_session).get_dict(wid)
    assert entry["status"] == "joined" and entry.get("joinedAt")

    # un autre compte ne peut pas réclamer la même invitation
    # (e-mail de profil différent : `users.email` est unique ; claim ne
    # compare pas l'e-mail du profil à celui du jeton)
    await UserRepository(pg_session).create_dict(
        {"id": "u2", "email": "autre@example.com", "role": "client", "status": "active"}
    )
    assert await claim(pg_session, AuthUser(uid="u2", email="aya@example.com")) == {"opened": False}

    # revoke : allowedEmails supprimé, statut repassé pending
    await revoke(pg_session, [wid])
    assert await AllowedEmailRepository(pg_session).get(wid) is None
    entry = await WaitlistRepository(pg_session).get_dict(wid)
    assert entry["status"] == "pending"
    assert (await renotify(pg_session, [wid]))[0]["error"] == "Demande non autorisée."


async def test_claim_suspended_and_unknown_profile(pg_session):
    wid = email_key("aya@example.com")
    await join(pg_session, dict(JOIN_BODY))
    await approve(pg_session, [wid], "staff1")
    await UserRepository(pg_session).create_dict(
        {"id": "s1", "email": "aya@example.com", "role": "client", "status": "suspended"}
    )
    assert await claim(pg_session, AuthUser(uid="s1", email="aya@example.com")) == {"opened": False}
    assert await claim(pg_session, AuthUser(uid="ghost", email="ghost@example.com")) == {"opened": False}
    with pytest.raises(AppError) as exc:
        await claim(pg_session, AuthUser(uid="s1", email=None))
    assert exc.value.status_code == 401


@pytest.fixture
async def api(pg_factory, monkeypatch):
    from app.api.v1.endpoints import waitlist as waitlist_ep

    waitlist_ep._limiter._buckets.clear()
    users_by_token = {
        "tok-staff": AuthUser(uid="staff", email="staff@yamarche.com"),
        "tok-aya": AuthUser(uid="u1", email="aya@example.com"),
    }

    async def fake_verify(token):
        return users_by_token.get(token or "")

    monkeypatch.setattr(waitlist_ep, "verify_id_token", fake_verify)

    async def _session_override():
        async with pg_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _session_override
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, pg_factory
    app.dependency_overrides.clear()


async def test_http_join_staff_approve_and_claim(api):
    client, factory = api
    async with factory() as session:
        await UserRepository(session).create_dict(
            {"id": "staff", "role": "vendeur", "status": "active", "modules": ["attente"]}
        )
        await UserRepository(session).create_dict(
            {"id": "u1", "email": "aya@example.com", "role": "client", "status": "active"}
        )
        await session.commit()

    res = await client.post("/api/waitlist", json={"action": "join", **JOIN_BODY})
    assert res.status_code == 200, res.text
    wid = email_key("aya@example.com")

    # claim sans jeton : 401 ; avec jeton mais avant approve : opened False
    assert (await client.post("/api/waitlist", json={"action": "claim"})).status_code == 401
    res = await client.post(
        "/api/waitlist", json={"action": "claim"}, headers={"Authorization": "Bearer tok-aya"}
    )
    assert res.json() == {"opened": False}

    # approve sans droits staff : 403 (jeton client) ; avec staff sans jeton : 401
    res = await client.post(
        "/api/waitlist",
        json={"action": "approve", "ids": [wid]},
        headers={"Authorization": "Bearer tok-aya"},
    )
    assert res.status_code == 403, res.text
    assert (await client.post("/api/waitlist", json={"action": "approve", "ids": [wid]})).status_code == 401

    res = await client.post(
        "/api/waitlist",
        json={"action": "approve", "ids": [wid]},
        headers={"Authorization": "Bearer tok-staff"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["results"][0]["notifyEmail"] == "failed"

    res = await client.post(
        "/api/waitlist", json={"action": "claim"}, headers={"Authorization": "Bearer tok-aya"}
    )
    assert res.json() == {"opened": True}
    async with factory() as session:
        user = await UserRepository(session).get_dict("u1")
        entry = await WaitlistRepository(session).get_dict(wid)
    assert user["whitelisted"] is True
    assert entry["status"] == "joined"


async def test_share_open_graph(api):
    client, factory = api
    async with factory() as session:
        await RecipeRepository(session).create_dict({
            "id": "rec1",
            "titre": "Kédjénou de poulet",
            "authorName": "Aya",
            "description": "Mijoté épicé.",
            "tempsPrep": 15,
            "tempsCuisson": 45,
            "portions": 4,
            "status": "published",
        })
        await RecipeRepository(session).create_dict({
            "id": "rec2", "titre": "Brouillon secret", "status": "pending",
        })
        await session.commit()

    res = await client.get("/api/share", params={"id": "rec1"})
    assert res.status_code == 200, res.text
    html = res.text
    assert "Kédjénou de poulet" in html
    assert "Recette de Aya · 60 min · 4 pers." in html
    assert "/r/rec1" in html
    assert "?open=recipe:rec1" in html

    # recette en attente ou inconnue : aperçus générique, jamais le contenu privé
    for rid in ("rec2", "inconnue"):
        res = await client.get("/api/share", params={"id": rid})
        assert res.status_code == 200
        assert "Le marché en ligne" in res.text
        assert "Brouillon secret" not in res.text

    res = await client.get("/api/share")
    assert res.status_code == 200 and "Le marché en ligne" in res.text
