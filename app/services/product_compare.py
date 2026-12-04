"""Comparações de lucro por produto: Mercado Livre × Shopee e "margem caiu" (mês atual × anterior).

Usa a mesma conta do Lucro real (app/services/margin_report.py, `item_profit`): taxa, frete,
publicidade e outros custos do pedido divididos entre os itens pelo valor de cada um. Só leitura.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.alerts import AlertSpec
from app.core.db import utcnow
from app.core.money import format_brl
from app.core.text import plural
from app.core.timeutil import local_day_bounds_utc, local_today
from app.models import Order, OrderItem, ProductCostChange
from app.models.enums import AlertSeverity, Channel, KanbanStatus
from app.services.costs import onix_costs
from app.services.dashboard import order_margin
from app.services.margin_report import item_profit
from app.services.store_settings import get_setting, other_costs_cents

COMPARE_DAYS = 30
TIE_PP = 1.0          # diferença de margem (pontos) abaixo da qual os dois marketplaces "empatam"
DROP_PP = 5.0         # margem caiu pelo menos isso (pontos percentuais) → aviso
DROP_MIN_UNITS = 3    # unidades mínimas em cada mês para comparar (evita aviso por 1 venda)
COST_UP_PCT = 2.0     # custo por unidade subiu mais que isso (%) → motivo "custo subiu"
FEE_UP_PP = 1.5       # taxas + frete subiram mais que isso (pontos do faturamento) → motivo "taxa mudou"
PRICE_DOWN_PCT = 2.0  # preço médio caiu mais que isso (%) → motivo "preço caiu"
MAX_DROP_ALERTS = 6


@dataclass
class Stat:
    units: int = 0
    revenue: int = 0
    platform: int = 0  # taxas + frete do marketplace
    cost: int = 0
    profit: int = 0

    @property
    def margin_pct(self) -> float | None:
        return self.profit / self.revenue * 100 if self.revenue else None

    @property
    def unit_cost(self) -> float | None:
        return self.cost / self.units if self.units else None

    @property
    def unit_price(self) -> float | None:
        return self.revenue / self.units if self.units else None

    @property
    def platform_pct(self) -> float | None:
        return self.platform / self.revenue * 100 if self.revenue else None

    def add(self, units: int, revenue: int, platform: int, cost: int, profit: int) -> None:
        self.units += units
        self.revenue += revenue
        self.platform += platform
        self.cost += cost
        self.profit += profit


@dataclass
class ProductStats:
    key: str
    product_id: int | None
    name: str
    sku: str
    total: Stat = field(default_factory=Stat)
    by_channel: dict[str, Stat] = field(default_factory=dict)


class CostAt:
    """Custo de um produto numa data, pelas mudanças de custo guardadas (ProductCostChange).

    Produto com custo do Onix usa sempre o custo do Onix de hoje (o histórico é só do Olist).
    """

    def __init__(self, db: Session):
        self.db = db
        self.changes: dict[int, list[tuple[datetime, int]]] = {}
        for c in db.scalars(select(ProductCostChange).order_by(ProductCostChange.changed_at)):
            self.changes.setdefault(c.product_id, []).append((c.changed_at, c.old_cost_cents))

    def __call__(self, product, when: datetime) -> int | None:
        if product is None or product.id not in self.changes or onix_costs(self.db).get(product.id):
            return None
        for changed_at, old in self.changes[product.id]:
            if changed_at > when:
                return old  # a primeira mudança depois da venda diz qual era o custo na época
        return None


def product_stats(db: Session, start: datetime, end: datetime, *, demo: bool = False,
                  historic_cost: bool = False) -> dict[str, ProductStats]:
    """Vendas, taxas, custo e lucro de cada produto no período, no total e por marketplace.

    `historic_cost`: usa o custo da época de cada venda (para comparar meses) em vez do de hoje.
    """
    tax = float(get_setting(db, "tax_rate_pct") or 0)
    other = other_costs_cents(db)
    cost_at = CostAt(db) if historic_cost else None
    out: dict[str, ProductStats] = {}
    for order in db.scalars(select(Order).where(
            Order.ordered_at >= start, Order.ordered_at < end, Order.kanban_status != KanbanStatus.CANCELLED,
            Order.is_demo.is_(demo)).options(selectinload(Order.items).selectinload(OrderItem.product))):
        m = order_margin(order, tax, other)
        items_total = sum(i.quantity * i.unit_price_cents for i in order.items) or 1
        for item in order.items:
            unit = cost_at(item.product, order.ordered_at) if cost_at else None
            rev, platform, cost, profit = item_profit(item, m, items_total, tax, unit)
            key = str(item.product_id or item.sku)
            entry = out.get(key)
            if entry is None:
                entry = out[key] = ProductStats(key, item.product_id, item.product.name if item.product else item.title,
                                                item.product.sku if item.product else (item.sku or ""))
            entry.total.add(item.quantity, rev, platform, cost, profit)
            entry.by_channel.setdefault(order.channel, Stat()).add(item.quantity, rev, platform, cost, profit)
    return out


# --- Mercado Livre × Shopee ---------------------------------------------------------------

@dataclass
class ChannelRow:
    stats: ProductStats
    ml: Stat
    shopee: Stat

    @property
    def both(self) -> bool:
        return bool(self.ml.units and self.shopee.units)

    @property
    def best(self) -> tuple[str, str]:
        """(texto do selo, cor): onde a margem é melhor."""
        if not self.both:
            return ("Só no Mercado Livre", "info") if self.ml.units else ("Só na Shopee", "info")
        a, b = self.ml.margin_pct or 0, self.shopee.margin_pct or 0
        if abs(a - b) < TIE_PP:
            return "Empate", "pausado"
        return ("Mercado Livre", "ok") if a > b else ("Shopee", "ok")


def channel_compare(db: Session, *, demo: bool = False, days: int = COMPARE_DAYS) -> list[ChannelRow]:
    end = utcnow()
    rows = []
    for st in product_stats(db, end - timedelta(days=days), end, demo=demo).values():
        ml, shopee = st.by_channel.get(Channel.ML, Stat()), st.by_channel.get(Channel.SHOPEE, Stat())
        if ml.units or shopee.units:
            rows.append(ChannelRow(st, ml, shopee))
    rows.sort(key=lambda r: (not r.both, -(r.ml.revenue + r.shopee.revenue)))
    return rows


# --- Margem caiu ----------------------------------------------------------------------------

@dataclass
class MarginDrop:
    stats: ProductStats
    before: Stat
    now: Stat
    reasons: list[str]

    @property
    def drop_pp(self) -> float:
        return (self.before.margin_pct or 0) - (self.now.margin_pct or 0)


def _month_bounds() -> tuple[datetime, datetime, datetime]:
    """Início do mês passado, início deste mês e agora (UTC), no fuso da loja."""
    today = local_today()
    first = today.replace(day=1)
    prev_first = (first - timedelta(days=1)).replace(day=1)
    return local_day_bounds_utc(prev_first)[0], local_day_bounds_utc(first)[0], utcnow()


def _pct(a: float, b: float) -> str:
    return f"{a:.1f}%".replace(".", ",") + " para " + f"{b:.1f}%".replace(".", ",")


def _reasons(before: Stat, now: Stat) -> list[str]:
    reasons = []
    if before.unit_cost and now.unit_cost and now.unit_cost > before.unit_cost * (1 + COST_UP_PCT / 100):
        reasons.append(f"o custo no Olist subiu de {format_brl(round(before.unit_cost))} para "
                       f"{format_brl(round(now.unit_cost))} por unidade")
    if before.platform_pct is not None and now.platform_pct is not None \
            and now.platform_pct - before.platform_pct > FEE_UP_PP:
        reasons.append(f"a taxa + frete do marketplace subiu de {_pct(before.platform_pct, now.platform_pct)} da venda")
    if before.unit_price and now.unit_price and now.unit_price < before.unit_price * (1 - PRICE_DOWN_PCT / 100):
        reasons.append(f"o preço médio caiu de {format_brl(round(before.unit_price))} para "
                       f"{format_brl(round(now.unit_price))}")
    return reasons or ["outros custos da venda (publicidade, frete ou embalagem) pesaram mais"]


def margin_drops(db: Session, *, demo: bool = False) -> list[MarginDrop]:
    """Produtos cuja margem real deste mês caiu DROP_PP pontos ou mais em relação ao mês passado."""
    prev_start, month_start, now = _month_bounds()
    before = product_stats(db, prev_start, month_start, demo=demo, historic_cost=True)
    current = product_stats(db, month_start, now, demo=demo, historic_cost=True)
    drops = []
    for key, st in current.items():
        old = before.get(key)
        if old is None or st.total.units < DROP_MIN_UNITS or old.total.units < DROP_MIN_UNITS:
            continue
        a, b = old.total.margin_pct, st.total.margin_pct
        if a is None or b is None or a - b < DROP_PP:
            continue
        drops.append(MarginDrop(st, old.total, st.total, _reasons(old.total, st.total)))
    drops.sort(key=lambda d: -d.drop_pp)
    return drops


def margin_drop_alerts(db: Session) -> list[AlertSpec]:
    specs = []
    for d in margin_drops(db):
        specs.append(AlertSpec(
            f"caiu:{d.stats.key}", AlertSeverity.WARNING, f"Margem caiu: {d.stats.name}",
            f"De {_pct(d.before.margin_pct, d.now.margin_pct)} neste mês: {'; '.join(d.reasons)}.", "produto"))
    if len(specs) > MAX_DROP_ALERTS:
        rest = len(specs) - MAX_DROP_ALERTS
        specs = specs[:MAX_DROP_ALERTS] + [AlertSpec("resumo", AlertSeverity.INFO,
                                                     f"Mais {plural(rest, 'produto')} com margem em queda",
                                                     "Veja em Lucro real → ML × Shopee e margem.", "pagina")]
    return specs




# --- Frete que come a margem -------------------------------------------------------------

HEAVY_FEES_PCT = 35.0   # taxa + frete acima disso (% da venda) = pesado demais (configurável)
TARGET_MARGIN = 0.20    # margem usada para o "preço mínimo" sugerido
HEAVY_MIN_UNITS = 2


@dataclass
class HeavyFeeRow:
    stats: ProductStats
    channel: str
    st: Stat

    @property
    def lost_cents(self) -> int:
        """Quanto sobraria a mais se taxa + frete fossem 25% da venda (referência)."""
        return max(0, self.st.platform - round(self.st.revenue * 0.25))

    @property
    def min_price_cents(self) -> int | None:
        """Preço por unidade estimado para sobrar TARGET_MARGIN (custos variáveis na mesma proporção de hoje)."""
        st = self.st
        if not st.units or not st.revenue or not st.cost:
            return None
        variable = 1 - (st.profit + st.cost) / st.revenue  # taxa, frete, imposto, publicidade e outros
        room = 1 - variable - TARGET_MARGIN
        if room <= 0.05:
            return None
        return round(st.cost / st.units / room)

    @property
    def todo(self) -> str:
        price = self.min_price_cents
        if price is None:
            return "Taxa e frete grandes demais para vender sozinho: venda em kit (um frete para mais unidades)."
        return f"Preço mínimo estimado para {TARGET_MARGIN:.0%} de margem: {format_brl(price)}; ou venda em kit."


def heavy_fees_pct(db: Session) -> float:
    try:
        return min(max(float(get_setting(db, "frete_pesado_pct") or HEAVY_FEES_PCT), 10.0), 80.0)
    except (TypeError, ValueError):
        return HEAVY_FEES_PCT


def heavy_fees(db: Session, *, demo: bool = False, days: int = COMPARE_DAYS) -> tuple[list[HeavyFeeRow], int]:
    """Produtos (por marketplace) em que taxa + frete passam do limite. Devolve (linhas, produtos vendidos)."""
    end = utcnow()
    limit = heavy_fees_pct(db)
    stats = product_stats(db, end - timedelta(days=days), end, demo=demo)
    rows = [HeavyFeeRow(st, channel, s) for st in stats.values() for channel, s in st.by_channel.items()
            if s.units >= HEAVY_MIN_UNITS and (s.platform_pct or 0) > limit]
    rows.sort(key=lambda r: -(r.st.platform_pct or 0))
    return rows, len(stats)


# --- Preço diferente entre Mercado Livre e Shopee -----------------------------------------

PRICE_GAP_PCT = 15.0


@dataclass
class PriceGapRow:
    stats: ProductStats | None
    product: object
    ml_cents: int
    shopee_cents: int
    ml: Stat
    shopee: Stat

    @property
    def gap_pct(self) -> float:
        return (self.shopee_cents - self.ml_cents) / self.ml_cents * 100

    @property
    def note(self) -> str:
        cheaper = "Shopee" if self.shopee_cents < self.ml_cents else "Mercado Livre"
        cheap = self.shopee if cheaper == "Shopee" else self.ml
        expensive = self.ml if cheaper == "Shopee" else self.shopee
        if cheap.units and cheap.margin_pct is not None and cheap.margin_pct < 15:
            return f"{cheaper} barata demais: a margem lá está baixa."
        if not expensive.units:
            return f"No {'Mercado Livre' if cheaper == 'Shopee' else 'Shopee'} o preço mais alto pode estar travando as vendas."
        return f"{cheaper} mais barata: confira se é de propósito."


def price_gaps(db: Session, *, demo: bool = False) -> list[PriceGapRow]:
    """Produtos com anúncio ativo nos dois marketplaces e preço muito diferente entre eles."""
    from app.models import Listing, Product

    prices: dict[int, dict[str, list[int]]] = {}
    for li in db.scalars(select(Listing).where(Listing.status == "active", Listing.product_id.is_not(None),
                                               Listing.price_cents > 0)):
        prices.setdefault(li.product_id, {}).setdefault(li.channel, []).append(li.price_cents)
    end = utcnow()
    stats = {st.product_id: st for st in product_stats(db, end - timedelta(days=COMPARE_DAYS), end, demo=demo).values()
             if st.product_id}
    rows = []
    for pid, by in prices.items():
        if Channel.ML not in by or Channel.SHOPEE not in by:
            continue
        ml, sh = round(sum(by[Channel.ML]) / len(by[Channel.ML])), round(sum(by[Channel.SHOPEE]) / len(by[Channel.SHOPEE]))
        if abs(sh - ml) / ml * 100 < PRICE_GAP_PCT:
            continue
        product = db.get(Product, pid)
        st = stats.get(pid)
        rows.append(PriceGapRow(st, product, ml, sh, st.by_channel.get(Channel.ML, Stat()) if st else Stat(),
                                st.by_channel.get(Channel.SHOPEE, Stat()) if st else Stat()))
    rows.sort(key=lambda r: -abs(r.gap_pct))
    return rows
