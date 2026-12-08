"""Reabre as mudanças de preço do ML de 08/12/2026 que o ML não gravou (de novo, sem olhar dry_run).

A 0056 filtrava dry_run = false, mas essa coluna guarda o modo de quando a mudança foi CRIADA: as do
dono foram criadas no modo simulação e aprovadas depois de desligá-lo, e ficaram de fora. "executada"
só existe fora do modo simulação, então basta o status.

O ML respondeu com o preço novo sem gravá-lo, e o painel (até a conferência em GET /items/{id}/prices)
marcou como feitas. Esta migração só de dados volta o preço guardado no painel para o anterior
(old_cents) e deixa essas ações como "falhou", para a pessoa aprovar de novo.

Revision ID: 0057
Revises: 0056
"""

import json
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0057'
down_revision: Union[str, Sequence[str], None] = '0056'
branch_labels = None
depends_on = None

MESSAGE = "Não confirmado: o Mercado Livre não gravou o preço. Aprove de novo."


def upgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(sa.text(
        "SELECT id, target_id, payload FROM actions WHERE type = 'mudar_preco' AND channel = 'ml' "
        "AND status = 'executada' AND executed_at >= :since"),
        {"since": "2026-12-08 00:00:00"}).fetchall()
    for action_id, target_id, payload in rows:
        data = json.loads(payload) if isinstance(payload, str) else (payload or {})
        old = data.get("old_cents")
        if not old:
            continue
        if str(target_id).isdigit():
            bind.execute(sa.text("UPDATE price_references SET current_cents = :old, listed_cents = :old, "
                                 "verdict = NULL WHERE id = :id"), {"old": int(old), "id": int(target_id)})
        if data.get("item_id"):
            bind.execute(sa.text("UPDATE listings SET price_cents = :old WHERE channel = 'ml' AND item_id = :item"),
                         {"old": int(old), "item": data["item_id"]})
        bind.execute(sa.text("UPDATE actions SET status = 'falhou', result = :msg WHERE id = :id"),
                     {"msg": MESSAGE, "id": action_id})


def downgrade() -> None:
    pass  # só dados: não há o que desfazer com segurança
