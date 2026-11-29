"""Portage de src/lib/stockRestore.js."""

from __future__ import annotations

from typing import Any


def _has(value: Any) -> bool:
    return value is not None and value != ""


def restore_map(items: list[dict[str, Any]] | None) -> dict[str, dict[str, int]]:
    back: dict[str, dict[str, int]] = {}
    for item in items or []:
        tracked = item.get("stockTracked")
        if tracked is None:
            tracked = bool(item.get("sizeId"))
        if not item.get("id") or not item.get("sizeId") or not tracked:
            continue
        product_map = back.setdefault(item["id"], {})
        size_id = item["sizeId"]
        product_map[size_id] = product_map.get(size_id, 0) + (item.get("qty") or 0)
    return back


def product_restore_patch(data: dict[str, Any], restores: dict[str, int]) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    sizes = data.get("sizes")
    if isinstance(sizes, list) and sizes:
        new_sizes = []
        for size in sizes:
            size_id = size.get("id") if isinstance(size, dict) else None
            n = restores.get(size_id) if isinstance(size_id, str) else None
            if n and isinstance(size, dict) and _has(size.get("stock")):  # type: ignore[arg-type]
                new_sizes.append({**size, "stock": int(size["stock"]) + n})
            else:
                new_sizes.append(size)
        patch["sizes"] = new_sizes
    return patch