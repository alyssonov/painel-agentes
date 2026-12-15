"""Blocos extras da Visão geral (04/12/2026): vendas do período contra o anterior (dia, semana
ou mês), mais vendidos da semana e o anel da meta.

Tudo só leitura, a partir dos pedidos já guardados no banco (sem chamada a marketplace).
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import local_day_bounds_utc, to_local
from app.models import Order, OrderItem
from app.models.enums import KanbanStatus

# Filtro do gráfico de comparação: (valor na URL, rótulo do botão).
COMPARE_MODES = [("dia", "Dia"), ("semana", "Semana"), ("mes", "Mês")]
# Medida dos gráficos e do ranking: valor vendido (R$) ou unidades.
METRICS = [("valor", "Valor"), ("unidades", "Unidades")]

# Textos de cada modo: título, legenda (atual, anterior), texto do selo, nome do período anterior
# (quadradinho) e "igualar" (para quanto falta).
_TEXTS = {
    "dia": ("Vendas de hoje", "hoje", "ontem", "em relação a ontem", "Ontem", "igualar ontem"),
    "semana": ("Vendas da semana", "esta semana", "semana passada", "em relação à semana passada",
               "Semana passada", "igualar a semana passada"),
    "mes": ("Vendas do mês", "este mês", "mês passado", "em relação ao mês passado",
            "Mês passado", "igualar o mês passado"),
}
_WEEKDAYS = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo"]
# A Visão geral abre em "Semana": em cima já tem o dia (cards de hoje) e embaixo o mês.
DEFAULT_MODE = "semana"


@dataclass
class CompareChart:
    """Faturamento acumulado do período atual (até agora) contra o período anterior inteiro."""
    mode: str
    metric: str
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
    title: str = ""
    legend_now: str = ""
    legend_before: str = ""
    versus: str = ""
    before_total_label: str = ""
    match_label: str = ""
    orders: int = 0  # pedidos do período atual até agora
    units: int = 0  # unidades do período atual até agora
    revenue: int = 0  # faturamento do período atual até agora (centavos)
    # Faixas para a dica ao passar o mouse: (x inicial, x final, rótulo, acumulado atual ou None
    # se ainda não chegou, acumulado anterior ou None) — um por hora/dia.
    points: list[tuple[float, float, str, int | None, int | None]] = field(default_factory=list)

    @property
    def forecast(self) -> int | None:
        """Previsão de fechamento: o que já vendeu × (anterior inteiro ÷ anterior até este ponto).

        Segue o "formato" do período anterior; sem base para comparar, não há previsão."""
        if not self.yesterday_same_time or not self.yesterday_total:
            return None
        return round(self.today_total * self.yesterday_total / self.yesterday_same_time)

    @property
    def match_pct(self) -> float:
        """Quanto do período anterior inteiro já foi alcançado (0 a 100), para a barrinha."""
        if not self.yesterday_total:
            return 100.0
        return min(self.today_total / self.yesterday_total * 100, 100.0)

    @property
    def match_gap(self) -> int:
        """Quanto falta (positivo) ou quanto já passou (negativo) do período anterior inteiro."""
        return self.yesterday_total - self.today_total

    @property
    def delta_pct(self) -> float | None:
        if not self.yesterday_same_time:
            return None
        return (self.today_total - self.yesterday_same_time) / self.yesterday_same_time * 100


def _month_start(day: date, back: int = 0) -> date:
    y, m = day.year, day.month - back
    while m < 1:
        y, m = y - 1, m + 12
    return date(y, m, 1)


def _days_in_month(first: date) -> int:
    return (_month_start(first + timedelta(days=32)) - first).days


def _sales(metric: str, start: datetime, end: datetime):
    """(data do pedido, valor) de cada pedido não cancelado: valor em centavos ou em unidades."""
    alive = (Order.ordered_at >= start, Order.ordered_at < end, Order.kanban_status != KanbanStatus.CANCELLED)
    if metric == "unidades":
        return (select(Order.ordered_at, func.sum(OrderItem.quantity)).join(OrderItem, OrderItem.order_id == Order.id)
                .where(*alive).group_by(Order.id, Order.ordered_at))
    return select(Order.ordered_at, Order.items_total_cents).where(*alive)


def compare_chart(db: Session, today: date, now: datetime, mode: str = DEFAULT_MODE, metric: str = "valor", *,
                  width: int = 1000, height: int = 200) -> CompareChart:
    """Gráfico "atual × anterior": dia (hora a hora), semana ou mês (dia a dia), em R$ ou unidades."""
    mode = mode if mode in _TEXTS else DEFAULT_MODE
    metric = metric if metric in dict(METRICS) else "valor"
    now_local = to_local(now)
    frac_day = (now_local.hour + now_local.minute / 60) / 24
    if mode == "dia":
        cur_first, prev_first, n, unit = today, today - timedelta(days=1), 24, "hour"
        position = frac_day * 24
        labels = [(h, f"{h}h") for h in (0, 6, 12, 18, 24)]
    elif mode == "semana":
        cur_first = today - timedelta(days=today.weekday())
        prev_first, n, unit = cur_first - timedelta(days=7), 7, "day"
        position = today.weekday() + frac_day
        labels = [(i + 0.5, d) for i, d in enumerate(["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"])]

    else:
        cur_first, prev_first, unit = _month_start(today), _month_start(today, 1), "day"
        n = _days_in_month(cur_first)
        position = today.day - 1 + frac_day
        labels = [(d - 0.5, str(d)) for d in (1, 8, 15, 22, n)]
    cur_start, _ = local_day_bounds_utc(cur_first)
    prev_start, _ = local_day_bounds_utc(prev_first)
    prev_n = n if mode != "mes" else _days_in_month(prev_first)

    def buckets(start_utc: datetime, first: date, size: int) -> list[int]:
        out = [0] * size
        end_utc = start_utc + (timedelta(hours=size) if unit == "hour" else timedelta(days=size + 1))
        for ordered_at, total in db.execute(_sales(metric, start_utc, end_utc)):
            local = to_local(ordered_at)
            i = local.hour if unit == "hour" else (local.date() - first).days
            if 0 <= i < size and (unit == "day" or local.date() == first):
                out[i] += total or 0
        return out

    cur, prev = buckets(cur_start, cur_first, n), buckets(prev_start, prev_first, prev_n)
    cum = lambda xs: [sum(xs[:i + 1]) for i in range(len(xs))]  # noqa: E731
    cum_cur, cum_prev = cum(cur), cum(prev)
    top = max(max(cum_prev, default=0), max(cum_cur, default=0), 1) * 1.1
    pad_l, pad_r, pad_t, pad_b = 10, 10, 12, 26

    def x(i: float) -> float:
        return round(pad_l + i / n * (width - pad_l - pad_r), 1)

    def y(v: int) -> float:
        return round(height - pad_b - v / top * (height - pad_t - pad_b), 1)

    last = min(int(position), n - 1)
    prev_pts = [(x(0), y(0))] + [(x(i + 1), y(cum_prev[i])) for i in range(min(prev_n, n))]
    cur_pts = [(x(0), y(0))] + [(x(i + 1), y(cum_cur[i])) for i in range(last)]
    cur_pts.append((x(position), y(cum_cur[last])))
    path = lambda pts: "M" + " L".join(f"{a},{b}" for a, b in pts)  # noqa: E731
    base = height - pad_b
    area = path(cur_pts) + f" L{cur_pts[-1][0]},{base} L{cur_pts[0][0]},{base} Z"
    # Período anterior até o mesmo ponto: mesma conta do card "Faturamento hoje" (horário exato).
    same_end = min(prev_start + (now - cur_start), cur_start)
    same_time = sum(int(v or 0) for _, v in db.execute(_sales(metric, prev_start, same_end)))
    title, l_now, l_before, versus, before_total, match = _TEXTS[mode]
    names = {"dia": lambda i: f"Das {i}h às {i + 1}h", "semana": lambda i: _WEEKDAYS[i],
             "mes": lambda i: f"Dia {i + 1}"}[mode]
    points = [(x(i), x(i + 1), names(i), cum_cur[i] if i <= last else None,
               cum_prev[i] if i < prev_n else None) for i in range(n)]
    # Pedidos e unidades do período atual até agora (sempre os dois, qualquer que seja a medida).
    orders, units = db.execute(
        select(func.count(func.distinct(Order.id)), func.coalesce(func.sum(OrderItem.quantity), 0))
        .select_from(Order).outerjoin(OrderItem, OrderItem.order_id == Order.id)
        .where(Order.ordered_at >= cur_start, Order.ordered_at < now,
               Order.kanban_status != KanbanStatus.CANCELLED)).one()
    return CompareChart(
        mode=mode, metric=metric, width=width, height=height, today_path=path(cur_pts), yesterday_path=path(prev_pts),
        today_area=area, now_x=cur_pts[-1][0], now_y=cur_pts[-1][1],
        labels=[(x(i), t) for i, t in labels], today_total=cum_cur[last], yesterday_same_time=same_time,
        yesterday_total=cum_prev[-1] if cum_prev else 0, title=title, legend_now=l_now, legend_before=l_before,
        versus=versus, before_total_label=before_total,
        match_label=match, orders=int(orders or 0), units=int(units or 0), points=points,
        revenue=int(db.scalar(select(func.coalesce(func.sum(Order.items_total_cents), 0)).where(
            Order.ordered_at >= cur_start, Order.ordered_at < now,
            Order.kanban_status != KanbanStatus.CANCELLED)) or 0))


@dataclass
class TopProduct:
    title: str
    sku: str
    units: int
    revenue: int
    pct: float  # parte do total do período (unidades ou valor, conforme o filtro), de 0 a 100
    product_id: int | None = None  # para abrir a página do produto
    moved: int | None = None  # posições que subiu (+) ou caiu (−) contra o período anterior; None = novo


# Período do ranking: (valor na URL, texto ao lado do título).
TOP_PERIODS = {"dia": "hoje", "semana": "esta semana", "mes": "este mês"}
# Texto do período anterior, para a dica das setas de posição.
TOP_BEFORE = {"dia": "ontem", "semana": "a semana passada", "mes": "o mês passado"}


def _ranking(db: Session, start: datetime, end: datetime, metric: str):
    """Linhas (sku, título, unidades, valor, id do produto) do período, da mais vendida para a menos."""
    units = func.sum(OrderItem.quantity)
    revenue = func.sum(OrderItem.quantity * OrderItem.unit_price_cents)
    order = revenue if metric == "valor" else units
    return db.execute(
        select(OrderItem.sku, func.max(OrderItem.title), units, revenue, func.max(OrderItem.product_id))
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.ordered_at >= start, Order.ordered_at < end, Order.kanban_status != KanbanStatus.CANCELLED)
        .group_by(OrderItem.sku).order_by(order.desc(), units.desc(), OrderItem.sku)).all()


def top_products(db: Session, today: date, *, period: str = "semana", metric: str = "unidades",
                 limit: int = 5) -> list[TopProduct]:
    """Os mais vendidos do período (hoje, esta semana desde segunda ou este mês), por unidades ou valor.

    Cada um traz quantas posições subiu ou caiu em relação ao período anterior inteiro (ontem,
    semana passada, mês passado); quem não vendeu nada antes aparece como "novo"."""
    from app.models import Product

    period = period if period in TOP_PERIODS else "semana"
    metric = metric if metric in dict(METRICS) else "unidades"
    first = {"dia": today, "semana": today - timedelta(days=today.weekday()), "mes": today.replace(day=1)}[period]
    prev_first = {"dia": today - timedelta(days=1), "semana": first - timedelta(days=7),
                  "mes": _month_start(today, 1)}[period]
    start, _ = local_day_bounds_utc(first)
    _, end = local_day_bounds_utc(today)
    prev_start, _ = local_day_bounds_utc(prev_first)
    rows = _ranking(db, start, end, metric)
    before = {sku: pos for pos, (sku, *_rest) in enumerate(_ranking(db, prev_start, start, metric), 1)}
    # A barra mostra quanto o produto representa do total vendido no período (como em "Por marketplace").
    total = sum(int((v if metric == "valor" else u) or 0) for _s, _t, u, v, _p in rows)
    top = rows[:limit]
    by_sku = dict(db.execute(select(Product.sku, Product.id).where(
        Product.sku.in_([s for s, _t, _u, _v, pid in top if not pid and s]))).all()) if top else {}
    out = []
    for pos, (s, t, u, v, pid) in enumerate(top, 1):
        out.append(TopProduct(
            title=t, sku=s, units=int(u or 0), revenue=int(v or 0),
            pct=round(int((v if metric == "valor" else u) or 0) / total * 100, 1) if total else 0.0,
            product_id=pid or by_sku.get(s), moved=(before[s] - pos) if s in before else None))
    return out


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



# Data por extenso para o modo Apple (15/12/2026), ex.: "Terça-feira, 15 de dezembro".
_LONG_WEEKDAYS = ["Segunda-feira", "Terça-feira", "Quarta-feira", "Quinta-feira", "Sexta-feira", "Sábado", "Domingo"]
_LONG_MONTHS = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto",
                "setembro", "outubro", "novembro", "dezembro"]


def long_date(day) -> str:
    """Dia da semana e data por extenso, ex.: "Terça-feira, 15 de dezembro"."""
    return f"{_LONG_WEEKDAYS[day.weekday()]}, {day.day} de {_LONG_MONTHS[day.month - 1]}"



# ---------------------------------------------------------------------------
# Modo Apple em teste (15/12/2026, "Seguir a prévia"): botão de ação em cada aviso, linha de
# tendência nos cartões de hoje e a faixa com a situação de cada agente.

# Origem do aviso → (página, texto do botão). Só leva a uma página do painel; nada é feito sozinho.
_ALERT_ACTIONS = {
    "despacho": ("/pedidos", "Ver pedidos"),
    "nfe": ("/pedidos", "Ver pedidos"),
    "perguntas": ("/perguntas", "Responder"),
    "perguntas_espera": ("/perguntas", "Responder"),
    "posvenda": ("/pos-venda", "Responder"),
    "devolucoes": ("/devolucoes", "Abrir"),
    "avaliacoes": ("/reputacao", "Abrir"),
    "reputacao": ("/reputacao", "Abrir"),
    "estoque": ("/estoque-precos", "Abrir"),
    "full": ("/estoque-precos", "Abrir"),
    "full_shopee": ("/estoque-precos", "Abrir"),
    "calendario": ("/calendario", "Abrir"),
    "queda_vendas": ("/produtos", "Revisar"),
    "margem": ("/precificacao", "Revisar"),
    "margem_caiu": ("/precificacao", "Revisar"),
    "preco_custo": ("/precificacao", "Revisar"),
    "precos": ("/precificacao", "Revisar"),
    "onix": ("/produtos", "Revisar"),
    "concorrentes": ("/precificacao/concorrentes", "Revisar"),
    "anuncios": ("/anuncios", "Abrir"),
    "compatibilidade": ("/anuncios", "Abrir"),
    "catalogo": ("/anuncios", "Abrir"),
    "publicidade": ("/publicidade", "Abrir"),
    "ml": ("/integracoes", "Ver conta"),
    "shopee": ("/integracoes", "Ver conta"),
    "olist": ("/integracoes", "Ver conta"),
    "relatorio": ("/relatorios", "Abrir"),
}


def alert_action(source: str | None) -> tuple[str, str] | None:
    """Página e texto do botão do aviso (None quando não há página certa para ele)."""
    return _ALERT_ACTIONS.get(source or "")


@dataclass
class Spark:
    """Linha pequena de tendência (últimos dias), desenhada num SVG de 100×28."""

    values: list[float]
    path: str
    up: bool | None  # subiu (True), caiu (False) ou igual / sem dado (None) contra o 1º dia


def _spark(values: list[float]) -> Spark | None:
    if len(values) < 2 or not any(values):
        return None
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1
    step = 100 / (len(values) - 1)
    pts = [f"{i * step:.1f},{24 - (v - lo) / span * 20:.1f}" for i, v in enumerate(values)]
    up = None if values[-1] == values[0] else values[-1] > values[0]
    return Spark(values, "M" + " L".join(pts), up)


def day_sparks(db: Session, today: date, days: int = 8) -> dict[str, Spark | None]:
    """Faturamento, pedidos e ticket médio de cada dia (o último é hoje), para as linhas dos cartões."""
    first = today - timedelta(days=days - 1)
    start, _ = local_day_bounds_utc(first)
    _, end = local_day_bounds_utc(today)
    revenue = [0] * days
    orders = [0] * days
    for ordered_at, total in db.execute(_sales("valor", start, end)):
        i = (to_local(ordered_at).date() - first).days
        if 0 <= i < days:
            revenue[i] += total or 0
            orders[i] += 1
    ticket = [r / o if o else 0 for r, o in zip(revenue, orders)]
    return {"revenue": _spark(revenue), "orders": _spark(orders), "ticket": _spark(ticket)}


@dataclass
class AgentStrip:
    """Um agente na faixa do Resumo: nome, última frase e situação (ok / atencao / erro)."""

    name: str
    summary: str
    state: str
    label: str


def agents_strip(db: Session, limit: int = 4) -> list[AgentStrip]:
    """Agentes ligados, com a situação: erro na última vez > esperando aprovação > em dia."""
    from app.models import Action, Agent, AgentRun
    from app.models.enums import ActionStatus

    agents = list(db.scalars(select(Agent).where(Agent.enabled.is_(True)).order_by(Agent.position, Agent.id)))
    if not agents:
        return []
    latest = select(func.max(AgentRun.id)).group_by(AgentRun.agent_id)
    runs = {r.agent_id: r for r in db.scalars(select(AgentRun).where(AgentRun.id.in_(latest)))}
    pending = dict(db.execute(select(Action.agent_slug, func.count()).where(
        Action.status == ActionStatus.PENDING, Action.agent_slug.is_not(None)).group_by(Action.agent_slug)).all())
    out = []
    for agent in agents:
        run = runs.get(agent.id)
        if run is None:
            continue  # nunca rodou: não tem o que mostrar
        waiting = pending.get(agent.slug, 0)
        if run.status == "erro":
            state, label, text = "erro", "Com erro", "Não deu certo na última vez"
        elif waiting:
            state, label = "atencao", "Precisa de você"
            text = f"{waiting} {'item esperando' if waiting == 1 else 'itens esperando'} aprovação"
        else:
            state, label, text = "ok", "Em dia", run.summary or "Rodou sem novidades"
        out.append(AgentStrip(agent.name, text, state, label))
    order = {"erro": 0, "atencao": 1, "ok": 2}
    out.sort(key=lambda a: order[a.state])
    return out[:limit]


__all__ = ["COMPARE_MODES", "METRICS", "TOP_PERIODS", "TOP_BEFORE", "compare_chart", "top_products", "GoalRing",
           "long_date", "alert_action", "day_sparks", "agents_strip"]
