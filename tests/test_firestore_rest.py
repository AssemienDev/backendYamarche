from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from app.core.firestore_rest import (
    ArrayRemove,
    ArrayUnion,
    FirestoreClient,
    Increment,
    _decode_value,
    _encode_value,
)


async def _fake_token() -> str:
    return "fake-token"


def test_encode_decode_primitives():
    for value in [None, True, False, 42, 3.14, "hello"]:
        encoded = _encode_value(value)
        decoded = _decode_value(encoded)
        assert decoded == value, (value, encoded, decoded)


def test_encode_decode_list_and_map():
    value = {"a": [1, 2, 3], "b": {"x": "y"}}
    encoded = _encode_value(value)
    assert _decode_value(encoded) == value


def test_encode_decode_timestamp():
    dt = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    encoded = _encode_value(dt)
    decoded = _decode_value(encoded)
    assert decoded == dt


def test_special_ops_encode():
    inc = _encode_value(Increment(5))
    assert "integerValue" in inc
    arr = _encode_value(ArrayUnion([1, 2]))
    assert "nullValue" in arr
    rem = _encode_value(ArrayRemove(["x"]))
    assert "nullValue" in rem


@pytest.mark.asyncio
async def test_get_document_not_found(respx_mock):
    respx_mock.get("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents/foo/bar").mock(
        return_value=httpx.Response(404, json={"error": {"message": "not found"}})
    )
    client = FirestoreClient(project_id="p", access_token_provider=_fake_token)
    doc = await client.get_document("foo/bar")
    assert doc is None


@pytest.mark.asyncio
async def test_get_document_success(respx_mock):
    respx_mock.get("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents/foo/bar").mock(
        return_value=httpx.Response(
            200,
            json={
                "name": "projects/p/databases/(default)/documents/foo/bar",
                "fields": {"name": {"stringValue": "test"}, "count": {"integerValue": "7"}},
            },
        )
    )
    client = FirestoreClient(project_id="p", access_token_provider=_fake_token)
    doc = await client.get_document("foo/bar")
    assert doc is not None
    assert doc["id"] == "bar"
    assert doc["name"] == "test"
    assert doc["count"] == 7


@pytest.mark.asyncio
async def test_list_collection(respx_mock):
    respx_mock.get("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents/items").mock(
        return_value=httpx.Response(
            200, json={"documents": [{"name": "projects/p/databases/(default)/documents/items/1", "fields": {"v": {"integerValue": "1"}}}]}
        )
    )
    client = FirestoreClient(project_id="p", access_token_provider=_fake_token)
    docs = await client.list_collection("items", max_results=10)
    assert len(docs) == 1
    assert docs[0]["id"] == "1"
    assert docs[0]["v"] == 1


@pytest.mark.asyncio
async def test_query_where_equals(respx_mock):
    respx_mock.post("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents:runQuery").mock(
        return_value=httpx.Response(200, json=[{"document": {"name": "projects/p/databases/(default)/documents/items/1", "fields": {"status": {"stringValue": "open"}}}}])
    )
    client = FirestoreClient(project_id="p", access_token_provider=_fake_token)
    docs = await client.query_where_equals("items", "status", "open", limit=5)
    assert len(docs) == 1
    assert docs[0]["status"] == "open"


@pytest.mark.asyncio
async def test_transaction_success(respx_mock):
    respx_mock.post("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents:beginTransaction").mock(
        return_value=httpx.Response(200, json={"transaction": "tx1"})
    )
    respx_mock.get("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents/items/1").mock(
        return_value=httpx.Response(200, json={"name": "projects/p/databases/(default)/documents/items/1", "fields": {"v": {"integerValue": "5"}}})
    )
    respx_mock.post("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents:commit").mock(
        return_value=httpx.Response(200, json={})
    )
    client = FirestoreClient(project_id="p", access_token_provider=_fake_token)

    async def work(tx):
        doc = await tx.get("items/1")
        assert doc is not None
        tx.update("items/1", {"v": 6})
        return "ok"

    result = await client.run_transaction(work)
    assert result == "ok"


@pytest.mark.asyncio
async def test_transaction_aborted_retry(respx_mock):
    respx_mock.post("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents:beginTransaction").mock(
        return_value=httpx.Response(200, json={"transaction": "tx1"})
    )
    respx_mock.get("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents/items/1").mock(
        return_value=httpx.Response(200, json={"name": "projects/p/databases/(default)/documents/items/1", "fields": {"v": {"integerValue": "5"}}})
    )
    respx_mock.post("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents:commit").mock(
        side_effect=[
            httpx.Response(409, json={"error": {"status": "ABORTED", "message": "aborted"}}),
            httpx.Response(200, json={}),
        ]
    )
    client = FirestoreClient(project_id="p", access_token_provider=_fake_token)

    async def work(tx):
        await tx.get("items/1")
        tx.update("items/1", {"v": 6})
        return "ok"

    result = await client.run_transaction(work)
    assert result == "ok"


@pytest.mark.asyncio
async def test_transaction_sync_lambda(respx_mock):
    respx_mock.post("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents:beginTransaction").mock(
        return_value=httpx.Response(200, json={"transaction": "tx1"})
    )
    respx_mock.get("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents/items/1").mock(
        return_value=httpx.Response(200, json={"name": "projects/p/databases/(default)/documents/items/1", "fields": {"v": {"integerValue": "5"}}})
    )
    respx_mock.post("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents:commit").mock(
        return_value=httpx.Response(200, json={})
    )
    client = FirestoreClient(project_id="p", access_token_provider=_fake_token)
    result = await client.run_transaction(lambda tx: tx.update("items/1", {"v": 6}))
    assert result is None


@pytest.mark.asyncio
async def test_touch_timestamp(respx_mock):
    respx_mock.patch("https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents/foo/bar?updateMask.fieldPaths=updatedAt&currentDocument.exists=true").mock(
        return_value=httpx.Response(200, json={})
    )
    client = FirestoreClient(project_id="p", access_token_provider=_fake_token)
    await client.touch_timestamp("foo/bar", "updatedAt")