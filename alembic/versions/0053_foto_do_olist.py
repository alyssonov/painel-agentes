"""Foto do produto no Olist (anexos do detalhe do produto)

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-04 20:00:00

Também zera brand_checked_at, para a sincronização reler o detalhe de todos os produtos (aos
poucos) e trazer a foto de quem já tinha a marca lida.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0053'
down_revision: Union[str, Sequence[str], None] = '0052'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("products") as batch:
        batch.add_column(sa.Column("image_url", sa.String(length=500), nullable=True))
    op.execute("UPDATE products SET brand_checked_at = NULL")


def downgrade() -> None:
    with op.batch_alter_table("products") as batch:
        batch.drop_column("image_url")
