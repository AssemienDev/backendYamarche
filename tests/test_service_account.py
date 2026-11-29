from __future__ import annotations

import base64
import json
import os

import httpx
import jwt
import pytest
from app.core.service_account import (
    ServiceAccount,
    _read_credentials,
    create_custom_token,
    get_credentials,
    get_service_account,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def _make_service_account(private_key_pem: str) -> dict:
    return {
        "type": "service_account",
        "project_id": "test-project",
        "client_email": "test@test-project.iam.gserviceaccount.com",
        "private_key": private_key_pem,
    }


@pytest.fixture
def rsa_key() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_pem, public_pem


def test_read_credentials_raw_json(rsa_key):
    creds = _read_credentials  # placeholder
    _ = creds
    private_pem, _ = rsa_key
    sa = _make_service_account(private_pem)
    os.environ["FIREBASE_SERVICE_ACCOUNT"] = json.dumps(sa)
    try:
        result = _read_credentials("core")
        assert result is not None
        assert result["client_email"] == sa["client_email"]
        assert "\n" in result["private_key"]
    finally:
        del os.environ["FIREBASE_SERVICE_ACCOUNT"]


def test_read_credentials_base64(rsa_key):
    private_pem, _ = rsa_key
    sa = _make_service_account(private_pem)
    os.environ["FIREBASE_SERVICE_ACCOUNT"] = base64.b64encode(json.dumps(sa).encode()).decode()
    try:
        result = _read_credentials("core")
        assert result is not None
        assert result["project_id"] == "test-project"
    finally:
        del os.environ["FIREBASE_SERVICE_ACCOUNT"]


def test_read_credentials_missing():
    os.environ.pop("FIREBASE_SERVICE_ACCOUNT", None)
    os.environ.pop("FIREBASE_SERVICE_ACCOUNT_PATH", None)
    assert _read_credentials("core") is None


def test_read_credentials_file(tmp_path, rsa_key):
    private_pem, _ = rsa_key
    sa = _make_service_account(private_pem)
    path = tmp_path / "sa.json"
    path.write_text(json.dumps(sa), encoding="utf-8")
    os.environ["FIREBASE_SERVICE_ACCOUNT_PATH"] = str(path)
    try:
        result = _read_credentials("core")
        assert result is not None
    finally:
        del os.environ["FIREBASE_SERVICE_ACCOUNT_PATH"]


def test_get_credentials_cache(rsa_key):
    private_pem, _ = rsa_key
    sa = _make_service_account(private_pem)
    os.environ["FIREBASE_SERVICE_ACCOUNT"] = json.dumps(sa)
    try:
        first = get_credentials("core")
        second = get_credentials("core")
        assert first is second
    finally:
        del os.environ["FIREBASE_SERVICE_ACCOUNT"]
        get_credentials.cache_clear() if hasattr(get_credentials, "cache_clear") else None


def test_get_service_account(rsa_key):
    private_pem, _ = rsa_key
    sa = _make_service_account(private_pem)
    os.environ["FIREBASE_SERVICE_ACCOUNT"] = json.dumps(sa)
    os.environ["FIREBASE_PROJECT_ID"] = "test-project"
    try:
        import asyncio

        result = asyncio.run(get_service_account("core"))
        assert result is not None
        assert result.project_id == "test-project"
        assert result.client_email == sa["client_email"]
    finally:
        del os.environ["FIREBASE_SERVICE_ACCOUNT"]
        os.environ.pop("FIREBASE_PROJECT_ID", None)


@pytest.mark.asyncio
async def test_access_token(rsa_key, respx_mock):
    private_pem, _ = rsa_key
    sa = _make_service_account(private_pem)
    os.environ["FIREBASE_SERVICE_ACCOUNT"] = json.dumps(sa)
    os.environ["FIREBASE_PROJECT_ID"] = "test-project"
    try:
        respx_mock.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(200, json={"access_token": "tok123", "expires_in": 3600})
        )
        service_account = await get_service_account("core")
        assert service_account is not None
        token = await service_account.access_token()
        assert token == "tok123"
        # cache
        token2 = await service_account.access_token()
        assert token2 == "tok123"
        assert respx_mock.calls.call_count == 1
    finally:
        del os.environ["FIREBASE_SERVICE_ACCOUNT"]
        os.environ.pop("FIREBASE_PROJECT_ID", None)


@pytest.mark.asyncio
async def test_access_token_failure(rsa_key, respx_mock):
    private_pem, _ = rsa_key
    sa = _make_service_account(private_pem)
    os.environ["FIREBASE_SERVICE_ACCOUNT"] = json.dumps(sa)
    os.environ["FIREBASE_PROJECT_ID"] = "test-project"
    try:
        respx_mock.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(401, json={"error": "invalid"})
        )
        service_account = await get_service_account("core")
        assert service_account is not None
        with pytest.raises(RuntimeError):
            await service_account.access_token()
    finally:
        del os.environ["FIREBASE_SERVICE_ACCOUNT"]
        os.environ.pop("FIREBASE_PROJECT_ID", None)


def test_create_custom_token(rsa_key):
    private_pem, public_pem = rsa_key
    sa = ServiceAccount(which="core", credentials=_make_service_account(private_pem), project_id="test-project")
    token = sa.create_custom_token("uid123", {"role": "vendeur"})
    # verify signature and claims
    decoded = jwt.decode(token, public_pem, algorithms=["RS256"], audience="https://identitytoolkit.googleapis.com/google.identity.identitytoolkit.v1.IdentityToolkit")
    assert decoded["uid"] == "uid123"
    assert decoded["claims"] == {"role": "vendeur"}
    assert decoded["iss"] == sa.client_email


def test_create_custom_token_via_helper(rsa_key):
    private_pem, _ = rsa_key
    sa = _make_service_account(private_pem)
    os.environ["FIREBASE_SERVICE_ACCOUNT"] = json.dumps(sa)
    os.environ["FIREBASE_PROJECT_ID"] = "test-project"
    try:
        import asyncio

        token = asyncio.run(create_custom_token("core", "uid456", {"owner": True}))
        assert token is not None
        assert isinstance(token, str)
    finally:
        del os.environ["FIREBASE_SERVICE_ACCOUNT"]
        os.environ.pop("FIREBASE_PROJECT_ID", None)


def test_resolve_project_fallback():
    os.environ.pop("FIREBASE_COMMUNITY_SERVICE_ACCOUNT", None)
    os.environ.pop("FIREBASE_COMMUNITY_SERVICE_ACCOUNT_PATH", None)
    from app.core.service_account import resolve_project

    assert resolve_project("community") == "core"