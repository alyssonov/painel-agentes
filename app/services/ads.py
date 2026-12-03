"""Mercado Ads: resumo do investimento e do retorno (dados lidos em app/sync/ml_ads.py).

- ROAS = receita gerada pelos anúncios ÷ investimento (quanto volta para cada R$ 1);
- ACOS = investimento ÷ receita dos anúncios × 100;
- TACOS = investimento ÷ faturamento TOTAL no Mercado Livre × 100 (peso real da
  publicidade no negócio, contando as vendas sem anúncio).
"""

from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import local_day_bounds_utc, local_today
from app.integrations.mercadolivre.auth import get_ml_account
from app.models import AdCampaign, AdDaily, AdGroup, Order
from app.models.enums import Channel, KanbanStatus
from app.sync.ml_ads import NO_SALES_MIN_COST_CENTS

PERIODS = {"7": "Últimos 7 dias", "30": "Últimos 30 dias", "90": "Últimos 90 dias"}
STATUS_TEXT = {
    "erro": "A última leitura da publicidade deu um erro inesperado (o resto do Mercado Livre não foi afetado). "
            "O painel tenta de novo sozinho em até 3 horas.",
    "sem_ads": "A conta do Mercado Livre não tem o Product Ads (anúncios patrocinados) ativo. "
               "Para ativar: Mercado Livre → Meu perfil → Publicidade.",
    "sem_permissao": "O aplicativo do painel não tem a permissão Publicidade. No DevCenter do Mercado Livre, "
                     "marque Publicidade (leitura) no aplicativo e depois clique em “Conectar de novo” em "
                     "Contas conectadas.",
}


def ads_cost_between(db: Session, start: date, end: date) -> int:
    """Investimento em publicidade (Mercado Ads + Shopee Ads) entre duas datas (inclusive), em centavos."""
    return int(db.scalar(select(func.coalesce(func.sum(AdDaily.cost_cents), 0))
                         .where(AdDaily.day >= start, AdDaily.day <= end)) or 0)


@dataclass
class DayRow:
    day: date
    cost: int = 0
    revenue: int = 0

    @property
    def roas(self) -> float | None:
        return self.revenue / self.cost if self.cost else None


@dataclass
class AdsSummary:
    status: str | None  # ok | sem_ads | sem_permissao | None (nunca leu)
    message: str | None
    days: int
    cost: int = 0
    revenue: int = 0
    clicks: int = 0
    sales: int = 0
    ml_revenue: int = 0  # faturamento total no Mercado Livre no período
    daily: list[DayRow] = field(default_factory=list)
    campaigns: list[AdCampaign] = field(default_factory=list)
    groups: list[AdGroup] = field(default_factory=list)
    wasting: int = 0

    @property
    def roas(self) -> float | None:
        return self.revenue / self.cost if self.cost else None

    @property
    def acos(self) -> float | None:
        return self.cost / self.revenue * 100 if self.revenue else None

    @property
    def tacos(self) -> float | None:
        return self.cost / self.ml_revenue * 100 if self.ml_revenue else None


def ads_summary(db: Session, days: int = 30) -> AdsSummary:
    account = get_ml_account(db)
    status = (account.extra or {}).get("ads_status") if account else None
    result = AdsSummary(status=status, message=STATUS_TEXT.get(status or ""), days=days)
    today = local_today()
    start = today - timedelta(days=days - 1)
    by_day = {start + timedelta(days=i): DayRow(start + timedelta(days=i)) for i in range(days)}
    for row in db.scalars(select(AdDaily).where(AdDaily.channel == "ml", AdDaily.day >= start, AdDaily.day <= today)):
        d = by_day.get(row.day)
        if d:
            d.cost += row.cost_cents
            d.revenue += row.revenue_cents
        result.cost += row.cost_cents
        result.revenue += row.revenue_cents
        result.clicks += row.clicks
        result.sales += row.sales
    result.daily = list(by_day.values())
    utc_start, utc_end = local_day_bounds_utc(start)[0], local_day_bounds_utc(today)[1]
    result.ml_revenue = int(db.scalar(select(func.coalesce(func.sum(Order.items_total_cents), 0)).where(
        Order.channel == Channel.ML, Order.ordered_at >= utc_start, Order.ordered_at < utc_end,
        Order.kanban_status != KanbanStatus.CANCELLED, Order.is_demo.is_(False))) or 0)
    result.campaigns = list(db.scalars(select(AdCampaign).order_by(AdCampaign.cost_cents.desc())))
    result.groups = list(db.scalars(select(AdGroup).order_by(AdGroup.cost_cents.desc()).limit(60)))
    result.wasting = sum(1 for g in result.groups if g.cost_cents >= NO_SALES_MIN_COST_CENTS and g.sales == 0)
    return result


@dataclass
class ShopeeAdsSummary:
    status: str | None
    cost: int = 0
    revenue: int = 0
    clicks: int = 0
    sales: int = 0
    shopee_revenue: int = 0

    @property
    def roas(self) -> float | None:
        return self.revenue / self.cost if self.cost else None

    @property
    def tacos(self) -> float | None:
        return self.cost / self.shopee_revenue * 100 if self.shopee_revenue else None


SHOPEE_STATUS_TEXT = {
    "sem_permissao": "O app da Shopee não tem acesso à API de anúncios (Shopee Ads).",
    "erro": "A última leitura do Shopee Ads deu erro; o painel tenta de novo sozinho.",
}


def shopee_ads_summary(db: Session, days: int = 30) -> ShopeeAdsSummary:
    """Shopee Ads (loja toda) no período: investimento, retorno e peso no faturamento da Shopee."""
    from app.integrations.shopee.auth import get_shopee_account

    account = get_shopee_account(db)
    result = ShopeeAdsSummary(status=(account.extra or {}).get("ads_status") if account else None)
    today = local_today()
    start = today - timedelta(days=days - 1)
    for row in db.scalars(select(AdDaily).where(AdDaily.channel == "shopee", AdDaily.day >= start,
                                                AdDaily.day <= today)):
        result.cost += row.cost_cents
        result.revenue += row.revenue_cents
        result.clicks += row.clicks
        result.sales += row.sales
    utc_start, utc_end = local_day_bounds_utc(start)[0], local_day_bounds_utc(today)[1]
    result.shopee_revenue = int(db.scalar(select(func.coalesce(func.sum(Order.items_total_cents), 0)).where(
        Order.channel == Channel.SHOPEE, Order.ordered_at >= utc_start, Order.ordered_at < utc_end,
        Order.kanban_status != KanbanStatus.CANCELLED, Order.is_demo.is_(False))) or 0)
    return result


def group_roas(group: AdGroup) -> float | None:
    return group.revenue_cents / group.cost_cents if group.cost_cents else None


# --- "O que fazer agora" por anúncio patrocinado -----------------------------------
# Regras simples, sem IA, a partir dos números do Mercado Ads e da margem real do produto.
# O painel só SUGERE: mudar campanha, orçamento ou preço continua sendo feito pela pessoa.

ADVICE = {
    "sem_venda": ("Gastando sem venda", "erro"),
    "revisar_preco": ("Revisar preço", "atencao"),
    "melhorar_anuncio": ("Melhorar anúncio", "atencao"),
    "sem_estoque": ("Sem estoque", "erro"),
    "investir_mais": ("Pode investir mais", "ok"),
}
ACTION_KEYS = ("sem_venda", "revisar_preco", "melhorar_anuncio", "sem_estoque")
MIN_CLICKS = 40          # cliques para julgar a conversão
LOW_CONVERSION = 0.01    # menos de 1 venda a cada 100 cliques
MIN_PRINTS = 1500        # vezes que apareceu, para julgar se chama atenção
LOW_CTR = 0.003          # menos de 3 cliques a cada 1.000 vezes que apareceu
GOOD_ROAS = 8.0
GOOD_SALES = 3


@dataclass
class AdAdvice:
    group: AdGroup
    keys: list[str] = field(default_factory=list)
    tips: list[str] = field(default_factory=list)
    margin_pct: float | None = None  # margem real do produto no período (já com a publicidade)
    stock: int | None = None

    @property
    def needs_action(self) -> bool:
        return any(k in ACTION_KEYS for k in self.keys)

    @property
    def tags(self) -> list[tuple[str, str]]:
        return [ADVICE[k] for k in self.keys]

    @property
    def conversion(self) -> float | None:
        return self.group.sales / self.group.clicks * 100 if self.group.clicks else None


def advise(group: AdGroup, margin_pct: float | None, stock: int | None) -> AdAdvice:
    """Etiquetas e a dica do que fazer com um anúncio patrocinado."""
    a = AdAdvice(group, margin_pct=margin_pct, stock=stock)
    g = group
    roas = group_roas(g)
    if stock is not None and stock <= 0 and g.cost_cents:
        a.keys.append("sem_estoque")
        a.tips.append("Está sem estoque: tire da campanha até repor, para não gastar à toa.")
    if g.cost_cents >= NO_SALES_MIN_COST_CENTS and g.sales == 0:
        a.keys.append("sem_venda")
        a.tips.append("Gastou sem nenhuma venda: revise preço, fotos e título, ou tire da campanha.")
    if margin_pct is not None and margin_pct < 0 and g.cost_cents:
        a.keys.append("revisar_preco")
        a.tips.append("O produto está dando prejuízo com a publicidade: confira o preço em Precificação → "
                      "Correção de preço antes de continuar anunciando.")
    elif roas is not None and margin_pct is not None and g.sales and roas < 3 and margin_pct < 5:
        a.keys.append("revisar_preco")
        a.tips.append("Retorno baixo e margem apertada: o anúncio vende, mas quase não sobra lucro.")
    if g.clicks >= MIN_CLICKS and g.sales / g.clicks < LOW_CONVERSION and "sem_venda" not in a.keys:
        a.keys.append("melhorar_anuncio")
        a.tips.append("Muita gente clica e pouca compra: compare o preço com os concorrentes e revise fotos, "
                      "descrição e compatibilidade.")
    elif g.prints >= MIN_PRINTS and g.clicks / g.prints < LOW_CTR:
        a.keys.append("melhorar_anuncio")
        a.tips.append("Aparece bastante, mas quase ninguém clica: melhore a foto principal e o título.")
    if not a.needs_action and roas is not None and roas >= GOOD_ROAS and g.sales >= GOOD_SALES \
            and (margin_pct is None or margin_pct >= 5):
        a.keys.append("investir_mais")
        a.tips.append("Bom retorno: vale aumentar o orçamento da campanha no Mercado Livre.")
    return a


def ads_advice(db: Session, groups: list[AdGroup], days: int = 30) -> list[AdAdvice]:
    """Dica para cada anúncio patrocinado, usando a margem real do produto e o estoque do anúncio."""
    from app.models import Listing
    from app.services.margin_report import margin_report
    from app.services.store_settings import get_setting
    from app.core.db import utcnow

    item_ids = [g.external_id for g in groups if g.external_id]
    listings: dict[str, list[Listing]] = {}
    if item_ids:
        for listing in db.scalars(select(Listing).where(Listing.channel == Channel.ML,
                                                        Listing.item_id.in_(item_ids))):
            listings.setdefault(listing.item_id, []).append(listing)
    end = utcnow()
    report = margin_report(db, end - timedelta(days=days), end, float(get_setting(db, "tax_rate_pct") or 0))
    margins = {p.key: p.margin_pct for p in report.products}
    out = []
    for g in groups:
        rows = listings.get(g.external_id or "", [])
        products = {str(r.product_id) for r in rows if r.product_id}
        margin = margins.get(products.pop()) if len(products) == 1 else None
        active = [r for r in rows if r.status == "active"]
        stock = sum(r.available_quantity for r in active) if active else None
        out.append(advise(g, margin, stock))
    return out
