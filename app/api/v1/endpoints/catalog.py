"""Écritures du catalogue et des réglages, côté serveur.

Remplace les `addDoc/updateDoc/deleteDoc/setDoc/runTransaction` du front sur
products, productCosts, categories, suppliers, couriers, banners, promoCodes et
settings. Ainsi les règles Firestore peuvent interdire toute écriture client.
"""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.core.firestore_rest import ServerTimestamp, get_firestore
from app.core.rate_limit import RateLimiter
from app.core.security import current_user, get_user_doc, has_module_access

router = APIRouter()
_limiter = RateLimiter()

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CODE_RE = re.compile(r"^[A-Z0-9_-]{3,40}$")

PRODUCT_FIELDS = {
    "name", "price", "unit", "category", "supplierId", "description", "imageUrl",
    "cloudinaryId", "sizes", "outOfStock", "prepService", "weightKg",
    "ingredientKey", "status", "active", "originCity", "badge",
}
SUPPLIER_FIELDS = {"name", "city", "phone", "contact", "notes", "lat", "lng", "place"}
COURIER_FIELDS = {"name", "phone", "active"}
BANNER_FIELDS = {"cloudinaryId", "format", "title", "linkType", "link", "active", "order"}
PROMO_FIELDS = {
    "type", "value", "active", "usesCount", "usedBy", "public", "userId", "userName",
    "expiresAt", "maxUses", "applyToProducts", "applyToDelivery", "applyToPackaging",
}


def _clip(value: Any, length: int) -> str:
    return " ".join(str(value or "").split())[:length]


def _text(value: Any, field: str, maximum: int, minimum: int = 0, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    clean = _clip(value, maximum)
    if len(clean) < minimum:
        raise AppError(400, f"Champ {field} invalide.", "INVALID")
    return clean


def _num(value: Any, field: str, minimum: float = 0, maximum: float | None = None) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise AppError(400, f"Champ {field} invalide.", "INVALID") from exc
    if number < minimum or (maximum is not None and number > maximum):
        raise AppError(400, f"Champ {field} invalide.", "INVALID")
    return number


def _pick(body: dict[str, Any], fields: set[str]) -> dict[str, Any]:
    return {key: value for key, value in body.items() if key in fields}


async def _require(user: AuthUser, modules: list[str]) -> None:
    doc = await get_user_doc(user.uid)
    if not doc or doc.get("status") != "active" or doc.get("role") not in ("vendeur", "admin"):
        raise AppError(403, "Réservé à l’équipe Yâmarché.", "FORBIDDEN")
    if not has_module_access(doc, modules):
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")


async def _json(request: Request) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    return body


async def _rate(user: AuthUser, key: str) -> None:
    if not _limiter.allow(f"catalog:{key}:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")


def _cost_doc(body: dict[str, Any], now: datetime) -> dict[str, Any]:
    cost = body.get("cost")
    sizes = body.get("costSizes")
    clean_sizes: dict[str, float] = {}
    if isinstance(sizes, dict):
        for key, value in list(sizes.items())[:100]:
            if isinstance(key, str) and ID_RE.fullmatch(key):
                number = _num(value, "cost", 0)
                if number is not None:
                    clean_sizes[key] = number
    parsed_cost = _num(cost, "cost", 0)
    return {
        "cost": parsed_cost,
        "sizes": clean_sizes,
        "updatedAt": now,
    }


def _product_patch(body: dict[str, Any], *, creating: bool) -> dict[str, Any]:
    raw = _pick(body, PRODUCT_FIELDS)
    patch: dict[str, Any] = {}
    if "name" in raw:
        patch["name"] = _text(raw["name"], "name", 160, minimum=1, required=True)
    if "price" in raw:
        patch["price"] = _num(raw["price"], "price", 0)
    if "unit" in raw:
        patch["unit"] = _text(raw["unit"], "unit", 40, minimum=1)
    if "category" in raw:
        patch["category"] = _text(raw["category"], "category", 80, minimum=1)
    if "supplierId" in raw:
        sid = raw["supplierId"]
        if sid is not None and not (isinstance(sid, str) and ID_RE.fullmatch(sid)):
            raise AppError(400, "Fournisseur invalide.", "INVALID")
        patch["supplierId"] = sid
    for field in ("description", "imageUrl", "cloudinaryId", "originCity", "ingredientKey", "badge"):
        if field in raw:
            patch[field] = _text(raw[field], field, 240)
    for field in ("outOfStock", "active"):
        if field in raw:
            patch[field] = raw[field] is True
    if "prepService" in raw:
        patch["prepService"] = None if raw["prepService"] is None else raw["prepService"] is True
    if "weightKg" in raw:
        patch["weightKg"] = _num(raw["weightKg"], "weightKg", 0)
    if "status" in raw:
        status = raw["status"]
        if status not in ("approved", "pending"):
            raise AppError(400, "Statut invalide.", "INVALID")
        patch["status"] = status
    if "sizes" in raw:
        sizes = raw["sizes"]
        if not isinstance(sizes, list) or len(sizes) > 60:
            raise AppError(400, "Conditionnements invalides.", "INVALID")
        clean = []
        for item in sizes:
            if not isinstance(item, dict):
                raise AppError(400, "Conditionnement invalide.", "INVALID")
            sid = item.get("id")
            clean.append(
                {
                    "id": sid if isinstance(sid, str) and ID_RE.fullmatch(sid) else secrets.token_hex(6),
                    "label": _text(item.get("label"), "label", 60, minimum=1, required=True),
                    "price": _num(item.get("price"), "price", 0, 100_000_000),
                    "weightKg": _num(item.get("weightKg"), "weightKg", 0),
                    "badge": _text(item.get("badge"), "badge", 30),
                    "note": _text(item.get("note"), "note", 160),
                    "stock": _num(item.get("stock"), "stock", 0),
                }
            )
        patch["sizes"] = clean
    if creating:
        patch.setdefault("active", True)
        patch.setdefault("status", "approved")
        patch.setdefault("salesCount", 0)
        patch["createdAt"] = ServerTimestamp()
    return patch


@router.post("/catalog/products")
async def create_product(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "products")
    await _require(user, ["produits"])
    body = await _json(request)
    now = datetime.now(UTC)
    patch = _product_patch(body, creating=True)
    if not patch.get("name") or patch.get("price") is None and not patch.get("sizes"):
        raise AppError(400, "Nom et prix requis.", "INVALID")
    product_id = secrets.token_hex(10)
    db = await get_firestore("core")

    async def work(tx):
        tx.create(f"products/{product_id}", patch)
        tx.create(f"productCosts/{product_id}", _cost_doc(body, now))

    await db.run_transaction(work)
    return {"ok": True, "id": product_id}


@router.patch("/catalog/products/{product_id}")
async def update_product(request: Request, product_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "products")
    await _require(user, ["produits"])
    if not ID_RE.fullmatch(product_id):
        raise AppError(400, "Produit invalide.", "BAD_REQUEST")
    body = await _json(request)
    db = await get_firestore("core")
    existing = await db.get_document(f"products/{product_id}")
    if existing is None:
        raise AppError(404, "Produit introuvable.", "NOT_FOUND")

    patch = _product_patch(body, creating=False)
    raw_preserve = body.get("preserveStockIds")
    preserve: list[Any] = raw_preserve if isinstance(raw_preserve, list) else []
    preserve_ids = {str(x) for x in preserve if isinstance(x, str)}
    if "sizes" in patch:
        previous = {s.get("id"): s for s in (existing.get("sizes") or []) if isinstance(s, dict)}
        for size in patch["sizes"]:
            if size["id"] in preserve_ids and size["id"] in previous:
                size["stock"] = previous[size["id"]].get("stock")
    now = datetime.now(UTC)

    async def work(tx):
        tx.update(f"products/{product_id}", patch)
        cost_ref = f"productCosts/{product_id}"
        current = await tx.get(cost_ref)
        cost = _cost_doc(body, now)
        if current is None:
            tx.create(cost_ref, cost)
        else:
            tx.update(cost_ref, cost)

    await db.run_transaction(work)
    return {"ok": True, "id": product_id}


@router.post("/catalog/products/bulk")
async def bulk_products(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "bulk")
    body = await _json(request)
    action = body.get("action")
    modules = ["categories"] if action == "set-category" else ["fournisseurs"] if action == "set-origin-city" else []
    if not modules:
        raise AppError(400, "Action inconnue.", "INVALID")
    await _require(user, modules)
    ids = body.get("ids")
    if not isinstance(ids, list) or len(ids) > 500:
        raise AppError(400, "Liste de produits invalide.", "INVALID")
    field, maximum = ("category", 80) if action == "set-category" else ("originCity", 80)
    value = _text(body.get("value"), field, maximum, minimum=1, required=True)
    clean_ids = [str(i) for i in ids if isinstance(i, str) and ID_RE.fullmatch(i)][:500]
    db = await get_firestore("core")

    async def work(tx):
        for pid in clean_ids:
            tx.update(f"products/{pid}", {field: value})

    await db.run_transaction(work)
    return {"ok": True, "updated": len(clean_ids)}


@router.delete("/catalog/products/{product_id}")
async def delete_product(product_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "products")
    await _require(user, ["produits"])
    if not ID_RE.fullmatch(product_id):
        raise AppError(400, "Produit invalide.", "BAD_REQUEST")
    db = await get_firestore("core")
    await db.delete_document(f"products/{product_id}")
    await db.delete_document(f"productCosts/{product_id}")
    return {"ok": True}


@router.post("/catalog/categories")
async def create_category(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "categories")
    await _require(user, ["categories"])
    body = await _json(request)
    name = _text(body.get("name"), "name", 80, minimum=2, required=True)
    image = _text(body.get("cloudinaryId"), "cloudinaryId", 200)
    db = await get_firestore("core")
    existing = await db.query_where_equals("categories", "name", name, limit=1)
    if existing:
        raise AppError(409, "Cette catégorie existe déjà.", "DUPLICATE")
    category_id = secrets.token_hex(10)

    async def work(tx):
        tx.create(f"categories/{category_id}", {"name": name, "cloudinaryId": image or "", "createdAt": ServerTimestamp()})

    await db.run_transaction(work)
    return {"ok": True, "id": category_id}


@router.patch("/catalog/categories/{category_id}")
async def update_category(request: Request, category_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "categories")
    await _require(user, ["categories"])
    if not ID_RE.fullmatch(category_id):
        raise AppError(400, "Catégorie invalide.", "BAD_REQUEST")
    body = await _json(request)
    name = _text(body.get("name"), "name", 80, minimum=2, required=True)
    image = _text(body.get("cloudinaryId"), "cloudinaryId", 200)
    db = await get_firestore("core")
    current = await db.get_document(f"categories/{category_id}")
    if current is None:
        raise AppError(404, "Catégorie introuvable.", "NOT_FOUND")

    async def work(tx):
        tx.update(f"categories/{category_id}", {"name": name, "cloudinaryId": image or ""})
        if current.get("name") != name:
            products = await db.query_where_equals("products", "category", current.get("name"), limit=500)
            for product in products:
                tx.update(f"products/{product['id']}", {"category": name})

    await db.run_transaction(work)
    return {"ok": True, "id": category_id}


@router.delete("/catalog/categories/{category_id}")
async def delete_category(category_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "categories")
    await _require(user, ["categories"])
    if not ID_RE.fullmatch(category_id):
        raise AppError(400, "Catégorie invalide.", "BAD_REQUEST")
    db = await get_firestore("core")
    current = await db.get_document(f"categories/{category_id}")
    if current is None:
        raise AppError(404, "Catégorie introuvable.", "NOT_FOUND")
    products = await db.query_where_equals("products", "category", current.get("name"), limit=1)
    if products:
        raise AppError(409, "Déplacez les produits de cette catégorie avant de la supprimer.", "IN_USE")
    await db.delete_document(f"categories/{category_id}")
    return {"ok": True}


def _supplier_patch(body: dict[str, Any], *, creating: bool) -> dict[str, Any]:
    raw = _pick(body, SUPPLIER_FIELDS)
    patch: dict[str, Any] = {
        "name": _text(raw.get("name"), "name", 80, minimum=2, required=True),
        "city": _text(raw.get("city"), "city", 60, minimum=2, required=True),
        "phone": _text(raw.get("phone"), "phone", 25) or "",
        "contact": _text(raw.get("contact"), "contact", 80) or "",
        "notes": _text(raw.get("notes"), "notes", 500) or "",
        "place": _text(raw.get("place"), "place", 160) or "",
    }
    for field in ("lat", "lng"):
        value = _num(raw.get(field), field, -180, 180)
        patch[field] = value
    if creating:
        patch["active"] = True
        patch["createdAt"] = ServerTimestamp()
    return patch


@router.post("/catalog/suppliers")
async def create_supplier(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "suppliers")
    await _require(user, ["fournisseurs"])
    body = await _json(request)
    patch = _supplier_patch(body, creating=True)
    db = await get_firestore("core")
    same = await db.query_where_equals("suppliers", "name", patch["name"], limit=1)
    if same:
        raise AppError(409, "Ce fournisseur existe déjà.", "DUPLICATE")
    sid = secrets.token_hex(10)

    async def work(tx):
        tx.create(f"suppliers/{sid}", patch)

    await db.run_transaction(work)
    return {"ok": True, "id": sid}


@router.patch("/catalog/suppliers/{supplier_id}")
async def update_supplier(request: Request, supplier_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "suppliers")
    await _require(user, ["fournisseurs"])
    if not ID_RE.fullmatch(supplier_id):
        raise AppError(400, "Fournisseur invalide.", "BAD_REQUEST")
    body = await _json(request)
    patch = _supplier_patch(body, creating=False)
    db = await get_firestore("core")
    current = await db.get_document(f"suppliers/{supplier_id}")
    if current is None:
        raise AppError(404, "Fournisseur introuvable.", "NOT_FOUND")

    async def work(tx):
        tx.update(f"suppliers/{supplier_id}", patch)
        if patch["city"] != (current.get("city") or ""):
            products = await db.query_where_equals("products", "supplierId", supplier_id, limit=500)
            for product in products:
                tx.update(f"products/{product['id']}", {"originCity": patch["city"]})

    await db.run_transaction(work)
    return {"ok": True, "id": supplier_id}


@router.delete("/catalog/suppliers/{supplier_id}")
async def delete_supplier(supplier_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "suppliers")
    await _require(user, ["fournisseurs"])
    if not ID_RE.fullmatch(supplier_id):
        raise AppError(400, "Fournisseur invalide.", "BAD_REQUEST")
    db = await get_firestore("core")
    products = await db.query_where_equals("products", "supplierId", supplier_id, limit=1)
    if products:
        raise AppError(409, "Changez le fournisseur de ses produits avant de le supprimer.", "IN_USE")
    await db.delete_document(f"suppliers/{supplier_id}")
    return {"ok": True}


def _courier_patch(body: dict[str, Any], *, creating: bool) -> dict[str, Any]:
    patch: dict[str, Any] = {
        "name": _text(body.get("name"), "name", 60, minimum=2, required=True),
        "phone": _text(body.get("phone"), "phone", 25, minimum=6, required=True),
    }
    if "active" in body:
        patch["active"] = body["active"] is True
    if creating:
        patch.setdefault("active", True)
        patch["createdAt"] = ServerTimestamp()
    return patch


@router.post("/catalog/couriers")
async def create_courier(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "couriers")
    await _require(user, ["livraisons"])
    patch = _courier_patch(await _json(request), creating=True)
    cid = secrets.token_hex(10)
    db = await get_firestore("core")
    async def work(tx):
        tx.create(f"couriers/{cid}", patch)
    await db.run_transaction(work)
    return {"ok": True, "id": cid}


@router.patch("/catalog/couriers/{courier_id}")
async def update_courier(request: Request, courier_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "couriers")
    await _require(user, ["livraisons"])
    if not ID_RE.fullmatch(courier_id):
        raise AppError(400, "Livreur invalide.", "BAD_REQUEST")
    patch = _courier_patch(await _json(request), creating=False)
    db = await get_firestore("core")
    async def work(tx):
        tx.update(f"couriers/{courier_id}", patch)
    await db.run_transaction(work)
    return {"ok": True, "id": courier_id}


@router.delete("/catalog/couriers/{courier_id}")
async def delete_courier(courier_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "couriers")
    await _require(user, ["livraisons"])
    if not ID_RE.fullmatch(courier_id):
        raise AppError(400, "Livreur invalide.", "BAD_REQUEST")
    db = await get_firestore("core")
    await db.delete_document(f"couriers/{courier_id}")
    return {"ok": True}


def _banner_patch(body: dict[str, Any], *, creating: bool) -> dict[str, Any]:
    raw = _pick(body, BANNER_FIELDS)
    patch: dict[str, Any] = {}
    if "cloudinaryId" in raw:
        patch["cloudinaryId"] = _text(raw["cloudinaryId"], "cloudinaryId", 200, minimum=1, required=True)
    for field in ("format", "title"):
        if field in raw:
            patch[field] = _text(raw[field], field, 120)
    if "linkType" in raw:
        if raw["linkType"] not in ("none", "page", "url"):
            raise AppError(400, "Type de lien invalide.", "INVALID")
        patch["linkType"] = raw["linkType"]
    if "link" in raw:
        link = _text(raw["link"], "link", 500)
        if link and raw.get("linkType") == "url" and not re.fullmatch(r"https?://.+", link):
            raise AppError(400, "Adresse invalide.", "INVALID")
        patch["link"] = link or ""
    if "active" in raw:
        patch["active"] = raw["active"] is True
    if "order" in raw:
        patch["order"] = _num(raw["order"], "order", -100000, 100000)
    if creating:
        patch.setdefault("active", True)
        patch["createdAt"] = ServerTimestamp()
    return patch


@router.post("/catalog/banners")
async def create_banner(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "banners")
    await _require(user, ["bannieres"])
    body = await _json(request)
    patch = _banner_patch(body, creating=True)
    if not patch.get("cloudinaryId"):
        raise AppError(400, "Image requise.", "INVALID")
    bid = secrets.token_hex(10)
    db = await get_firestore("core")
    async def work(tx):
        tx.create(f"banners/{bid}", patch)
    await db.run_transaction(work)
    return {"ok": True, "id": bid}


@router.patch("/catalog/banners/{banner_id}")
async def update_banner(request: Request, banner_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "banners")
    await _require(user, ["bannieres"])
    if not ID_RE.fullmatch(banner_id):
        raise AppError(400, "Bannière invalide.", "BAD_REQUEST")
    patch = _banner_patch(await _json(request), creating=False)
    db = await get_firestore("core")
    async def work(tx):
        tx.update(f"banners/{banner_id}", patch)
    await db.run_transaction(work)
    return {"ok": True, "id": banner_id}


@router.post("/catalog/banners/reorder")
async def reorder_banners(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "banners")
    await _require(user, ["bannieres"])
    body = await _json(request)
    ids = body.get("ids")
    if not isinstance(ids, list) or len(ids) > 100:
        raise AppError(400, "Liste invalide.", "INVALID")
    clean = [str(i) for i in ids if isinstance(i, str) and ID_RE.fullmatch(i)]
    db = await get_firestore("core")

    async def work(tx):
        for index, bid in enumerate(clean):
            tx.update(f"banners/{bid}", {"order": index})

    await db.run_transaction(work)
    return {"ok": True}


@router.delete("/catalog/banners/{banner_id}")
async def delete_banner(banner_id: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "banners")
    await _require(user, ["bannieres"])
    if not ID_RE.fullmatch(banner_id):
        raise AppError(400, "Bannière invalide.", "BAD_REQUEST")
    db = await get_firestore("core")
    await db.delete_document(f"banners/{banner_id}")
    return {"ok": True}


def _promo_patch(body: dict[str, Any], *, creating: bool) -> dict[str, Any]:
    raw = _pick(body, PROMO_FIELDS)
    patch: dict[str, Any] = {}
    if "type" in raw:
        if raw["type"] not in ("percent", "fixed"):
            raise AppError(400, "Type de réduction invalide.", "INVALID")
        patch["type"] = raw["type"]
    if "value" in raw:
        value = _num(raw["value"], "value", 0, 100 if raw.get("type") == "percent" else None)
        if not value or value <= 0:
            raise AppError(400, "Valeur invalide.", "INVALID")
        patch["value"] = value
    for field in ("active", "public", "applyToProducts", "applyToDelivery", "applyToPackaging"):
        if field in raw:
            patch[field] = raw[field] is True
    for field in ("userId", "userName"):
        if field in raw:
            patch[field] = _text(raw[field], field, 120)
    if "usesCount" in raw:
        patch["usesCount"] = max(0, int(_num(raw["usesCount"], "usesCount", 0) or 0))
    if "usedBy" in raw and isinstance(raw["usedBy"], list):
        patch["usedBy"] = [str(x) for x in raw["usedBy"][:1000] if isinstance(x, str)]
    if "maxUses" in raw:
        patch["maxUses"] = int(_num(raw["maxUses"], "maxUses", 0) or 0)
    if "expiresAt" in raw:
        value = raw["expiresAt"]
        if isinstance(value, datetime):
            patch["expiresAt"] = value
        elif isinstance(value, str) and value.strip():
            text = value.strip()[:40]
            try:
                patch["expiresAt"] = datetime.fromisoformat(text)
            except ValueError as exc:
                raise AppError(400, "Date d'expiration invalide.", "INVALID") from exc
    if creating:
        patch.setdefault("active", True)
        patch["createdAt"] = ServerTimestamp()
    return patch


@router.post("/catalog/promos")
async def create_promo(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "promos")
    await _require(user, ["promos"])
    body = await _json(request)
    code = _text(body.get("code"), "code", 40, minimum=3) or ""
    code = code.upper()
    if not CODE_RE.fullmatch(code):
        raise AppError(400, "Code invalide.", "INVALID")
    patch = _promo_patch(body, creating=True)
    patch["createdBy"] = user.uid
    db = await get_firestore("core")
    existing = await db.get_document(f"promoCodes/{code}")
    if existing is not None:
        raise AppError(409, "Ce code existe déjà.", "DUPLICATE")

    async def work(tx):
        tx.create(f"promoCodes/{code}", patch)

    await db.run_transaction(work)
    return {"ok": True, "id": code}


@router.patch("/catalog/promos/{code}")
async def update_promo(request: Request, code: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "promos")
    await _require(user, ["promos"])
    if not CODE_RE.fullmatch(code):
        raise AppError(400, "Code invalide.", "BAD_REQUEST")
    patch = _promo_patch(await _json(request), creating=False)
    db = await get_firestore("core")
    async def work(tx):
        tx.update(f"promoCodes/{code}", patch)
    await db.run_transaction(work)
    return {"ok": True, "id": code}


@router.delete("/catalog/promos/{code}")
async def delete_promo(code: str, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "promos")
    await _require(user, ["promos"])
    if not CODE_RE.fullmatch(code):
        raise AppError(400, "Code invalide.", "BAD_REQUEST")
    db = await get_firestore("core")
    await db.delete_document(f"promoCodes/{code}")
    return {"ok": True}


@router.patch("/catalog/settings")
async def update_settings(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    await _rate(user, "settings")
    body = await _json(request)
    section = body.get("section")
    modules = ["paiement"] if section == "payment" else ["promos"] if section == "referral" else []
    if not modules:
        raise AppError(400, "Section inconnue.", "INVALID")
    await _require(user, modules)
    values = body.get("values")
    if not isinstance(values, dict):
        raise AppError(400, "Valeurs invalides.", "INVALID")

    if section == "payment":
        slots = values.get("deliverySlots")
        if not isinstance(slots, list) or not slots or len(slots) > 40:
            raise AppError(400, "Créneaux invalides.", "INVALID")
        clean_slots = []
        for slot in slots[:40]:
            text = _text(slot, "deliverySlots", 20)
            if not text or not re.fullmatch(r"\d{2}:\d{2}-\d{2}:\d{2}", text):
                raise AppError(400, "Créneau invalide.", "INVALID")
            clean_slots.append(text)
        patch = {
            "prepService": {"enabled": values.get("prepEnabled") is True},
            "minOrder": int(_num(values.get("minOrder"), "minOrder", 0, 10_000_000) or 0),
            "deliverySlots": clean_slots,
            "slotLeadMinutes": int(_num(values.get("slotLeadMinutes"), "slotLeadMinutes", 0, 1440) or 0),
            "slotDays": max(1, int(_num(values.get("slotDays"), "slotDays", 1, 30) or 1)),
            "slotMinDays": max(0, int(_num(values.get("slotMinDays"), "slotMinDays", 0, 30) or 0)),
        }
    else:
        points = _num(values.get("pointsPerReferral"), "pointsPerReferral", 0, 100000)
        point_value = _num(values.get("pointValue"), "pointValue", 1, 100000)
        percent = _num(values.get("filleulDiscountPercent"), "filleulDiscountPercent", 0, 100)
        if points is None or point_value is None or percent is None:
            raise AppError(400, "Valeurs invalides.", "INVALID")
        patch = {
            "referral": {
                "pointsPerReferral": int(points),
                "pointValue": point_value,
                "filleulDiscountPercent": percent,
            }
        }

    db = await get_firestore("core")

    async def work(tx):
        tx.update("settings/app", patch)

    await db.run_transaction(work)
    return {"ok": True}
