"""Dados da Visão geral do painel.

Tudo aqui é leitura do banco local (que espelha Olist e marketplaces).
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, object_session, selectinload

from app.config import get_settings
from app.core.text import plural
from app.core.timeutil import local_day_bounds_utc, local_today, to_local, utcnow
from app.agents.config import has_real_data
from app.integrations.mercadolivre.mapping import DISPATCHED_SUBSTATUSES, left_the_store
from app.models import Agent, AgentRun, AiUsage, Alert, IntegrationAccount, Order, OrderItem, Question, Shipment
from app.models.enums import (
    CHANNEL_LABELS,
    KANBAN_COLUMNS,
    KANBAN_LABELS,
    PROVIDER_LABELS,
    AlertSeverity,
    AlertStatus,
    Channel,
    IntegrationStatus,
    KanbanStatus,
    Provider,
    QuestionStatus,
)
from app.services.margin import MarginResult, calculate_margin
from app.services.store_settings import get_setting
from app.services.store_settings import other_costs_cents
from app.services.costs import unit_cost
from app.services.labels import can_print

_SEVERITY_ORDER = {AlertSeverity.CRITICAL: 0, AlertSeverity.WARNING: 1, AlertSeverity.INFO: 2}


@dataclass
class IntegrationView:
    provider: str
    label: str
    status: str
    detail: str
    is_real: bool = False  # conta de verdade (não a da simulação), com token


@dataclass
class OrderCard:
    id: int
    channel: str
    channel_label: str
    external_id: str
    customer: str
    summary: str
    total_cents: int
    time_label: str
    problem: str | None
    is_loss: bool
    units: int = 0  # unidades vendidas no pedido
    shipment_pk: int = 0  # id do envio no painel (para imprimir a etiqueta)
    label_ready: bool = False  # a etiqueta já pode ser impressa pelo painel


@dataclass
class KanbanColumn:
    status: str
    label: str
    orders: list[OrderCard] = field(default_factory=list)


@dataclass
class AgentView:
    slug: str
    name: str
    enabled: bool
    mode: str
    status: str  # ok | erro | pausado | sem_execucao
    metric: str
    last_run_label: str | None
    pending: int = 0  # ações propostas por ele esperando aprovação

    @property
    def needs_you(self) -> bool:
        """Aparece na Visão geral: tem algo esperando você ou deu erro."""
        return self.pending > 0 or self.status == "erro"


@dataclass
class Overview:
    revenue_today_cents: int
    revenue_yesterday_cents: int
    orders_today: int
    avg_margin_pct: float | None
    loss_orders: int
    questions_answered: int
    questions_today: int
    questions_waiting: int
    reputation_ml: str | None
    reputation_shopee: str | None
    reputation_shopee_level: int | None  # 1 Ruim … 4 Excelente (saúde da loja na Shopee)
    alerts: list[Alert]
    agents: list[AgentView]
    ai_cost_today_cents: int
    ai_budget_cents: int
    # true quando há vendas de hoje cuja taxa do marketplace ainda não é conhecida
    fees_missing: bool = False
    tax_configured: bool = True
    dispatch: "DispatchDay | None" = None  # envios do dia (só com conta real)
    units_today: int = 0  # unidades vendidas hoje
    orders_yesterday: int = 0  # pedidos de ontem até o mesmo horário (para comparar)
    margin_yesterday_pct: float | None = None  # margem real de ontem até o mesmo horário

    @property
    def ticket_today_cents(self) -> int | None:
        """Ticket médio de hoje (faturamento ÷ pedidos)."""
        return round(self.revenue_today_cents / self.orders_today) if self.orders_today else None

    @property
    def ticket_yesterday_cents(self) -> int | None:
        """Ticket médio de ontem até o mesmo horário."""
        return round(self.revenue_yesterday_cents / self.orders_yesterday) if self.orders_yesterday else None


# Venda ainda não conferida (o marketplace ainda não informou o valor recebido / as taxas):
# em vez de contar taxa zero (lucro inflado), o painel estima o que a plataforma fica
# com o % real das vendas já conferidas do mesmo marketplace nos últimos 60 dias.
# Sem vendas conferidas suficientes (ex.: Shopee ainda não conectada), usa FALLBACK_RATE.
RATE_WINDOW_DAYS = 60
RATE_MIN_ORDERS = 10
FALLBACK_RATE = 0.25
_RATE_CACHE_SECONDS = 300


def platform_rate(db: Session | None, channel: str) -> tuple[float, bool]:
    """(% que o marketplace fica, se veio de vendas conferidas) — cache curto na sessão."""
    if db is None:
        return FALLBACK_RATE, False
    now = utcnow()
    cache = db.info.get("platform_rates")
    if not cache or (now - cache[0]).total_seconds() > _RATE_CACHE_SECONDS:
        cache = (now, _platform_rates(db, now))
        db.info["platform_rates"] = cache
    rate = cache[1].get(str(channel))
    return (rate, True) if rate is not None else (FALLBACK_RATE, False)


def _platform_rates(db: Session, now: datetime) -> dict[str, float]:
    from datetime import timedelta
    since = now - timedelta(days=RATE_WINDOW_DAYS)
    base = (Order.ordered_at >= since, Order.kanban_status != KanbanStatus.CANCELLED, Order.items_total_cents > 0)
    rates: dict[str, float] = {}
    # Com valor recebido (ML e Shopee): o que foi descontado = preço − recebido.
    rows = db.execute(select(Order.channel, Order.is_demo, func.count(), func.sum(Order.items_total_cents),
                             func.sum(Order.items_total_cents - Order.net_received_cents))
                      .where(*base, Order.net_received_cents.is_not(None))
                      .group_by(Order.channel, Order.is_demo)).all()
    # Sem valor recebido mas com taxa conhecida (outros canais).
    rows += db.execute(select(Order.channel, Order.is_demo, func.count(), func.sum(Order.items_total_cents),
                              func.sum(Order.marketplace_fee_cents + Order.shipping_cost_cents))
                       .where(*base, Order.net_received_cents.is_(None), Order.fees_known.is_(True),
                              Order.channel != Channel.ML)
                       .group_by(Order.channel, Order.is_demo)).all()
    totals: dict[str, list[int]] = {}
    for channel, _demo, count, revenue, withheld in rows:
        t = totals.setdefault(str(channel), [0, 0, 0])
        t[0] += count or 0
        t[1] += int(revenue or 0)
        t[2] += int(withheld or 0)
    for channel, (count, revenue, withheld) in totals.items():
        if count >= RATE_MIN_ORDERS and revenue > 0:
            rates[channel] = min(max(withheld / revenue, 0.0), 0.6)
    return rates


def order_margin(order: Order, tax_rate_pct: float, other_cents: int = 0) -> MarginResult:
    """Margem real de um pedido (custo dos itens vem do cadastro do Olist).

    Mercado Livre com valor recebido conhecido (regra do dono): lucro = o que a loja
    RECEBE pela venda (líquido do Mercado Pago, igual ao "detalhe da venda") − custo do
    Olist − impostos − outros custos − publicidade da venda. Tudo que o Mercado Livre descontou vira taxa (comissão do item) +
    "frete e tarifas" (o resto). Sem o valor recebido, usa taxa + frete informados.
    """
    cost = sum(item.quantity * unit_cost(item.product) for item in order.items)
    fee, shipping = order.marketplace_fee_cents, order.shipping_cost_cents
    if order.net_received_cents is not None:
        withheld = order.items_total_cents - order.net_received_cents
        fee = min(order.marketplace_fee_cents, max(withheld, 0))
        shipping = withheld - fee  # pode ser negativo: bônus de frete pago à loja (ex.: Flex)
    estimated = 0
    if not money_confirmed(order) and order.items_total_cents > 0 and not order.is_demo:
        rate, _ = platform_rate(object_session(order), order.channel)
        expected = round(order.items_total_cents * rate)
        if expected > fee + shipping:
            estimated = expected - fee - shipping
            shipping += estimated
    return calculate_margin(
        revenue_cents=order.items_total_cents,
        fee_cents=fee,
        shipping_cents=shipping,
        cost_cents=cost,
        tax_rate_pct=tax_rate_pct,
        other_cents=other_cents if order.items_total_cents > 0 else 0,
        ads_cents=order.ads_cost_cents or 0,
        estimated_cents=estimated,
    )


def money_confirmed(order: Order) -> bool:
    """O valor de taxas e frete desta venda é o real? (ML: precisa do valor recebido.)"""
    if order.channel == Channel.ML:
        return order.net_received_cents is not None
    return order.fees_known


def _margin_pct(db: Session, start: datetime, end: datetime, tax_rate: float, other) -> float | None:
    """Margem real (lucro ÷ faturamento) dos pedidos do período, ou None sem vendas."""
    margins = [order_margin(o, tax_rate, other) for o in _orders_between(db, start, end)]
    revenue = sum(m.revenue_cents for m in margins)
    return sum(m.profit_cents for m in margins) / revenue * 100 if revenue else None


def _orders_between(db: Session, start: datetime, end: datetime, channel: str | None = None) -> list[Order]:
    """Pedidos do período, sem os cancelados."""
    stmt = (
        select(Order)
        .where(Order.ordered_at >= start, Order.ordered_at < end,
               Order.kanban_status != KanbanStatus.CANCELLED)
        .options(selectinload(Order.items).selectinload(OrderItem.product))
        .order_by(Order.ordered_at.desc())
    )
    if channel:
        stmt = stmt.where(Order.channel == channel)
    return list(db.scalars(stmt))


def integrations(db: Session) -> list[IntegrationView]:
    """Status das contas conectadas, na ordem do menu lateral."""
    # Conta real tem prioridade sobre a conta fictícia da simulação.
    accounts: dict[str, IntegrationAccount] = {}
    for account in db.scalars(select(IntegrationAccount).order_by(IntegrationAccount.is_demo.desc())):
        accounts[account.provider] = account
    views = []
    for provider in (Provider.ML, Provider.SHOPEE, Provider.OLIST):
        account = accounts.get(provider)
        if account is None or (not account.is_demo and not account.access_token_enc):
            views.append(IntegrationView(provider, PROVIDER_LABELS[provider],
                                         IntegrationStatus.DISCONNECTED, "Não conectado"))
            continue
        detail = {
            IntegrationStatus.OK: "Conectado",
            IntegrationStatus.ERROR: "Com erro",
            IntegrationStatus.DISCONNECTED: "Desconectado",
        }.get(account.status, account.status)
        if account.status == IntegrationStatus.OK and account.last_ok_at and not account.is_demo:
            detail = f"Atualizado {to_local(account.last_ok_at).strftime('%H:%M')}"
        views.append(IntegrationView(provider, PROVIDER_LABELS[provider], account.status, detail,
                                     is_real=not account.is_demo))
    return views


SHIPPED_STATUSES = {"shipped", "delivered"}
# Pronto para sair: Shopee com documento de envio gerado ("printed"); ML com etiqueta impressa.
ML_PACKED_SUBSTATUSES = {"printed", "ready_for_pickup"}
WAITING_STATUSES = {"pending", "handling", "ready_to_ship"}
SHOPEE_WINDOW = timedelta(hours=24)  # "Dentro das 24h" da Shopee


@dataclass
class DispatchDay:
    """Resumo dos envios do dia (para o quadro e para o Alerta de despacho)."""

    to_ship: int = 0  # prazo hoje e ainda não saiu
    shipped: int = 0  # já despachado hoje
    late: int = 0  # prazo vencido e ainda não saiu


def _shipment_cards(db: Session, channel: str | None) -> tuple[list[KanbanColumn], DispatchDay]:
    """Quadro "Envios de hoje": pedidos com PRAZO DE DESPACHO hoje + atrasados.

    O dia de envio vem do marketplace (SLA de cada envio), não da data da venda.
    Envios Full ficam de fora (quem despacha é o Mercado Livre).
    """
    columns = {status: KanbanColumn(status, KANBAN_LABELS[status]) for status in KANBAN_COLUMNS}
    day = DispatchDay()
    # Mercado Livre e Shopee informam o prazo de despacho; outros canais ficam de fora.
    channels = [Channel.ML, Channel.SHOPEE] if channel is None else [channel]
    if not set(channels) <= {Channel.ML, Channel.SHOPEE}:
        return list(columns.values()), day
    now = utcnow()
    start, end = local_day_bounds_utc(local_today())
    tax_rate = float(get_setting(db, "tax_rate_pct") or 0)
    other = other_costs_cents(db)
    # Shopee: "Dentro das 24h" em Envio em massa é o que precisa sair hoje (o ship_by_date costuma cair na
    # manhã seguinte), então conta o prazo até daqui a 24 horas — pedido do dono, 18/12/2026. ML: prazo de hoje.
    shopee_end = max(end, now + SHOPEE_WINDOW)
    waiting = and_(Shipment.status.in_(WAITING_STATUSES),
                   or_(Shipment.substatus.is_(None), Shipment.substatus.not_in(DISPATCHED_SUBSTATUSES)))
    rows = db.scalars(select(Shipment).where(
        Shipment.channel.in_(channels),
        or_(Shipment.logistic_type.is_(None), Shipment.logistic_type != "fulfillment"),
        or_(
            # ainda não saiu e o prazo é hoje (ou já venceu)
            and_(waiting, Shipment.channel != Channel.SHOPEE, Shipment.dispatch_deadline < end),
            # (sem os não pagos: a Shopee só manda enviar depois do pagamento)
            and_(waiting, Shipment.channel == Channel.SHOPEE, Shipment.status != "pending",
                 Shipment.dispatch_deadline < shopee_end),
            # saiu hoje (mesmo que o prazo fosse outro dia)
            and_(Shipment.shipped_at >= start, Shipment.shipped_at < end),
            # saiu (enviado, ou coletado/no centro), sem data de saída conhecida, e o prazo era hoje
            and_(or_(Shipment.status.in_(SHIPPED_STATUSES), Shipment.substatus.in_(DISPATCHED_SUBSTATUSES)),
                 Shipment.shipped_at.is_(None),
                 Shipment.dispatch_deadline >= start, Shipment.dispatch_deadline < end),
        )).order_by(Shipment.dispatch_deadline))
    for row in rows:
        order = db.scalar(select(Order).where(Order.channel == row.channel, Order.external_id == row.order_ref)
                          .options(selectinload(Order.items).selectinload(OrderItem.product)))
        deadline = to_local(row.dispatch_deadline) if row.dispatch_deadline else None
        problem = order.problem_note if order else None
        if is_shipped(row, order):
            status, label = KanbanStatus.SHIPPED, "enviado"
            day.shipped += 1
        else:
            # Shopee: só o documento de envio decide (gerado = Embalado; não gerado = Em aberto), como no
            # Envio em massa → Gerar documento. A nota "Faturada" no Olist não conta (pedido do dono, 18/12/2026).
            # Mercado Livre: igual à tela de Vendas do ML — etiqueta impressa, esperando a coleta
            # (ready_for_pickup/printed) = Embalado; nota pendente ou etiqueta por imprimir = Em aberto.
            # A nota "Faturado" no Olist não decide (diagnóstico real de 18/12/2026: 54 ready_for_pickup
            # = 54 embalados no ML; 2 ready_to_print + 1 invoice_pending = 3 em aberto).
            packed = row.substatus in ML_PACKED_SUBSTATUSES
            status = KanbanStatus.PROBLEM if problem else (KanbanStatus.PACKED if packed else KanbanStatus.TO_PICK)
            if is_late(row, now):
                # Atrasado vai para "Com problema" (pedido do dono, 18/12/2026 — depois de testar na coluna
                # do marketplace). Só é atrasado quando o ML não diz "a tempo" (is_late).
                status = KanbanStatus.PROBLEM
                last = to_local(final_deadline(row))
                problem = problem or (f"Prazo venceu {last:%d/%m às %H:%M}" if last.date() != local_today()
                                      else f"Prazo venceu às {last:%H:%M}")
                label = "atrasado"
                day.late += 1
            else:
                if deadline and is_pickup(row):
                    # Coleta: mostra a janela do motorista, ex.: "coleta 12:00–14:00"
                    last = to_local(final_deadline(row))
                    label = (f"coleta {deadline:%H:%M}–{last:%H:%M}" if deadline.date() == local_today()
                             else f"coleta {deadline:%d/%m %H:%M}–{last:%H:%M}")
                else:
                    label = (f"até {deadline:%H:%M}" if deadline.date() == local_today()
                             else f"até {deadline:%d/%m %H:%M}") if deadline else "hoje"
                    if row.dispatch_deadline and row.dispatch_deadline <= now:
                        label = "no prazo (Mercado Livre)"  # horário passou, mas o ML diz que está a tempo
                day.to_ship += 1
        if order and order.items:
            first, extra = order.items[0].title, len(order.items) - 1
            summary = first + (f" + {plural(extra, 'item', 'itens')}" if extra > 0 else "")
        else:
            summary = "Pedido ainda não importado do Olist"
        columns[status].orders.append(OrderCard(
            id=order.id if order else 0, channel=row.channel, channel_label=CHANNEL_LABELS[row.channel],
            external_id=row.order_ref, customer=order.customer_short_name if order else "—", summary=summary,
            total_cents=order.items_total_cents if order else 0, time_label=label, problem=problem,
            is_loss=order_margin(order, tax_rate, other).is_loss if order else False,
            units=sum(i.quantity or 0 for i in order.items) if order else 0,
            shipment_pk=row.id, label_ready=status != KanbanStatus.SHIPPED and can_print(row)))
    return list(columns.values()), day


# Quanto tempo vale o "a tempo" do Mercado Livre depois de lido (os envios são relidos a cada 15 min).
SLA_TRUST = timedelta(minutes=30)
# Coleta do Mercado Livre: a loja tem duas janelas por dia (12h–14h e 15h–17h, tela "Envios de hoje" do
# ML). A API só informa o INÍCIO da janela (SLA expected_date) e manda lead_time.pickup_promise vazio
# (diagnóstico real de 18/12/2026), então o fim é o início + 2 horas (pedido do dono, 18/12/2026).
PICKUP_WINDOW = timedelta(hours=2)


def is_pickup(row: Shipment) -> bool:
    """Envio por Coleta do Mercado Livre (o motorista passa numa janela de horário)?"""
    return row.channel == Channel.ML and row.logistic_type == "cross_docking"


def final_deadline(row: Shipment):
    """Até quando o pedido pode sair: na Coleta, o fim da janela (início + 2 h); nos outros, o prazo."""
    if not row.dispatch_deadline:
        return None
    return row.dispatch_deadline + PICKUP_WINDOW if is_pickup(row) else row.dispatch_deadline


def is_late(row: Shipment, now) -> bool:
    """O prazo de despacho venceu? Na Coleta vale o fim da janela (12h → 14h, 15h → 17h). Se o próprio
    Mercado Livre disse há pouco que o envio está "a tempo" (SLA on_time/early), não é atraso; se disse
    "atrasado" (delayed), é (pedido do dono, 18/12/2026)."""
    if not row.dispatch_deadline or row.dispatch_deadline > now:
        return False
    fresh = row.checked_at and row.checked_at >= now - SLA_TRUST
    if fresh and row.sla_status in ("on_time", "early"):
        return False
    if row.sla_status == "delayed":
        return True
    return final_deadline(row) <= now


def is_shipped(row: Shipment, order: Order | None) -> bool:
    """Saiu da loja? Vale o Mercado Livre (enviado, ou coletado/no centro) OU o Olist ("Enviado"/"Entregue")."""
    return left_the_store(row.status, row.substatus) or bool(order and order.kanban_status == KanbanStatus.SHIPPED)


def dispatch_day(db: Session) -> DispatchDay:
    """Quantos pedidos precisam sair hoje, quantos já saíram e quantos estão atrasados."""
    return _shipment_cards(db, None)[1]


def kanban(db: Session, channel: str | None = None) -> list[KanbanColumn]:
    """Quadro da Visão geral, com filtro opcional por marketplace.

    Com conta real conectada: "Envios de hoje" (pelo prazo de despacho do marketplace).
    Na simulação: os pedidos fictícios do dia.
    """
    if channel not in (None, Channel.ML, Channel.SHOPEE, Channel.OTHER):
        channel = None
    if has_real_data(db):
        return _shipment_cards(db, channel)[0]
    start, end = local_day_bounds_utc(local_today())
    tax_rate = float(get_setting(db, "tax_rate_pct") or 0)
    other = other_costs_cents(db)
    columns = {status: KanbanColumn(status, KANBAN_LABELS[status]) for status in KANBAN_COLUMNS}
    for order in _orders_between(db, start, end, channel):
        first = order.items[0].title if order.items else "Pedido"
        extra = len(order.items) - 1
        summary = first + (f" + {plural(extra, 'item', 'itens')}" if extra > 0 else "")
        card = OrderCard(
            id=order.id,
            channel=order.channel,
            channel_label=CHANNEL_LABELS.get(Channel(order.channel), order.channel),
            external_id=order.external_id,
            customer=order.customer_short_name,
            summary=summary,
            total_cents=order.items_total_cents,
            time_label=to_local(order.ordered_at).strftime("%H:%M"),
            problem=order.problem_note,
            is_loss=order_margin(order, tax_rate, other).is_loss,
            units=sum(i.quantity or 0 for i in order.items),
        )
        columns.get(KanbanStatus(order.kanban_status), columns[KanbanStatus.PROBLEM]).orders.append(card)
    return list(columns.values())


def _agents(db: Session) -> list[AgentView]:
    agents = list(db.scalars(select(Agent).order_by(Agent.position)))
    # Última execução de cada agente.
    latest_ids = select(func.max(AgentRun.id)).group_by(AgentRun.agent_id)
    runs = {r.agent_id: r for r in db.scalars(select(AgentRun).where(AgentRun.id.in_(latest_ids)))}
    from app.models.action import Action
    from app.models.enums import ActionStatus
    pending = dict(db.execute(
        select(Action.agent_slug, func.count()).where(Action.status == ActionStatus.PENDING)
        .group_by(Action.agent_slug)).all())
    views = []
    for agent in agents:
        run = runs.get(agent.id)
        if not agent.enabled:
            status = "pausado"
        elif run is None:
            status = "sem_execucao"
        else:
            status = run.status
        views.append(AgentView(
            slug=agent.slug,
            name=agent.name,
            enabled=agent.enabled,
            mode=agent.mode,
            status=status,
            metric=(run.summary if run and run.summary else "Ainda não rodou"),
            last_run_label=to_local(run.finished_at or run.started_at).strftime("%H:%M") if run else None,
            pending=pending.get(agent.slug, 0),
        ))
    return views


def open_alerts(db: Session) -> list[Alert]:
    """Avisos abertos, do mais urgente para o menos (e os mais novos primeiro)."""
    return sorted(
        db.scalars(select(Alert).where(Alert.status == AlertStatus.OPEN)),
        key=lambda a: (_SEVERITY_ORDER.get(AlertSeverity(a.severity), 9), -a.id),
    )


def overview(db: Session) -> Overview:
    """Números e listas da Visão geral."""
    today = local_today()
    start, end = local_day_bounds_utc(today)
    now = utcnow()
    tax_rate = float(get_setting(db, "tax_rate_pct") or 0)
    other = other_costs_cents(db)

    orders_today = _orders_between(db, start, end)
    margins = [order_margin(o, tax_rate, other) for o in orders_today]
    revenue = sum(m.revenue_cents for m in margins)
    profit = sum(m.profit_cents for m in margins)

    # Faturamento de ontem até o mesmo horário, para comparar de forma justa.
    y_start = start - (end - start)
    y_now = min(now - (end - start), start)
    revenue_yesterday = db.scalar(
        select(func.coalesce(func.sum(Order.items_total_cents), 0)).where(
            Order.ordered_at >= y_start, Order.ordered_at < y_now,
            Order.kanban_status != KanbanStatus.CANCELLED,
        )
    )

    q_today = db.scalar(select(func.count()).select_from(Question).where(
        Question.asked_at >= start, Question.asked_at < end))
    q_answered = db.scalar(select(func.count()).select_from(Question).where(
        Question.asked_at >= start, Question.asked_at < end,
        Question.status.in_([QuestionStatus.ANSWERED, QuestionStatus.SIMULATED])))
    q_waiting = db.scalar(select(func.count()).select_from(Question).where(
        Question.status.in_([QuestionStatus.NEW, QuestionStatus.PROPOSED, QuestionStatus.HUMAN])))

    accounts = {a.provider: a for a in db.scalars(
        select(IntegrationAccount).order_by(IntegrationAccount.is_demo.desc()))}
    ml, shopee = accounts.get(Provider.ML), accounts.get(Provider.SHOPEE)
    rep_ml = (ml.extra or {}).get("reputation_label") if ml else None
    shopee_extra = (shopee.extra or {}) if shopee else {}
    rating = shopee_extra.get("rating")
    parts = [f"{rating:.1f}".replace(".", ",") + " ★" if rating else None, shopee_extra.get("performance_label")]
    rep_shopee = " · ".join(p for p in parts if p) or None

    alerts = open_alerts(db)

    ai_millicents = db.scalar(select(func.coalesce(func.sum(AiUsage.cost_brl_millicents), 0)).where(
        AiUsage.at >= start, AiUsage.at < end))

    return Overview(
        revenue_today_cents=revenue,
        revenue_yesterday_cents=int(revenue_yesterday or 0),
        orders_today=len(orders_today),
        units_today=sum(i.quantity or 0 for o in orders_today for i in o.items),
        orders_yesterday=int(db.scalar(select(func.count()).select_from(Order).where(
            Order.ordered_at >= y_start, Order.ordered_at < y_now,
            Order.kanban_status != KanbanStatus.CANCELLED)) or 0),
        avg_margin_pct=(profit / revenue * 100) if revenue else None,
        margin_yesterday_pct=_margin_pct(db, y_start, y_now, tax_rate, other),
        loss_orders=sum(1 for m in margins if m.is_loss),
        questions_answered=q_answered or 0,
        questions_today=q_today or 0,
        questions_waiting=q_waiting or 0,
        reputation_ml=rep_ml,
        reputation_shopee=rep_shopee,
        reputation_shopee_level=shopee_extra.get("performance_level"),
        alerts=alerts,
        agents=_agents(db),
        ai_cost_today_cents=round((ai_millicents or 0) / 1000),
        ai_budget_cents=round(get_settings().ai_daily_budget_brl * 100),
        fees_missing=any(not o.fees_known for o in orders_today),
        tax_configured=tax_rate > 0,
        dispatch=dispatch_day(db) if has_real_data(db) else None,
    )
