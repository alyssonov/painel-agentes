"""Devoluções da Shopee na tabela de reclamações (valor, itens e motivo mais longo)

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-04 14:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0043'
down_revision: Union[str, Sequence[str], None] = '0042'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('claims', schema=None) as batch_op:
        batch_op.alter_column('reason_id', existing_type=sa.String(length=20), type_=sa.String(length=40),
                              existing_nullable=True)
        batch_op.add_column(sa.Column('refund_cents', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('items', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('claims', schema=None) as batch_op:
        batch_op.drop_column('items')
        batch_op.drop_column('refund_cents')
        batch_op.alter_column('reason_id', existing_type=sa.String(length=40), type_=sa.String(length=20),
                              existing_nullable=True)
