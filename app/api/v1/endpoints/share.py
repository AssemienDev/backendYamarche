"""Page de partage `/api/share` : aperçu Open Graph générique + redirection.

Les recettes ne sont accessibles qu'aux comptes connectés : cette page publique
n'expose donc aucune donnée de recette (titre, auteur, photo…). Elle redirige
vers l'application, qui demandera la connexion puis ouvrira la recette.
"""

from __future__ import annotations

import os
import re

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

router = APIRouter()
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SITE_URL = (os.environ.get("SITE_URL") or "https://www.yamarche.com").rstrip("/")

TITLE = "Yâmarché – Le marché en ligne, livré chez vous"
DESC = "Commandez vos courses et planifiez votre menu selon votre budget grâce à l'IA."


def _esc(s) -> str:
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;")


@router.get("/share")
async def share(request: Request) -> HTMLResponse:
    recipe_id = request.query_params.get("id")
    if not recipe_id or not ID_RE.fullmatch(recipe_id):
        # try path
        m = re.match(r"^/r/([A-Za-z0-9_-]{1,64})/?$", request.url.path)
        if m:
            recipe_id = m.group(1)
    if not recipe_id or not ID_RE.fullmatch(recipe_id):
        recipe_id = None

    origin = f"{request.url.scheme}://{request.url.hostname}" if request.url.hostname else SITE_URL
    image = f"{origin}/icon-512-v3.png"
    page_url = f"{SITE_URL}/r/{recipe_id}" if recipe_id else SITE_URL
    target = f"/?open=recipe:{recipe_id}" if recipe_id else "/"

    html = f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{_esc(TITLE)}</title>
<meta name="description" content="{_esc(DESC)}" />
<link rel="canonical" href="{_esc(page_url)}" />
<meta property="og:type" content="website" />
<meta property="og:site_name" content="Yâmarché" />
<meta property="og:title" content="{_esc(TITLE)}" />
<meta property="og:description" content="{_esc(DESC)}" />
<meta property="og:url" content="{_esc(page_url)}" />
<meta property="og:image" content="{_esc(image)}" />
<meta name="twitter:card" content="summary_large_image" />
<meta name="twitter:title" content="{_esc(TITLE)}" />
<meta name="twitter:description" content="{_esc(DESC)}" />
<meta name="twitter:image" content="{_esc(image)}" />
<meta http-equiv="refresh" content="0; url={_esc(target)}" />
</head>
<body>
<p>Redirection vers Yâmarché…</p>
<script>window.location.replace({target!r});</script>
</body>
</html>"""
    return HTMLResponse(content=html, status_code=200)
