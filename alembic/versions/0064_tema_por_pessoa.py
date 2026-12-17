"""Tema de cores escolhido por cada pessoa (pedido do dono, 17/12/2026)

Revision ID: 0064
Revises: 0063
Create Date: 2026-12-17

Vazio = Azul-noite (o padrão).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0064'
down_revision: Union[str, Sequence[str], None] = '0063'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('users') as batch_op:
        batch_op.add_column(sa.Column('theme', sa.String(length=20), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('users') as batch_op:
        batch_op.drop_column('theme')
