"""Single-tenant baseline: create the full current schema (2026-11 reset).

The 22 legacy migrations (0001-0022) are collapsed into this one baseline.
Reasons:

- 2026-11 removed the multi-tenant design wholesale: business tables no
  longer carry ``organization_id``, ``t_organization`` is gone, and the old
  chain (RLS policies, org columns, org-scoped seeds) could no longer
  produce a schema matching ``kf_agent.models``.
- The chain was broken in practice long before that: 0004 imported the
  since-deleted ``kf_agent.tenant.rls`` module, and no real database was
  ever managed by alembic (they were built by ``Base.metadata.create_all``).

``upgrade()`` runs ``Base.metadata.create_all(checkfirst=True)`` — the same
mechanism the old 0002/0003 fallback migrations, the pytest conftest and
``scripts/bootstrap_admin.py`` rely on — so a fresh database gets the exact
schema implied by the current models, and re-running is a no-op for tables
that already exist.

Existing databases created outside alembic can adopt management afterwards
with ``alembic stamp head`` (``scripts/bootstrap_admin.py`` brings an empty
database to that state, plus seed data).

``downgrade()`` drops **everything**: it only makes sense on a scratch
database, never on one holding data.
"""

from __future__ import annotations

from alembic import op
from kf_agent.models import Base

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    # checkfirst=True: only creates missing tables, leaves existing untouched.
    Base.metadata.create_all(bind=bind, checkfirst=True)


def downgrade() -> None:
    """Drop all tables. Destructive — for scratch databases only."""
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind)
