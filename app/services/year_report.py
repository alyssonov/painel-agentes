"""Relatório do ano: quanto vendeu, quanto lucrou e para onde foi o dinheiro, mês a mês.

As vendas vêm de `year_sales` (lidas direto do Mercado Livre e da Shopee, ver
`app/sync/year_history.py`), porque o Olist não tem o ano inteiro. O resto segue o DRE do mês:
custo dos produtos do cadastro (custo da época, quando o Olist registrou a mudança), impostos
pela alíquota da loja, outros custos por venda, publicidade lida dos marketplaces e as
despesas lançadas no painel.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import local_today, to_local
from app.models import AdDaily, AdsBilling, Listing, Product, ProductCostChange, YearSale
from app.models.enums import Channel
from app.services.costs import onix_costs, unit_cost
from app.services.dre import MONTHS, add_months, expenses_for
from app.services.products import sku_key
from app.services.store_settings import get_setting, other_costs_cents
from app.sync.year_history import progress_key, read_progress, year_bounds

KIT_PART = re.compile(r"^\s*(\d+)\s*x\s*(.+?)\s*$", re.IGNORECASE)
CHANNEL_LABELS = {Channel.ML: "Mercado Livre", Channel.SHOPEE: "Shopee"}


@dataclass
class Totals:
    orders: int = 0
    units: int = 0
    revenue: int = 0
    fees: int = 0
    shipping: int = 0
    taxes: int = 0
    cost: int = 0
    other: int = 0
    ads: int = 0
    expenses: int = 0

    @property
    def gross_profit(self) -> int:
        """Lucro das vendas: depois de taxas, frete, impostos, custo, outros custos e publicidade."""
        return self.revenue - self.fees - self.shipping - self.taxes - self.cost - self.other - self.ads

    @property
    def profit(self) -> int:
        """Lucro do período: lucro das vendas − despesas lançadas."""
        return self.gross_profit - self.expenses

    @property
    def ticket(self) -> int:
        return round(self.revenue / self.orders) if self.orders else 0

    def pct(self, value: int) -> float | None:
        return value / self.revenue * 100 if self.revenue else None

    def add(self, other: "Totals") -> None:
        for name in ("orders", "units", "revenue", "fees", "shipping", "taxes", "cost", "other", "ads", "expenses"):
            setattr(self, name, getattr(self, name) + getattr(other, name))


@dataclass
class MonthRow(Totals):
    month: date = date(2000, 1, 1)
    ads_by: dict[str, int] = field(default_factory=dict)  # publicidade do mês por marketplace
    expenses_registered: int = 0  # despesas cadastradas em Financeiro → Despesas (antes do valor digitado)
    taxes_calculated: int = 0  # imposto pela alíquota da loja (antes do valor digitado)

    @property
    def label(self) -> str:
        return MONTHS[self.month.month - 1]


@dataclass
class MissingRow:
    """Item vendido no ano sem custo: produto sem custo cadastrado ou produto não encontrado."""
    key: str  # "<canal>:<anúncio>" — chave do custo digitado no relatório
    channel: str
    title: str
    sku: str
    product_id: int | None  # None = o painel não achou o produto (anúncio sem ligação e SKU desconhecido)
    sales: int = 0
    units: int = 0
    revenue: int = 0


@dataclass
class ProductRow:
    title: str
    units: int = 0
    revenue: int = 0
    cost: int = 0


@dataclass
class Coverage:
    """O que ainda falta ler ou cadastrar (o relatório avisa em vez de esconder)."""
    ml_until: datetime | None = None
    shopee_until: datetime | None = None
    fees_pending: int = 0  # vendas com tarifa/frete ainda não lidos
    fees_pending_by: dict[str, int] = field(default_factory=dict)  # canal → vendas com tarifa/frete por ler
    missing_cost: int = 0  # vendas com algum produto sem custo
    ads_since: dict[str, date] = field(default_factory=dict)  # canal → primeiro dia com publicidade


@dataclass
class YearReport:
    year: int
    total: Totals
    months: list[MonthRow]
    channels: list[tuple[str, Totals]]
    products: list[ProductRow]
    coverage: Coverage
    partial: bool = False  # ano ainda não acabou
    has_sales: bool = False
    expense_months: int = 0
    notes: list[str] = field(default_factory=list)
    missing: list[MissingRow] = field(default_factory=list)  # itens sem custo, os que mais venderam primeiro
    top_units: list[ProductRow] = field(default_factory=list)  # 5 mais vendidos em unidades (folha impressa)
    top_value: list[ProductRow] = field(default_factory=list)  # 5 mais vendidos em valor (folha impressa)

    @property
    def year_start(self) -> date:
        return date(self.year, 1, 1)


class _Costs:
    """Custo de cada item vendido: anúncio → produto (ou SKU, ou kit "2x123/1x456"), custo da época."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.products = {p.id: p for p in db.scalars(select(Product))}
        self.by_sku = {sku_key(p.sku): p.id for p in self.products.values() if p.sku}
        self.by_listing = {(l.channel, l.external_id): l.product_id
                           for l in db.scalars(select(Listing).where(Listing.product_id.is_not(None)))}
        self.onix = onix_costs(db)
        self.manual: dict[str, int] = {}  # custos digitados no Relatório do ano (por anúncio)
        self.changes: dict[int, list[ProductCostChange]] = {}
        for change in db.scalars(select(ProductCostChange).order_by(ProductCostChange.changed_at)):
            self.changes.setdefault(change.product_id, []).append(change)

    def _cost_at(self, product_id: int, when: datetime) -> int:
        product = self.products.get(product_id)
        if product is None:
            return 0
        if self.onix.get(product_id):
            return unit_cost(product, self.db)
        # Custo da época: o "antes" da primeira mudança depois da venda; sem mudança, o de hoje.
        for change in self.changes.get(product_id, []):
            if change.changed_at > when:
                return change.old_cost_cents
        return product.cost_cents or 0

    def _product_ids(self, channel: str, item: dict) -> list[tuple[int, int]]:
        """(produto, quantidade por unidade vendida)."""
        item_id, variation = item.get("item_id"), item.get("variation_id")
        keys = [f"{item_id}-{variation}"] if variation else []
        keys.append(str(item_id))
        for key in keys:
            pid = self.by_listing.get((channel, key))
            if pid:
                return [(pid, 1)]
        sku = item.get("sku") or ""
        if sku_key(sku) in self.by_sku:
            return [(self.by_sku[sku_key(sku)], 1)]
        parts = []
        for part in str(sku).split("/"):
            match = KIT_PART.match(part)
            pid = self.by_sku.get(sku_key(match.group(2))) if match else None
            if not pid:
                return []
            parts.append((pid, int(match.group(1))))
        return parts

    def item_cost(self, channel: str, item: dict, when: datetime) -> int | None:
        """Custo total do item (quantidade × custo). None = produto sem custo cadastrado.

        Sem custo no cadastro, vale o custo digitado no Relatório do ano para aquele anúncio."""
        parts = self._product_ids(channel, item)
        costs = [(self._cost_at(pid, when), qty) for pid, qty in parts]
        if not costs or any(c <= 0 for c, _ in costs):
            manual = self.manual.get(missing_key(channel, item))
            return int(item.get("qty") or 0) * manual if manual else None
        return int(item.get("qty") or 0) * sum(c * qty for c, qty in costs)

    def olist_name(self, channel: str, item: dict) -> tuple[str, str] | None:
        """(chave, nome) do produto como está no Olist; kit vira "2× A + 1× B". None = não achou."""
        parts = self._product_ids(channel, item)
        if not parts:
            return None
        names = []
        for pid, qty in parts:
            product = self.products.get(pid)
            if product is None or not product.name:
                return None
            names.append(product.name if qty == 1 and len(parts) == 1 else f"{qty}× {product.name}")
        return "p:" + "+".join(f"{qty}x{pid}" for pid, qty in parts), " + ".join(names)

    def product_of(self, channel: str, item: dict) -> int | None:
        """Produto do item (o primeiro, se for kit), para o link "cadastrar custo"."""
        parts = self._product_ids(channel, item)
        return parts[0][0] if parts else None


def _month_of(dt_utc: datetime) -> date:
    local = to_local(dt_utc)
    return date(local.year, local.month, 1)


MANUAL_COSTS_KEY = "ano_custos_digitados"  # {"<canal>:<anúncio>": centavos por unidade}


def missing_key(channel: str, item: dict) -> str:
    item_id, variation = item.get("item_id"), item.get("variation_id")
    return f"{channel}:{item_id}-{variation}" if variation else f"{channel}:{item_id}"


def manual_costs(db: Session) -> dict[str, int]:
    return {str(k): int(v) for k, v in (get_setting(db, MANUAL_COSTS_KEY) or {}).items() if v}


def manual_key(year: int) -> str:
    return f"ano_{year}_publicidade_manual"


def expenses_key(year: int) -> str:
    return f"ano_{year}_despesas_manual"


def manual_expenses(db: Session, year: int) -> dict[str, int]:
    """Despesas do mês digitadas no Relatório do ano: {"2026-01": centavos}."""
    return {str(k): int(v) for k, v in (get_setting(db, expenses_key(year)) or {}).items()}


def taxes_key(year: int) -> str:
    return f"ano_{year}_impostos_manual"


def manual_taxes(db: Session, year: int) -> dict[str, int]:
    """Imposto do mês digitado no Relatório do ano (pedido do dono, 17/12/2026): {"2026-01": centavos}."""
    return {str(k): int(v) for k, v in (get_setting(db, taxes_key(year)) or {}).items()}


def manual_ads(db: Session, year: int) -> dict[str, dict[str, int]]:
    """Publicidade lançada à mão: {"shopee": {"2026-01": centavos}, "ml": {...}}."""
    value = get_setting(db, manual_key(year)) or {}
    return {ch: {k: int(v) for k, v in (months or {}).items()} for ch, months in value.items()
            if ch in (Channel.ML, Channel.SHOPEE)}


def year_report(db: Session, year: int, *, top: int = 10, top_by: str = "valor",
                channel: str | None = None) -> YearReport:
    """Relatório do ano. `top_by`: \"valor\" (vendas em R$) ou \"unidades\" para os mais vendidos.

    `channel` ("ml" ou "shopee"): só as vendas e a publicidade daquele marketplace; as despesas
    são da empresa toda e ficam de fora (zero)."""
    first, last = year_bounds(year)
    today = local_today()
    tax_rate = float(get_setting(db, "tax_rate_pct") or 0)
    other = other_costs_cents(db)
    costs = _Costs(db)
    costs.manual = manual_costs(db)
    missing_rows: dict[str, MissingRow] = {}
    last_month = date(year, 12, 1) if today.year > year else date(year, today.month, 1)
    months = {} if today.year < year else {
        add_months(date(year, 1, 1), i): MonthRow(month=add_months(date(year, 1, 1), i))
        for i in range(last_month.month)}
    channels: dict[str, Totals] = {}
    products: dict[str, ProductRow] = {}
    coverage = Coverage(ml_until=read_progress(db, year, Channel.ML),
                        shopee_until=read_progress(db, year, Channel.SHOPEE))
    query = select(YearSale).where(YearSale.sold_at >= first, YearSale.sold_at < last)
    if channel:
        query = query.where(YearSale.channel == channel)
    sales = db.scalars(query.order_by(YearSale.sold_at)).all()
    packs: set[tuple[str, str]] = set()
    ch_month: dict[tuple[str, str], list[int]] = {}  # (mês, canal) → [vendas, imposto calculado]
    for sale in sales:
        month = months.get(_month_of(sale.sold_at))
        if month is None:
            continue
        ch = channels.setdefault(sale.channel, Totals())
        new_pack = (sale.channel, sale.pack_ref) not in packs
        packs.add((sale.channel, sale.pack_ref))
        sale_cost = 0
        missing = False
        for item in sale.items or []:
            cost = costs.item_cost(sale.channel, item, sale.sold_at)
            missing = missing or cost is None
            sale_cost += cost or 0
            if cost is None or missing_key(sale.channel, item) in costs.manual:
                mkey = missing_key(sale.channel, item)
                miss = missing_rows.get(mkey)
                if miss is None:
                    miss = missing_rows[mkey] = MissingRow(
                        key=mkey, channel=sale.channel, title=str(item.get("title") or "?"),
                        sku=str(item.get("sku") or ""), product_id=costs.product_of(sale.channel, item))
                miss.sales += 1
                miss.units += int(item.get("qty") or 0)
                miss.revenue += int(item.get("qty") or 0) * int(item.get("price_cents") or 0)
            # Nome igual ao do Olist (pedido do dono, 17/12/2026); o mesmo produto no ML e na Shopee soma junto.
            named = costs.olist_name(sale.channel, item)
            key = named[0] if named else (item.get("sku") or item.get("title") or "?")
            row = products.setdefault(key, ProductRow(title=named[1] if named else (item.get("title") or key)))
            row.units += int(item.get("qty") or 0)
            row.revenue += int(item.get("qty") or 0) * int(item.get("price_cents") or 0)
            row.cost += cost or 0
        pending = sale.fee_cents is None or (sale.shipping_cents is None and
                                             (sale.channel != Channel.ML or bool(sale.shipment_id)))
        coverage.fees_pending += pending
        if pending:
            coverage.fees_pending_by[sale.channel] = coverage.fees_pending_by.get(sale.channel, 0) + 1
        coverage.missing_cost += missing
        part = Totals(orders=int(new_pack), units=sale.units, revenue=sale.revenue_cents,
                      fees=sale.fee_cents or 0, shipping=sale.shipping_cents or 0,
                      taxes=round(sale.revenue_cents * tax_rate / 100), cost=sale_cost,
                      other=other if new_pack and sale.revenue_cents > 0 else 0)
        month.add(part)
        ch.add(part)
        acc = ch_month.setdefault((month.month.strftime("%Y-%m"), sale.channel), [0, 0])
        acc[0] += part.revenue
        acc[1] += part.taxes
    # Imposto digitado no mês substitui o calculado; dividido entre os marketplaces pela parte das vendas.
    manual_tax = manual_taxes(db, year)
    all_revenue: dict[str, int] = {}
    if manual_tax:
        for sold_at, revenue in db.execute(select(YearSale.sold_at, YearSale.revenue_cents)
                                           .where(YearSale.sold_at >= first, YearSale.sold_at < last)):
            key = sold_at.strftime("%Y-%m")
            all_revenue[key] = all_revenue.get(key, 0) + (revenue or 0)
    for month in months.values():
        month.taxes_calculated = month.taxes
        key = month.month.strftime("%Y-%m")
        if key not in manual_tax:
            continue
        month.taxes = 0
        for (mkey, ch_name), (revenue, calculated) in ch_month.items():
            if mkey != key:
                continue
            share = round(manual_tax[key] * revenue / all_revenue[key]) if all_revenue.get(key) else 0
            channels[ch_name].taxes += share - calculated
            month.taxes += share
    # Publicidade, mês a mês e por canal. Mercado Livre: a fatura (12 períodos, dividida pelos
    # dias de cada período); onde a fatura não cobre, as métricas do Mercado Ads. Shopee: Shopee Ads.
    year_start, year_end = date(year, 1, 1), min(today, date(year, 12, 31))
    ads_by_day: dict[tuple[date, str], float] = {}
    billed: set[date] = set()
    # Período com R$ 0 na fatura não apaga o que o Mercado Ads informou naqueles dias.
    for bill in db.scalars(select(AdsBilling).where(AdsBilling.date_to >= year_start, AdsBilling.cost_cents > 0,
                                                    AdsBilling.date_from <= year_end)):
        end = min(bill.date_to, today)
        days = (end - bill.date_from).days + 1
        if days <= 0:
            continue
        for i in range(days):
            day = bill.date_from + timedelta(days=i)
            billed.add(day)
            key = (day, bill.channel)
            ads_by_day[key] = ads_by_day.get(key, 0) + bill.cost_cents / days
    for day, ad_ch, cost in db.execute(select(AdDaily.day, AdDaily.channel, AdDaily.cost_cents)
                                         .where(AdDaily.day >= year_start, AdDaily.day <= year_end)):
        if ad_ch == Channel.ML and day in billed:
            continue
        ads_by_day[(day, ad_ch)] = ads_by_day.get((day, ad_ch), 0) + (cost or 0)
    month_ads: dict[tuple[date, str], float] = {}
    for (day, ad_ch), cost in ads_by_day.items():
        if year_start <= day <= year_end:
            key = (date(day.year, day.month, 1), ad_ch)
            month_ads[key] = month_ads.get(key, 0) + cost
            since = coverage.ads_since.get(ad_ch)
            if cost and (since is None or day < since):
                coverage.ads_since[ad_ch] = day
    # Publicidade lançada à mão (meses que a API não informa — a Shopee só volta 6 meses):
    # onde há valor lançado, ele substitui o que veio da API naquele mês e marketplace.
    manual = manual_ads(db, year)
    for ad_ch, values in manual.items():
        for key, cents in values.items():
            first_day = date.fromisoformat(key + "-01")
            if first_day in months:
                month_ads[(first_day, ad_ch)] = cents
    for (first, ad_channel), cost in month_ads.items():
        month = months.get(first)
        if month is not None and (not channel or ad_channel == channel):
            month.ads += round(cost)
            month.ads_by[ad_channel] = month.ads_by.get(ad_channel, 0) + round(cost)
            channels.setdefault(ad_channel, Totals()).ads += round(cost)
    expense_months = 0
    manual_exp = manual_expenses(db, year)  # total do mês digitado no relatório substitui o das Despesas
    for month in months.values():
        key = month.month.strftime("%Y-%m")
        month.expenses_registered = sum(e.amount_cents for e in expenses_for(db, month.month))
        month.expenses = 0 if channel else (manual_exp[key] if key in manual_exp else month.expenses_registered)
        expense_months += month.expenses > 0
    total = Totals()
    for month in months.values():
        total.add(month)
    by_units = sorted(products.values(), key=lambda r: (r.units, r.revenue), reverse=True)
    by_value = sorted(products.values(), key=lambda r: (r.revenue, r.units), reverse=True)
    top_rows = (by_units if top_by == "unidades" else by_value)[:top]
    channel_rows = [(CHANNEL_LABELS.get(k, k), channels[k]) for k in (Channel.ML, Channel.SHOPEE) if k in channels]
    return YearReport(year=year, total=total, months=list(months.values()), channels=channel_rows,
                      products=top_rows, coverage=coverage,
                      missing=sorted(missing_rows.values(), key=lambda m: m.revenue, reverse=True), partial=today.year == year,
                      has_sales=bool(sales), expense_months=expense_months,
                      top_units=by_units[:5], top_value=by_value[:5])


def loading(report: YearReport, now: datetime, channels: list[str]) -> bool:
    """A busca do ano ainda está lendo os marketplaces conectados (`channels`)?"""
    _, last = year_bounds(report.year)
    end = min(now, last) - timedelta(days=4)
    c = report.coverage
    until = {Channel.ML: c.ml_until, Channel.SHOPEE: c.shopee_until}
    return any(until.get(ch) is None or until[ch] < end for ch in channels) or c.fees_pending > 0

__all__ = ["year_report", "manual_expenses", "expenses_key", "manual_taxes", "taxes_key", "manual_ads", "manual_key", "manual_costs", "missing_key", "MANUAL_COSTS_KEY", "MissingRow", "YearReport", "Totals", "MonthRow", "ProductRow", "Coverage", "loading", "progress_key"]
