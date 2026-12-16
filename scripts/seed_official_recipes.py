"""Importe les recettes officielles dans PostgreSQL (table `recipes`).

Les 621 recettes du catalogue (`app/data/recettes-catalogue.json`) et les 7
recettes d'exemple historiques (`app/data/recipes-sample.json`) vivaient dans
l'ancien projet Firestore « communauté » (`recipes`) et servaient au planificateur
via `app/data/recettes.json`. Elles sont importées ici avec les mêmes IDs et les
mêmes champs (français) que dans Firestore :

- `status = ""` : statut vide = recette de catalogue publique (même sémantique
  que les documents Firestore sans `status`) ; cela la rend visible dans
  `GET /api/recipes` tout en l'excluant de `list_by_status("published")`, donc
  `/api/menu/sync` ne la réindexe pas comme recette communautaire en doublon du
  catalogue statique du planificateur ;
- `published = True`.

Idempotent (upsert par ID, une seule transaction par lot). Dry-run par défaut,
`--apply` pour écrire.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from app.core.db import get_session_factory
from app.models.base import model_apply, touch
from app.models.community import Recipe
from sqlalchemy import select

DATA_DIR = Path(__file__).resolve().parents[1] / "app" / "data"
SOURCES = (
    DATA_DIR / "recettes-catalogue.json",
    DATA_DIR / "recipes-sample.json",
)


def official_docs() -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in SOURCES:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            continue
        for doc in raw:
            rid = doc.get("id") if isinstance(doc, dict) else None
            if isinstance(rid, str) and rid and rid not in seen:
                seen.add(rid)
                docs.append(doc)
    return docs


def to_payload(doc: dict[str, Any]) -> dict[str, Any]:
    payload = dict(doc)
    payload["status"] = ""
    payload["published"] = True
    return payload


async def seed(apply: bool) -> int:
    docs = official_docs()
    if not apply:
        print(f"[dry-run] {len(docs)} recettes officielles prêtes à importer (relancez avec --apply).")
        return 0

    factory = get_session_factory()
    created = updated = 0
    async with factory() as session:
        existing = {obj.id: obj for obj in (await session.execute(select(Recipe))).scalars()}
        for doc in docs:
            rid = doc["id"]
            payload = to_payload(doc)
            obj = existing.get(rid)
            if obj is None:
                obj = Recipe(id=rid)
                model_apply(obj, payload)
                session.add(obj)
                created += 1
            else:
                model_apply(obj, payload)
                touch(obj)
                updated += 1
        await session.commit()
    print(f"{len(docs)} recettes officielles importées dans recipes ({created} créées, {updated} mises à jour).")
    return len(docs)


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed des recettes officielles dans PostgreSQL (Neon).")
    parser.add_argument("--apply", action="store_true", help="écrire en base (sinon dry-run)")
    args = parser.parse_args()
    asyncio.run(seed(args.apply))


if __name__ == "__main__":
    main()
