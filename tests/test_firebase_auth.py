from __future__ import annotations

import os

import httpx
import pytest
from app.core.firebase_auth import verify_id_token


@pytest.mark.asyncio
async def test_verify_id_token_valid(respx_mock):
    os.environ["FIREBASE_API_KEY"] = "test-key"
    try:
        respx_mock.post("https://identitytoolkit.googleapis.com/v1/accounts:lookup?key=test-key").mock(
            return_value=httpx.Response(200, json={"users": [{"localId": "uid123", "email": "a@b.com"}]})
        )
        user = await verify_id_token("valid-token")
        assert user is not None
        assert user.uid == "uid123"
        assert user.email == "a@b.com"
    finally:
        del os.environ["FIREBASE_API_KEY"]


@pytest.mark.asyncio
async def test_verify_id_token_invalid(respx_mock):
    os.environ["FIREBASE_API_KEY"] = "test-key"
    try:
        respx_mock.post("https://identitytoolkit.googleapis.com/v1/accounts:lookup?key=test-key").mock(
            return_value=httpx.Response(400, json={"error": "invalid"})
        )
        user = await verify_id_token("bad-token")
        assert user is None
    finally:
        del os.environ["FIREBASE_API_KEY"]


@pytest.mark.asyncio
async def test_verify_id_token_empty_users(respx_mock):
    os.environ["FIREBASE_API_KEY"] = "test-key"
    try:
        respx_mock.post("https://identitytoolkit.googleapis.com/v1/accounts:lookup?key=test-key").mock(
            return_value=httpx.Response(200, json={"users": []})
        )
        user = await verify_id_token("tok")
        assert user is None
    finally:
        del os.environ["FIREBASE_API_KEY"]


@pytest.mark.asyncio
async def test_verify_id_token_no_api_key():
    os.environ.pop("FIREBASE_API_KEY", None)
    os.environ.pop("VITE_FIREBASE_API_KEY", None)
    user = await verify_id_token("tok")
    assert user is None


@pytest.mark.asyncio
async def test_verify_id_token_no_token():
    os.environ["FIREBASE_API_KEY"] = "test-key"
    try:
        user = await verify_id_token(None)
        assert user is None
    finally:
        del os.environ["FIREBASE_API_KEY"]