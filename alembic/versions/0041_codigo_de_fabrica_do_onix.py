"""Código de fábrica do Onix guardado à parte (coluna "Código" em Produtos)

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-04 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0041'
down_revision: Union[str, Sequence[str], None] = '0040'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('product_extras') as batch_op:
        batch_op.add_column(sa.Column('onix_factory_code', sa.String(length=64), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('product_extras') as batch_op:
        batch_op.drop_column('onix_factory_code')
