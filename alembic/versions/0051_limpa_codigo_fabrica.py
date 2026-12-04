"""Limpa a pontuação solta no código de fábrica (".53200…", ":53200…") vinda do Onix

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-04 12:00:00

Só dados (sem mudança de tabela). Mesma regra de app.integrations.onix.mapping.clean_code.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0051'
down_revision: Union[str, Sequence[str], None] = '0050'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_JUNK = " .:;,-_/*'\"`"


def upgrade() -> None:
    bind = op.get_bind()
    table = sa.table("product_extras", sa.column("id", sa.Integer), sa.column("onix_factory_code", sa.String),
                     sa.column("supplier_code", sa.String))
    rows = bind.execute(sa.select(table.c.id, table.c.onix_factory_code, table.c.supplier_code)).all()
    for row_id, factory, supplier in rows:
        changes = {}
        for name, value in (("onix_factory_code", factory), ("supplier_code", supplier)):
            if value and value.strip(_JUNK) != value:
                changes[name] = value.strip(_JUNK) or None
        if changes:
            bind.execute(table.update().where(table.c.id == row_id).values(**changes))


def downgrade() -> None:
    """Nada a desfazer: a pontuação removida não tinha significado."""
