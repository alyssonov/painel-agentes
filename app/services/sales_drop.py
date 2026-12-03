"""Anúncio que parou de vender e dia fraco (alerta de "queda fora do normal"). Só leitura.

- Produto que vendia com frequência (em pelo menos MIN_WEEKS das últimas BASE_WEEKS semanas)
  e não vendeu nada nos últimos QUIET_DAYS dias, com estoque no Olist. Sem estoque, quem avisa
  é o Vigia de estoque. Junto vai a pista mais provável (anúncio pausado, só em um marketplace…).
- Dia fraco: o faturamento de ontem ficou abaixo de WEAK_DAY_RATIO da mediana do mesmo dia da
  semana nas últimas WEEKDAY_WEEKS semanas (terça com terça, sábado com sábado).
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import median

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import local_day_bounds_utc, local_today, to_local
from app.models import Listing, Order, OrderItem, Product
from app.models.enums import CHANNEL_LABELS, KanbanStatus

QUIET_DAYS = 7
BASE_WEEKS = 8
MIN_WEEKS = 4  # vendia em pelo menos 4 das 8 semanas anteriores
WEEKDAY_WEEKS = 6
WEAK_DAY_RATIO = 0.5
MIN_WEAK_MEDIAN_CENTS = 20_000  # dia "normal" pequeno demais não gera alerta (ruído)
WEEKDAYS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]


@dataclass
class StoppedProduct:
    product_id: int
    name: str
    sku: str
    weeks_selling: int  # semanas (das BASE_WEEKS) em que vendeu
    units_before: int  # unidades nas BASE_WEEKS semanas anteriores
    last_sale: date | None
    available: int | None
    hint: str  # pista do motivo
    listings: list[str] = field(default_factory=list)

    @property
    def weekly_avg(self) -> float:
        return self.units_before / BASE_WEEKS


@dataclass
class WeakDay:
    day: date
    revenue_cents: int
    usual_cents: int  # mediana do mesmo dia da semana

    @property
    def weekday(self) -> str:
        return WEEKDAYS[self.day.weekday()]

    @property
    def ratio(self) -> float:
        return self.revenue_cents / self.usual_cents if self.usual_cents else 1.0


def _valid(demo: bool):
    return (Order.is_demo.is_(demo), Order.kanban_status != KanbanStatus.CANCELLED)


def _hint(listings: list[Listing]) -> str:
    if not listings:
        return "Sem anúncio ligado a este produto no painel — confira se o anúncio existe e está com o SKU certo."
    active = [li for li in listings if li.status == "active"]
    if not active:
        return "Todos os anúncios deste produto estão pausados ou encerrados."
    channels = {li.channel for li in active}
    if len(channels) == 1 and len({li.channel for li in listings}) > 1:
        off = ({li.channel for li in listings} - channels).pop()
        return f"Pausado no {CHANNEL_LABELS.get(off, off)}; confira preço e concorrência no anúncio ativo."
    if any(li.available_quantity == 0 for li in active):
        return "Algum anúncio ativo está com estoque zero no marketplace — confira a sincronização do Olist."
    return "Anúncio ativo: confira preço, concorrência, perda do catálogo ou da Full e as perguntas sem resposta."


def stopped_products(db: Session, *, demo: bool = False, today: date | None = None,
                     available: dict[int, int | None] | None = None) -> list[StoppedProduct]:
    """Produtos que vendiam toda semana e não vendem há QUIET_DAYS dias (maior venda primeiro)."""
    today = today or local_today()
    quiet_start, _ = local_day_bounds_utc(today - timedelta(days=QUIET_DAYS - 1))
    base_start, _ = local_day_bounds_utc(today - timedelta(days=QUIET_DAYS + BASE_WEEKS * 7 - 1))
    rows = db.execute(select(OrderItem.product_id, Order.ordered_at, OrderItem.quantity).join(Order).where(
        *_valid(demo), OrderItem.product_id.is_not(None), Order.ordered_at >= base_start)).all()
    weeks: dict[int, set[int]] = {}
    units: dict[int, int] = {}
    recent: set[int] = set()
    last: dict[int, date] = {}
    for pid, when, qty in rows:
        if when >= quiet_start:
            recent.add(pid)
            continue
        week = (quiet_start - when).days // 7
        weeks.setdefault(pid, set()).add(week)
        units[pid] = units.get(pid, 0) + int(qty or 0)
        day = to_local(when).date()
        last[pid] = max(last.get(pid, day), day)
    candidates = [pid for pid, w in weeks.items() if len(w) >= MIN_WEEKS and pid not in recent]
    if not candidates:
        return []
    products = {p.id: p for p in db.scalars(select(Product).where(Product.id.in_(candidates)))}
    listings: dict[int, list[Listing]] = {}
    for li in db.scalars(select(Listing).where(Listing.product_id.in_(candidates))):
        listings.setdefault(li.product_id, []).append(li)
    result = []
    for pid in candidates:
        product = products.get(pid)
        if product is None:
            continue
        stock = (available or {}).get(pid)
        if available is not None and stock is not None and stock <= 0:
            continue  # sem estoque: o Vigia de estoque já avisa
        own = listings.get(pid, [])
        result.append(StoppedProduct(pid, product.name, product.sku, len(weeks[pid]), units[pid], last.get(pid),
                                     stock, _hint(own),
                                     [f"{CHANNEL_LABELS.get(li.channel, li.channel)} ({'ativo' if li.status == 'active' else li.status})"
                                      for li in own]))
    result.sort(key=lambda s: -s.units_before)
    return result


def weak_day(db: Session, *, demo: bool = False, today: date | None = None) -> WeakDay | None:
    """Ontem vendeu bem menos que o normal para aquele dia da semana? (None = dia normal)."""
    today = today or local_today()
    day = today - timedelta(days=1)

    def revenue(d: date) -> int:
        start, end = local_day_bounds_utc(d)
        return int(db.scalar(select(func.coalesce(func.sum(Order.items_total_cents), 0)).where(
            *_valid(demo), Order.ordered_at >= start, Order.ordered_at < end)) or 0)

    history = [revenue(day - timedelta(days=7 * k)) for k in range(1, WEEKDAY_WEEKS + 1)]
    if sum(1 for v in history if v > 0) < WEEKDAY_WEEKS - 1:
        return None  # pouco histórico para dizer o que é normal
    usual = int(median(history))
    current = revenue(day)
    if usual < MIN_WEAK_MEDIAN_CENTS or current >= usual * WEAK_DAY_RATIO:
        return None
    return WeakDay(day, current, usual)
