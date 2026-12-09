"""Correção de preço: quanto falta para cada anúncio chegar na margem desejada e o plano semanal.

Regra do dono (03/12/2026):
- Não subir tudo de uma vez: no máximo 3% do preço atual por semana, até chegar no preço ideal
  (senão o anúncio para de vender). Alguns chegam em 1 semana, outros levam uns 2 meses.
- Produto SEM venda nos últimos 30 dias pode ir direto ao preço ideal (não tem venda para perder).
- Cada passo tem uma caixinha (em todas as semanas: às vezes dá para fazer dois ajustes na mesma
  semana). O plano parte do maior entre o preço atual do anúncio e o último passo marcado; os passos
  feitos ficam à esquerda, em verde, como histórico.

Conta da margem (a mesma da calculadora, ``app/services/pricing_calc.py``):
    margem = (preço − taxa do marketplace − frete pago pela loja − custo − imposto − outros) / preço
- Mercado Livre: taxa e frete da referência oficial de preço do anúncio (quando o painel já leu);
  sem ela, a % de reserva da Tabela de taxas (estimativa).
- Shopee: tabela de taxas por faixa de preço (Precificação → Tabela de taxas).
- Taxa REAL (regra do dono, 04/12/2026): o marketplace divulga uma taxa padrão, mas cobra diferente
  (principalmente a Shopee). Se o anúncio vendeu nos últimos 30 dias com o valor recebido já
  conferido, o painel compara o que foi descontado de verdade (preço − valor recebido) com o que a
  tabela daria nas mesmas vendas e soma a diferença (mediana das vendas, para uma venda estranha não
  puxar tudo): Mercado Livre em R$ por venda (é quase sempre frete, que não cresce com o preço);
  Shopee em % do preço (comissões de programas e campanhas). Vendas com devolução/reembolso (o
  marketplace "ficou" com mais de 60% ou devolveu dinheiro) ficam de fora. Sem venda: tabela.
- Custo: Onix (sem ele, Olist). Imposto e "outros custos por venda": Contas conectadas.
Publicidade: a pessoa informa um % do preço (campo "Publicidade" na tela); vazio = 0.
Só leitura: nada muda nos anúncios.

Faixas de taxa da Shopee (regra do dono, 03/12/2026): a taxa muda por faixa de preço (até R$ 79,99:
20% + R$ 4; acima: 14% + R$ 16...). Logo acima de cada faixa existe uma "zona ruim": o preço é maior,
mas sobra MENOS do que no teto da faixa de baixo (ex.: R$ 84 rende menos que R$ 79,99). O plano:
- nunca para dentro da zona ruim: um passo que cairia nela fica no teto da faixa (R$ 79,99);
- se o preço ideal cai na zona ruim, o ideal vira o teto da faixa (rende mais e é mais barato);
- para passar da faixa, o passo pula direto para o fim da zona ruim (avisado na tela);
- se o anúncio já está na zona ruim, a tela avisa que baixar para o teto dá mais lucro.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.timeutil import local_today
from app.models import Listing, Order, OrderItem, PriceFix, PriceReference, Product, StockSnapshot
from app.models.enums import Channel, KanbanStatus
from app.services.costs import unit_cost
from app.services.marketplace_fees import load_fees
from app.services.pricing_calc import Costs, band_fee, evaluate, flat_fee, price_for, round_up_price
from app.services.pricing_calc import Channel as PriceChannel
from app.services.search import matches, terms
from app.services.store_settings import get_setting, other_costs_cents, set_setting

WEEKLY_PCT = 3.0       # subida máxima por semana (% do preço atual)
SALES_DAYS = 30        # "sem venda" = nenhuma venda nestes dias
MAX_WEEKS = 52
SHOW_STEPS = 10   # passos a fazer mostrados; o resto vira um quadrado "+N semanas"
SHOW_HISTORY = 6  # passos já feitos mostrados à esquerda
TARGET_KEY = "correcao_margem_alvo"
ADS_KEY = "correcao_ads_pct"  # publicidade em % do preço (entra na conta da margem)
ENDING_KEY = "correcao_final_90"

SORTS = {
    "longe": "Mais longe da margem",
    "perto": "Mais perto da margem",
    "acima": "Mais acima da margem",
    "vendidos": "Mais vendidos (unidades)",
    "vendidos_rs": "Mais vendidos (R$)",
    "estoque_maior": "Maior estoque",
    "estoque_menor": "Menor estoque",
    "semanas": "Mais semanas até o ideal",
}
SHOWS = {
    "abaixo": "Abaixo da margem",
    "acima": "Na margem ou acima",
    "esta_semana": "Para corrigir esta semana",
    "corrigidos": "Já corrigidos esta semana",
    "sem_vendas": "Sem vendas em 30 dias",
    "estoque_zero": "Estoque zero",
    "sem_custo": "Sem custo (não dá para calcular)",
    "faixa_ruim": "Shopee: preço numa faixa ruim de taxa",
    "todos": "Todos",
}


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def get_target(db: Session) -> float:
    try:
        return float(get_setting(db, TARGET_KEY) or 20.0)
    except (TypeError, ValueError):
        return 20.0


def get_ending_90(db: Session) -> bool:
    value = get_setting(db, ENDING_KEY)
    return True if value is None else bool(value)


def get_ads_pct(db: Session) -> float:
    try:
        return float(get_setting(db, ADS_KEY) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def save_options(db: Session, target_pct: float, ending_90: bool, ads_pct: float | None = None) -> None:
    set_setting(db, TARGET_KEY, round(max(0.0, min(target_pct, 90.0)), 2))
    set_setting(db, ENDING_KEY, bool(ending_90))
    if ads_pct is not None:
        set_setting(db, ADS_KEY, round(max(0.0, min(ads_pct, 60.0)), 2))


@dataclass(frozen=True)
class Zone:
    """Zona ruim logo acima de uma faixa de taxa: de ``ceiling`` (exclusive) até ``end`` (exclusive)."""
    ceiling: int  # teto da faixa de baixo (ex.: 7999)
    end: int      # primeiro preço acima que rende pelo menos o mesmo que o teto

    def contains(self, price: int) -> bool:
        return self.ceiling < price < self.end


def bad_zones(costs: Costs, channel: PriceChannel, ceilings: list[int], *, ending_90: bool = True) -> list[Zone]:
    """Para cada teto de faixa, até onde vai a zona em que sobra menos do que no teto."""
    zones = []
    for ceiling in sorted(c for c in ceilings if c):
        base = evaluate(costs, channel, ceiling).profit_cents
        price = ceiling + 1
        limit = int(ceiling * 1.6)
        while price <= limit and evaluate(costs, channel, price).profit_cents < base:
            price += 10
        if price <= ceiling + 1:
            continue  # subir de faixa não piora nada aqui
        while price > ceiling + 1 and evaluate(costs, channel, price - 1).profit_cents >= base:
            price -= 1
        end = round_up_price(price, True) if ending_90 else price
        zones.append(Zone(ceiling, end))
    return zones


def _zone_of(price: int, zones: list[Zone]) -> Zone | None:
    return next((z for z in zones if z.contains(price)), None)


def weekly_steps(current: int, ideal: int, sold: int, *, ending_90: bool = True,
                 weekly_pct: float = WEEKLY_PCT, zones: list[Zone] | None = None) -> list[int]:
    """Preços de cada semana até o ideal (o último é o próprio ideal). Vazio = já está no ideal.

    ``zones``: zonas ruins das faixas da Shopee — nenhum passo para dentro delas.
    """
    zones = zones or []
    if current <= 0 or ideal <= current:
        return []
    if sold == 0:
        return [ideal]
    steps, price = [], current
    while price < ideal and len(steps) < MAX_WEEKS:
        nxt = int(price * (1 + weekly_pct / 100))
        if ending_90:
            # ,90 sem passar dos 3%: o ,90 logo abaixo — desde que não perca mais da metade da subida
            # (senão fica o valor exato dos 3%, para o plano não andar devagar demais).
            down = (nxt // 100) * 100 - 10 if nxt % 100 < 90 else (nxt // 100) * 100 + 90
            if down - price >= (nxt - price) / 2:
                nxt = down
        nxt = max(nxt, price + 1)
        if nxt >= ideal:
            nxt = ideal
        near = next((z for z in zones if price < z.ceiling and z.ceiling * 0.98 <= nxt <= z.ceiling), None)
        if near is not None and nxt < ideal:
            nxt = near.ceiling  # a menos de 2% do teto: vai direto ao teto (sem passo de centavos depois)
        zone = _zone_of(nxt, zones)
        if zone is not None:
            # Não para na zona ruim: fica no teto da faixa; se já está no teto (ou acima), pula a zona.
            nxt = zone.ceiling if price < zone.ceiling else min(max(zone.end, price + 1), max(ideal, zone.end))
        steps.append(nxt)
        price = nxt
    return steps


@dataclass
class Step:
    week: date
    price_cents: int
    note: str | None = None  # ex.: "teto da faixa da Shopee" / "pula a faixa ruim"


@dataclass
class FixRow:
    listing: Listing
    product: Product | None
    current_cents: int
    cost_cents: int
    margin_pct: float | None
    ideal_cents: int | None
    sold_units: int
    sold_cents: int
    stock: int | None
    estimated_fee: bool
    steps: list[Step] = field(default_factory=list)         # passos a fazer
    done: list[PriceFix] = field(default_factory=list)      # passos já feitos (mais antigos primeiro)
    fee_sales: int = 0                # vendas conferidas usadas na taxa real
    now_calc: object | None = None    # conta no preço atual (pricing_calc.Result)
    ideal_calc: object | None = None  # conta no preço ideal
    real_fee_pct: float | None = None   # o que o marketplace descontou de verdade (% do preço)
    table_fee_pct: float | None = None  # o que a tabela daria nas mesmas vendas (% do preço)
    zone_warning: Zone | None = None  # o preço de hoje está numa zona ruim da Shopee
    ideal_at_ceiling: bool = False    # o ideal virou o teto de uma faixa (rende mais que acima dela)
    inputs: tuple | None = None       # (Costs, canal com as taxas) — para a margem em outro preço

    def margin_at(self, price_cents: int) -> float | None:
        """Margem (%) se o anúncio for vendido por ``price_cents`` (mesma conta da tela)."""
        if not self.inputs or not price_cents:
            return None
        return evaluate(self.inputs[0], self.inputs[1], price_cents).margin_pct

    @property
    def suspicious(self) -> bool:
        """Preço ideal mais que o dobro do atual: vale conferir custo e taxas antes de seguir."""
        return bool(self.ideal_cents and self.current_cents and self.ideal_cents > 2 * self.current_cents)

    @property
    def gap_cents(self) -> int:
        return (self.ideal_cents - self.current_cents) if self.ideal_cents else 0

    @property
    def gap_pct(self) -> float:
        return self.gap_cents / self.current_cents * 100 if self.current_cents and self.ideal_cents else 0.0

    @property
    def below(self) -> bool:
        return bool(self.ideal_cents) and self.current_cents < self.ideal_cents

    @property
    def done_this_week(self) -> list[PriceFix]:
        week = monday(local_today())
        return [f for f in self.done if f.week == week]

    @property
    def this_week(self) -> Step | None:
        """Passo previsto para esta semana e ainda não feito."""
        return self.steps[0] if self.steps and self.steps[0].week == monday(local_today()) else None

    @property
    def weeks(self) -> int:
        return len(self.steps)

    @property
    def shown_steps(self) -> list[Step]:
        return self.steps[:SHOW_STEPS]

    @property
    def hidden_steps(self) -> int:
        return max(0, len(self.steps) - SHOW_STEPS)

    @property
    def history(self) -> list[PriceFix]:
        return self.done[-SHOW_HISTORY:]

    @property
    def channel_label(self) -> str:
        return "Shopee" if self.listing.channel == Channel.SHOPEE else "Mercado Livre"


def _ceilings(db: Session) -> list[int]:
    """Tetos das faixas da Shopee (ex.: 7999, 9999, 19999), da Tabela de taxas."""
    return [b["max"] for b in load_fees(db)["shopee"]["bands"] if b.get("max")]


def _channels(db: Session):
    fees = load_fees(db)
    refs = {r.item_id: r for r in db.scalars(select(PriceReference).where(PriceReference.channel == Channel.ML))}
    shopee = PriceChannel("Shopee", band_fee(fees["shopee"]["bands"]))
    ml_fallback = float(fees["ml_classico"]["fallback_pct"])

    def for_listing(listing: Listing) -> tuple[PriceChannel, bool]:
        if listing.channel == Channel.SHOPEE:
            return shopee, False
        ref = refs.get(listing.item_id)
        if ref and ref.fee_pct is not None and ref.ship_cost_cents is not None:
            # Tarifa e frete reais do anúncio, lidos do ML (sync_listing_costs, 09/12/2026).
            return PriceChannel("Mercado Livre", flat_fee(ref.fee_pct, ref.fee_fixed_cents or 0),
                                shipping_cents=ref.ship_cost_cents), False
        if ref and ref.selling_fee_cents and ref.suggested_cents:
            pct = ref.selling_fee_cents / ref.suggested_cents * 100
            return PriceChannel("Mercado Livre", flat_fee(pct), shipping_cents=ref.shipping_fee_cents or 0), False
        return PriceChannel("Mercado Livre", flat_fee(ml_fallback)), True

    return for_listing


def _sales(db: Session, demo: bool) -> dict[tuple[str, int], tuple[int, int]]:
    """(canal, produto) → (unidades, R$) nos últimos 30 dias."""
    since = utcnow() - timedelta(days=SALES_DAYS)
    rows = db.execute(select(Order.channel, OrderItem.product_id, func.sum(OrderItem.quantity),
                             func.sum(OrderItem.quantity * OrderItem.unit_price_cents))
                      .join(Order, Order.id == OrderItem.order_id)
                      .where(Order.ordered_at >= since, Order.is_demo.is_(demo),
                             Order.kanban_status != KanbanStatus.CANCELLED, OrderItem.product_id.is_not(None))
                      .group_by(Order.channel, OrderItem.product_id)).all()
    return {(str(ch), pid): (int(u or 0), int(v or 0)) for ch, pid, u, v in rows}


@dataclass
class SoldLine:
    unit_price: int
    quantity: int
    withheld: int  # parte do que o marketplace descontou que cabe a esta linha


OUTLIER_MAX = 0.60   # descontou mais de 60% do pedido: devolução/reembolso — fora da conta
OUTLIER_MIN = -0.05  # o marketplace "pagou" mais que o preço: ajuste/bônus — fora da conta


def _real_fees(db: Session, demo: bool) -> dict[tuple[str, int], list[SoldLine]]:
    """(canal, produto) → linhas vendidas nos últimos 30 dias com o desconto REAL do marketplace.

    Só vendas com o dinheiro conferido (ML: valor recebido do Mercado Pago; Shopee: taxa da venda).
    Pedido com vários produtos: o desconto é dividido pelo valor de cada item. Pedidos com devolução
    ou reembolso (desconto acima de 60% do valor, ou negativo) ficam de fora.
    """
    from sqlalchemy.orm import selectinload

    from app.services.dashboard import money_confirmed

    since = utcnow() - timedelta(days=SALES_DAYS)
    out: dict[tuple[str, int], list[SoldLine]] = defaultdict(list)
    for order in db.scalars(select(Order).where(Order.ordered_at >= since, Order.is_demo.is_(demo),
                                                Order.kanban_status != KanbanStatus.CANCELLED,
                                                Order.items_total_cents > 0)
                            .options(selectinload(Order.items))):
        if not money_confirmed(order):
            continue
        if order.net_received_cents is not None:
            withheld = order.items_total_cents - order.net_received_cents
        else:
            withheld = (order.marketplace_fee_cents or 0) + (order.shipping_cost_cents or 0)
        rate = withheld / order.items_total_cents
        if rate > OUTLIER_MAX or rate < OUTLIER_MIN:
            continue
        total = sum(i.quantity * i.unit_price_cents for i in order.items) or order.items_total_cents
        for item in order.items:
            if not item.product_id or not total:
                continue
            value = item.quantity * item.unit_price_cents
            out[(str(order.channel), item.product_id)].append(
                SoldLine(item.unit_price_cents, item.quantity, round(withheld * value / total)))
    return out


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    n = len(ordered)
    return (ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2) if n else 0.0


def _with_real_fee(channel: PriceChannel, lines: list[SoldLine], *, per_sale: bool
                   ) -> tuple[PriceChannel, float, float]:
    """Ajusta a taxa da tabela pelo que foi cobrado de verdade. Devolve (canal ajustado, real %, tabela %).

    ``per_sale`` (Mercado Livre): a diferença vira R$ por unidade vendida (frete); senão (Shopee),
    vira % do preço. Usa a mediana das vendas, para uma venda fora da curva não distorcer.
    """
    revenue = sum(l.unit_price * l.quantity for l in lines)
    actual = sum(l.withheld for l in lines)
    modeled_total, diffs = 0, []
    for l in lines:
        pct, fixed = channel.fee(l.unit_price)
        modeled = round(l.unit_price * l.quantity * pct / 100) + fixed * l.quantity + channel.shipping_cents
        modeled_total += modeled
        diff = l.withheld - modeled
        diffs.append(diff / l.quantity if per_sale else diff / (l.unit_price * l.quantity) * 100)
    extra = _median(diffs)
    base_fee = channel.fee
    if per_sale:
        extra_cents = int(max(-5000, min(15000, round(extra))))
        adjusted = PriceChannel(channel.name, base_fee, shipping_cents=channel.shipping_cents,
                                extra_cents=channel.extra_cents + extra_cents, source="real")
    else:
        extra_pct = max(-10.0, min(15.0, extra))

        def fee(price: int) -> tuple[float, int]:
            pct, fixed = base_fee(price)
            return max(0.0, pct + extra_pct), fixed

        adjusted = PriceChannel(channel.name, fee, shipping_cents=channel.shipping_cents,
                                extra_cents=channel.extra_cents, source="real")
    return adjusted, actual / revenue * 100, modeled_total / revenue * 100


def _stock(db: Session) -> dict[int, int]:
    latest = select(func.max(StockSnapshot.id)).group_by(StockSnapshot.product_id)
    return {s.product_id: s.quantity - (s.reserved or 0)
            for s in db.scalars(select(StockSnapshot).where(StockSnapshot.id.in_(latest)))}


def build(db: Session, *, target_pct: float, ending_90: bool, demo: bool = False,
          ads_pct: float | None = None) -> list[FixRow]:
    """Uma linha por anúncio ativo (ML: o anúncio; Shopee: cada variação, que tem preço próprio)."""
    today_monday = monday(local_today())
    ads = get_ads_pct(db) if ads_pct is None else ads_pct
    tax = float(get_setting(db, "tax_rate_pct") or 0)
    other = other_costs_cents(db)
    channel_for = _channels(db)
    ceilings = _ceilings(db)
    sales = _sales(db, demo)
    real = _real_fees(db, demo)
    stock = _stock(db)
    fixes: dict[int, list[PriceFix]] = defaultdict(list)
    for f in db.scalars(select(PriceFix).order_by(PriceFix.done_at)):
        fixes[f.listing_id].append(f)
    groups: dict[tuple[str, str], list[Listing]] = defaultdict(list)
    for listing in db.scalars(select(Listing).where(Listing.status == "active").order_by(Listing.title)):
        key = (listing.channel, listing.external_id if listing.channel == Channel.SHOPEE else listing.item_id)
        groups[key].append(listing)
    rows = []
    for (channel, _key), listings in groups.items():
        main = listings[0]
        pids = sorted({l.product_id for l in listings if l.product_id})
        product = db.get(Product, pids[0]) if pids else None
        units = sum(sales.get((channel, pid), (0, 0))[0] for pid in pids)
        revenue = sum(sales.get((channel, pid), (0, 0))[1] for pid in pids)
        have_stock = [stock[pid] for pid in pids if pid in stock]
        qty = sum(have_stock) if have_stock else (sum(l.available_quantity for l in listings) if listings else None)
        cost = unit_cost(product, db) if product else 0
        price = main.price_cents
        pchannel, estimated = channel_for(main)
        lines = [l for pid in pids for l in real.get((channel, pid), [])]
        real_pct = table_pct = None
        if lines:
            pchannel, real_pct, table_pct = _with_real_fee(pchannel, lines, per_sale=channel == Channel.ML)
            estimated = False
        if not cost or not price:
            rows.append(FixRow(main, product, price, cost, None, None, units, revenue, qty, estimated))
            continue
        costs = Costs(cost_cents=cost, tax_pct=tax, other_cents=other, ads_pct=ads)
        margin = evaluate(costs, pchannel, price).margin_pct
        result = price_for(costs, pchannel, margin_pct=target_pct, ending_90=ending_90)
        ideal = result.listed_cents if result else None
        zones = bad_zones(costs, pchannel, ceilings, ending_90=ending_90) if main.channel == Channel.SHOPEE else []
        at_ceiling = False
        if ideal and zones:
            # Teto de faixa que já bate a margem (ex.: R$ 79,99): mais barato e sem a taxa da faixa de cima.
            ok = [z.ceiling for z in zones if z.ceiling < ideal
                  and (evaluate(costs, pchannel, z.ceiling).margin_pct or -1e9) >= target_pct - 1e-9]
            zone = _zone_of(ideal, zones)
            if ok:
                ideal, at_ceiling = min(ok), True
            elif zone is not None:  # o teto da faixa rende mais e é mais barato para o cliente
                ideal, at_ceiling = zone.ceiling, True
        row = FixRow(main, product, price, cost, margin, ideal, units, revenue, qty, estimated)
        row.fee_sales, row.real_fee_pct, row.table_fee_pct = len(lines), real_pct, table_pct
        row.now_calc = evaluate(costs, pchannel, price)
        row.inputs = (costs, pchannel)
        row.ideal_calc = evaluate(costs, pchannel, ideal) if ideal else None
        row.ideal_at_ceiling = at_ceiling
        row.zone_warning = _zone_of(price, zones)
        done = fixes.get(main.id, [])
        # Ciclo atual: passos até o ideal e não muito abaixo do preço de hoje (um passo bem abaixo do
        # preço atual é de um plano antigo — o preço mudou por outro caminho — e não conta mais).
        row.done = [f for f in done if (ideal is None or f.target_cents <= ideal)
                    and f.target_cents >= price * 0.9][-50:]
        if ideal:
            base = max([price] + [f.target_cents for f in row.done])
            start = today_monday + timedelta(weeks=1) if row.done_this_week else today_monday
            prices = weekly_steps(base, ideal, units, ending_90=ending_90, zones=zones)
            prev, row.steps = base, []
            for i, p in enumerate(prices):
                note = None
                if any(z.ceiling == p for z in zones):
                    note = "teto da faixa"
                elif any(prev <= z.ceiling < p and p >= z.end for z in zones) and p > prev * (1 + WEEKLY_PCT / 100) + 1:
                    note = "pula a faixa ruim"
                row.steps.append(Step(start + timedelta(weeks=i), p, note))
                prev = p
        rows.append(row)
    return rows


def filter_and_sort(rows: list[FixRow], *, show: str = "abaixo", sort: str = "longe", channel: str = "",
                    q: str = "") -> list[FixRow]:
    wanted = terms(q)
    out = []
    for r in rows:
        if channel in (Channel.ML, Channel.SHOPEE) and r.listing.channel != channel:
            continue
        if wanted and not matches(wanted, r.listing.title, r.listing.sku, r.listing.item_id,
                                  r.product.name if r.product else None):
            continue
        ok = {
            "abaixo": r.below,
            "acima": r.ideal_cents is not None and not r.below,
            "esta_semana": r.this_week is not None,
            "corrigidos": bool(r.done_this_week),
            "sem_vendas": r.sold_units == 0,
            "estoque_zero": r.stock is not None and r.stock <= 0,
            "sem_custo": r.margin_pct is None,
            "faixa_ruim": r.zone_warning is not None,
        }.get(show, True)
        if ok:
            out.append(r)
    keys = {
        "longe": lambda r: -(r.gap_pct if r.below else -1e9),
        "perto": lambda r: (r.gap_pct if r.below else 1e9),
        "acima": lambda r: -(r.margin_pct if r.margin_pct is not None else -1e9),
        "vendidos": lambda r: -r.sold_units,
        "vendidos_rs": lambda r: -r.sold_cents,
        "estoque_maior": lambda r: -(r.stock or 0),
        "estoque_menor": lambda r: (r.stock if r.stock is not None else 1e9),
        "semanas": lambda r: -r.weeks,
    }
    return sorted(out, key=keys.get(sort, keys["longe"]))


def mark_done(db: Session, listing: Listing, target_cents: int, user_id: int) -> PriceFix | None:
    """Marca um passo do plano como feito (qualquer semana: pode haver mais de um por semana)."""
    if target_cents <= 0:
        return None
    exists = db.scalar(select(PriceFix).where(PriceFix.listing_id == listing.id,
                                              PriceFix.target_cents == target_cents))
    if exists is not None:
        return exists
    fix = PriceFix(listing_id=listing.id, week=monday(local_today()), target_cents=target_cents, done_by=user_id,
                   done_at=utcnow())
    db.add(fix)
    return fix


def unmark(db: Session, fix: PriceFix) -> None:
    db.delete(fix)


ML_LIST_HEADER = ["O que fazer", "Código do anúncio", "Título", "Variação", "SKU", "Preço hoje",
                  "Preço novo do anúncio", "Preço com desconto", "Desconto (%)", "Margem hoje (%)",
                  "Margem no preço final (%)", "Atenção"]


def ml_price_list(rows: list[FixRow]) -> list[list]:
    """Lista do Mercado Livre para corrigir à mão (Editor em massa e Central de promoções) — 08/12/2026.

    Abaixo da margem: sobe o preço do anúncio até o ideal, sem desconto. Acima: o preço do anúncio
    fica como está (é um preço real) e o desconto leva ao ideal. Nunca sobe o preço para dar desconto
    (CDC art. 37). Só leitura: nada é enviado ao Mercado Livre.
    """
    def pct(value):
        return round(value, 1) if value is not None else None

    def money(cents):
        return round(cents / 100, 2) if cents else None

    up, down = [], []
    for r in rows:
        if r.listing.channel != Channel.ML or not r.ideal_cents or not r.current_cents or r.margin_pct is None:
            continue
        if r.ideal_cents == r.current_cents:
            continue
        notes = []
        if r.suspicious:
            notes.append("preço ideal mais que o dobro do atual: confira custo e taxas")
        base = [r.listing.item_id, r.listing.title, r.listing.variation_label or "", r.listing.sku or "",
                money(r.current_cents)]
        if r.below:
            up.append((-r.gap_pct, ["Subir o preço", *base, money(r.ideal_cents), None, None, pct(r.margin_pct),
                                    pct(r.margin_at(r.ideal_cents)), "; ".join(notes)]))
        else:
            off = (r.current_cents - r.ideal_cents) / r.current_cents * 100
            if off < 5:
                notes.append("desconto menor que 5%: o Mercado Livre pode não aceitar")
            down.append((-off, ["Criar desconto", *base, None, money(r.ideal_cents), round(off, 1),
                                pct(r.margin_pct), pct(r.margin_at(r.ideal_cents)), "; ".join(notes)]))
    return [row for _key, row in sorted(up, key=lambda t: t[0])] + [row for _key, row in sorted(down, key=lambda t: t[0])]
