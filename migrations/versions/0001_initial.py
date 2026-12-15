"""Schéma initial PostgreSQL (migration Firestore → Neon).

Crée l'extension pgvector puis toutes les tables des modèles SQLAlchemy.
Les migrations suivantes seront autogénérées (`alembic revision --autogenerate`).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from app.models import *  # noqa: F403,F401  (peuple Base.metadata)
from app.models import Base
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_initial"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind, checkfirst=True)
    op.execute("DROP EXTENSION IF EXISTS vector")
    # postgresql est importé pour les migrations autogénérées futures.
    _ = (sa, postgresql)
