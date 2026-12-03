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


# --- Tela (decisão de 03/12/2026): gráfico do saldo + tabela só com os dias que importam ---

@dataclass
class BalanceChart:
    """Linha do saldo dia a dia, já em coordenadas do SVG (largura x altura)."""
    width: int
    height: int
    path: str
    zero_y: float
    negatives: list[tuple[float, float, str]]  # (x, y, dica) dos dias com saldo negativo
    outflows: list[tuple[float, float, float, str]]  # (x, y do saldo, y da base, dica) dos dias com despesa
    labels: list[tuple[float, str]]  # (x, "dd/mm") no eixo
    points: list[tuple[float, float, str]]  # (x, y, dica) de todos os dias (para a dica ao passar o mouse)


def balance_chart(flow: CashFlow, *, width: int = 1000, height: int = 220) -> BalanceChart | None:
    """Coordenadas do gráfico do saldo. None sem saldo informado."""
    if flow.start_balance is None or not flow.days:
        return None
    from app.core.money import format_brl

    pad_x, top, bottom = 40, 16, 26
    values = [d.balance for d in flow.days]
    high, low = max(max(values), 0), min(min(values), 0)
    span = (high - low) or 1
    step = (width - 2 * pad_x) / max(1, len(values) - 1)

    def x(i: int) -> float:
        return round(pad_x + i * step, 1)

    def y(v: int) -> float:
        return round(top + (high - v) / span * (height - top - bottom), 1)

    tip = lambda d: f"{d.day:%d/%m}: saldo {format_brl(d.balance)}"  # noqa: E731
    path = " ".join(f"{'M' if i == 0 else 'L'}{x(i)},{y(v)}" for i, v in enumerate(values))
    base = height - bottom
    return BalanceChart(
        width=width, height=height, path=path, zero_y=y(0),
        negatives=[(x(i), y(d.balance), tip(d)) for i, d in enumerate(flow.days) if d.balance < 0],
        outflows=[(x(i), y(d.balance), base, f"{d.day:%d/%m}: sai {format_brl(d.outflow)} ({', '.join(d.outflow_names)})")
                  for i, d in enumerate(flow.days) if d.outflow],
        labels=[(x(i), f"{d.day:%d/%m}") for i, d in enumerate(flow.days) if i % 5 == 0 or i == len(values) - 1],
        points=[(x(i), y(d.balance), tip(d)) for i, d in enumerate(flow.days)],
    )


@dataclass
class CashGroup:
    """Dias seguidos sem despesa e com saldo positivo, juntos numa linha só (abre ao clicar)."""
    key: str
    days: list[CashDay]

    @property
    def inflow(self) -> int:
        return sum(d.inflow for d in self.days)

    @property
    def end_balance(self) -> int:
        return self.days[-1].balance


def table_rows(flow: CashFlow) -> list[CashDay | CashGroup]:
    """Mostra sempre os dias com despesa ou saldo negativo; os outros, agrupados."""
    rows: list[CashDay | CashGroup] = []
    pending: list[CashDay] = []

    def flush() -> None:
        if len(pending) == 1:
            rows.append(pending[0])
        elif pending:
            rows.append(CashGroup(key=f"g{len(rows)}", days=list(pending)))
        pending.clear()

    for d in flow.days:
        if d.outflow or d.balance < 0:
            flush()
            rows.append(d)
        else:
            pending.append(d)
    flush()
    return rows
