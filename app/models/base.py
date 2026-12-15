"""Base déclarative et sérialisation dict <-> modèle.

Stratégie de migration depuis Firestore :
- les identifiants existants restent des `text` (liens, `shortId`, UID Firebase) ;
- les champs requêtés/filtrés deviennent de vraies colonnes ;
- les structures variables (`items`, `sizes`, `meta`, historiques…) restent en JSONB ;
- tout champ inconnu est conservé dans `extra` (JSONB) pour ne rien perdre
  pendant la migration, puis reclassé au fil des phases.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import DateTime, Numeric
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.sql import func


class Base(DeclarativeBase):
    pass


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat() if value.tzinfo else value.replace(tzinfo=UTC).isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _to_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)):
        stamp = float(value)
        if stamp > 1e12:  # millisecondes
            stamp /= 1000
        return datetime.fromtimestamp(stamp, tz=UTC)
    if isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    if isinstance(value, dict) and "toMillis" in value:
        return _to_datetime(value["toMillis"])
    return None


def _convert(column: Any, value: Any) -> Any:
    if value is None:
        return None
    if isinstance(column.type, DateTime):
        return _to_datetime(value)
    if isinstance(column.type, Numeric):
        try:
            return Decimal(str(value))
        except Exception:
            return value
    type_name = type(column.type).__name__
    if type_name in ("Integer", "BigInteger", "SmallInteger"):
        try:
            return int(float(value))  # accepte "12" et 12.0
        except (TypeError, ValueError):
            return value
    if type_name == "Float":
        try:
            return float(value)
        except (TypeError, ValueError):
            return value
    if type_name == "Boolean":
        return value is True
    if isinstance(column.type, JSONB):
        return _jsonable(value)
    if type_name in ("String", "Text", "VARCHAR", "TEXT"):
        return str(value)
    return value


def model_to_dict(obj: Any) -> dict[str, Any]:
    """Modèle → dict au format historique (clés camelCase, `extra` fusionné)."""
    out: dict[str, Any] = {}
    extra = getattr(obj, "extra", None)
    if isinstance(extra, dict):
        out.update(_jsonable(extra))
    field_map: dict[str, str] = getattr(obj.__class__, "_field_map", {})
    always: set[str] = set(getattr(obj.__class__, "_always_include", ()))
    for camel, attr in field_map.items():
        if attr == "embedding":
            continue  # vecteur interne : jamais exposé dans les dicts API
        value = getattr(obj, attr, None)
        if value is None and attr not in always:
            continue
        out[camel] = _jsonable(value)
    doc_id = getattr(obj, "id", None)
    if doc_id is not None:
        out["id"] = doc_id
    return out


def model_apply(obj: Any, data: dict[str, Any]) -> Any:
    """Dict camelCase → modèle. Les clés inconnues partent dans `extra`."""
    field_map: dict[str, str] = getattr(obj.__class__, "_field_map", {})
    extra: dict[str, Any] = {}
    current_extra = getattr(obj, "extra", None)
    if isinstance(current_extra, dict):
        extra.update(current_extra)
    columns = obj.__table__.columns  # type: ignore[attr-defined]
    for key, value in data.items():
        if key == "id":
            continue
        attr = field_map.get(key)
        if attr is None or attr not in columns:
            if hasattr(obj, "extra"):
                extra[key] = _jsonable(value)
            continue
        setattr(obj, attr, _convert(columns[attr], value))
    if hasattr(obj, "extra"):
        obj.extra = extra
    return obj


def jsonb_list() -> Any:
    return mapped_column(JSONB, default=list, nullable=False)


def jsonb_dict() -> Any:
    return mapped_column(JSONB, default=dict, nullable=False)


class TimestampMixin:
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=True
    )
    # Pas d'`onupdate` ORM : il expire l'attribut après flush (MissingGreenlet
    # en async). Les repositories appellent `touch()` explicitement.
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=True
    )


def touch(obj: Any) -> None:
    if hasattr(obj, "updated_at"):
        obj.updated_at = datetime.now(UTC)
