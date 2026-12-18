"""Situação do prazo de despacho informada pelo Mercado Livre (pedido do dono, 18/12/2026)

Revision ID: 0065
Revises: 0064
Create Date: 2026-12-18

Coleta com janela 12h–14h aparecia como atrasada às 12h: o painel passa a guardar o "status" do SLA
(on_time / delayed) e só chama de atrasado quando o Mercado Livre também diz.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0065'
down_revision: Union[str, Sequence[str], None] = '0064'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('shipments') as batch_op:
        batch_op.add_column(sa.Column('sla_status', sa.String(length=20), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('shipments') as batch_op:
        batch_op.drop_column('sla_status')
