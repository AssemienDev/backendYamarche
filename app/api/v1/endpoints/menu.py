"""Planning de menus + RAG (PostgreSQL/pgvector).

- POST /api/menu : génération (catalogue officiel + recettes communautaires publiées).
- POST /api/menu/resolve : rapprochement ingrédients → produits du marché.
- GET|POST /api/menu/sync : indexation pgvector des recettes communautaires
  (cron `CRON_SECRET` ou équipe modération) ; sans clé OpenRouter, rapport `skipped`.
"""

from __future__ import annotations

import hashlib
import os
import re
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.firebase_auth import AuthUser, verify_id_token
from app.core.rate_limit import RateLimiter
from app.core.security import current_user, get_user_doc, has_module_access
from app.models.community import EMBED_DIMS
from app.repositories.catalog import ProductRepository
from app.repositories.community import RecipeIndexRepository, RecipeRepository
from app.services.menu_plan import (
    MEAL_LABEL,
    MEALS,
    build_price_book,
    describe_official,
    load_official_recipes,
    normalize_text,
    parse_grams,
    parse_prefs,
    plan_menu,
    suggest_sides,
)

router = APIRouter()
_limiter = RateLimiter()
EMBED_MODEL_DEFAULT = "openai/text-embedding-3-small"


def _clean_wish(value: Any) -> str:
    return " ".join(re.sub(r"[\x00-\x1f<>{}]", " ", str(value or "")).split())[:200]


def _parse_params(body: dict[str, Any]) -> dict[str, Any]:
    try:
        people = round(float(body.get("people") or 0))
        days = round(float(body.get("days") or 0))
        budget = round(float(body.get("budget") or 0))
    except (TypeError, ValueError):
        raise AppError(400, "Nombre de personnes invalide (1-20).", "INVALID") from None
    meals = list(dict.fromkeys(m for m in (body.get("meals") or []) if m in MEALS)) if isinstance(body.get("meals"), list) else []
    if not (1 <= people <= 20):
        raise AppError(400, "Nombre de personnes invalide (1-20).", "INVALID")
    if not (1 <= days <= 14):
        raise AppError(400, "Nombre de jours invalide (1-14).", "INVALID")
    if not (1000 <= budget <= 5_000_000):
        raise AppError(400, "Budget invalide.", "INVALID")
    if not meals:
        raise AppError(400, "Aucun type de repas sélectionné.", "INVALID")
    return {"people": people, "days": days, "budget": budget, "meals": meals, "prefs": parse_prefs(body, people), "wish": _clean_wish(body.get("envie"))}


def _community_transform(recipe: dict[str, Any], index_extra: dict[str, Any] | None = None) -> dict[str, Any]:
    ingredients_raw = recipe.get("ingredients") or []
    refs = recipe.get("ingredientRefs") or []
    planner_ingredients: list[dict[str, Any]] = []
    lines: list[dict[str, Any]] = []
    for i, item in enumerate(ingredients_raw):
        text = str(item.get("text") or "") if isinstance(item, dict) else str(item or "")
        product_id = str(item.get("productId") or "") if isinstance(item, dict) else str(refs[i] if i < len(refs) else "")
        grams = parse_grams(text) or 100.0
        without = re.sub(r"\d+(?:[.,]\d+)?\s*(kg|g|ml|cl|l)\b", "", normalize_text(text)).strip()
        planner_ingredients.append({"ing": without or normalize_text(text), "g": grams})
        lines.append({"text": text, "productId": product_id})
    index_lines = (index_extra or {}).get("lines")
    if isinstance(index_lines, list) and index_lines:
        lines = [{"text": str(x.get("text") or ""), "productId": str(x.get("productId") or "")} for x in index_lines if isinstance(x, dict)]
    categorie = str(recipe.get("categorie") or recipe.get("category") or "plat")
    type_map = {"entrée": "entree", "plat": "plat", "dessert": "dessert", "boisson": "boisson"}
    minutes = (recipe.get("tempsPrep") or 0) + (recipe.get("tempsCuisson") or 0)
    etapes = recipe.get("etapes") or recipe.get("steps") or []
    return {
        "id": recipe["id"],
        "nom": recipe.get("titre") or recipe.get("title") or "Recette",
        "moments": list(MEALS),
        "type": type_map.get(categorie, "plat"),
        "cuisine": "",
        "rubrique": "",
        "tempsMin": minutes or None,
        "portions": recipe.get("portions") or 4,
        "ingredients": planner_ingredients,
        "lines": lines,
        "allergenes": [],
        "equipements": [],
        "alcool": False,
        "adultes": False,
        "pimente": "piment" in normalize_text(f"{recipe.get('titre')} {recipe.get('ingredients')}"),
        "profil": [],
        "unite": "personnes",
        "source": "communaute",
        "auteur": recipe.get("authorName") or "",
        "_detail": {
            "titre": recipe.get("titre") or recipe.get("title") or "",
            "description": recipe.get("description") or "",
            "portions": recipe.get("portions") or 4,
            "minutes": minutes or None,
            "lignes": [str(x.get("text") or "") if isinstance(x, dict) else str(x) for x in ingredients_raw],
            "etapes": [str(x) for x in etapes if str(x).strip()],
        },
    }


async def _embed_texts(texts: list[str]) -> list[list[float]] | None:
    api_key = (os.environ.get("OPENROUTER_API_KEY") or "").strip()
    if not api_key or not texts:
        return None
    model = (os.environ.get("OPENROUTER_EMBED_MODEL") or EMBED_MODEL_DEFAULT).strip()
    dims = (os.environ.get("OPENROUTER_EMBED_DIMS") or "").strip()
    body: dict[str, Any] = {"model": model, "input": texts}
    if dims.isdigit():
        body["dimensions"] = int(dims)
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                "https://openrouter.ai/api/v1/embeddings",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=body,
            )
        if response.status_code != 200:
            return None
        rows = sorted(response.json().get("data") or [], key=lambda r: r.get("index", 0))
        vectors = [[float(x) for x in row.get("embedding") or []] for row in rows]
        if vectors and all(len(v) == EMBED_DIMS for v in vectors):
            return vectors
        return None
    except Exception:
        return None


def _recipe_text_hash(recipe: dict[str, Any]) -> str:
    raw = "|".join([
        str(recipe.get("titre") or recipe.get("title") or ""),
        ",".join(str(x) for x in (recipe.get("ingredients") or [])),
        ",".join(str(x) for x in (recipe.get("etapes") or recipe.get("steps") or [])),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@router.post("/menu")
async def generate_menu(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"menu:{user.uid}", 5, 60_000):
        raise AppError(429, "Trop de générations, réessayez dans une minute.", "RATE")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    params = _parse_params(body)

    product_rows = await ProductRepository(session).list_where(limit=1000)
    from app.models.base import model_to_dict

    products = [model_to_dict(obj) for obj in product_rows]
    book, real_prices, products_by_id = build_price_book(products)

    recipes = load_official_recipes()
    # Détail officiel embarqué dans les slots.
    for recipe in recipes:
        detail = describe_official(str(recipe.get("id")))
        if detail:
            recipe["_detail"] = detail["detail"]

    community_recipes = await RecipeRepository(session).list_by_status("published", limit=500)
    index_rows = await RecipeIndexRepository(session).list_where(limit=1000)
    index_by_recipe = {obj.recipe_id: model_to_dict(obj) for obj in index_rows}
    transformed: list[dict[str, Any]] = []
    for obj in community_recipes:
        data = model_to_dict(obj)
        transformed.append(_community_transform(data, index_by_recipe.get(obj.id)))
    recipes = [*recipes, *transformed]

    # Bonus sémantiques : embedding pgvector si clé dispo, sinon mots-clés de l'envie.
    bonuses: dict[str, float] = {}
    wish = params["wish"]
    semantic_used = False
    if wish:
        vectors = await _embed_texts([wish])
        if vectors:
            nearest = await RecipeIndexRepository(session).nearest_recipes(vectors[0], limit=20)
            for index_row, distance in nearest:
                bonuses[index_row.recipe_id] = max(bonuses.get(index_row.recipe_id, 0), max(0.0, 1.0 - float(distance)) * 3)
            semantic_used = bool(bonuses)
        if not semantic_used:
            tokens = [t for t in normalize_text(wish).split() if len(t) >= 3]
            for recipe in recipes:
                haystack = normalize_text(
                    f"{recipe.get('nom')} {' '.join(str(i.get('ing') or '') for i in recipe.get('ingredients') or [] if isinstance(i, dict))}"
                )
                hits = sum(1 for token in tokens if token in haystack)
                if hits:
                    bonuses[str(recipe["id"])] = min(3.0, hits * 0.5)

    try:
        out = plan_menu(recipes, book, products_by_id, params, bonuses=bonuses)
    except Exception as exc:
        raise AppError(502, "La génération du menu a échoué, réessayez.", "MENU_ERROR") from exc
    if out.get("error") == "empty" or not out.get("slots"):
        restricted = params["prefs"].get("diet") != "all" or bool(params["prefs"].get("avoid"))
        raise AppError(
            422,
            "Aucune recette ne correspond à vos exclusions. Assouplissez-les et réessayez."
            if restricted
            else f"Aucune recette disponible pour : {', '.join(MEAL_LABEL[m] for m in params['meals'])}.",
            "EMPTY",
        )
    slots = [
        {**slot, "accompagnements": [] if slot.get("accompagnement") else suggest_sides(str(slot.get("name") or ""))}
        for slot in out["slots"]
    ]
    return {**out, "slots": slots, "pricing": {"realPrices": real_prices}, "rag": {"semantic": semantic_used, "communityRecipes": len(transformed)}}


@router.post("/menu/resolve")
async def resolve_recipe(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"resolve:{user.uid}", 20, 3_600_000):
        raise AppError(429, "Trop de demandes, réessayez plus tard.", "RATE")
    body = await request.json()
    recipe_id = str((body or {}).get("recipeId") or "") if isinstance(body, dict) else ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", recipe_id):
        raise AppError(400, "Recette invalide.", "INVALID")
    from app.models.base import model_to_dict

    recipe = await RecipeRepository(session).get_dict(recipe_id)
    if recipe is None:
        raise AppError(404, "Recette introuvable.", "NOT_FOUND")
    if recipe.get("status") not in (None, "published") and recipe.get("authorId") != user.uid:
        raise AppError(403, "Recette non publiée.", "FORBIDDEN")

    text_hash = _recipe_text_hash(recipe)
    indexes = RecipeIndexRepository(session)
    existing = await indexes.get_dict(recipe_id)
    if existing and existing.get("textHash") == text_hash and isinstance(existing.get("lines"), list):
        return {"lines": existing["lines"], "cached": True}

    product_rows = await ProductRepository(session).list_where(limit=1000)
    products = [model_to_dict(obj) for obj in product_rows]
    refs = recipe.get("ingredientRefs") or []
    product_ids = {str(p["id"]) for p in products}
    lines: list[dict[str, Any]] = []
    raw_ingredients = recipe.get("ingredients") or []
    for i, item in enumerate(raw_ingredients):
        text = str(item.get("text") or "") if isinstance(item, dict) else str(item or "")
        product_id = str(refs[i] or "") if i < len(refs) else ""
        if product_id not in product_ids:
            product_id = ""
            norm_text = normalize_text(text)
            for product in products:
                pname = normalize_text(product.get("name") or "")
                if pname and (pname in norm_text or norm_text in pname):
                    product_id = str(product["id"])
                    break
        lines.append({"text": text, "productId": product_id})

    await indexes.upsert_dict({"recipeId": recipe_id, "textHash": text_hash, "lines": lines}, recipe_id)
    await session.commit()
    return {"lines": lines, "cached": False}


@router.api_route("/menu/sync", methods=["GET", "POST"])
async def sync_menu_index(request: Request, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    # Autorisation : cron (CRON_SECRET) ou équipe modération.
    secret = (os.environ.get("CRON_SECRET") or "").strip()
    authorized = bool(secret) and request.headers.get("authorization") == f"Bearer {secret}"
    if not authorized:
        token = request.headers.get("authorization", "")
        token = token[7:].strip() if token.lower().startswith("bearer ") else ""
        user = await verify_id_token(token)
        if not user:
            raise AppError(401, "Non autorisé.", "AUTH")
        doc = await get_user_doc(user.uid, session)
        if not doc or not has_module_access(doc, ["moderation"]):
            raise AppError(401, "Non autorisé.", "AUTH")

    try:
        limit = int(request.query_params.get("limit") or 6)
    except ValueError:
        limit = 6
    limit = max(1, min(limit, 20))

    published = await RecipeRepository(session).list_by_status("published", limit=1000)
    from app.models.base import model_to_dict

    indexes = RecipeIndexRepository(session)
    todo: list[tuple[dict[str, Any], str]] = []
    for obj in published:
        data = model_to_dict(obj)
        text_hash = _recipe_text_hash(data)
        existing = await indexes.get_dict(obj.id)
        if existing is None or existing.get("textHash") != text_hash or not existing.get("embedding"):
            todo.append((data, text_hash))

    if not (os.environ.get("OPENROUTER_API_KEY") or "").strip():
        return {"communityRecipes": len(published), "indexed": 0, "remaining": len(todo), "skipped": "OPENROUTER_API_KEY manquant"}

    done = 0
    errors: list[dict[str, Any]] = []
    for data, text_hash in todo[:limit]:
        text = " ".join([
            str(data.get("titre") or data.get("title") or ""),
            " ".join(str(x) for x in (data.get("ingredients") or [])),
            " ".join(str(x) for x in (data.get("etapes") or data.get("steps") or [])),
        ])[:2000]
        vectors = await _embed_texts([text])
        if not vectors:
            errors.append({"id": data["id"], "error": "embedding indisponible"})
            continue
        await indexes.upsert_dict(
            {
                "recipeId": data["id"],
                "embedding": vectors[0],
                "model": (os.environ.get("OPENROUTER_EMBED_MODEL") or EMBED_MODEL_DEFAULT).strip(),
                "configTag": "pgvector-512",
                "textHash": text_hash,
                "indexedAt": datetime.now(UTC),
            },
            str(data["id"]),
        )
        await session.commit()
        done += 1
    return {
        "communityRecipes": len(published),
        "indexed": done,
        "rejected": 0,
        "failed": len(errors),
        "remaining": max(0, len(todo) - done - len(errors)),
        "errors": errors,
    }
