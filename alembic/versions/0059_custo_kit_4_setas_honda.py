"""Custo informado pelo dono em 08/12/2026: Kit 4 Setas Pisca Original Honda (SKU 13914/2) = R$ 24,00
o kit inteiro (só dados). Grava como custo digitado no cadastro complementar, que o custo calculado de
kit do Onix não troca.

Revision ID: 0059
Revises: 0058
"""

from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0059'
down_revision: Union[str, Sequence[str], None] = '0058'
branch_labels = None
depends_on = None

SKU, NAME, CENTS = "13914/2", "kit 4 setas pisca%", 2400


def upgrade() -> None:
    bind = op.get_bind()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for product_id, company_id in bind.execute(sa.text(
            "SELECT id, company_id FROM products WHERE sku = :sku AND LOWER(name) LIKE :name"),
            {"sku": SKU, "name": NAME}).fetchall():
        extra = bind.execute(sa.text("SELECT id FROM product_extras WHERE product_id = :p"), {"p": product_id}).fetchone()
        if extra:
            bind.execute(sa.text("UPDATE product_extras SET onix_cost_cents = :c, onix_cost_at = :now, "
                                 "cost_manual = :t, updated_at = :now WHERE id = :id"),
                         {"c": CENTS, "now": now, "t": True, "id": extra[0]})
        else:
            bind.execute(sa.text(
                "INSERT INTO product_extras (company_id, product_id, onix_cost_cents, onix_cost_at, cost_manual, "
                "compatibility, created_at, updated_at) VALUES (:co, :p, :c, :now, :t, :compat, :now, :now)")
                .bindparams(sa.bindparam("compat", type_=sa.JSON)),
                {"co": company_id, "p": product_id, "c": CENTS, "now": now, "t": True, "compat": []})
        bind.execute(sa.text(
            "INSERT INTO audit_log (company_id, at, actor, event, target_type, target_id, details, dry_run) "
            "VALUES (:co, :now, 'system', 'produto.custo_informado', 'produto', :p, :d, :t)")
            .bindparams(sa.bindparam("d", type_=sa.JSON)),
            {"co": company_id, "now": now, "p": str(product_id), "t": True,
             "d": {"sku": SKU, "custo_cents": CENTS, "origem": "informado pelo dono em 08/12/2026"}})


def downgrade() -> None:
    pass  # só dados
