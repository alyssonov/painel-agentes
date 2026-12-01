"""Caixa previsto."""

from datetime import date, datetime, timedelta

from app.models import Expense, Payment
from app.services.cashflow import cash_flow, due_date, get_balance
from tests.conftest import csrf_from


def test_saldo_entradas_e_vencimentos(db):
    today = date(2026, 12, 1)
    from app.services.cashflow import set_balance
    set_balance(db, 1_000_00, today)
    db.add_all([Expense(name="Aluguel", category="aluguel", amount_cents=2_000_00, recurring=True,
                        start_month=date(2026, 1, 1), due_day=5),
                Expense(name="Contador", category="outros", amount_cents=500_00, recurring=True,
                        start_month=date(2026, 1, 1))])  # sem dia → 10
    db.commit()
    assert due_date(Expense(name="x", amount_cents=1, due_day=31, start_month=today), date(2027, 2, 1)) == date(2027, 2, 28)
    flow = cash_flow(db, today)
    by = {d.day: d for d in flow.days}
    assert by[date(2026, 12, 5)].outflow == 2_000_00 and by[date(2026, 12, 10)].outflow == 500_00
    assert flow.first_negative.day == date(2026, 12, 5) and flow.first_negative.balance == -1_000_00
    assert flow.days[-1].balance == 1_000_00 - 2_500_00


def test_tela_e_saldo(logged_client, db):
    page = logged_client.get("/financeiro/caixa")
    assert "Informe o saldo de hoje" in page.text
    logged_client.post("/financeiro/caixa", data={"csrf_token": csrf_from(page.text), "saldo": "15.000"})
    cents, _ = get_balance(db)
    assert cents == 1_500_000
    html = logged_client.get("/financeiro/caixa").text
    assert "Menor saldo" in html and 'href="/financeiro/caixa"' in html
