"""Migration des données Firestore (3 projets) → PostgreSQL/Neon.

Usage :
    uv run python scripts/firestore_to_postgres.py                 # audit (dry-run)
    uv run python scripts/firestore_to_postgres.py --apply         # import réel
    uv run python scripts/firestore_to_postgres.py --apply --project core

- Dry-run par défaut : lit Firestore, compte, signale les orphelins, n'écrit rien.
- `--apply` : upsert idempotent (relançable), ordre respectant les clés étrangères.
- Les IDs Firestore sont conservés tels quels.
- Un projet inaccessible (ex. 403 IAM) est signalé et ignoré, les autres continuent.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from app.core.config import get_settings  # noqa: E402
from app.core.db import asyncpg_connect_args, normalize_async_url  # noqa: E402
from app.core.firestore_rest import get_firestore  # noqa: E402
from app.models import Base  # noqa: E402
from app.models.accounts import UserAddress  # noqa: E402
from app.models.base import model_apply  # noqa: E402
from app.models.live import PushToken  # noqa: E402
from app.repositories.catalog import (  # noqa: E402
    BannerRepository,
    CategoryRepository,
    CourierRepository,
    ProductCostRepository,
    ProductRepository,
    PromoCodeRepository,
    SupplierRepository,
)
from app.repositories.commerce import (  # noqa: E402
    AllowedEmailRepository,
    DeliveryCodeRepository,
    JekoLinkRepository,
    OrderRepository,
    ParcelLabelRepository,
    ReferralCodeRepository,
    ReturnRepository,
    SettingsRepository,
    WaitlistRepository,
)
from app.repositories.community import (  # noqa: E402
    BlogCommentRepository,
    BlogLikeRepository,
    BlogPostRepository,
    CustomEmojiRepository,
    FollowRepository,
    RecipeCommentRepository,
    RecipeIndexRepository,
    RecipeLikeRepository,
    RecipeRepository,
    ReportRepository,
)
from app.repositories.live import (  # noqa: E402
    AnnouncementRepository,
    CartReminderRepository,
    NotificationRepository,
    TicketMessageRepository,
    TicketRepository,
)
from app.repositories.users import (  # noqa: E402
    PublicProfileRepository,
    UserFavoriteRepository,
    UserPlanningRepository,
    UserRepository,
)
from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

CORE = [
    "couriers", "users", "categories", "suppliers", "products", "productCosts", "banners",
    "promoCodes", "referralCodes", "settings", "orders", "returns", "jekoLinks",
    "deliveryCodes", "parcelLabels", "waitlist", "allowedEmails",
]
LIVE = ["notifications", "pushTokens", "tickets", "announcements", "cartReminders"]
COMMUNITY = [
    "publicProfiles", "recipes", "blogPosts", "follows", "reports", "customEmojis", "recipeIndex",
]
PROJECTS: dict[str, list[str]] = {"core": CORE, "live": LIVE, "community": COMMUNITY}


class Report:
    def __init__(self) -> None:
        self.fetched: dict[str, int] = {}
        self.imported: dict[str, int] = {}
        self.warnings: list[str] = []
        self.errors: list[str] = []

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)
        print(f"  ! {msg}")

    def error(self, msg: str) -> None:
        self.errors.append(msg)
        print(f"  X {msg}")


async def fetch_project(project: str, names: list[str], limit: int, report: Report) -> dict[str, list[dict[str, Any]]]:
    db = await get_firestore(project)
    data: dict[str, list[dict[str, Any]]] = {}
    for name in names:
        try:
            docs = await db.list_collection(name, max_results=limit)
        except Exception as exc:  # 403 IAM, etc. : on signale et on continue
            report.error(f"[{project}] {name} : lecture impossible ({str(exc)[:90]})")
            data[name] = []
            continue
        data[name] = docs
        report.fetched[f"{project}/{name}"] = len(docs)
    return data


async def fetch_sub(db, path: str, label: str, report: Report) -> list[dict[str, Any]]:
    try:
        return await db.list_collection(path, max_results=20000)
    except Exception as exc:
        report.error(f"{label} : lecture impossible ({str(exc)[:80]})")
        return []


def orphan_checks(core: dict[str, list[dict[str, Any]]], comm: dict[str, list[dict[str, Any]]], report: Report) -> None:
    user_ids = {u["id"] for u in core.get("users", [])}
    supplier_ids = {s["id"] for s in core.get("suppliers", [])}
    order_ids = {o["id"] for o in core.get("orders", [])}
    checks = [
        ("products.supplierId", core.get("products", []), lambda d: d.get("supplierId") in supplier_ids if d.get("supplierId") else True),
        ("orders.userId", core.get("orders", []), lambda d: not d.get("userId") or d.get("userId") == "guest" or d.get("userId") in user_ids),
        ("returns.orderId", core.get("returns", []), lambda d: d.get("orderId") in order_ids),
        ("publicProfiles.id", comm.get("publicProfiles", []), lambda d: d.get("id") in user_ids),
    ]
    for label, docs, ok in checks:
        bad = [d.get("id") for d in docs if not ok(d)]
        if bad:
            report.warn(f"orphelins {label} : {len(bad)} ({', '.join(str(b)[:12] for b in bad[:5])})")


async def import_docs(session, repo, docs, label, report, transform=None) -> int:
    count = 0
    for doc in docs:
        try:
            data = transform(doc) if transform else doc
            if data is None:
                continue
            await repo.upsert_dict(data, data.get("id") or doc.get("id"))
            count += 1
            if count % 100 == 0:
                await session.commit()
        except Exception as exc:
            await session.rollback()
            report.error(f"{label}/{doc.get('id')} : {str(exc)[:120]}")
    await session.commit()
    report.imported[label] = count
    return count


async def import_core(session, data, report) -> None:
    print("core :")
    await import_docs(session, CourierRepository(session), data["couriers"], "couriers", report)

    users = UserRepository(session)
    stripped = [{k: v for k, v in d.items() if k != "referredBy"} for d in data["users"]]
    await import_docs(session, users, stripped, "users", report)
    for doc in data["users"]:
        if doc.get("referredBy") and doc["referredBy"] != doc["id"]:
            try:
                await users.update_dict(doc["id"], {"referredBy": doc["referredBy"]})
            except Exception as exc:
                await session.rollback()
                report.error(f"users/{doc['id']}.referredBy : {str(exc)[:100]}")
    await session.commit()

    # Sous-collections utilisateurs
    print("core/users sous-collections :")
    db = await get_firestore("core")
    fav_repo, plan_repo = UserFavoriteRepository(session), UserPlanningRepository(session)
    n_addr = n_fav = n_plan = 0
    for user in data["users"]:
        uid = user["id"]
        for doc in await fetch_sub(db, f"users/{uid}/addresses", f"addresses/{uid}", report):
            try:
                obj = await session.get(UserAddress, doc["id"])
                if obj is None:
                    obj = UserAddress(id=doc["id"], user_id=uid)
                    session.add(obj)
                model_apply(obj, doc)
                await session.flush()
                n_addr += 1
            except Exception as exc:
                await session.rollback()
                report.error(f"addresses/{doc.get('id')} : {str(exc)[:100]}")
        await session.commit()
        for doc in await fetch_sub(db, f"users/{uid}/favorites", f"favorites/{uid}", report):
            try:
                await fav_repo.set_favorite(uid, doc["id"], str(doc.get("kind") or "product"))
                n_fav += 1
            except Exception as exc:
                await session.rollback()
                report.error(f"favorites/{doc.get('id')} : {str(exc)[:100]}")
        await session.commit()
        for doc in await fetch_sub(db, f"users/{uid}/plannings", f"plannings/{uid}", report):
            try:
                payload = {k: v for k, v in doc.items() if k != "id"}
                await plan_repo.save_for_user(uid, doc["id"], payload)
                n_plan += 1
            except Exception as exc:
                await session.rollback()
                report.error(f"plannings/{doc.get('id')} : {str(exc)[:100]}")
        await session.commit()
    report.imported["user_addresses"] = n_addr
    report.imported["user_favorites"] = n_fav
    report.imported["user_plannings"] = n_plan

    await import_docs(session, CategoryRepository(session), data["categories"], "categories", report)
    await import_docs(session, SupplierRepository(session), data["suppliers"], "suppliers", report)
    await import_docs(session, ProductRepository(session), data["products"], "products", report)
    await import_docs(session, ProductCostRepository(session), data["productCosts"], "productCosts", report)
    await import_docs(session, BannerRepository(session), data["banners"], "banners", report)
    await import_docs(session, PromoCodeRepository(session), data["promoCodes"], "promoCodes", report)
    await import_docs(session, ReferralCodeRepository(session), data["referralCodes"], "referralCodes", report)
    for doc in data["settings"]:
        await SettingsRepository(session).save_data({k: v for k, v in doc.items() if k != "id"}, doc["id"])
        report.imported["settings"] = report.imported.get("settings", 0) + 1
    await session.commit()

    await import_docs(session, OrderRepository(session), data["orders"], "orders", report)
    await import_docs(session, ReturnRepository(session), data["returns"], "returns", report)
    await import_docs(session, JekoLinkRepository(session), data["jekoLinks"], "jekoLinks", report)
    await import_docs(session, DeliveryCodeRepository(session), data["deliveryCodes"], "deliveryCodes", report)
    await import_docs(session, ParcelLabelRepository(session), data["parcelLabels"], "parcelLabels", report)
    await import_docs(session, WaitlistRepository(session), data["waitlist"], "waitlist", report)
    await import_docs(session, AllowedEmailRepository(session), data["allowedEmails"], "allowedEmails", report)


async def import_live(session, data, report) -> None:
    print("live :")
    await import_docs(session, NotificationRepository(session), data["notifications"], "notifications", report)
    # pushTokens : PK = token
    count = 0
    for doc in data["pushTokens"]:
        try:
            token = str(doc.get("token") or doc["id"])
            obj = await session.get(PushToken, token)
            if obj is None:
                obj = PushToken(token=token)
                session.add(obj)
            model_apply(obj, doc)
            await session.flush()
            count += 1
            if count % 100 == 0:
                await session.commit()
        except Exception as exc:
            await session.rollback()
            report.error(f"pushTokens/{doc.get('id')} : {str(exc)[:100]}")
    await session.commit()
    report.imported["pushTokens"] = count

    await import_docs(session, TicketRepository(session), data["tickets"], "tickets", report)
    db = await get_firestore("live")
    msg_repo = TicketMessageRepository(session)
    n_msg = 0
    for ticket in data["tickets"]:
        for doc in await fetch_sub(db, f"tickets/{ticket['id']}/messages", f"messages/{ticket['id']}", report):
            try:
                payload = dict(doc)
                payload.setdefault("ticketId", ticket["id"])
                await msg_repo.upsert_dict(payload, doc["id"])
                n_msg += 1
            except Exception as exc:
                await session.rollback()
                report.error(f"ticket_messages/{doc.get('id')} : {str(exc)[:100]}")
        await session.commit()
    report.imported["ticket_messages"] = n_msg

    await import_docs(session, AnnouncementRepository(session), data["announcements"], "announcements", report)
    await import_docs(session, CartReminderRepository(session), data["cartReminders"], "cartReminders", report)


async def import_community(session, data, report) -> None:
    print("community :")
    await import_docs(session, PublicProfileRepository(session), data["publicProfiles"], "publicProfiles", report)
    await import_docs(session, RecipeRepository(session), data["recipes"], "recipes", report)

    db = await get_firestore("community")
    like_repo, comment_repo = RecipeLikeRepository(session), RecipeCommentRepository(session)
    n_like = n_comment = 0
    for recipe in data["recipes"]:
        rid = recipe["id"]
        for doc in await fetch_sub(db, f"recipes/{rid}/likes", f"recipe_likes/{rid}", report):
            try:
                await like_repo.upsert_dict({"id": f"{rid}:{doc['id']}", "recipeId": rid, "userId": doc["id"]})
                n_like += 1
            except Exception as exc:
                await session.rollback()
                report.error(f"recipe_likes/{doc.get('id')} : {str(exc)[:100]}")
        await session.commit()
        for doc in await fetch_sub(db, f"recipes/{rid}/comments", f"recipe_comments/{rid}", report):
            try:
                payload = dict(doc)
                payload.setdefault("recipeId", rid)
                await comment_repo.upsert_dict(payload, doc["id"])
                n_comment += 1
            except Exception as exc:
                await session.rollback()
                report.error(f"recipe_comments/{doc.get('id')} : {str(exc)[:100]}")
        await session.commit()
    report.imported["recipe_likes"] = n_like
    report.imported["recipe_comments"] = n_comment

    await import_docs(session, BlogPostRepository(session), data["blogPosts"], "blogPosts", report)
    blog_like, blog_comment = BlogLikeRepository(session), BlogCommentRepository(session)
    n_blike = n_bcomment = 0
    for post in data["blogPosts"]:
        pid = post["id"]
        for doc in await fetch_sub(db, f"blogPosts/{pid}/likes", f"blog_likes/{pid}", report):
            try:
                await blog_like.upsert_dict({"id": f"{pid}:{doc['id']}", "postId": pid, "userId": doc["id"]})
                n_blike += 1
            except Exception as exc:
                await session.rollback()
                report.error(f"blog_likes/{doc.get('id')} : {str(exc)[:100]}")
        await session.commit()
        for doc in await fetch_sub(db, f"blogPosts/{pid}/comments", f"blog_comments/{pid}", report):
            try:
                payload = dict(doc)
                payload.setdefault("postId", pid)
                await blog_comment.upsert_dict(payload, doc["id"])
                n_bcomment += 1
            except Exception as exc:
                await session.rollback()
                report.error(f"blog_comments/{doc.get('id')} : {str(exc)[:100]}")
        await session.commit()
    report.imported["blog_likes"] = n_blike
    report.imported["blog_comments"] = n_bcomment

    await import_docs(session, FollowRepository(session), data["follows"], "follows", report)
    await import_docs(session, ReportRepository(session), data["reports"], "reports", report)
    await import_docs(session, CustomEmojiRepository(session), data["customEmojis"], "customEmojis", report)

    def clean_index(doc):
        payload = dict(doc)
        emb = payload.get("embedding") or payload.get("vector")
        if emb is not None:
            if isinstance(emb, list) and len(emb) == 512 and all(isinstance(x, (int, float)) for x in emb):
                payload["embedding"] = [float(x) for x in emb]
            else:
                payload.pop("embedding", None)
                payload.pop("vector", None)
                report.warn(f"recipeIndex/{doc.get('id')} : embedding inexploitable ignoré")
        return payload

    await import_docs(session, RecipeIndexRepository(session), data["recipeIndex"], "recipeIndex", report, transform=clean_index)


async def verify_counts(session, report: Report) -> None:
    print("vérification des volumes en base :")
    for table in sorted(Base.metadata.tables.values(), key=lambda t: t.name):
        count = await session.scalar(select(func.count()).select_from(table))
        print(f"  {table.name} = {count}")


async def main() -> int:
    parser = argparse.ArgumentParser(description="Migration Firestore → Postgres/Neon")
    parser.add_argument("--apply", action="store_true", help="écrire en base (défaut : audit seul)")
    parser.add_argument("--project", choices=["core", "live", "community", "all"], default="all")
    parser.add_argument("--limit", type=int, default=20000)
    args = parser.parse_args()

    projects = ["core", "live", "community"] if args.project == "all" else [args.project]
    report = Report()
    fetched: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for project in projects:
        print(f"lecture Firestore [{project}]…")
        fetched[project] = await fetch_project(project, PROJECTS[project], args.limit, report)

    orphan_checks(fetched.get("core", {}), fetched.get("community", {}), report)

    print("\nvolumes lus :")
    for label, count in sorted(report.fetched.items()):
        print(f"  {label} = {count}")

    if not args.apply:
        print(f"\ndry-run terminé : {len(report.warnings)} avertissement(s), {len(report.errors)} erreur(s).")
        print("Relancer avec --apply pour importer.")
        return 1 if report.errors and args.project != "all" else 0

    settings = get_settings()
    raw_url = settings.database_url or settings.direct_url
    engine = create_async_engine(normalize_async_url(raw_url), connect_args=asyncpg_connect_args(raw_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            if "core" in fetched:
                await import_core(session, fetched["core"], report)
            if "live" in fetched:
                await import_live(session, fetched["live"], report)
            if "community" in fetched:
                await import_community(session, fetched["community"], report)
            await verify_counts(session, report)
    finally:
        await engine.dispose()

    print("\nimporté :")
    for label, count in sorted(report.imported.items()):
        print(f"  {label} = {count}")
    print(f"\n{len(report.warnings)} avertissement(s), {len(report.errors)} erreur(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
