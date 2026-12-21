"""Ficha do produto no painel (Etapa 1 do plano de trocar o Olist, aprovada em 21/12/2026)

Revision ID: 0066
Revises: 0065
Create Date: 2026-12-21

Cria product_records e marca os produtos para o detalhe do Olist ser lido de novo (a ficha é
importada nessa leitura, aos poucos).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0066'
down_revision: Union[str, Sequence[str], None] = '0065'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('product_records',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('product_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=255), nullable=True),
    sa.Column('unit', sa.String(length=10), nullable=True),
    sa.Column('ncm', sa.String(length=10), nullable=True),
    sa.Column('gtin', sa.String(length=14), nullable=True),
    sa.Column('origin', sa.String(length=1), nullable=True),
    sa.Column('category', sa.String(length=255), nullable=True),
    sa.Column('weight_net_g', sa.Integer(), nullable=True),
    sa.Column('weight_gross_g', sa.Integer(), nullable=True),
    sa.Column('width_mm', sa.Integer(), nullable=True),
    sa.Column('height_mm', sa.Integer(), nullable=True),
    sa.Column('length_mm', sa.Integer(), nullable=True),
    sa.Column('kit', sa.JSON(), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('olist_data', sa.JSON(), nullable=True),
    sa.Column('olist_read_at', sa.DateTime(), nullable=True),
    sa.Column('imported_at', sa.DateTime(), nullable=True),
    sa.Column('edited_at', sa.DateTime(), nullable=True),
    sa.Column('company_id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['company_id'], ['companies.id'], name=op.f('fk_product_records_company_id_companies'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], name=op.f('fk_product_records_product_id_products'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_product_records')),
    sa.UniqueConstraint('company_id', 'product_id', name=op.f('uq_product_records_company_id_product_id'))
    )
    with op.batch_alter_table('product_records', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_product_records_company_id'), ['company_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_product_records_product_id'), ['product_id'], unique=False)
    # Lê de novo o detalhe de todos os produtos (60 por sincronização): é nessa leitura que a ficha nasce.
    op.execute("UPDATE products SET brand_checked_at = NULL WHERE olist_id IS NOT NULL")


def downgrade() -> None:
    op.drop_table('product_records')
