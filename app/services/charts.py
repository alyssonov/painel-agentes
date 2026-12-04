"""Gráficos da Margem real: faturamento e lucro real por dia (SVG gerado no servidor).

Sem bibliotecas de terceiros (CSP 'self') e sem estilo inline: a geometria é
calculada aqui e o template só desenha. Regras de visualização seguidas:
uma escala por gráfico (faturamento e lucro em gráficos separados), barras
finas (≤ 24px) com ponta arredondada de 4px e base reta, grade discreta,
dica ao passar o mouse e tabela com os mesmos números.
"""

import math
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.money import format_brl
from app.core.timeutil import local_day_bounds_utc, local_today, to_local
from app.models import Order, OrderItem
from app.models.enums import KanbanStatus
from app.services.dashboard import order_margin
from app.services.store_settings import other_costs_cents
from app.core.text import plural

WEEKDAYS = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]


@dataclass
class DayPoint:
    day: date
    revenue: int = 0
    profit: int = 0
    orders: int = 0


def daily_points(db: Session, days: int, tax_rate_pct: float, *, demo: bool = False) -> list[DayPoint]:
    """Um ponto por dia (fuso da loja), incluindo os dias sem venda."""
    today = local_today()
    return range_points(db, today - timedelta(days=days - 1), today, tax_rate_pct, demo=demo)


def range_points(db: Session, first: date, last: date, tax_rate_pct: float, *,
                 demo: bool = False) -> list[DayPoint]:
    """Um ponto por dia de `first` até `last` (inclusive), no fuso da loja, com os dias sem venda."""
    start, _ = local_day_bounds_utc(first)
    _, end = local_day_bounds_utc(last)
    days = (last - first).days + 1
    points = {first + timedelta(days=i): DayPoint(first + timedelta(days=i)) for i in range(max(days, 0))}
    other = other_costs_cents(db)
    for order in db.scalars(select(Order).where(
            Order.ordered_at >= start, Order.ordered_at < end, Order.kanban_status != KanbanStatus.CANCELLED,
            Order.is_demo.is_(demo)).options(selectinload(Order.items).selectinload(OrderItem.product))):
        point = points.get(to_local(order.ordered_at).date())
        if point is None:
            continue
        m = order_margin(order, tax_rate_pct, other)
        point.revenue += m.revenue_cents
        point.profit += m.profit_cents
        point.orders += 1
    return [points[d] for d in sorted(points)]


# --- Geometria ---------------------------------------------------------------------

@dataclass
class Bar:
    path: str
    hit_x: float
    hit_w: float
    negative: bool
    tip: str


@dataclass
class Tick:
    y: float
    label: str


@dataclass
class XLabel:
    x: float
    label: str


@dataclass
class BarChart:
    width: int
    height: int
    plot_left: int
    plot_right: int
    plot_top: int
    plot_bottom: int
    baseline: float
    bars: list[Bar] = field(default_factory=list)
    ticks: list[Tick] = field(default_factory=list)
    xlabels: list[XLabel] = field(default_factory=list)
    has_negative: bool = False
    # Barras do período comparado, ao lado das do período escolhido (mesmo dia do mês) —
    # escolha do dono em 04/12/2026 ("barras lado a lado").
    compare_bars: list[str] = field(default_factory=list)


def nice_step(span: float, target_ticks: int = 4) -> float:
    """Passo "redondo" (1, 2, 5 × 10ⁿ) para a grade."""
    if span <= 0:
        return 1.0
    raw = span / target_ticks
    power = 10 ** math.floor(math.log10(raw))
    for mult in (1, 2, 5, 10):
        if raw <= mult * power:
            return mult * power
    return 10 * power


def money_tick(cents: float) -> str:
    """Rótulo do eixo: completo abaixo de R$ 10 mil, compacto acima (um estilo por eixo)."""
    reais = cents / 100
    if abs(reais) >= 10_000:
        return f"R$ {reais / 1000:,.0f} mil".replace(",", ".")
    return format_brl(round(cents)).split(",")[0]


def _bar_path(x: float, w: float, y_value: float, baseline: float, radius: float = 4.0) -> str:
    """Retângulo com a ponta (lado do valor) arredondada e a base reta."""
    h = abs(baseline - y_value)
    r = min(radius, h, w / 2)
    if h <= 0:
        return ""
    if y_value < baseline:  # para cima
        top = y_value
        return (f"M{x:.1f},{baseline:.1f} V{top + r:.1f} Q{x:.1f},{top:.1f} {x + r:.1f},{top:.1f} "
                f"H{x + w - r:.1f} Q{x + w:.1f},{top:.1f} {x + w:.1f},{top + r:.1f} V{baseline:.1f} Z")
    bottom = y_value  # para baixo (valor negativo)
    return (f"M{x:.1f},{baseline:.1f} V{bottom - r:.1f} Q{x:.1f},{bottom:.1f} {x + r:.1f},{bottom:.1f} "
            f"H{x + w - r:.1f} Q{x + w:.1f},{bottom:.1f} {x + w:.1f},{bottom - r:.1f} V{baseline:.1f} Z")


def bar_chart(points: list[DayPoint], metric: str, *, width: int = 760, height: int = 240,
              show_orders: bool = True, compare: list[DayPoint] | None = None,
              compare_label: str = "", day_labels: bool = False, slots: int = 0) -> BarChart:
    """Barras por dia. Com `compare`, desenha ao lado de cada barra uma barra cinza com o valor do
    outro período no mesmo dia (dia 1 com dia 1…) e põe os dois valores na dica.
    `day_labels`: eixo com o dia do mês ("1", "8"…) em vez da data. `slots`: quantas colunas
    reservar (o mês inteiro, mesmo com só alguns dias passados)."""
    values = [getattr(p, metric) for p in points]
    other = [getattr(p, metric) for p in compare] if compare else []
    hi, lo = max(values + other + [0]), min(values + other + [0])
    step = nice_step(hi - lo or 100_00)
    top_v = math.ceil(hi / step) * step if hi > 0 else step
    bottom_v = math.floor(lo / step) * step if lo < 0 else 0
    left, right, top, bottom = 76, width - 8, 12, height - 28
    span = top_v - bottom_v

    def y_of(v: float) -> float:
        return top + (top_v - v) / span * (bottom - top)

    chart = BarChart(width, height, left, right, top, bottom, y_of(0), has_negative=lo < 0)
    tick = bottom_v
    while tick <= top_v + 1e-6:
        chart.ticks.append(Tick(y_of(tick), money_tick(tick)))
        tick += step
    n = max(len(points), len(other), slots, 1)
    band = (right - left) / n
    bar_w = max(min(24.0, band - 2), 1.0)  # 2px de ar entre barras vizinhas
    if other:  # duas barras por dia, com 1px entre elas
        bar_w = max((min(30.0, band - 2) - 1) / 2, 1.0)
    every = max(1, math.ceil(n / 8))  # no máximo ~8 datas no eixo
    for i, (point, value) in enumerate(zip(points, values, strict=True)):
        x0 = left + i * band
        x = x0 + band / 2 - bar_w - 0.5 if other else x0 + (band - bar_w) / 2
        label = f"{WEEKDAYS[point.day.weekday()]} {point.day:%d/%m}"
        tip = (f"{label} · {format_brl(value)}" + (" (prejuízo)" if value < 0 else "")
               + (f" · {plural(point.orders, 'pedido')}" if show_orders else ""))
        if compare and i < len(other):
            tip += f" · {compare_label} dia {compare[i].day.day}: {format_brl(other[i])}"
        chart.bars.append(Bar(_bar_path(x, bar_w, y_of(value), chart.baseline), x0, band, value < 0, tip))
        if day_labels:
            pass  # rótulos do dia do mês: depois, para todas as colunas (inclusive dias que ainda não chegaram)
        elif (len(points) - 1 - i) % every == 0:
            chart.xlabels.append(XLabel(x0 + band / 2, f"{point.day:%d/%m}"))
    if day_labels:
        for i in range(n):
            if i + 1 in (1, 8, 15, 22) or i == n - 1:
                chart.xlabels.append(XLabel(left + i * band + band / 2, str(i + 1)))
    for i, (point, value) in enumerate(zip(compare or [], other)):
        x0 = left + i * band
        path = _bar_path(x0 + band / 2 + 0.5, bar_w, y_of(value), chart.baseline)
        if path:
            chart.compare_bars.append(path)
        if i >= len(points):  # dia que ainda não chegou no mês escolhido: dica só com o outro mês
            chart.bars.append(Bar("", x0, band, False, f"{compare_label} dia {point.day.day}: {format_brl(value)}"))
    return chart


# --- Melhor dia e hora para vender (dica 5 do dono, 04/12/2026) -----------------------------

WEEKDAY_NAMES = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
HEAT_DAYS = 90
HEAT_LEVELS = 5  # 0 = sem venda … 4 = o mais forte


@dataclass
class HeatCell:
    orders: int
    level: int
    hint: str


@dataclass
class HeatMap:
    days: int
    rows: list[tuple[str, list[HeatCell]]]  # (dia da semana, 24 horas)
    total: int
    peak: str | None        # "sexta, das 20h às 22h"
    best_day: str | None
    weak_day: str | None


def sales_heatmap(db: Session, *, days: int = HEAT_DAYS, demo: bool = False) -> HeatMap:
    """Pedidos por dia da semana × hora (fuso da loja) nos últimos `days` dias."""
    first = local_today() - timedelta(days=days - 1)
    start, _ = local_day_bounds_utc(first)
    grid = [[0] * 24 for _ in range(7)]
    for (when,) in db.execute(select(Order.ordered_at).where(
            Order.is_demo.is_(demo), Order.ordered_at >= start, Order.kanban_status != KanbanStatus.CANCELLED)):
        local = to_local(when)
        grid[local.weekday()][local.hour] += 1
    top = max(max(r) for r in grid)
    total = sum(sum(r) for r in grid)

    def level(n: int) -> int:
        return 0 if not n or not top else max(1, math.ceil(n / top * (HEAT_LEVELS - 1)))

    rows = [(WEEKDAYS[d], [HeatCell(n, level(n), f"{WEEKDAY_NAMES[d]}, {h}h: {plural(n, 'pedido')}")
                           for h, n in enumerate(grid[d])]) for d in range(7)]
    peak = best_day = weak_day = None
    if total:
        # Pico: a janela de 2 horas seguidas com mais pedidos.
        d, h = max(((d, h) for d in range(7) for h in range(23)), key=lambda k: grid[k[0]][k[1]] + grid[k[0]][k[1] + 1])
        peak = f"{WEEKDAY_NAMES[d]}, das {h}h às {h + 2}h"
        by_day = [sum(r) for r in grid]
        best_day = WEEKDAY_NAMES[max(range(7), key=lambda i: by_day[i])]
        weak_day = WEEKDAY_NAMES[min(range(7), key=lambda i: by_day[i])]
    return HeatMap(days, rows, total, peak, best_day, weak_day)


def count_chart(values: list[int], labels: list[str], tips: list[str], *, width: int = 760, height: int = 200,
                label_every: int = 3) -> BarChart:
    """Barras simples de contagem (eixo com números inteiros), uma por rótulo — ex.: perguntas por hora."""
    hi = max(values + [0])
    step = max(1, math.ceil(nice_step(hi or 4)))
    top_v = max(step, math.ceil(hi / step) * step)
    left, right, top, bottom = 44, width - 8, 12, height - 28

    def y_of(v: float) -> float:
        return top + (top_v - v) / top_v * (bottom - top)

    chart = BarChart(width, height, left, right, top, bottom, y_of(0))
    for tick in range(0, top_v + 1, step):
        chart.ticks.append(Tick(y_of(tick), str(tick)))
    n = max(len(values), 1)
    band = (right - left) / n
    bar_w = max(min(24.0, band - 2), 1.0)
    for i, (value, label, tip) in enumerate(zip(values, labels, tips, strict=True)):
        x0 = left + i * band
        chart.bars.append(Bar(_bar_path(x0 + (band - bar_w) / 2, bar_w, y_of(value), chart.baseline), x0, band,
                              False, tip))
        if i % label_every == 0:
            chart.xlabels.append(XLabel(x0 + band / 2, label))
    return chart
