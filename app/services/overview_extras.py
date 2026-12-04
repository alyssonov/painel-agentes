"""Blocos extras da Visão geral (prévia de 04/12/2026): atalhos com números, vendas de hoje
hora a hora contra ontem, mais vendidos da semana, últimas vendas e a próxima data forte.

Tudo só leitura, a partir dos pedidos já guardados no banco (sem chamada a marketplace).
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.money import format_brl
from app.core.timeutil import local_day_bounds_utc, to_local
from app.models import Action, Order, OrderItem
from app.models.enums import CHANNEL_LABELS, ActionStatus, ActionType, Channel, KanbanStatus

WEEKDAYS = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo"]
MONTHS = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto",
          "setembro", "outubro", "novembro", "dezembro"]

# Ações que falam com cliente (Perguntas / Pós-venda) e as que mudam preço ou anúncio.
_ANSWERS = (ActionType.ANSWER_QUESTION, ActionType.SEND_MESSAGE)


def today_label(day: date) -> str:
    """"Sexta, 4 de dezembro"."""
    return f"{WEEKDAYS[day.weekday()]}, {day.day} de {MONTHS[day.month - 1]}"


@dataclass
class QuickAction:
    label: str
    href: str
    count: int | None = None  # None = atalho sem número
    icon: str = "i-check"
    urgent: bool = False


def quick_actions(db: Session, to_ship: int) -> list[QuickAction]:
    """Atalhos do topo: o que precisa de alguém agora, com o número de cada coisa."""
    pending = dict(db.execute(
        select(Action.type, func.count()).where(Action.status == ActionStatus.PENDING).group_by(Action.type)).all())
    answers = sum(pending.get(t, 0) for t in _ANSWERS)
    approvals = sum(n for t, n in pending.items() if t not in _ANSWERS)
    return [
        QuickAction("respostas para aprovar", "/perguntas", answers, "i-chat", urgent=answers > 0),
        QuickAction("pedidos para enviar hoje", "/pedidos?situacao=a_enviar", to_ship, "i-box", urgent=to_ship > 0),
        QuickAction("preços e anúncios para aprovar", "/precificacao/sugestoes", approvals, "i-tag"),
        QuickAction("Lista de separação", "/pedidos/separacao", None, "i-file"),
        QuickAction("Conferir embalagem", "/envios/conferir", None, "i-search"),
    ]


@dataclass
class HourChart:
    """Faturamento acumulado hora a hora: hoje (até agora) e ontem (o dia todo)."""
    width: int
    height: int
    today_path: str
    yesterday_path: str
    today_area: str
    now_x: float
    now_y: float
    labels: list[tuple[float, str]]
    today_total: int
    yesterday_same_time: int
    yesterday_total: int

    @property
    def delta_pct(self) -> float | None:
        if not self.yesterday_same_time:
            return None
        return (self.today_total - self.yesterday_same_time) / self.yesterday_same_time * 100


def _hourly(db: Session, day: date) -> list[int]:
    start, end = local_day_bounds_utc(day)
    per_hour = [0] * 24
    for ordered_at, total in db.execute(select(Order.ordered_at, Order.items_total_cents).where(
            Order.ordered_at >= start, Order.ordered_at < end, Order.kanban_status != KanbanStatus.CANCELLED)):
        per_hour[to_local(ordered_at).hour] += total or 0
    return per_hour


def hour_chart(db: Session, today: date, now: datetime, *, width: int = 1000, height: int = 200) -> HourChart:
    now_local = to_local(now)
    today_hours, yday_hours = _hourly(db, today), _hourly(db, today - timedelta(days=1))
    cum_today, cum_yday, acc_t, acc_y = [], [], 0, 0
    for h in range(24):
        acc_t += today_hours[h]
        acc_y += yday_hours[h]
        cum_today.append(acc_t)
        cum_yday.append(acc_y)
    hour_now = now_local.hour + now_local.minute / 60
    top = max(max(cum_yday), max(cum_today), 1) * 1.1
    pad_l, pad_r, pad_t, pad_b = 10, 10, 12, 26

    def x(h: float) -> float:
        return round(pad_l + h / 24 * (width - pad_l - pad_r), 1)

    def y(v: int) -> float:
        return round(height - pad_b - v / top * (height - pad_t - pad_b), 1)

    # Ponto em cada fim de hora (0h = começo do dia, com zero).
    yday_pts = [(x(0), y(0))] + [(x(h + 1), y(cum_yday[h])) for h in range(24)]
    last = int(hour_now)
    today_pts = [(x(0), y(0))] + [(x(h + 1), y(cum_today[h])) for h in range(min(last, 24))]
    today_pts.append((x(hour_now), y(cum_today[min(last, 23)])))
    path = lambda pts: "M" + " L".join(f"{a},{b}" for a, b in pts)  # noqa: E731
    base = height - pad_b
    area = path(today_pts) + f" L{today_pts[-1][0]},{base} L{today_pts[0][0]},{base} Z"
    # Ontem até este mesmo horário: mesma conta do card "Faturamento hoje" (horário exato).
    y_start, _ = local_day_bounds_utc(today - timedelta(days=1))
    t_start, _ = local_day_bounds_utc(today)
    same_time = int(db.scalar(select(func.coalesce(func.sum(Order.items_total_cents), 0)).where(
        Order.ordered_at >= y_start, Order.ordered_at < min(now - (t_start - y_start), t_start),
        Order.kanban_status != KanbanStatus.CANCELLED)) or 0)
    return HourChart(
        width=width, height=height, today_path=path(today_pts), yesterday_path=path(yday_pts), today_area=area,
        now_x=today_pts[-1][0], now_y=today_pts[-1][1],
        labels=[(x(h), f"{h}h") for h in (0, 6, 12, 18, 24)],
        today_total=cum_today[min(last, 23)], yesterday_same_time=same_time, yesterday_total=cum_yday[23])


@dataclass
class TopProduct:
    title: str
    sku: str
    units: int
    revenue: int
    pct: float  # da barra (o primeiro = 100)


def top_products(db: Session, today: date, *, days: int = 7, limit: int = 5) -> list[TopProduct]:
    """Os mais vendidos (em unidades) nos últimos `days` dias, contando hoje."""
    start, _ = local_day_bounds_utc(today - timedelta(days=days - 1))
    _, end = local_day_bounds_utc(today)
    rows = db.execute(
        select(OrderItem.sku, func.max(OrderItem.title), func.sum(OrderItem.quantity),
               func.sum(OrderItem.quantity * OrderItem.unit_price_cents))
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.ordered_at >= start, Order.ordered_at < end, Order.kanban_status != KanbanStatus.CANCELLED)
        .group_by(OrderItem.sku).order_by(func.sum(OrderItem.quantity).desc()).limit(limit)).all()
    best = max((int(r[2] or 0) for r in rows), default=0) or 1
    return [TopProduct(title=t, sku=s, units=int(u or 0), revenue=int(v or 0), pct=round(int(u or 0) / best * 100))
            for s, t, u, v in rows]


@dataclass
class RecentSale:
    time_label: str
    channel: str
    channel_label: str
    summary: str
    total_cents: int
    is_today: bool = True


def latest_sales(db: Session, today: date, *, limit: int = 5) -> list[RecentSale]:
    orders = db.scalars(select(Order).where(Order.kanban_status != KanbanStatus.CANCELLED)
                        .options(selectinload(Order.items)).order_by(Order.ordered_at.desc()).limit(limit))
    out = []
    for o in orders:
        local = to_local(o.ordered_at)
        first = o.items[0].title if o.items else "Pedido"
        more = len(o.items) - 1
        try:
            label = CHANNEL_LABELS[Channel(o.channel)]
        except ValueError:
            label = o.channel
        out.append(RecentSale(
            time_label=local.strftime("%H:%M") if local.date() == today else local.strftime("%d/%m %H:%M"),
            channel=o.channel, channel_label=label, summary=first + (f" + {more} item(ns)" if more > 0 else ""),
            total_cents=o.items_total_cents, is_today=local.date() == today))
    return out


def next_strong_date(db: Session, today: date):
    """A próxima data forte nos próximos 30 dias (ou None)."""
    from app.services.sales_calendar import upcoming
    dates = upcoming(db, today, days=30, top=0)
    return min(dates, key=lambda d: d.days_until) if dates else None


@dataclass
class GoalRing:
    """Anel da meta do mês: círculo SVG com o traço proporcional à porcentagem."""
    pct: float
    radius: int = 52
    circumference: float = field(init=False)
    dash: float = field(init=False)

    def __post_init__(self):
        import math
        self.circumference = round(2 * math.pi * self.radius, 1)
        self.dash = round(self.circumference * min(max(self.pct, 0), 100) / 100, 1)


__all__ = ["quick_actions", "hour_chart", "top_products", "latest_sales", "next_strong_date", "today_label",
           "GoalRing", "format_brl"]
