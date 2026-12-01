"""Códigos de barras aprendidos na conferência de embalagem (cadastro complementar)

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-01 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0036'
down_revision: Union[str, Sequence[str], None] = '0035'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('product_extras') as batch_op:
        batch_op.add_column(sa.Column('barcodes', sa.JSON(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('product_extras') as batch_op:
        batch_op.drop_column('barcodes')
