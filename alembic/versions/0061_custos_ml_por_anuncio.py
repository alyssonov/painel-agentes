"""Custos reais do Mercado Livre por anúncio: tarifa de venda e frete pago pela loja

Revision ID: 0061
Revises: 0060
Create Date: 2026-12-09

Para anúncios sem venda recente, a Correção de preço estimava a taxa e deixava o frete de fora.
Agora a sincronização guarda a tarifa (Custos por vender) e o frete (shipping_options/free) de cada anúncio.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0061'
down_revision: Union[str, Sequence[str], None] = '0060'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('price_references') as batch:
        batch.add_column(sa.Column('fee_pct', sa.Float(), nullable=True))
        batch.add_column(sa.Column('fee_fixed_cents', sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column('ship_cost_cents', sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column('costs_price_cents', sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column('costs_checked_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('price_references') as batch:
        for name in ('costs_checked_at', 'costs_price_cents', 'ship_cost_cents', 'fee_fixed_cents', 'fee_pct'):
            batch.drop_column(name)
