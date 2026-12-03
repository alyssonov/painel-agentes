"""Estado (UF) de entrega do pedido, para "Vendas por estado"

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-04 15:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0044'
down_revision: Union[str, Sequence[str], None] = '0043'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('orders', schema=None) as batch_op:
        batch_op.add_column(sa.Column('state_uf', sa.String(length=2), nullable=True))
        batch_op.create_index(batch_op.f('ix_orders_state_uf'), ['state_uf'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('orders', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_orders_state_uf'))
        batch_op.drop_column('state_uf')
