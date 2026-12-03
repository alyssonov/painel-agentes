"""Promoções do Mercado Livre (campanhas e os anúncios de cada uma), para ver a margem no preço da promoção

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-03 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0046'
down_revision: Union[str, Sequence[str], None] = '0045'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _common(table: str) -> list:
    return [
        sa.Column('is_demo', sa.Boolean(), nullable=False),
        sa.Column('company_id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], name=op.f(f'fk_{table}_company_id_companies'),
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f(f'pk_{table}')),
    ]


def upgrade() -> None:
    op.create_table(
        'promotions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('channel', sa.String(length=20), nullable=False),
        sa.Column('external_id', sa.String(length=64), nullable=False),
        sa.Column('type', sa.String(length=40), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=True),
        sa.Column('name', sa.String(length=255), nullable=True),
        sa.Column('start_date', sa.DateTime(), nullable=True),
        sa.Column('finish_date', sa.DateTime(), nullable=True),
        sa.Column('deadline_date', sa.DateTime(), nullable=True),
        sa.Column('benefits', sa.JSON(), nullable=True),
        sa.Column('checked_at', sa.DateTime(), nullable=False),
        *_common('promotions'),
        sa.UniqueConstraint('company_id', 'channel', 'external_id',
                            name=op.f('uq_promotions_company_id_channel_external_id')),
    )
    with op.batch_alter_table('promotions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_promotions_channel'), ['channel'], unique=False)
        batch_op.create_index(batch_op.f('ix_promotions_checked_at'), ['checked_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_promotions_company_id'), ['company_id'], unique=False)
    op.create_table(
        'promotion_items',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('promotion_id', sa.String(length=64), nullable=False),
        sa.Column('item_id', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=True),
        sa.Column('price_cents', sa.BigInteger(), nullable=True),
        sa.Column('original_price_cents', sa.BigInteger(), nullable=True),
        sa.Column('suggested_cents', sa.BigInteger(), nullable=True),
        sa.Column('min_cents', sa.BigInteger(), nullable=True),
        sa.Column('max_cents', sa.BigInteger(), nullable=True),
        sa.Column('meli_pct', sa.Float(), nullable=True),
        sa.Column('seller_pct', sa.Float(), nullable=True),
        sa.Column('boost_cents', sa.BigInteger(), nullable=True),
        sa.Column('checked_at', sa.DateTime(), nullable=False),
        *_common('promotion_items'),
        sa.UniqueConstraint('company_id', 'promotion_id', 'item_id',
                            name=op.f('uq_promotion_items_company_id_promotion_id_item_id')),
    )
    with op.batch_alter_table('promotion_items', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_promotion_items_promotion_id'), ['promotion_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_promotion_items_item_id'), ['item_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_promotion_items_company_id'), ['company_id'], unique=False)


def downgrade() -> None:
    op.drop_table('promotion_items')
    op.drop_table('promotions')
