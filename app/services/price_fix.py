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
- Custo: Onix (sem ele, Olist). Imposto e "outros custos por venda": Contas conectadas.
Publicidade não entra (varia por dia). Só leitura: nada muda nos anúncios.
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


def save_options(db: Session, target_pct: float, ending_90: bool) -> None:
    set_setting(db, TARGET_KEY, round(max(0.0, min(target_pct, 90.0)), 2))
    set_setting(db, ENDING_KEY, bool(ending_90))


def weekly_steps(current: int, ideal: int, sold: int, *, ending_90: bool = True,
                 weekly_pct: float = WEEKLY_PCT) -> list[int]:
    """Preços de cada semana até o ideal (o último é o próprio ideal). Vazio = já está no ideal."""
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
        steps.append(nxt)
        price = nxt
    return steps


@dataclass
class Step:
    week: date
    price_cents: int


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


def _channels(db: Session):
    fees = load_fees(db)
    refs = {r.item_id: r for r in db.scalars(select(PriceReference).where(PriceReference.channel == Channel.ML))}
    shopee = PriceChannel("Shopee", band_fee(fees["shopee"]["bands"]))
    ml_fallback = float(fees["ml_classico"]["fallback_pct"])

    def for_listing(listing: Listing) -> tuple[PriceChannel, bool]:
        if listing.channel == Channel.SHOPEE:
            return shopee, False
        ref = refs.get(listing.item_id)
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


def _stock(db: Session) -> dict[int, int]:
    latest = select(func.max(StockSnapshot.id)).group_by(StockSnapshot.product_id)
    return {s.product_id: s.quantity - (s.reserved or 0)
            for s in db.scalars(select(StockSnapshot).where(StockSnapshot.id.in_(latest)))}


def build(db: Session, *, target_pct: float, ending_90: bool, demo: bool = False) -> list[FixRow]:
    """Uma linha por anúncio ativo (ML: o anúncio; Shopee: cada variação, que tem preço próprio)."""
    today_monday = monday(local_today())
    tax = float(get_setting(db, "tax_rate_pct") or 0)
    other = other_costs_cents(db)
    channel_for = _channels(db)
    sales = _sales(db, demo)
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
        if not cost or not price:
            rows.append(FixRow(main, product, price, cost, None, None, units, revenue, qty, estimated))
            continue
        costs = Costs(cost_cents=cost, tax_pct=tax, other_cents=other)
        margin = evaluate(costs, pchannel, price).margin_pct
        result = price_for(costs, pchannel, margin_pct=target_pct, ending_90=ending_90)
        ideal = result.listed_cents if result else None
        row = FixRow(main, product, price, cost, margin, ideal, units, revenue, qty, estimated)
        done = fixes.get(main.id, [])
        # Ciclo atual: só os passos feitos desde a última vez que o anúncio estava no ideal ou acima.
        row.done = [f for f in done if ideal is None or f.target_cents <= ideal][-50:]
        if ideal:
            base = max([price] + [f.target_cents for f in row.done])
            start = today_monday + timedelta(weeks=1) if row.done_this_week else today_monday
            row.steps = [Step(start + timedelta(weeks=i), p)
                         for i, p in enumerate(weekly_steps(base, ideal, units, ending_90=ending_90))]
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
