"""Login usuario@loja: @ da loja (companies.login_handle) e usuário (users.username)

Revision ID: 0033
Revises: 0032
Create Date: 2026-11-30 21:00:00

"""
import re
import unicodedata
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0033'
down_revision: Union[str, Sequence[str], None] = '0032'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _clean(text):
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9._-]+", "", plain.replace(" ", ""))


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('companies') as batch_op:
        batch_op.add_column(sa.Column('login_handle', sa.String(length=40), nullable=True))
        batch_op.create_unique_constraint('uq_companies_login_handle', ['login_handle'])
    with op.batch_alter_table('users') as batch_op:
        batch_op.add_column(sa.Column('username', sa.String(length=40), nullable=True))
        batch_op.create_unique_constraint('uq_users_company_id_username', ['company_id', 'username'])
    # Preenche um usuário para cada pessoa (primeiro nome); o @ da loja fica para definir em Equipe.
    conn = op.get_bind()
    taken: dict[int, set[str]] = {}
    for uid, company_id, name in conn.execute(sa.text("SELECT id, company_id, name FROM users ORDER BY id")):
        base = _clean((name or "").split(" ")[0]) or "usuario"
        base = base if len(base) >= 3 else (base + "user")[:3]
        used = taken.setdefault(company_id, set())
        candidate, n = base, 2
        while candidate in used:
            candidate, n = f"{base}{n}", n + 1
        used.add(candidate)
        conn.execute(sa.text("UPDATE users SET username = :u WHERE id = :i"), {"u": candidate, "i": uid})


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('users') as batch_op:
        batch_op.drop_constraint('uq_users_company_id_username', type_='unique')
        batch_op.drop_column('username')
    with op.batch_alter_table('companies') as batch_op:
        batch_op.drop_constraint('uq_companies_login_handle', type_='unique')
        batch_op.drop_column('login_handle')
