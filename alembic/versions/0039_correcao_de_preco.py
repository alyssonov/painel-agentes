"""Correção de preço: passos semanais marcados como feitos

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-03 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0039'
down_revision: Union[str, Sequence[str], None] = '0038'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('price_fixes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('listing_id', sa.Integer(), nullable=False),
    sa.Column('week', sa.Date(), nullable=False),
    sa.Column('target_cents', sa.BigInteger(), nullable=False),
    sa.Column('done_by', sa.Integer(), nullable=True),
    sa.Column('done_at', sa.DateTime(), nullable=False),
    sa.Column('company_id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['company_id'], ['companies.id'], name=op.f('fk_price_fixes_company_id_companies'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['done_by'], ['users.id'], name=op.f('fk_price_fixes_done_by_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['listing_id'], ['listings.id'], name=op.f('fk_price_fixes_listing_id_listings'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_price_fixes')),
    sa.UniqueConstraint('company_id', 'listing_id', 'week', name=op.f('uq_price_fixes_company_id_listing_id_week'))
    )
    with op.batch_alter_table('price_fixes') as batch_op:
        batch_op.create_index(batch_op.f('ix_price_fixes_company_id'), ['company_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_price_fixes_listing_id'), ['listing_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_price_fixes_week'), ['week'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('price_fixes')
