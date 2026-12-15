"""Moteur de planning de menus (portage simplifié de api/_lib/planner.js).

Catalogue officiel : `app/data/recettes.json` + détail (`recettes-detail.json`),
prix de référence (`prix-ingredients.json`), grammaire (`menuRules.json`) et
accompagnements (`pairings.json`), copiés depuis l'ancien backend JS.
Les recettes communautaires (Postgres) sont transformées dans le même format.
Aucun LLM : composition algorithmique déterministe (hors aléa de scoring).
"""

from __future__ import annotations

import json
import random
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parents[1] / "data"

MEALS = ["petit-dej", "dejeuner", "diner"]
MEAL_LABEL = {"petit-dej": "petit-déjeuner", "dejeuner": "déjeuner", "diner": "dîner"}
MEAL_SHARE = {"petit-dej": 0.6, "dejeuner": 1.25, "diner": 1.0}
MAX_USES = 2
DEFAULT_PRICE_KG = 2000

DIETS = ["all", "no-pork", "pesco", "veg"]
AVOIDS = ["arachide", "oeuf", "lait", "poisson", "crustaces"]
STYLES = ["ivoirien", "grillades", "leger", "moderne"]
SPICES = ["doux", "moyen", "pimente"]
COOK_TIMES = ["rapide", "normal", "mijote"]
PRIORITIES = ["eco", "equilibre", "plaisir"]

_PORK = ["porc", "cochon", "jambon", "lard", "bacon", "saucisse", "charcuterie", "boudin"]
_MEAT = [
    *_PORK, "viande", "boeuf", "poulet", "poule", "coq", "mouton", "agneau", "cabri", "dinde", "pintade",
    "lapin", "canard", "gibier", "foie", "tripe", "abats", "steak", "merguez", "chorizo", "brochette", "escargot",
    "veau", "gigot", "cotelette", "pilon", "escalope", "gesier", "queue de boeuf", "pieds de",
]
_FISH = [
    "poisson", "thon", "sardine", "capitaine", "carpe", "machoiron", "tilapia", "maquereau", "silure",
    "daurade", "saumon", "morue", "hareng", "anchois", "sole",
]
_SHELLFISH = ["crevette", "crabe", "homard", "langouste", "gambas", "fruits de mer", "calamar", "poulpe", "huitre", "moule"]
_DAIRY = ["lait", "fromage", "beurre", "yaourt", "yogourt", "creme", "mozzarella", "parmesan", "gruyere"]
_EGG = ["oeuf", "omelette", "mayonnaise"]
_PEANUT = ["arachide", "cacahuete", "cacahuette"]
_BY_AVOID = {"arachide": _PEANUT, "oeuf": _EGG, "lait": _DAIRY, "poisson": _FISH, "crustaces": _SHELLFISH}
_BY_DIET = {"all": [], "no-pork": _PORK, "pesco": _MEAT, "veg": [*_MEAT, *_FISH, *_SHELLFISH]}
_AVOID_ALLERGENS = {"arachide": ["arachides"], "oeuf": ["oeufs"], "lait": ["lait"], "poisson": ["poisson"], "crustaces": ["crustaces", "mollusques"]}

STAPLE = re.compile(r"^(riz|attieke|igname|plantain|pate de manioc|pates|gari|pomme de terre|patate douce|farine de mais|farine de mil|couscous|semoule|fonio|niebe|haricots|lentilles|pois chiches|taro|pain)")
PROTEIN = re.compile(r"poulet|boeuf|mouton|cabri|agneau|porc|poisson|thon|crevette|gambas|crabe|calamar|moules|huitre|oeuf|morue|sardine|pintade|canard|lapin|veau|abats|escargot|viande|pieds|queue|niebe|lentilles|pois chiches|haricots")
GRAMS_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kg|g|ml|cl|l)\b")


def normalize_text(value: Any) -> str:
    text = str(value or "").lower().replace("œ", "oe").replace("æ", "ae")
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _neutralize(text: str) -> str:
    text = re.sub(r"\blait (de |d )?(coco|soja|amande|riz|avoine|noix)\b", " ", text)
    text = re.sub(r"\bbeurre (de |d )?(karite|cacao|coco)\b", " ", text)
    return re.sub(r"\bpoivre de cayenne\b", " ", text)


def build_matcher(keywords: list[str]):
    if not keywords:
        return lambda _text: False
    pattern = re.compile(rf"(?:^|[^a-z])(?:{'|'.join(re.escape(k) for k in keywords)})(?:s|x)?(?:[^a-z]|$)")

    def matches(text: str) -> bool:
        return bool(pattern.search(_neutralize(normalize_text(text))))

    return matches


def excluded_keywords(prefs: dict[str, Any]) -> list[str]:
    keys = set(_BY_DIET.get(prefs.get("diet", "all"), []))
    for avoid in prefs.get("avoid") or []:
        keys.update(_BY_AVOID.get(avoid, []))
    return sorted(keys)


def parse_prefs(body: dict[str, Any], people: int) -> dict[str, Any]:
    def pick(value: Any, allowed: list[str], fallback: str) -> str:
        return value if value in allowed else fallback

    def pick_many(value: Any, allowed: list[str]) -> list[str]:
        return list(dict.fromkeys(v for v in value if v in allowed)) if isinstance(value, list) else []

    try:
        children = round(float(body.get("children") or 0))
    except (TypeError, ValueError):
        children = -1
    return {
        "children": children if 0 <= children < people else 0,
        "diet": pick(body.get("diet"), DIETS, "all"),
        "avoid": pick_many(body.get("avoid"), AVOIDS),
        "styles": pick_many(body.get("styles"), STYLES),
        "spice": pick(body.get("spice"), SPICES, "moyen"),
        "cookTime": pick(body.get("cookTime"), COOK_TIMES, "normal"),
        "priority": pick(body.get("priority"), PRIORITIES, "equilibre"),
    }


def _load(name: str) -> Any:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _catalog() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return _load("recettes.json"), _load("prix-ingredients.json")


@lru_cache(maxsize=1)
def _details() -> dict[str, Any]:
    try:
        return _load("recettes-detail.json")
    except Exception:
        return {}


@lru_cache(maxsize=1)
def _menu_rules() -> dict[str, Any]:
    raw = _load("menuRules.json")
    return {
        **raw,
        "feculentRe": re.compile(raw["feculentsSeuls"]),
        "sauces": [{"re": re.compile(s["match"]), "feculents": [re.compile(f) for f in s["feculents"]]} for s in raw["sauces"]],
        "interdits": [{"re": re.compile(i["match"])} for i in raw["interdits"]],
        "noyau": [re.compile(n) for n in raw["noyau"]],
    }


@lru_cache(maxsize=1)
def _pairings() -> list[dict[str, Any]]:
    raw = _load("pairings.json")
    return [{"re": re.compile(r["match"]), "avec": r.get("avec") or [], "note": r.get("note") or ""} for r in raw.get("rules") or []]


def load_official_recipes() -> list[dict[str, Any]]:
    recipes, _prix = _catalog()
    return list(recipes)


def _singular(text: str) -> str:
    return " ".join(w[:-1] if w.endswith(("s", "x")) and len(w) > 1 else w for w in normalize_text(text).split())


def product_price_per_kg(product: dict[str, Any]) -> float | None:
    try:
        price = float(product.get("price") or 0)
    except (TypeError, ValueError):
        return None
    if not (price > 0):
        return None
    unit = re.sub(r"\s+", "", normalize_text(product.get("unit")))
    if re.fullmatch(r"(1)?(kg|kilo|l|litre)", unit):
        return price
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(g|gr)", unit)
    if m:
        return price / float(m.group(1)) * 1000
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(cl|ml)", unit)
    if m:
        return price / (float(m.group(1)) * (10 if m.group(2) == "cl" else 1)) * 1000
    return None


def build_price_book(products: list[dict[str, Any]] | None = None) -> tuple[dict[str, Any], int, dict[str, Any]]:
    _recipes, prix = _catalog()
    book: dict[str, Any] = {k: {"prixKg": float(v.get("prixKg") or DEFAULT_PRICE_KG), "source": "reference"} for k, v in prix.items()}
    products_by_id: dict[str, Any] = {}
    real = 0
    for p in products or []:
        if p.get("active") is False or (p.get("status") and p.get("status") != "approved") or p.get("outOfStock") is True:
            continue
        per_kg = product_price_per_kg(p)
        if not per_kg:
            continue
        products_by_id[str(p["id"])] = {"id": p["id"], "name": p.get("name"), "prixKg": per_kg}
        key = p.get("ingredientKey") if p.get("ingredientKey") in book else None
        if key is None:
            target = _singular(p.get("name") or "")
            key = next((k for k in book if _singular(k) == target), None)
        if not key:
            continue
        cur = book[key]
        if cur.get("source") == "produit" and cur["prixKg"] <= per_kg:
            continue
        book[key] = {"prixKg": per_kg, "source": "produit", "productId": p["id"], "productName": p.get("name")}
        real += 1
    return book, real, products_by_id


def parse_grams(text: str) -> float | None:
    m = GRAMS_RE.search(normalize_text(text).replace(",", "."))
    if not m:
        return None
    value = float(m.group(1))
    return value * (1000 if m.group(2) == "kg" or m.group(2) == "l" else 10 if m.group(2) == "cl" else 1)


def purchase_lines(recipe: dict[str, Any], book: dict[str, Any], products_by_id: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    products_by_id = products_by_id or {}
    out: list[dict[str, Any]] = []

    def canon(ing: str, grams: float) -> None:
        entry = book.get(ing)
        per_kg = float(entry["prixKg"]) if entry else DEFAULT_PRICE_KG
        cost = grams * per_kg / 1000
        if entry and entry.get("source") == "produit":
            out.append({"shop": True, "key": f"p:{entry['productId']}", "name": entry.get("productName") or ing, "productId": entry["productId"], "grams": grams, "cost": cost})
        else:
            line: dict[str, Any] = {"shop": False, "key": f"i:{ing}", "name": ing, "grams": grams, "cost": cost}
            if not entry:
                line["approx"] = True
            out.append(line)

    lines = recipe.get("lines")
    if isinstance(lines, list) and lines:
        for line in lines:
            grams = parse_grams(str(line.get("text") or ""))
            product_id = str(line.get("productId") or "")
            product = products_by_id.get(product_id)
            if product and grams:
                out.append({"shop": True, "key": f"p:{product['id']}", "name": product.get("name"), "productId": product["id"], "grams": grams, "cost": grams * float(product["prixKg"]) / 1000})
            elif grams:
                canon(str(line.get("text") or "ingrédient"), grams)
            else:
                out.append({"shop": False, "key": f"x:{normalize_text(line.get('text'))}", "name": line.get("text") or "ingrédient", "grams": None, "cost": 200.0, "approx": True})
    else:
        for item in recipe.get("ingredients") or []:
            if isinstance(item, dict):
                canon(str(item.get("ing") or ""), float(item.get("g") or 100))
        for extra in recipe.get("extras") or []:
            out.append({"shop": False, "key": f"x:{normalize_text(extra.get('nom'))}", "name": extra.get("nom"), "grams": None, "cost": float(extra.get("prix") or 0), "approx": True})
    return out


def _round25(value: float) -> int:
    return max(25, round(value / 25) * 25)


def fmt_fcfa(value: float) -> str:
    return f"{round(value):,}".replace(",", " ")


def group_factor(people: int, children: int) -> float:
    return max(0.5, people - children + 0.5 * children)


def cost_recipes(recipes: list[dict[str, Any]], book: dict[str, Any], products_by_id: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    products_by_id = products_by_id or {}
    out = []
    for recipe in recipes:
        shop = 0.0
        other = 0.0
        elsewhere: list[str] = []
        for line in purchase_lines(recipe, book, products_by_id):
            if line["shop"]:
                shop += line["cost"]
            else:
                other += line["cost"]
                if line["name"] not in elsewhere:
                    elsewhere.append(line["name"])
        total = shop + other
        out.append({**recipe, "costPortion": total / (recipe.get("portions") or 1), "shopShare": shop / total if total > 0 else 0, "elsewhere": elsewhere})
    return out


def _is_community(recipe: dict[str, Any]) -> bool:
    return recipe.get("source") == "communaute"


def _is_sauce(recipe: dict[str, Any]) -> bool:
    return normalize_text(recipe.get("nom")).startswith("sauce ") or str(recipe.get("rubrique") or "").startswith("Sauces")


def _pair_up(sauce: dict[str, Any], feculent: dict[str, Any]) -> dict[str, Any]:
    ratio = (sauce.get("portions") or 4) / (feculent.get("portions") or 4)
    merged: dict[str, float] = {}
    for item in sauce.get("ingredients") or []:
        merged[item["ing"]] = merged.get(item["ing"], 0) + float(item.get("g") or 0)
    for item in feculent.get("ingredients") or []:
        merged[item["ing"]] = merged.get(item["ing"], 0) + float(item.get("g") or 0) * ratio
    moments = [m for m in sauce.get("moments") or [] if m in (feculent.get("moments") or [])]
    def union(a, b):
        return list(dict.fromkeys([*(a or []), *(b or [])]))
    return {
        **sauce,
        "nom": f"{sauce.get('nom')} avec {feculent.get('nom')}",
        "ingredients": [{"ing": name, "g": round(g)} for name, g in merged.items()],
        "moments": moments or sauce.get("moments") or [],
        "tempsMin": max(sauce.get("tempsMin") or 0, feculent.get("tempsMin") or 0) or None,
        "allergenes": union(sauce.get("allergenes"), feculent.get("allergenes")),
        "pimente": bool(sauce.get("pimente") or feculent.get("pimente")),
        "alcool": bool(sauce.get("alcool") or feculent.get("alcool")),
        "adultes": bool(sauce.get("adultes") or feculent.get("adultes")),
        "equipements": union(sauce.get("equipements"), feculent.get("equipements")),
        "profil": union(sauce.get("profil"), feculent.get("profil")),
        "pair": {"id": feculent.get("id"), "nom": feculent.get("nom")},
        "noyau": True,
    }


def apply_menu_rules(recipes: list[dict[str, Any]], rng: random.Random | None = None) -> list[dict[str, Any]]:
    rng = rng or random.Random()
    rules = _menu_rules()
    official = [r for r in recipes if not _is_community(r) and r.get("rubrique") not in rules.get("exclureRubriques", [])]
    feculents = [r for r in official if rules["feculentRe"].search(normalize_text(r.get("nom"))) and not _is_sauce(r)]
    out: list[dict[str, Any]] = []
    for recipe in recipes:
        if _is_community(recipe):
            out.append(recipe)
            continue
        if recipe.get("rubrique") in rules.get("exclureRubriques", []):
            continue
        name_norm = normalize_text(recipe.get("nom"))
        if any(rule["re"].search(name_norm) for rule in rules["interdits"]):
            continue
        if rules["feculentRe"].search(name_norm) and not _is_sauce(recipe):
            continue
        if _is_sauce(recipe):
            rule = next((s for s in rules["sauces"] if s["re"].search(name_norm)), None)
            if not rule:
                continue
            options = [f for f in feculents if any(pat.search(normalize_text(f.get("nom"))) for pat in rule["feculents"])]
            if not options:
                continue
            out.append(_pair_up(recipe, options[rng.randrange(len(options))]))
            continue
        out.append({**recipe, "noyau": any(pat.search(name_norm) for pat in rules["noyau"])})
    return out


def meal_eligible(recipe: dict[str, Any], meal: str) -> bool:
    rules = _menu_rules()
    if normalize_text(recipe.get("unite")) != "personnes":
        return False
    if meal == "petit-dej":
        return recipe.get("type") in rules["petitDej"].get("types", []) or (
            not _is_community(recipe) and recipe.get("rubrique") in rules["petitDej"].get("rubriques", [])
        )
    return recipe.get("type") == "plat" or (recipe.get("type") == "entree" and recipe.get("rubrique") in rules.get("entreesPrincipales", []))


def _score_of(recipe: dict[str, Any], meal: str, cost: float, target: float, prefs: dict[str, Any], rng: random.Random, bonus: float = 0) -> float:
    score = rng.random() * 2 + bonus
    cuisine = recipe.get("cuisine") or ""
    ingredients = recipe.get("ingredients") or []
    friture = any(i.get("ing") == "huile de friture" for i in ingredients if isinstance(i, dict))
    if meal != "petit-dej":
        score += 2 if recipe.get("type") == "plat" else -2.5
        staple = any(STAPLE.search(str(i.get("ing") or "")) for i in ingredients if isinstance(i, dict))
        protein = any(PROTEIN.search(str(i.get("ing") or "")) for i in ingredients if isinstance(i, dict))
        score += (1 if staple else 0) + (1.5 if protein else 0) - (2 if not staple and not protein else 0)
    if meal == "petit-dej" and recipe.get("type") == "boisson":
        score -= 2
    for style in prefs.get("styles") or []:
        if style == "ivoirien":
            score += 2 if cuisine == "ivoirienne" else 1 if cuisine == "africaine" else 0
        elif style == "moderne":
            score += 1.5 if cuisine in ("internationale", "europeenne") else 0
        elif style == "grillades":
            grilled = any(re.search(r"charbon|grill", str(e), re.I) for e in recipe.get("equipements") or []) or bool(re.search(r"grill|brais|brochette|roti", str(recipe.get("nom") or ""), re.I))
            score += 2.5 if grilled else 0
        elif style == "leger":
            score += 2 if not friture and (recipe.get("tempsMin") or 999) <= 45 else -1 if friture else 0
    if recipe.get("noyau"):
        score += 3 if "ivoirien" in (prefs.get("styles") or []) else 1
    if recipe.get("pimente"):
        score += -2.5 if prefs.get("spice") == "doux" else 1.5 if prefs.get("spice") == "pimente" else 0
        if (prefs.get("children") or 0) > 0:
            score -= 1
    temps = recipe.get("tempsMin") or 30
    if prefs.get("cookTime") == "normal" and temps > 90:
        score -= 3
    elif prefs.get("cookTime") == "rapide" and temps > 30:
        score -= 1.5
    elif prefs.get("cookTime") == "mijote" and temps >= 60:
        score += 1.5
    ratio = cost / max(target, 1)
    if prefs.get("priority") == "eco":
        score += 4 * (1 - min(ratio, 2))
    elif prefs.get("priority") == "plaisir":
        score += 2 * ratio / 1.5 if ratio <= 1.5 else -2 * (ratio - 1.5)
    else:
        score += 1 if ratio <= 1 else -2 * (min(ratio, 3) - 1)
    if ratio > 2.5:
        score -= 3
    return score


def build_pools(priced: list[dict[str, Any]], params: dict[str, Any], rng: random.Random, bonuses: dict[str, float] | None = None):
    bonuses = bonuses or {}
    people, days, budget, meals, prefs = params["people"], params["days"], params["budget"], params["meals"], params["prefs"]
    factor = group_factor(people, prefs.get("children") or 0)
    excluded = build_matcher(excluded_keywords(prefs))
    allergens = {a for avoid in prefs.get("avoid") or [] for a in _AVOID_ALLERGENS.get(avoid, [])}

    def is_safe(recipe: dict[str, Any]) -> bool:
        if recipe.get("alcool") or recipe.get("adultes"):
            return False
        if allergens.intersection(recipe.get("allergenes") or []):
            return False
        text = f"{recipe.get('nom')} {' '.join(str(i.get('ing') or '') for i in recipe.get('ingredients') or [] if isinstance(i, dict))} {recipe.get('texteBrut') or ''}"
        return not excluded(text)

    safe = [r for r in priced if is_safe(r)]
    share_sum = sum(MEAL_SHARE[m] for m in meals)
    targets: dict[str, float] = {}
    pools: dict[str, list[dict[str, Any]]] = {}
    for meal in meals:
        targets[meal] = (budget / days) * MEAL_SHARE[meal] / share_sum
        scored = []
        for recipe in safe:
            if meal not in (recipe.get("moments") or []) or not meal_eligible(recipe, meal):
                continue
            cost = _round25(float(recipe.get("costPortion") or 0) * factor)
            scored.append(
                {
                    "id": recipe["id"],
                    "r": recipe,
                    "cost": cost,
                    "costShop": round(cost * float(recipe.get("shopShare") or 0)),
                    "score": _score_of(recipe, meal, cost, targets[meal], prefs, rng, bonuses.get(recipe["id"], 0)),
                }
            )
        scored.sort(key=lambda c: c["score"], reverse=True)
        pools[meal] = scored[:36] if meal != "petit-dej" else scored
    return pools, targets, factor


def _compose(days: int, meals: list[str], pools: dict[str, list[Any]]) -> dict[str, Any]:
    slot_map: dict[str, Any] = {}
    uses: dict[str, int] = {}
    for day in range(days):
        for meal in meals:
            for candidate in pools.get(meal) or []:
                if uses.get(candidate["id"], 0) < MAX_USES:
                    slot_map[f"{day}-{meal}"] = candidate
                    uses[candidate["id"]] = uses.get(candidate["id"], 0) + 1
                    break
    return slot_map


def _total_of(slot_map: dict[str, Any]) -> int:
    return sum(int(c.get("cost") or 0) for c in slot_map.values())


def _enforce_budget(slot_map: dict[str, Any], pools: dict[str, list[Any]], budget: int) -> dict[str, Any]:
    for _pass in range(2):
        if _total_of(slot_map) <= budget:
            break
        uses: dict[str, int] = {}
        for cand in slot_map.values():
            uses[cand["id"]] = uses.get(cand["id"], 0) + 1
        for key in sorted(slot_map, key=lambda k: slot_map[k].get("cost") or 0, reverse=True):
            current = slot_map[key]
            meal = key.split("-", 1)[1]
            cheaper = next(
                (c for c in reversed(pools.get(meal) or []) if c["id"] != current["id"] and uses.get(c["id"], 0) < MAX_USES and (c.get("cost") or 0) < (current.get("cost") or 0)),
                None,
            )
            if cheaper:
                uses[current["id"]] -= 1
                uses[cheaper["id"]] = uses.get(cheaper["id"], 0) + 1
                slot_map[key] = cheaper
                if _total_of(slot_map) <= budget:
                    break
    return slot_map


def _budget_report(total: int, budget: int, priority: str) -> dict[str, Any]:
    if total > budget:
        return {"limit": budget, "total": total, "status": "over", "note": f"Le menu dépasse un peu le budget (environ {fmt_fcfa(total - budget)} FCFA de trop). Relancez la génération pour obtenir une autre proposition."}
    if total < budget * 0.6 and priority != "plaisir":
        return {"limit": budget, "total": total, "status": "under", "note": f"Il vous reste une marge d'environ {fmt_fcfa(budget - total)} FCFA : choisissez « Se faire plaisir » pour des plats plus gourmands."}
    return {"limit": budget, "total": total, "status": "ok", "note": ""}


def group_lines(item: dict[str, Any], book: dict[str, Any], factor: float, products_by_id: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    factor_k = factor / (item["r"].get("portions") or 1)
    by_key: dict[str, dict[str, Any]] = {}
    for line in purchase_lines(item["r"], book, products_by_id):
        cur = by_key.setdefault(
            line["key"],
            {"name": line["name"], "grams": 0, "cost": 0.0, "inStore": bool(line["shop"]), **({"productId": line["productId"]} if line.get("productId") else {}), **({"approx": True} if line.get("approx") else {})},
        )
        cur["grams"] = cur["grams"] + line["grams"] * factor_k if line.get("grams") is not None and cur.get("grams") is not None else None
        cur["cost"] = float(cur["cost"]) + float(line["cost"]) * factor_k
    out = []
    for cur in sorted(by_key.values(), key=lambda c: c["cost"], reverse=True):
        rest = {k: v for k, v in cur.items() if k not in ("cost", "grams")}
        out.append({**rest, **({"grams": round(cur["grams"])} if cur.get("grams") is not None else {}), "estimatedCost": _round25(float(cur["cost"]))})
    return out


def build_shopping_list(slot_map: dict[str, Any], book: dict[str, Any], factor: float, products_by_id: dict[str, Any] | None = None) -> dict[str, Any]:
    store: dict[str, dict[str, Any]] = {}
    other: dict[str, dict[str, Any]] = {}
    in_store_total = 0
    elsewhere_total = 0

    def add(mapping: dict[str, Any], key: str, base: dict[str, Any], grams: float | None, price: float) -> None:
        cur = mapping.setdefault(key, {**base, "grams": 0, "cost": 0.0})
        cur["grams"] = cur["grams"] + grams if grams is not None and cur.get("grams") is not None else None
        cur["cost"] = float(cur["cost"]) + price

    for item in slot_map.values():
        in_store_total += int(item.get("costShop") or 0)
        elsewhere_total += int(item.get("cost") or 0) - int(item.get("costShop") or 0)
        ratio = factor / (item["r"].get("portions") or 1)
        for line in purchase_lines(item["r"], book, products_by_id):
            grams = line["grams"] * ratio if line.get("grams") is not None else None
            if line["shop"]:
                add(store, line["key"], {"name": line["name"], "productId": line.get("productId")}, grams, float(line["cost"]) * ratio)
            else:
                add(other, line["key"], {"name": line["name"], **({"approx": True} if line.get("approx") else {})}, grams, float(line["cost"]) * ratio)

    def lines(mapping: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for cur in sorted(mapping.values(), key=lambda c: c["cost"], reverse=True):
            rest = {k: v for k, v in cur.items() if k not in ("cost", "grams")}
            out.append({**rest, **({"grams": round(cur["grams"])} if cur.get("grams") is not None else {}), "estimatedCost": _round25(float(cur["cost"]))})
        return out

    elsewhere = lines(other)
    return {
        "inStore": lines(store),
        "elsewhere": elsewhere,
        "inStoreTotal": in_store_total,
        "elsewhereTotal": elsewhere_total,
        "note": (
            f"{len(elsewhere)} ingrédient{'s' if len(elsewhere) > 1 else ''} ne {'sont' if len(elsewhere) > 1 else 'est'} pas vendu{'s' if len(elsewhere) > 1 else ''} sur Yâmarché : "
            f"prévoyez environ {fmt_fcfa(elsewhere_total)} FCFA à acheter ailleurs (prix estimatifs)."
            if elsewhere else ""
        ),
    }


def suggest_sides(recipe_name: str) -> list[str]:
    name = normalize_text(recipe_name)
    for rule in _pairings():
        if rule["re"].search(name):
            return [a for a in rule["avec"] if normalize_text(a).split(" ")[0] not in name][:3]
    return []


def describe_official(recipe_id: str) -> dict[str, Any] | None:
    detail = _details().get(recipe_id)
    if not detail:
        return None
    return {
        "detail": {
            "titre": detail.get("t") or "",
            "description": detail.get("d") or "",
            "portions": detail.get("p") or 4,
            "minutes": detail.get("m"),
            "lignes": detail.get("i") or [],
            "etapes": detail.get("e") or [],
        }
    }


def plan_menu(
    recipes: list[dict[str, Any]],
    book: dict[str, Any],
    products_by_id: dict[str, Any],
    params: dict[str, Any],
    bonuses: dict[str, float] | None = None,
    rng: random.Random | None = None,
) -> dict[str, Any]:
    rng = rng or random.Random()
    priced = cost_recipes(apply_menu_rules(recipes, rng), book, products_by_id)
    pools, _targets, factor = build_pools(priced, params, rng, bonuses)
    meals, days = params["meals"], params["days"]
    missing = [m for m in meals if not pools.get(m)]
    if len(missing) == len(meals):
        return {"error": "empty"}
    slot_map = _enforce_budget(_compose(days, meals, pools), pools, params["budget"])
    total = _total_of(slot_map)
    report = _budget_report(total, params["budget"], params["prefs"].get("priority") or "")
    shopping = build_shopping_list(slot_map, book, factor, products_by_id)

    slots: list[dict[str, Any]] = []
    for key, item in slot_map.items():
        day_str, meal = key.split("-", 1)
        recipe = item["r"]
        slot: dict[str, Any] = {
            "day": int(day_str),
            "meal": meal,
            "kind": "recipe",
            "id": item["id"],
            "name": recipe.get("nom"),
            "estimatedCost": item.get("cost"),
            "costInStore": item.get("costShop") or 0,
            "costElsewhere": (item.get("cost") or 0) - (item.get("costShop") or 0),
            **({"ingredientsAilleurs": recipe["elsewhere"][:12]} if recipe.get("elsewhere") else {}),
            "minutes": recipe.get("tempsMin"),
            "source": recipe.get("source") or "officielle",
            **({"accompagnement": {"id": recipe["pair"]["id"], "name": recipe["pair"]["nom"]}} if recipe.get("pair") else {}),
            **({"auteur": recipe["auteur"]} if recipe.get("auteur") else {}),
            "groupe": group_lines(item, book, factor, products_by_id),
        }
        detail = recipe.get("_detail")
        if detail:
            slot["detail"] = detail
        if recipe.get("pair"):
            pair_detail = describe_official(recipe["pair"]["id"])
            if pair_detail:
                slot["accompagnementDetail"] = pair_detail["detail"]
        slots.append(slot)
    slots.sort(key=lambda s: (s["day"], MEALS.index(s["meal"]) if s["meal"] in MEALS else 99))

    distinct = len({item["id"] for item in slot_map.values()})
    ivo = sum(1 for item in slot_map.values() if item["r"].get("cuisine") == "ivoirienne")
    summary = (
        f"{days} jour{'s' if days > 1 else ''} pour {params['people']} personne{'s' if params['people'] > 1 else ''} : {distinct} recettes différentes"
        + (", surtout de la cuisine ivoirienne." if slot_map and ivo >= len(slot_map) / 2 else ".")
    )
    return {
        "slots": slots,
        "estimatedTotal": report["total"],
        "summary": summary,
        "budget": {**report, "inStoreTotal": shopping["inStoreTotal"], "elsewhereTotal": shopping["elsewhereTotal"]},
        "shopping": shopping,
        "source": "algo",
        "warning": (
            f"Aucune recette ne correspond à vos critères pour : {', '.join(MEAL_LABEL[m] for m in missing)}."
            if missing else ""
        ),
    }
