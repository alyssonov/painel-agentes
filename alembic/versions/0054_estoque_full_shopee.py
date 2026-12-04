"""Estoque da Shopee por lugar (armazém da Shopee, loja, reservado para promoção)

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-04 22:00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0054'
down_revision: Union[str, Sequence[str], None] = '0053'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("listings") as batch:
        batch.add_column(sa.Column("full_quantity", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("seller_quantity", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("reserved_quantity", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("listings") as batch:
        batch.drop_column("reserved_quantity")
        batch.drop_column("seller_quantity")
        batch.drop_column("full_quantity")
