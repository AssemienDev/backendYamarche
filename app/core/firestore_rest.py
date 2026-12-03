"""Client REST Firestore et transactions.

Portage de api/_lib/firebase.js et api/_lib/firestoreTx.js.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.errors import AppError
from app.core.service_account import get_service_account, resolve_project

BASE_URL = "https://firestore.googleapis.com/v1"

# ---- Opérations spéciales ----


class ServerTimestamp:
    pass


class Increment:
    def __init__(self, value: int | float) -> None:
        self.value = value


class ArrayUnion:
    def __init__(self, values: list[Any]) -> None:
        self.values = values


class ArrayRemove:
    def __init__(self, values: list[Any]) -> None:
        self.values = values


class DeleteField:
    """Supprime un champ lors d'un `update` (équivalent de firestore.FieldValue.delete())."""


DELETE_FIELD = DeleteField()


SERVER_TIMESTAMP = ServerTimestamp()


def _encode_value(value: Any) -> dict[str, Any]:
    if value is None:
        return {"nullValue": None}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, int):
        return {"integerValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, str):
        return {"stringValue": value}
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=UTC)
        return {"timestampValue": dt.astimezone(UTC).isoformat().replace("+00:00", "Z")}
    if isinstance(value, list):
        return {"arrayValue": {"values": [_encode_value(v) for v in value]}}
    if isinstance(value, dict):
        return {"mapValue": {"fields": {k: _encode_value(v) for k, v in value.items()}}}
    if isinstance(value, ServerTimestamp):
        return {"nullValue": None}  # placeholder, handled via transforms
    if isinstance(value, Increment):
        return {"integerValue": str(0)}  # placeholder
    if isinstance(value, ArrayUnion):
        return {"nullValue": None}
    if isinstance(value, ArrayRemove):
        return {"nullValue": None}
    raise ValueError(f"Valeur Firestore non supportée : {type(value)!r}")


def _decode_value(value: dict[str, Any] | None) -> Any:
    if not value:
        return None
    if "nullValue" in value:
        return None
    if "stringValue" in value:
        return value["stringValue"]
    if "integerValue" in value:
        return int(value["integerValue"])
    if "doubleValue" in value:
        return value["doubleValue"]
    if "booleanValue" in value:
        return value["booleanValue"]
    if "timestampValue" in value:
        raw = value["timestampValue"]
        try:
            return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            return raw
    if "arrayValue" in value:
        return [_decode_value(v) for v in (value["arrayValue"].get("values") or [])]
    if "mapValue" in value:
        fields = value["mapValue"].get("fields") or {}
        return {k: _decode_value(v) for k, v in fields.items()}
    return None


def _decode_doc(doc: dict[str, Any]) -> dict[str, Any]:
    name = doc.get("name", "")
    doc_id = name.rsplit("/", 1)[-1]
    out = {"id": doc_id}
    for k, v in (doc.get("fields") or {}).items():
        out[k] = _decode_value(v)
    return out


def _split_ops(data: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    plain: dict[str, Any] = {}
    transforms: list[dict[str, Any]] = []
    for field_path, value in data.items():
        if isinstance(value, ServerTimestamp):
            transforms.append({"fieldPath": field_path, "setToServerValue": "REQUEST_TIME"})
        elif isinstance(value, Increment):
            transforms.append({"fieldPath": field_path, "increment": _encode_value(value.value)})
        elif isinstance(value, ArrayUnion):
            transforms.append(
                {
                    "fieldPath": field_path,
                    "appendMissingElements": {"values": [_encode_value(v) for v in value.values]},
                }
            )
        elif isinstance(value, ArrayRemove):
            transforms.append(
                {
                    "fieldPath": field_path,
                    "removeAllFromArray": {"values": [_encode_value(v) for v in value.values]},
                }
            )
        else:
            plain[field_path] = value
    return plain, transforms


class FirestoreClient:
    def __init__(self, project_id: str, access_token_provider) -> None:
        self.project_id = project_id
        self._token_provider = access_token_provider

    @property
    def base_url(self) -> str:
        return f"{BASE_URL}/projects/{self.project_id}/databases/(default)/documents"

    async def _token(self) -> str:
        return await self._token_provider()

    async def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        token = await self._token()
        headers = kwargs.pop("headers", {})
        headers["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(timeout=15.0) as client:
            return await client.request(method, url, headers=headers, **kwargs)

    async def get_document(self, path: str, transaction_id: str | None = None) -> dict[str, Any] | None:
        url = f"{self.base_url}/{path}"
        params = {}
        if transaction_id:
            params["transaction"] = transaction_id
        response = await self._request("GET", url, params=params)
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise RuntimeError(f"Firestore {path} : HTTP {response.status_code}")
        return _decode_doc(response.json())

    async def list_collection(self, name: str, max_results: int = 500) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page_token = ""
        while len(out) < max_results:
            page_size = min(200, max_results - len(out))
            params: dict[str, Any] = {"pageSize": page_size}
            if page_token:
                params["pageToken"] = page_token
            response = await self._request("GET", f"{self.base_url}/{name}", params=params)
            if response.status_code != 200:
                raise RuntimeError(f"Firestore {name} : HTTP {response.status_code}")
            data = response.json()
            for doc in data.get("documents") or []:
                out.append(_decode_doc(doc))
            page_token = data.get("nextPageToken") or ""
            if not page_token:
                break
        return out

    async def query_where_equals(
        self, collection: str, field: str, value: Any, limit: int = 50
    ) -> list[dict[str, Any]]:
        body = {
            "structuredQuery": {
                "from": [{"collectionId": collection}],
                "where": {
                    "fieldFilter": {
                        "field": {"fieldPath": field},
                        "op": "EQUAL",
                        "value": _encode_value(value),
                    }
                },
                "limit": limit,
            }
        }
        response = await self._request("POST", f"{self.base_url}:runQuery", json=body)
        if response.status_code != 200:
            raise RuntimeError(f"Firestore {collection} : HTTP {response.status_code}")
        rows = response.json()
        return [_decode_doc(row["document"]) for row in rows if row.get("document")]

    async def query_in(
        self, collection: str, field: str, values: list[Any], limit: int = 500
    ) -> list[dict[str, Any]]:
        if not values:
            return []
        body = {
            "structuredQuery": {
                "from": [{"collectionId": collection}],
                "where": {
                    "fieldFilter": {
                        "field": {"fieldPath": field},
                        "op": "IN",
                        "value": {"arrayValue": {"values": [_encode_value(v) for v in values]}},
                    }
                },
                "limit": limit,
            }
        }
        response = await self._request("POST", f"{self.base_url}:runQuery", json=body)
        if response.status_code != 200:
            raise RuntimeError(f"Firestore {collection} : HTTP {response.status_code}")
        rows = response.json()
        return [_decode_doc(row["document"]) for row in rows if row.get("document")]

    async def touch_timestamp(self, path: str, field: str) -> None:
        url = f"{self.base_url}/{path}?updateMask.fieldPaths={field}&currentDocument.exists=true"
        response = await self._request(
            "PATCH",
            url,
            json={"fields": {field: {"timestampValue": datetime.now(UTC).isoformat().replace("+00:00", "Z")}}},
        )
        if response.status_code != 200:
            raise RuntimeError(f"Firestore {path} : HTTP {response.status_code}")

    async def delete_document(self, path: str) -> None:
        with contextlib.suppress(Exception):
            await self._request("DELETE", f"{self.base_url}/{path}")

    async def run_transaction(self, work: Callable[[Transaction], Any], attempts: int = 5) -> Any:
        for attempt in range(1, attempts + 1):
            # begin
            response = await self._request("POST", f"{BASE_URL}/projects/{self.project_id}/databases/(default)/documents:beginTransaction", json={"options": {"readWrite": {}}})
            if response.status_code != 200:
                raise RuntimeError(f"Firestore beginTransaction : HTTP {response.status_code}")
            transaction_id = response.json()["transaction"]

            tx = Transaction(self, transaction_id)
            try:
                result = work(tx)
                import inspect

                if inspect.isawaitable(result):
                    result = await result
            except Exception:
                await self._rollback(transaction_id)
                raise

            # commit
            commit_response = await self._request(
                "POST",
                f"{BASE_URL}/projects/{self.project_id}/databases/(default)/documents:commit",
                json={"writes": tx.writes, "transaction": transaction_id},
            )
            if commit_response.status_code == 200:
                return result
            err = commit_response.json().get("error", {})
            status = err.get("status")
            if status == "ABORTED" and attempt < attempts:
                continue
            if status == "ABORTED":
                raise AppError(503, "Forte affluence, réessayez dans un instant.", "BUSY")
            if status == "ALREADY_EXISTS":
                raise AppError(409, "Commande déjà enregistrée.", "DUPLICATE")
            raise RuntimeError(f"Firestore commit : HTTP {commit_response.status_code} {err.get('message', '')}")

        raise RuntimeError("Firestore transaction failed")

    async def _rollback(self, transaction_id: str) -> None:
        with contextlib.suppress(Exception):
            await self._request(
                "POST",
                f"{BASE_URL}/projects/{self.project_id}/databases/(default)/documents:rollback",
                json={"transaction": transaction_id},
            )


class Transaction:
    def __init__(self, client: FirestoreClient, transaction_id: str) -> None:
        self._client = client
        self.transaction_id = transaction_id
        self.writes: list[dict[str, Any]] = []

    async def get(self, path: str) -> dict[str, Any] | None:
        return await self._client.get_document(path, transaction_id=self.transaction_id)

    def create(self, path: str, data: dict[str, Any]) -> None:
        self._put(path, data, exists=False)

    def update(self, path: str, data: dict[str, Any]) -> None:
        self._put(path, data, exists=True)

    def _put(self, path: str, data: dict[str, Any], exists: bool) -> None:
        plain, transforms = _split_ops(data)
        deleted = {k for k, v in plain.items() if isinstance(v, DeleteField)}
        write: dict[str, Any] = {
            "update": {
                "name": f"projects/{self._client.project_id}/databases/(default)/documents/{path}",
                "fields": {k: _encode_value(v) for k, v in plain.items() if k not in deleted},
            },
            "currentDocument": {"exists": exists},
        }
        if exists:
            write["updateMask"] = {"fieldPaths": list(plain.keys())}
        if transforms:
            write["updateTransforms"] = transforms
        self.writes.append(write)

    # Expose writes for commit
    @property
    def writes_list(self) -> list[dict[str, Any]]:
        return self.writes


# ---- Fabriques par projet ----

_clients: dict[str, FirestoreClient] = {}


async def get_firestore(which: str = "core") -> FirestoreClient:
    target = resolve_project(which)
    if target in _clients:
        return _clients[target]
    sa = await get_service_account(target)
    if not sa:
        # Fallback : si pas de service account, on ne peut pas accéder à Firestore.
        raise RuntimeError(f"Compte de service manquant pour le projet {target}")
    client = FirestoreClient(project_id=sa.project_id, access_token_provider=sa.access_token)
    _clients[target] = client
    return client


def encode_fields(obj: dict[str, Any]) -> dict[str, Any]:
    return {k: _encode_value(v) for k, v in obj.items()}


# Compatibilité avec les noms attendus par les endpoints (pas de classe dédiée)