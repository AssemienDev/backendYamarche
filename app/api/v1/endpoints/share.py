from __future__ import annotations

import os
import re

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cloudinary import cloud_name_of
from app.core.db import get_session
from app.repositories.community import RecipeRepository

router = APIRouter()
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SITE_URL = (os.environ.get("SITE_URL") or "https://www.yamarche.com").rstrip("/")


def _esc(s) -> str:
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;")


def _clip(s, n: int) -> str:
    t = " ".join(str(s or "").split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


@router.get("/share")
async def share(request: Request, session: AsyncSession = Depends(get_session)) -> HTMLResponse:
    recipe_id = request.query_params.get("id")
    if not recipe_id or not ID_RE.fullmatch(recipe_id):
        # try path
        m = re.match(r"^/r/([A-Za-z0-9_-]{1,64})/?$", request.url.path)
        if m:
            recipe_id = m.group(1)
    if not recipe_id or not ID_RE.fullmatch(recipe_id):
        recipe_id = None

    origin = f"{request.url.scheme}://{request.url.hostname}" if request.url.hostname else SITE_URL
    recipe = None
    if recipe_id:
        try:
            r = await RecipeRepository(session).get_dict(recipe_id)
            if r and (not r.get("status") or r.get("status") == "published"):
                recipe = r
        except Exception:
            recipe = None

    if recipe:
        # `titre`/`tempsPrep`/… : format historique (champ `extra`) ;
        # `title`/`durationMinutes` : colonnes du modèle communauté.
        title = _clip(recipe.get("titre") or recipe.get("title"), 100)
        author = recipe.get("authorName")
        total = (recipe.get("tempsPrep") or 0) + (recipe.get("tempsCuisson") or 0) or (recipe.get("durationMinutes") or 0)
        bits = []
        if author:
            bits.append(f"Recette de {author}")
        if total > 0:
            bits.append(f"{total} min")
        if (recipe.get("portions") or 0) > 0:
            bits.append(f"{recipe.get('portions')} pers.")
        head = " · ".join(bits)
        desc = _clip(" — ".join(x for x in [head, recipe.get("description")] if x) or "Une recette à découvrir sur Yâmarché.", 200)
        cloud = cloud_name_of(str(recipe.get("cloudinaryId"))) if recipe.get("cloudinaryId") else ""
        if recipe.get("cloudinaryId") and cloud:
            image = f"https://res.cloudinary.com/{cloud}/image/upload/w_1200,h_630,c_fill,g_auto,q_auto,f_jpg/{recipe.get('cloudinaryId')}"
        elif isinstance(recipe.get("image"), str) and recipe.get("image", "").startswith("https://"):
            image = recipe["image"]
        else:
            image = f"{origin}/icon-512-v3.png"
    else:
        title = "Yâmarché – Le marché en ligne, livré chez vous"
        desc = "Commandez vos courses et planifiez votre menu selon votre budget grâce à l'IA."
        image = f"{origin}/icon-512-v3.png"

    page_url = f"{SITE_URL}/r/{recipe_id}" if recipe_id else SITE_URL
    target = f"/?open=recipe:{recipe_id}" if recipe_id else "/"

    html = f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{_esc(title)}</title>
<meta name="description" content="{_esc(desc)}" />
<link rel="canonical" href="{_esc(page_url)}" />
<meta property="og:type" content="article" />
<meta property="og:site_name" content="Yâmarché" />
<meta property="og:title" content="{_esc(title)}" />
<meta property="og:description" content="{_esc(desc)}" />
<meta property="og:url" content="{_esc(page_url)}" />
<meta property="og:image" content="{_esc(image)}" />
<meta name="twitter:card" content="summary_large_image" />
<meta name="twitter:title" content="{_esc(title)}" />
<meta name="twitter:description" content="{_esc(desc)}" />
<meta name="twitter:image" content="{_esc(image)}" />
<meta http-equiv="refresh" content="0; url={_esc(target)}" />
</head>
<body>
<p>Redirection vers Yâmarché…</p>
<script>window.location.replace({target!r});</script>
</body>
</html>"""
    return HTMLResponse(content=html, status_code=200)