"""Correção de preço: permite mais de um ajuste por semana no mesmo anúncio

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-03 12:00:00

"""
from typing import Sequence, Union

from alembic import op


revision: str = '0040'
down_revision: Union[str, Sequence[str], None] = '0039'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('price_fixes') as batch_op:
        batch_op.drop_constraint('uq_price_fixes_company_id_listing_id_week', type_='unique')


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('price_fixes') as batch_op:
        batch_op.create_unique_constraint('uq_price_fixes_company_id_listing_id_week',
                                          ['company_id', 'listing_id', 'week'])
