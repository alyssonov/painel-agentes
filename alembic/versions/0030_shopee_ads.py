"""Shopee Ads: canal no dia a dia da publicidade (ad_daily.channel)

Revision ID: 0030
Revises: 0029
Create Date: 2026-11-30 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0030'
down_revision: Union[str, Sequence[str], None] = '0029'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('ad_daily') as batch_op:
        batch_op.add_column(sa.Column('channel', sa.String(length=20), server_default='ml', nullable=False))
        batch_op.create_index('ix_ad_daily_channel', ['channel'])


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('ad_daily') as batch_op:
        batch_op.drop_index('ix_ad_daily_channel')
        batch_op.drop_column('channel')
