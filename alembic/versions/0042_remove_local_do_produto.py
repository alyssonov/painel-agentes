"""Remove o "local na prateleira" do cadastro complementar (não é usado — decisão do dono)

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-04 11:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0042'
down_revision: Union[str, Sequence[str], None] = '0041'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('product_extras') as batch_op:
        batch_op.drop_column('location')


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('product_extras') as batch_op:
        batch_op.add_column(sa.Column('location', sa.String(length=60), nullable=True))
