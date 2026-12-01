"""Hora da venda vinda do marketplace (o Olist às vezes manda só a data)

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-01 14:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0035'
down_revision: Union[str, Sequence[str], None] = '0034'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('marketplace_fees') as batch_op:
        batch_op.add_column(sa.Column('sold_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('marketplace_fees') as batch_op:
        batch_op.drop_column('sold_at')
