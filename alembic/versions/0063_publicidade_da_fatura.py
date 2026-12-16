"""Publicidade cobrada na fatura do Mercado Livre (Relatório do ano)

Revision ID: 0063
Revises: 0062
Create Date: 2026-12-16

As métricas do Product Ads só voltam 90 dias; a fatura do ML traz a publicidade dos
últimos 12 períodos. Uma linha por período de faturamento.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0063'
down_revision: Union[str, Sequence[str], None] = '0062'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('ads_billing',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('channel', sa.String(length=20), nullable=False),
    sa.Column('period_key', sa.String(length=10), nullable=False),
    sa.Column('date_from', sa.Date(), nullable=False),
    sa.Column('date_to', sa.Date(), nullable=False),
    sa.Column('cost_cents', sa.BigInteger(), nullable=False),
    sa.Column('closed', sa.Boolean(), nullable=False),
    sa.Column('company_id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['company_id'], ['companies.id'], name=op.f('fk_ads_billing_company_id_companies'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ads_billing')),
    sa.UniqueConstraint('company_id', 'channel', 'period_key', name=op.f('uq_ads_billing_company_id_channel_period_key'))
    )
    with op.batch_alter_table('ads_billing', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_ads_billing_company_id'), ['company_id'], unique=False)


def downgrade() -> None:
    op.drop_table('ads_billing')
