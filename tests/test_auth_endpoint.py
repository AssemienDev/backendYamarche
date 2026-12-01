from __future__ import annotations

import json
import os

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


@pytest.fixture
def rsa_env():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    sa = {
        "type": "service_account",
        "project_id": "test-project",
        "client_email": "test@test-project.iam.gserviceaccount.com",
        "private_key": private_pem,
    }
    os.environ["FIREBASE_SERVICE_ACCOUNT"] = json.dumps(sa)
    os.environ["FIREBASE_PROJECT_ID"] = "test-project"
    os.environ["FIREBASE_API_KEY"] = "test-api-key"
    # Isolate from real .env community/live creds
    for k in ("FIREBASE_COMMUNITY_SERVICE_ACCOUNT", "FIREBASE_COMMUNITY_SERVICE_ACCOUNT_PATH",
              "FIREBASE_COMMUNITY_PROJECT_ID", "FIREBASE_LIVE_SERVICE_ACCOUNT",
              "FIREBASE_LIVE_SERVICE_ACCOUNT_PATH", "FIREBASE_LIVE_PROJECT_ID"):
        os.environ.pop(k, None)
    yield
    for k in ("FIREBASE_SERVICE_ACCOUNT", "FIREBASE_PROJECT_ID", "FIREBASE_API_KEY"):
        os.environ.pop(k, None)


@pytest.mark.asyncio
async def test_firebase_token_success(rsa_env, respx_mock):
    # Identity Toolkit lookup
    respx_mock.post("https://identitytoolkit.googleapis.com/v1/accounts:lookup?key=test-api-key").mock(
        return_value=httpx.Response(200, json={"users": [{"localId": "uid123", "email": "a@b.com"}]})
    )
    # OAuth token for Firestore
    respx_mock.post("https://oauth2.googleapis.com/token").mock(
        return_value=httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
    )
    # Firestore user profile
    respx_mock.get("https://firestore.googleapis.com/v1/projects/test-project/databases/(default)/documents/users/uid123").mock(
        return_value=httpx.Response(
            200,
            json={
                "name": "projects/test-project/databases/(default)/documents/users/uid123",
                "fields": {"role": {"stringValue": "vendeur"}, "status": {"stringValue": "active"}, "isOwner": {"booleanValue": True}},
            },
        )
    )
    from app.main import app
    from fastapi.testclient import TestClient

    client = TestClient(app)
    response = client.post("/api/firebase-token", headers={"Authorization": "Bearer fake-id-token"})
    assert response.status_code == 200
    data = response.json()
    assert data["claims"]["role"] == "vendeur"
    assert data["claims"]["owner"] is True
    assert data["projects"]["community"] is False


@pytest.mark.asyncio
async def test_firebase_token_unauthorized(respx_mock):
    os.environ["FIREBASE_API_KEY"] = "test-api-key"
    try:
        respx_mock.post("https://identitytoolkit.googleapis.com/v1/accounts:lookup?key=test-api-key").mock(
            return_value=httpx.Response(400, json={"error": "invalid"})
        )
        from app.main import app
        from fastapi.testclient import TestClient

        client = TestClient(app)
        response = client.post("/api/firebase-token", headers={"Authorization": "Bearer bad"})
        assert response.status_code == 401
    finally:
        os.environ.pop("FIREBASE_API_KEY", None)