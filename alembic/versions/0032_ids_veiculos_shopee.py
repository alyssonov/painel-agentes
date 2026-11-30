"""Ids dos veículos da Shopee na compatibilidade (listing_compat.vehicle_ids)

Revision ID: 0032
Revises: 0031
Create Date: 2026-11-30 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0032'
down_revision: Union[str, Sequence[str], None] = '0031'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('listing_compat') as batch_op:
        batch_op.add_column(sa.Column('vehicle_ids', sa.JSON(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('listing_compat') as batch_op:
        batch_op.drop_column('vehicle_ids')
