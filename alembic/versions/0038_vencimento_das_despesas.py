"""Dia de vencimento das despesas (para o caixa previsto)

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-01 20:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0038'
down_revision: Union[str, Sequence[str], None] = '0037'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('expenses') as batch_op:
        batch_op.add_column(sa.Column('due_day', sa.Integer(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('expenses') as batch_op:
        batch_op.drop_column('due_day')
