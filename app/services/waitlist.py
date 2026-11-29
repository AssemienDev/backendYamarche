"""Portage de api/_lib/waitlist.js et de api/fournisseur.js (formulaire fournisseur)."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.errors import AppError
from app.core.firestore_rest import get_firestore
from app.core.security import has_module_access

STAFF_ROLES = ("vendeur", "admin")
CHANNELS = ["email", "sms", "whatsapp"]
MAX_BATCH = 15
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
PHONE_RE = re.compile(r"^\+\d{8,15}$")


def one_line(value, max_len: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.replace("\x00", " ").split())[:max_len].strip()


def multi_line(value, max_len: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:max_len]


def esc(s) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def email_key(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:32]


def normalize_phone(raw) -> str:
    p = re.sub(r"[\s().-]", "", str(raw or ""))
    if p.startswith("00"):
        p = "+" + p[2:]
    if not p.startswith("+"):
        p = "+225" + p
    return p if PHONE_RE.fullmatch(p) else ""


def site_url() -> str:
    return (os.environ.get("SITE_URL") or "https://www.yamarche.com").rstrip("/")


def signup_link(email: str) -> str:
    return f"{site_url()}/?inscription=1&email={__import__('urllib.parse', fromlist=['quote']).quote(email)}"


def first_name(name) -> str:
    return one_line(name, 100).split(" ")[0] if name else ""


async def _firestore(sa, method, path, fields=None, mask=None, create_only=False):
    # Compat : on utilise get_firestore
    db = await get_firestore("core")
    if method == "GET":
        return await db.get_document(path)
    if method == "DELETE":
        await db.delete_document(path)
        return None
    # PATCH/POST/CREATE
    if fields is None:
        fields = {}
    if create_only:
        # create if not exists: try create via transaction
        async def work(tx):
            existing = await tx.get(path)
            if existing is not None:
                raise AppError(409, "exists", "DUPLICATE")
            tx.create(path, fields)
            return True
        with contextlib.suppress(AppError):
            await db.run_transaction(work)
        return None
    # update
    async def _update(tx):
        tx.update(path, fields)

    await db.run_transaction(_update)
    return None


async def require_staff(request) -> str | None:

    auth_header = request.headers.get("authorization") if hasattr(request, "headers") else None
    token = None
    if auth_header and auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    from app.core.firebase_auth import verify_id_token

    user = await verify_id_token(token)
    if not user or not user.email:
        return None
    from app.core.firestore_rest import get_firestore

    db = await get_firestore("core")
    profile = await db.get_document(f"users/{user.uid}")
    if not profile or profile.get("role") not in STAFF_ROLES or (profile.get("status") and profile.get("status") != "active"):
        return None
    if not has_module_access(profile, ["attente"]):
        return None
    return user.uid


async def join(req, body, sa) -> dict[str, Any]:
    # honeypot
    if isinstance(body.get("website"), str) and body["website"].strip():
        return {"ok": True}
    # rate limit by IP handled by caller or here? We'll handle in endpoint.
    email = one_line(body.get("email"), 120).lower()
    name = one_line(body.get("name"), 100)
    phone = normalize_phone(one_line(body.get("phone"), 25))
    profession = one_line(body.get("profession"), 120)
    channel_raw = body.get("channel")
    channel: str = str(channel_raw) if channel_raw in CHANNELS else ""
    if not EMAIL_RE.fullmatch(email):
        raise AppError(400, "Adresse e-mail invalide.", "INVALID")
    if len(name) < 2:
        raise AppError(400, "Indiquez votre nom.", "INVALID")
    if not phone:
        raise AppError(400, "Numéro de téléphone invalide.", "INVALID")
    if len(profession) < 2:
        raise AppError(400, "Indiquez votre profession.", "INVALID")
    if not channel:
        raise AppError(400, "Choisissez comment vous souhaitez recevoir la réponse.", "INVALID")

    answers: dict[str, Any] = {}
    raw = body.get("answers")
    if isinstance(raw, dict) and not isinstance(raw, list):
        for k, v in list(raw.items())[:40]:
            if not re.fullmatch(r"[a-zA-Z0-9_]{1,40}", str(k)):
                continue
            if isinstance(v, list):
                answers[k] = [one_line(x, 120) for x in v[:10] if one_line(x, 120)]
            elif isinstance(v, str):
                t = multi_line(v, 2000)
                if t:
                    answers[k] = t

    wid = email_key(email)
    doc = {
        "email": email,
        "name": name,
        "phone": phone,
        "profession": profession,
        "channel": channel,
        "answers": answers,
        "status": "pending",
        "createdAt": datetime.now(UTC),
    }
    db = await get_firestore("core")
    # create if not exists
    existing = await db.get_document(f"waitlist/{wid}")
    if existing is None:

        async def _create(tx):
            tx.create(f"waitlist/{wid}", doc)

        await db.run_transaction(_create)
    else:
        return {"ok": True, "already": True}
    return {"ok": True}


async def check(body) -> dict[str, Any]:
    email = one_line(body.get("email"), 120).lower()
    if not EMAIL_RE.fullmatch(email):
        raise AppError(400, "Adresse e-mail invalide.", "INVALID")
    wid = email_key(email)
    db = await get_firestore("core")
    allowed = await db.get_document(f"allowedEmails/{wid}")
    requested = await db.get_document(f"waitlist/{wid}")
    return {"allowed": allowed is not None, "requested": requested is not None}


async def claim(request) -> dict[str, Any]:
    from app.core.firebase_auth import verify_id_token

    token = None
    auth_header = request.headers.get("authorization") if hasattr(request, "headers") else None
    if auth_header and auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    caller = await verify_id_token(token)
    if not caller or not caller.email:
        raise AppError(401, "Connexion requise.", "AUTH")
    wid = email_key(caller.email)
    db = await get_firestore("core")
    allowed = await db.get_document(f"allowedEmails/{wid}")
    profile = await db.get_document(f"users/{caller.uid}")
    if not allowed or not profile:
        return {"opened": False}
    if profile.get("status") == "suspended":
        return {"opened": False}
    if allowed.get("claimedBy") and allowed.get("claimedBy") != caller.uid:
        return {"opened": False}
    if profile.get("whitelisted") is True:
        return {"opened": True}
    async def _upd_user(tx):
        tx.update(f"users/{caller.uid}", {
            "whitelisted": True,
            "whitelistedAt": datetime.now(UTC),
            "whitelistedBy": "waitlist",
        })

    async def _upd_allowed(tx):
        tx.update(f"allowedEmails/{wid}", {
            "claimedBy": caller.uid,
            "claimedAt": datetime.now(UTC),
        })

    async def _upd_waitlist(tx):
        tx.update(f"waitlist/{wid}", {
            "status": "joined",
            "joinedAt": datetime.now(UTC),
        })

    await db.run_transaction(_upd_user)
    await db.run_transaction(_upd_allowed)
    await db.run_transaction(_upd_waitlist)
    return {"opened": True}


async def approve(ids, staff_uid) -> list[dict[str, Any]]:
    results = []
    db = await get_firestore("core")
    for wid in ids:
        entry = await db.get_document(f"waitlist/{wid}")
        if not entry:
            results.append({"id": wid, "error": "Demande introuvable."})
            continue
        now = datetime.now(UTC)

        async def create_allowed(tx, wid=wid, entry=entry, now=now, staff_uid=staff_uid):
            tx.create(f"allowedEmails/{wid}", {
                "email": entry.get("email"),
                "approvedAt": now,
                "approvedBy": staff_uid,
            })

        async def update_waitlist(tx, wid=wid, now=now, staff_uid=staff_uid):
            tx.update(f"waitlist/{wid}", {
                "status": "approved",
                "approvedAt": now,
                "approvedBy": staff_uid,
            })

        await db.run_transaction(create_allowed)
        await db.run_transaction(update_waitlist)
        results.append(await notify_entry(entry, wid))
    return results


async def renotify(ids) -> list[dict[str, Any]]:
    results = []
    db = await get_firestore("core")
    for wid in ids:
        entry = await db.get_document(f"waitlist/{wid}")
        if not entry or entry.get("status") == "pending":
            results.append({"id": wid, "error": "Demande non autorisée."})
            continue
        results.append(await notify_entry(entry, wid))
    return results


async def revoke(ids) -> None:
    db = await get_firestore("core")
    for wid in ids:
        await db.delete_document(f"allowedEmails/{wid}")

        async def reset_status(tx, wid=wid):
            tx.update(f"waitlist/{wid}", {"status": "pending"})

        await db.run_transaction(reset_status)


async def notify_entry(entry, wid) -> dict[str, Any]:
    msg = _message_text(entry)
    channel_raw = entry.get("channel")
    channel: str = str(channel_raw) if channel_raw in CHANNELS else "email"
    phone = entry.get("phone") or ""
    email_result = await _send_email(entry, msg)
    extra = None
    if channel == "sms":
        extra = await _send_sms(phone, msg["short"])
    elif channel == "whatsapp":
        extra = await _send_whatsapp(phone, msg)
    update = {
        "notifyEmail": email_result.get("status"),
        "notifyChannel": channel,
        "notifyChannelStatus": extra.get("status") if extra else "none",
        "notifyError": " · ".join(x for x in [email_result.get("error"), (extra or {}).get("error")] if x)[:300],
        "notifiedAt": datetime.now(UTC),
    }
    db = await get_firestore("core")

    async def _upd(tx):
        tx.update(f"waitlist/{wid}", update)

    await db.run_transaction(_upd)
    result = {"id": wid, "email": entry.get("email"), **update}
    result.pop("notifiedAt", None)
    return result


def _message_text(entry) -> dict[str, Any]:
    name = first_name(entry.get("name"))
    link = signup_link(entry.get("email", ""))
    return {
        "subject": "Votre accès à Yâmarché est ouvert 🎉",
        "short": f"Bonjour{(' ' + name) if name else ''}, bonne nouvelle : vous faites partie des personnes sélectionnées pour accéder à Yâmarché ! Créez votre compte avec l'adresse {entry.get('email')} ici : {link}",
        "link": link,
        "name": name,
    }


async def _send_email(entry, msg) -> dict[str, str]:
    api_key = os.environ.get("RESEND_API_KEY")
    if not api_key:
        return {"status": "failed", "error": "RESEND_API_KEY manquant"}
    html = (
        '<div style="font-family:Arial,sans-serif;font-size:15px;color:#1c1c1c;max-width:520px">'
        '<h2 style="color:#E77E23;margin:0 0 12px">Votre accès à Yâmarché est ouvert 🎉</h2>'
        f'<p>Bonjour{(" " + esc(msg["name"])) if msg["name"] else ""},</p>'
        "<p>Merci de vous être inscrit(e) sur notre liste d'attente : vous faites partie des personnes sélectionnées pour accéder à Yâmarché.</p>"
        f'<p>Pour créer votre compte, utilisez <strong>exactement cette adresse e-mail</strong> : <strong>{esc(entry.get("email"))}</strong></p>'
        f'<p style="margin:24px 0"><a href="{esc(msg["link"])}" style="background:#E77E23;color:#fff;text-decoration:none;padding:12px 22px;border-radius:12px;font-weight:bold">Créer mon compte</a></p>'
        f'<p style="color:#666;font-size:13px">Si le bouton ne fonctionne pas, copiez ce lien dans votre navigateur :<br>{esc(msg["link"])}</p>'
        "</div>"
    )
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "from": os.environ.get("WAITLIST_MAIL_FROM") or os.environ.get("SUPPLIER_MAIL_FROM") or "Yâmarché <noreply@yamarche.com>",
                    "to": [entry.get("email")],
                    "subject": msg["subject"],
                    "text": msg["short"],
                    "html": html,
                },
            )
        if not response.is_success:
            return {"status": "failed", "error": f"E-mail refusé (HTTP {response.status_code})"}
        return {"status": "sent"}
    except Exception as e:
        return {"status": "failed", "error": "E-mail : " + (str(e) or "erreur réseau")}


async def _send_sms(phone: str, text: str) -> dict[str, str]:
    sid = os.environ.get("TWILIO_ACCOUNT_SID")
    token = os.environ.get("TWILIO_AUTH_TOKEN")
    from_number = os.environ.get("TWILIO_SMS_FROM")
    if not sid or not token or not from_number:
        return {"status": "manual"}
    if not phone:
        return {"status": "failed", "error": "Téléphone manquant"}
    return await _twilio({"To": phone, "From": from_number, "Body": text}, sid, token)


async def _send_whatsapp(phone: str, msg: dict[str, Any]) -> dict[str, str]:
    sid = os.environ.get("TWILIO_ACCOUNT_SID")
    token = os.environ.get("TWILIO_AUTH_TOKEN")
    from_number = os.environ.get("TWILIO_WHATSAPP_FROM")
    if not sid or not token or not from_number:
        return {"status": "manual"}
    if not phone:
        return {"status": "failed", "error": "Téléphone manquant"}
    params = {"To": f"whatsapp:{phone}", "From": f"whatsapp:{from_number}"}
    content_sid = os.environ.get("TWILIO_WHATSAPP_CONTENT_SID")
    if content_sid:
        params["ContentSid"] = content_sid
        params["ContentVariables"] = json.dumps({"1": msg.get("name") or "", "2": msg.get("link")})
    else:
        params["Body"] = msg["short"]
    return await _twilio(params, sid, token)


async def _twilio(params: dict[str, str], sid: str, token: str) -> dict[str, str]:
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
                headers={
                    "Authorization": "Basic " + base64.b64encode(f"{sid}:{token}".encode()).decode(),
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data=params,
            )
        if not response.is_success:
            data = {}
            try:
                data = response.json()
            except Exception:
                data = {}
            return {"status": "failed", "error": f"Twilio : {data.get('message') or f'HTTP {response.status_code}'}"[:160]}
        return {"status": "sent"}
    except Exception as e:
        return {"status": "failed", "error": f"Twilio : {str(e) or 'erreur réseau'}"[:160]}


# ---- Fournisseur (formulaire landing) ----

PRODUCTS = ["Légumes", "Tubercules", "Fruits", "Viande et volaille", "Épicerie", "Autres"]
VISITS = ["Oui", "Sur rendez-vous", "Non"]
AVAILABILITY = ["Oui, toute l'année", "Selon la saison", "Non"]


def _one_line_supplier(v, max_len: int) -> str:
    if not isinstance(v, str):
        return ""
    return " ".join(v.replace("\x00", " ").split())[:max_len].strip()


def _multi_line_supplier(v, max_len: int) -> str:
    if not isinstance(v, str):
        return ""
    return v.strip()[:max_len]


async def handle_supplier_form(body: dict[str, Any]) -> dict[str, Any]:
    # honeypot
    if isinstance(body.get("website"), str) and body["website"].strip():
        return {"ok": True}
    name = _one_line_supplier(body.get("name"), 100)
    company = _one_line_supplier(body.get("company"), 120)
    phone = _one_line_supplier(body.get("phone"), 25)
    email = _one_line_supplier(body.get("email"), 120)
    zone = _one_line_supplier(body.get("zone") or body.get("city"), 100)
    visits = body.get("visits") if body.get("visits") in VISITS else ""
    availability = body.get("availability") if body.get("availability") in AVAILABILITY else ""
    quantity = _one_line_supplier(body.get("quantity"), 160)
    prices = _one_line_supplier(body.get("prices"), 160)
    quality = _multi_line_supplier(body.get("quality"), 1000)
    delivery = _multi_line_supplier(body.get("delivery"), 1000)
    conditions = _multi_line_supplier(body.get("conditions"), 1000)
    products = []
    if isinstance(body.get("products"), list):
        products = list({p for p in body["products"] if p in PRODUCTS})
    place = _one_line_supplier(body.get("place"), 160)
    lat = body.get("lat")
    lng = body.get("lng")
    has_pos = (
        lat is not None
        and lng is not None
        and isinstance(lat, (int, float))
        and isinstance(lng, (int, float))
        and abs(lat) <= 90
        and abs(lng) <= 180
    )
    position = {"lat": round(float(lat or 0), 6), "lng": round(float(lng or 0), 6)} if has_pos else None

    if len(name) < 2:
        raise AppError(400, "Indiquez votre nom.", "INVALID")
    if not re.fullmatch(r"^\+?[\d\s().-]{8,22}$", phone):
        raise AppError(400, "Numéro de téléphone invalide.", "INVALID")
    if len(zone) < 2:
        raise AppError(400, "Indiquez votre zone de production.", "INVALID")
    if not position:
        raise AppError(400, "Placez votre localisation exacte sur la carte.", "INVALID")
    if not products:
        raise AppError(400, "Choisissez au moins un type de produit.", "INVALID")
    if email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise AppError(400, "Adresse e-mail invalide.", "INVALID")

    sheet_url = os.environ.get("GOOGLE_SHEET_WEBHOOK_URL")
    api_key = os.environ.get("RESEND_API_KEY")
    if not sheet_url and not api_key:
        raise AppError(500, "L'envoi n'est pas encore configuré. Contactez-nous directement à contact@yamarche.com.", "NOT_CONFIGURED")

    lead = {
        "name": name,
        "company": company,
        "phone": phone,
        "email": email,
        "zone": zone,
        "visits": visits,
        "products": products,
        "quantity": quantity,
        "prices": prices,
        "availability": availability,
        "quality": quality,
        "delivery": delivery,
        "conditions": conditions,
        "place": place,
        "lat": position["lat"] if position else "",
        "lng": position["lng"] if position else "",
        "mapUrl": f"https://www.google.com/maps?q={position['lat']},{position['lng']}" if position else "",
    }

    results = []
    if sheet_url:
        results.append(await _save_to_sheet(sheet_url, lead))
    if api_key:
        results.append(await _send_supplier_mail(api_key, lead))

    if not any(results):
        raise AppError(502, "L'envoi a échoué. Réessayez dans un instant ou écrivez-nous à contact@yamarche.com.", "UPSTREAM_ERROR")
    return {"ok": True}


async def _save_to_sheet(url: str, lead: dict[str, Any]) -> bool:
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                url,
                headers={"Content-Type": "application/json"},
                json={"secret": os.environ.get("GOOGLE_SHEET_SECRET") or "", "date": datetime.now(UTC).isoformat(), **lead, "products": ", ".join(lead["products"])},
                follow_redirects=True,
            )
        data = {}
        try:
            data = response.json()
        except Exception:
            data = {}
        return not (not response.is_success or not data.get("ok"))
    except Exception:
        return False


async def _send_supplier_mail(api_key: str, lead: dict[str, Any]) -> bool:
    rows = [
        ("Nom", lead["name"]),
        ("Entreprise / Coopérative / Exploitation", lead["company"] or "-"),
        ("Téléphone", lead["phone"]),
        ("E-mail", lead["email"] or "-"),
        ("Zone de production", lead["zone"]),
        ("Localisation exacte", lead["place"] or ("Repère placé" if lead["mapUrl"] else "-")),
        ("Lien carte", lead["mapUrl"] or "-"),
        ("Visites autorisées", lead["visits"] or "-"),
        ("Produits", ", ".join(lead["products"])),
        ("Quantité par semaine", lead["quantity"] or "-"),
        ("Intervalle de prix", lead["prices"] or "-"),
        ("Disponibilité régulière", lead["availability"] or "-"),
        ("Qualité et fraîcheur", lead["quality"] or "-"),
        ("Mode de livraison", lead["delivery"] or "-"),
        ("Conditions", lead["conditions"] or "-"),
    ]
    text = "\n".join(f"{k} : {v}" for k, v in rows)
    html = (
        '<div style="font-family:Arial,sans-serif;font-size:15px;color:#1c1c1c">'
        '<h2 style="color:#E77E23;margin:0 0 12px">Nouvelle demande fournisseur</h2>'
        '<table style="border-collapse:collapse">'
        + "".join(f'<tr><td style="padding:4px 14px 4px 0;color:#666;vertical-align:top">{esc(k)}</td><td style="padding:4px 0;white-space:pre-wrap"><strong>{esc(v)}</strong></td></tr>' for k, v in rows)
        + "</table></div>"
    )
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "from": os.environ.get("SUPPLIER_MAIL_FROM") or "Yâmarché <noreply@yamarche.com>",
                    "to": [os.environ.get("SUPPLIER_MAIL_TO") or "contact@yamarche.com"],
                    "reply_to": lead["email"] or None,
                    "subject": f"Nouvelle demande fournisseur : {lead['name']} ({lead['zone']})",
                    "text": text,
                    "html": html,
                },
            )
        return response.is_success
    except Exception:
        return False