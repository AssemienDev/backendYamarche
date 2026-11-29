"""Portage de src/lib/slots.js."""

from __future__ import annotations

from datetime import date, datetime, timedelta

DEFAULT_SLOTS = ["08:00-12:00", "12:00-14:00", "14:00-16:00", "16:00-18:00", "18:00-20:00"]
DEFAULT_LEAD_MINUTES = 60
DEFAULT_SLOT_DAYS = 3
DEFAULT_MIN_DAYS_AHEAD = 2
SLOT_FORMAT = None


def _slot_format_ok(slot_id: str) -> bool:
    import re

    return bool(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d", slot_id))


def iso_date(d: datetime | date) -> str:
    return d.strftime("%Y-%m-%d")


def _hh_to_label(hhmm: str) -> str:
    h, m = hhmm.split(":")
    h = int(h)
    if m == "00":
        return f"{h}h"
    return f"{h}h{m}"


def slot_range_label(slot_id: str) -> str:
    a, b = slot_id.split("-")
    return f"{_hh_to_label(a)} – {_hh_to_label(b)}"


_JOURS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]
_MOIS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def _label_day(day: datetime, index: int) -> str:
    if index == 0:
        return "Aujourd'hui"
    if index == 1:
        return "Demain"
    return f"{_JOURS[day.weekday()]} {day.day} {_MOIS[day.month - 1]}"


def build_slot_options(slots=None, now=None, days=None, lead_minutes=None, min_days_ahead=None):
    now = now or datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    slot_list = [s for s in (slots or DEFAULT_SLOTS) if _slot_format_ok(s)]
    if not slot_list:
        slot_list = DEFAULT_SLOTS
    n_days = days if days is not None else DEFAULT_SLOT_DAYS
    lead = (lead_minutes if lead_minutes is not None else DEFAULT_LEAD_MINUTES) * 60 * 1000
    min_days = DEFAULT_MIN_DAYS_AHEAD if min_days_ahead is None else min_days_ahead
    try:
        first = min(30, max(0, int(min_days)))
    except (TypeError, ValueError):
        first = DEFAULT_MIN_DAYS_AHEAD

    out = []
    for k in range(n_days):
        i = first + k
        day = today + timedelta(days=i)
        slots_out = []
        for sid in slot_list:
            a, b = sid.split("-")
            ah, am = [int(x) for x in a.split(":")]
            bh, bm = [int(x) for x in b.split(":")]
            start_at = day.replace(hour=ah, minute=am).timestamp() * 1000
            end_at = day.replace(hour=bh, minute=bm).timestamp() * 1000
            slots_out.append(
                {
                    "id": sid,
                    "label": slot_range_label(sid),
                    "start": a,
                    "end": b,
                    "startAt": int(start_at),
                    "endAt": int(end_at),
                    "available": int(start_at) - int(now.timestamp() * 1000) >= lead,
                }
            )
        out.append(
            {
                "date": iso_date(day),
                "label": _label_day(day, i),
                "slots": slots_out,
            }
        )
    return out


def to_order_slot(date_str, slot):
    return {
        "date": date_str,
        "id": slot["id"],
        "start": slot["start"],
        "end": slot["end"],
        "startAt": slot["startAt"],
        "endAt": slot["endAt"],
    }


def format_order_slot(slot, now=None):
    now = now or datetime.now()
    today = iso_date(now)
    tomorrow = iso_date(now + timedelta(days=1))
    if slot.get("date") == today:
        day = "Aujourd'hui"
    elif slot.get("date") == tomorrow:
        day = "Demain"
    else:
        try:
            d = datetime.strptime(slot["date"], "%Y-%m-%d")
            day = d.strftime("%a. %d %b").replace(".", "")
        except ValueError:
            day = slot["date"]
    return f"{day} · {slot_range_label(slot['id'])}"