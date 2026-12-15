"""Quadro "Faturamento" da Visão geral com filtros (pedido do dono, 04/12/2026).

- Últimos 30, 60 ou 90 dias;
- um mês escolhido (dia 1 até o fim do mês, ou até hoje no mês atual);
- comparar o mês escolhido com outro mês: barras lado a lado, dia a dia, e a diferença no total.
  No mês atual, o outro mês conta só até o mesmo dia (comparação justa).

Só leitura, a partir dos pedidos já guardados no banco.
"""

import calendar
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import local_today, to_local
from app.models import Order
from app.services.charts import BarChart, DayPoint, bar_chart, range_points
from app.services.month import MONTHS

RANGES = [("30", "30 dias"), ("60", "60 dias"), ("90", "90 dias"), ("mes", "Mês")]
MAX_MONTHS = 24  # meses oferecidos na lista


@dataclass
class RevenueView:
    mode: str  # "30" | "60" | "90" | "mes"
    title: str
    chart: BarChart
    total: int
    month: str = ""  # "2026-12" no modo mês
    compare: str = ""  # mês comparado ("" = sem comparação)
    compare_title: str = ""
    compare_total: int | None = None
    compare_note: str = ""  # "até o dia 4" quando o mês escolhido é o atual
    days: int = 0  # dias contados (para a média por dia)

    @property
    def daily_avg(self) -> int:
        return self.total // self.days if self.days else 0

    @property
    def delta_pct(self) -> float | None:
        if not self.compare_total:
            return None
        return (self.total - self.compare_total) / self.compare_total * 100


# O quadro ocupa a largura toda da Visão geral (15/12/2026): barras mais largas, números no tamanho certo.
CHART_WIDTH = 1400

def month_name(key: str) -> str:
    y, m = int(key[:4]), int(key[5:7])
    return f"{MONTHS[m - 1].capitalize()} de {y}"


def _parse_month(key: str | None) -> date | None:
    try:
        y, m = int(key[:4]), int(key[5:7])  # type: ignore[index]
        return date(y, m, 1) if key and len(key) == 7 and key[4] == "-" and 1 <= m <= 12 else None
    except (TypeError, ValueError):
        return None


def month_options(db: Session, today: date | None = None) -> list[tuple[str, str]]:
    """Meses com dados (do primeiro pedido até o mês atual), do mais novo para o mais antigo."""
    today = today or local_today()
    first_at = db.scalar(select(func.min(Order.ordered_at)))
    first = to_local(first_at).date().replace(day=1) if first_at else today.replace(day=1)
    out, y, m = [], today.year, today.month
    while (y, m) >= (first.year, first.month) and len(out) < MAX_MONTHS:
        key = f"{y:04d}-{m:02d}"
        out.append((key, month_name(key)))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out


def revenue_view(db: Session, tax_rate_pct: float, *, demo: bool, mode: str = "30", month: str | None = None,
                 compare: str | None = None, height: int = 220) -> RevenueView:
    today = local_today()
    mode = mode if mode in dict(RANGES) else "30"
    if mode != "mes":
        days = int(mode)
        points = range_points(db, today.fromordinal(today.toordinal() - days + 1), today, tax_rate_pct, demo=demo)
        return RevenueView(mode, f"Faturamento — últimos {days} dias", bar_chart(points, "revenue", width=CHART_WIDTH, height=height),
                           sum(p.revenue for p in points), days=len(points))
    first = _parse_month(month) or today.replace(day=1)
    if first > today:
        first = today.replace(day=1)
    key = f"{first:%Y-%m}"
    n = calendar.monthrange(first.year, first.month)[1]
    last = min(first.replace(day=n), today)
    points = range_points(db, first, last, tax_rate_pct, demo=demo)
    view = RevenueView("mes", f"Faturamento — {month_name(key).lower()}", bar_chart(points, "revenue", width=CHART_WIDTH),
                       sum(p.revenue for p in points), month=key, days=len(points))
    other_first = _parse_month(compare)
    if other_first and other_first != first and other_first <= today:
        on = calendar.monthrange(other_first.year, other_first.month)[1]
        other_last = min(other_first.replace(day=on), today)
        other: list[DayPoint] = range_points(db, other_first, other_last, tax_rate_pct, demo=demo)
        okey = f"{other_first:%Y-%m}"
        label = MONTHS[other_first.month - 1][:3]
        view.chart = bar_chart(points, "revenue", width=CHART_WIDTH, height=height, compare=other, compare_label=label,
                               day_labels=True, slots=n)
        view.compare, view.compare_title = okey, month_name(okey)
        if last < first.replace(day=n):  # mês escolhido ainda não acabou: compara até o mesmo dia
            view.compare_total = sum(p.revenue for p in other if p.day.day <= last.day)
            view.compare_note = f"até o dia {last.day}"
        else:
            view.compare_total = sum(p.revenue for p in other)
    else:
        view.chart = bar_chart(points, "revenue", width=CHART_WIDTH, height=height, day_labels=True, slots=n)
    return view
