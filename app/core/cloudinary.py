"""Helpers Cloudinary : signature d'upload, multi-cloud, suppression.

À porter depuis api/_lib/cloudinary.js.
"""

from __future__ import annotations

import hashlib


def sha1(value: str) -> str:
    return hashlib.sha1(value.encode()).hexdigest()


def sign_upload(api_secret: str, folder: str, timestamp: int) -> str:
    return sha1(f"folder={folder}&timestamp={timestamp}{api_secret}")