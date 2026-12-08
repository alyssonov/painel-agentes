"""Custos informados pelo dono em 08/12/2026 para anúncios do ML sem custo (só dados).

- Seta Pisca Suzuki Intruder 125/250: R$ 26,00 cada seta (direita 1626 ou esquerda 1627). Os SKUs
  dos anúncios dizem quantas vão: "1x1626" = 1 seta; "1x1627/1x1626" e "2x1626" = 2; "2x1627/2x1626" = 4.
- Suporte Celular Capacete Proteção Chuva Sol (todas as cores): R$ 20,00.

Grava como custo digitado (cadastro complementar, `product_extras`; nada vai ao Olist), que o custo
calculado de kit do Onix não troca. Só preenche quem ainda está sem custo nenhum.

Revision ID: 0058
Revises: 0057
"""

from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0058'
down_revision: Union[str, Sequence[str], None] = '0057'
branch_labels = None
depends_on = None

SETA = 2600
COSTS = [  # (SKU, começo do nome, custo em centavos)
    ("1x1626", "seta pisca suzuki intruder", SETA),
    ("1x1627", "seta pisca suzuki intruder", SETA),
    ("1x1627/1x1626", "seta pisca suzuki intruder", 2 * SETA),
    ("2x1626", "seta pisca suzuki intruder", 2 * SETA),
    ("2x1627", "seta pisca suzuki intruder", 2 * SETA),
    ("2x1627/2x1626", "seta pisca suzuki intruder", 4 * SETA),
] + [(sku, "suporte celular", 2000) for sku in ("AMARELO", "AZUL", "AZULBEBÊ", "BRANCO", "PRETO", "VERMELHO")]


def upgrade() -> None:
    bind = op.get_bind()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for sku, name, cents in COSTS:
        products = bind.execute(sa.text(
            "SELECT id, company_id, cost_cents FROM products WHERE sku = :sku AND LOWER(name) LIKE :name"),
            {"sku": sku, "name": name + "%"}).fetchall()
        for product_id, company_id, olist_cost in products:
            extra = bind.execute(sa.text("SELECT id, onix_cost_cents FROM product_extras WHERE product_id = :p"),
                                 {"p": product_id}).fetchone()
            if (extra and extra[1]) or olist_cost:
                continue  # já tem custo: não mexe
            if extra:
                bind.execute(sa.text("UPDATE product_extras SET onix_cost_cents = :c, onix_cost_at = :now, "
                                     "cost_manual = :t, updated_at = :now WHERE id = :id"),
                             {"c": cents, "now": now, "t": True, "id": extra[0]})
            else:
                bind.execute(sa.text(
                    "INSERT INTO product_extras (company_id, product_id, onix_cost_cents, onix_cost_at, cost_manual, "
                    "compatibility, created_at, updated_at) VALUES (:co, :p, :c, :now, :t, :compat, :now, :now)")
                    .bindparams(sa.bindparam("compat", type_=sa.JSON)),
                    {"co": company_id, "p": product_id, "c": cents, "now": now, "t": True, "compat": []})
            bind.execute(sa.text(
                "INSERT INTO audit_log (company_id, at, actor, event, target_type, target_id, details, dry_run) "
                "VALUES (:co, :now, 'system', 'produto.custo_informado', 'produto', :p, :d, :t)")
                .bindparams(sa.bindparam("d", type_=sa.JSON)),
                {"co": company_id, "now": now, "p": str(product_id), "t": True,
                 "d": {"sku": sku, "custo_cents": cents, "origem": "informado pelo dono em 08/12/2026"}})


def downgrade() -> None:
    pass  # só dados
