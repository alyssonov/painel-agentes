"""Caixa previsto: saldo de hoje + recebimentos previstos − despesas que vencem, dia a dia.

- Saldo de hoje: digitado pela pessoa (o painel não lê banco nenhum).
- Entradas: dinheiro das vendas do Mercado Livre que o Mercado Pago vai liberar, na data
  informada por ele (mesma conta da Previsão de recebimentos). A Shopee não informa a data de
  liberação no que o painel lê hoje, então fica de fora (aviso na tela).
- Saídas: despesas lançadas em Financeiro → Despesas, no dia de vencimento (vazio = dia 10).
Só leitura e só contas: nada é pago nem alterado em lugar nenhum.
"""

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy.orm import Session

from app.models import Expense
from app.services.dre import expenses_for, month_start
from app.services.receivables import forecast
from app.services.store_settings import get_setting, set_setting

DEFAULT_DUE_DAY = 10
KEY = "caixa_saldo"  # {"cents": int, "date": "AAAA-MM-DD"}


def get_balance(db: Session) -> tuple[int | None, date | None]:
    value = get_setting(db, KEY) or {}
    try:
        return int(value["cents"]), date.fromisoformat(value["date"])
    except (KeyError, TypeError, ValueError):
        return None, None


def set_balance(db: Session, cents: int, day: date) -> None:
    set_setting(db, KEY, {"cents": int(cents), "date": day.isoformat()})


def due_date(expense: Expense, month: date) -> date:
    last = calendar.monthrange(month.year, month.month)[1]
    return month.replace(day=min(expense.due_day or DEFAULT_DUE_DAY, last))


@dataclass
class CashDay:
    day: date
    inflow: int = 0
    outflow: int = 0
    balance: int = 0
    outflow_names: list[str] = field(default_factory=list)


@dataclass
class CashFlow:
    start_balance: int | None
    balance_date: date | None
    days: list[CashDay]
    total_in: int
    total_out: int
    overdue_in: int  # recebimentos com data vencida (Mercado Pago ainda não liberou)

    @property
    def lowest(self) -> CashDay | None:
        return min(self.days, key=lambda d: d.balance) if self.days and self.start_balance is not None else None

    @property
    def first_negative(self) -> CashDay | None:
        if self.start_balance is None:
            return None
        return next((d for d in self.days if d.balance < 0), None)


def cash_flow(db: Session, today: date, *, horizon: int = 30, demo: bool = False) -> CashFlow:
    balance, balance_date = get_balance(db)
    days = {today + timedelta(days=i): CashDay(today + timedelta(days=i)) for i in range(horizon)}
    receivables = forecast(db, horizon_days=horizon, demo=demo)
    for r in receivables.days:
        if r.day in days:
            days[r.day].inflow += r.net_cents
    month = month_start(today)
    while month <= today + timedelta(days=horizon):
        for expense in expenses_for(db, month):
            day = due_date(expense, month)
            if day in days:
                days[day].outflow += expense.amount_cents
                days[day].outflow_names.append(expense.name)
        month = (month + timedelta(days=32)).replace(day=1)
    running = balance or 0
    out = []
    for day in sorted(days):
        d = days[day]
        running += d.inflow - d.outflow
        d.balance = running
        out.append(d)
    return CashFlow(balance, balance_date, out, sum(d.inflow for d in out), sum(d.outflow for d in out),
                    receivables.overdue_cents)
