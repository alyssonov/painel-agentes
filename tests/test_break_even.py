"""Ponto de equilíbrio do mês (Visão geral)."""

from datetime import date

from app.core.timeutil import local_today
from app.models import Expense
from app.models.enums import Channel
from app.services.goal import BreakEven, break_even_view
from tests.olist_helpers import connect_account
from tests.test_phase4 import product, sale


def test_conta_do_ponto_de_equilibrio():
    be = BreakEven(expenses=3_000_00, target=10_000_00, achieved=4_000_00, contribution_pct=30.0, days_left=10)
    assert be.missing == 6_000_00 and be.per_day == 600_00 and round(be.pct) == 40 and not be.done
    assert BreakEven(3_000_00, 10_000_00, 12_000_00, 30.0, 5).done
    assert BreakEven(3_000_00, None, 1_000_00, -5.0, 5).missing == 0


def test_sem_despesas_nao_mostra(db):
    assert break_even_view(db, local_today()) is None


def test_visao_geral_mostra_o_ponto_de_equilibrio(logged_client, db):
    connect_account(db)
    p = product(db, "EQ-1", cost=2000, price=10000)
    sale(db, p, channel=Channel.ML, hours_ago=1)
    db.add(Expense(name="Aluguel", category="aluguel", amount_cents=1_000_00, recurring=True,
                   start_month=date(2020, 1, 1)))
    db.commit()
    be = break_even_view(db, local_today())
    assert be is not None and be.expenses >= 1_000_00 and be.target and be.contribution_pct > 0
    html = logged_client.get("/").text
    assert "Ponto de equilíbrio" in html and "Ver o DRE do mês" in html
