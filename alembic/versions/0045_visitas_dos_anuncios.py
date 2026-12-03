"""Visitas dos anúncios (uma foto por dia do contador), para a conversão

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-04 16:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0045'
down_revision: Union[str, Sequence[str], None] = '0044'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'item_views',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('channel', sa.String(length=20), nullable=False),
        sa.Column('item_id', sa.String(length=32), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('views', sa.BigInteger(), nullable=False),
        sa.Column('company_id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], name=op.f('fk_item_views_company_id_companies'),
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_item_views')),
        sa.UniqueConstraint('company_id', 'channel', 'item_id', 'day',
                            name=op.f('uq_item_views_company_id_channel_item_id_day')),
    )
    with op.batch_alter_table('item_views', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_item_views_channel'), ['channel'], unique=False)
        batch_op.create_index(batch_op.f('ix_item_views_item_id'), ['item_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_item_views_day'), ['day'], unique=False)
        batch_op.create_index(batch_op.f('ix_item_views_company_id'), ['company_id'], unique=False)


def downgrade() -> None:
    op.drop_table('item_views')
