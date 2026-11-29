"""Portage de api/_lib/cloudinary.js : multi-cloud, signature, suppression."""

from __future__ import annotations

import hashlib
import os
import random
from typing import Any

MAX_CLOUDS = 3
FOLDER_PREFIX = "yamarche/"
OWNED_FOLDERS = [
    "yamarche/recipes",
    "yamarche/emojis",
    "yamarche/emojis-animated",
    "yamarche/avatars",
    "yamarche/avatars-animated",
    "yamarche/avatars-video",
    "yamarche/tickets",
    "yamarche/payment-proofs",
]
FLOWS = {
    "boutique": ["products", "categories", "banners", "announcements", "uploads"],
    "communaute": ["recipes", "avatars", "avatars-animated", "avatars-video", "emojis", "emojis-animated"],
    "blog": ["blog"],
    "support": ["tickets", "payment-proofs"],
}
DEFAULT_FLOW_CLOUDS = {"boutique": 1, "communaute": 2, "blog": 3, "support": 3}
MARKER = None  # compiled below


def _marker():
    import re

    return re.compile(r"(?:^|/)cld([2-9])/[^/]+$")


_MARKER = _marker()


def sha1(value: str) -> str:
    return hashlib.sha1(value.encode()).hexdigest()


def cloud_index_of(public_id: str) -> int:
    m = _MARKER.search(str(public_id or ""))
    return int(m.group(1)) if m else 1


def load_clouds(env=None) -> tuple[dict[int, dict[str, Any]], list[int]]:
    if env is None:
        env = os.environ
    clouds: dict[int, dict[str, Any]] = {}
    partial: list[int] = []
    for n in range(1, MAX_CLOUDS + 1):
        s = "" if n == 1 else f"_{n}"
        name = env.get(f"CLOUDINARY_CLOUD_NAME{s}") or env.get(f"VITE_CLOUDINARY_CLOUD{s}")
        api_key = env.get(f"CLOUDINARY_API_KEY{s}")
        api_secret = env.get(f"CLOUDINARY_API_SECRET{s}")
        if name and api_key and api_secret:
            clouds[n] = {"index": n, "name": name, "apiKey": api_key, "apiSecret": api_secret}
        elif name or api_key or api_secret:
            partial.append(n)
    return clouds, partial


def cloud_name_of(public_id: str, env=None) -> str:
    if env is None:
        env = os.environ
    clouds, _ = load_clouds(env)
    n = cloud_index_of(public_id)
    fallback = env.get("VITE_CLOUDINARY_CLOUD") or env.get("CLOUDINARY_CLOUD_NAME")
    if n == 1:
        return fallback or (clouds.get(1, {}).get("name") or "")
    return env.get(f"VITE_CLOUDINARY_CLOUD_{n}") or env.get(f"CLOUDINARY_CLOUD_NAME_{n}") or fallback or ""


def upload_candidates(clouds: dict[int, dict[str, Any]], env=None) -> list[int]:
    if env is None:
        env = os.environ
    configured = sorted(clouds.keys())
    wanted_raw = str(env.get("CLOUDINARY_UPLOAD_CLOUDS") or "")
    wanted = [int(x.strip()) for x in wanted_raw.split(",") if x.strip().isdigit()]
    active = [n for n in configured if n in wanted] if wanted else configured
    return active if active else configured


def flow_of(folder: str) -> str | None:
    name = str(folder or "").split("/")[1] if "/" in str(folder or "") else ""
    for flow, folders in FLOWS.items():
        if name in folders:
            return flow
    return None


def flow_clouds(env=None) -> dict[str, int]:
    if env is None:
        env = os.environ
    mapping = dict(DEFAULT_FLOW_CLOUDS)
    raw = str(env.get("CLOUDINARY_FLOW_CLOUDS") or "")
    for part in raw.split(","):
        if "=" not in part:
            continue
        flow, n = [x.strip() for x in part.split("=", 1)]
        if flow in mapping:
            try:
                ni = int(n)
            except ValueError:
                continue
            if 1 <= ni <= MAX_CLOUDS:
                mapping[flow] = ni
    return mapping


def pick_upload_cloud(clouds, folder, env=None):
    if env is None:
        env = os.environ
    active = upload_candidates(clouds, env)
    wanted = flow_clouds(env).get(flow_of(folder) or "")
    if wanted and wanted in active:
        return clouds[wanted]
    if not active:
        return clouds[sorted(clouds.keys())[0]]
    return clouds[random.choice(active)]


def with_cloud_marker(folder: str, index: int) -> str:
    return f"{folder}/cld{index}" if index > 1 else folder


def sign_upload(cloud, folder: str, timestamp: int) -> str:
    return sha1(f"folder={folder}&timestamp={timestamp}{cloud['apiSecret']}")


def is_owned_by(public_id: str, uid: str) -> bool:
    safe = "".join(ch for ch in uid if ch.isalnum() or ch in "_-")
    return any(public_id.startswith(f"{f}/u_{safe}/") for f in OWNED_FOLDERS)


async def destroy_asset(cloud, public_id: str, resource_type: str = "image") -> str:
    import httpx

    timestamp = int(__import__("time").time())
    signature = sha1(f"invalidate=true&public_id={public_id}&timestamp={timestamp}{cloud['apiSecret']}")
    body = {
        "public_id": public_id,
        "timestamp": str(timestamp),
        "invalidate": "true",
        "api_key": cloud["apiKey"],
        "signature": signature,
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            f"https://api.cloudinary.com/v1_1/{cloud['name']}/{resource_type}/destroy",
            data=body,
        )
    data = {}
    try:
        data = response.json()
    except Exception:
        data = {}
    if not response.is_success:
        raise RuntimeError(data.get("error", {}).get("message") or f"Cloudinary HTTP {response.status_code}")
    return data.get("result") or "unknown"