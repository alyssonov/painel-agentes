"""Vendas do ano lidas direto do Mercado Livre e da Shopee (Relatório do ano)

Revision ID: 0062
Revises: 0061
Create Date: 2026-12-16

O Olist não tem o ano inteiro de pedidos: o Relatório do ano lê as vendas nos marketplaces
(só leitura) e guarda uma linha por pedido em year_sales.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0062'
down_revision: Union[str, Sequence[str], None] = '0061'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('year_sales',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('channel', sa.String(length=20), nullable=False),
    sa.Column('order_ref', sa.String(length=64), nullable=False),
    sa.Column('pack_ref', sa.String(length=64), nullable=False),
    sa.Column('sold_at', sa.DateTime(), nullable=False),
    sa.Column('status', sa.String(length=30), nullable=False),
    sa.Column('revenue_cents', sa.BigInteger(), nullable=False),
    sa.Column('units', sa.Integer(), nullable=False),
    sa.Column('fee_cents', sa.BigInteger(), nullable=True),
    sa.Column('shipment_id', sa.String(length=32), nullable=True),
    sa.Column('shipping_cents', sa.BigInteger(), nullable=True),
    sa.Column('net_cents', sa.BigInteger(), nullable=True),
    sa.Column('items', sa.JSON(), nullable=False),
    sa.Column('company_id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['company_id'], ['companies.id'], name=op.f('fk_year_sales_company_id_companies'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_year_sales')),
    sa.UniqueConstraint('company_id', 'channel', 'order_ref', name=op.f('uq_year_sales_company_id_channel_order_ref'))
    )
    with op.batch_alter_table('year_sales', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_year_sales_channel'), ['channel'], unique=False)
        batch_op.create_index(batch_op.f('ix_year_sales_company_id'), ['company_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_year_sales_shipment_id'), ['shipment_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_year_sales_sold_at'), ['sold_at'], unique=False)


def downgrade() -> None:
    op.drop_table('year_sales')
