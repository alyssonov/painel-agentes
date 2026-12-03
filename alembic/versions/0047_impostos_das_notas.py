"""Impostos destacados nas notas fiscais (estado de destino, ICMS, DIFAL, PIS/Cofins), para "Imposto por estado"

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-03 20:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0047'
down_revision: Union[str, Sequence[str], None] = '0046'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('invoices', schema=None) as batch_op:
        batch_op.add_column(sa.Column('dest_uf', sa.String(length=2), nullable=True))
        batch_op.add_column(sa.Column('icms_cents', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('difal_cents', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('pis_cofins_cents', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('taxes_read_at', sa.DateTime(), nullable=True))
        batch_op.create_index(batch_op.f('ix_invoices_dest_uf'), ['dest_uf'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('invoices', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_invoices_dest_uf'))
        batch_op.drop_column('taxes_read_at')
        batch_op.drop_column('pis_cofins_cents')
        batch_op.drop_column('difal_cents')
        batch_op.drop_column('icms_cents')
        batch_op.drop_column('dest_uf')
