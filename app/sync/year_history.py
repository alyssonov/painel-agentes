"""Busca das vendas do ano no Mercado Livre e na Shopee (Relatório do ano) — SÓ LEITURA.

O Olist não guarda o ano inteiro de pedidos (pedido do dono em 16/12/2026: "buscar tudo no
Mercado Livre e na Shopee"). Esta busca lê as vendas direto dos marketplaces, aos poucos, e
guarda uma linha por pedido em `year_sales`:

- Mercado Livre: GET /orders/search por fatias de 1 mês (o ML guarda 12 meses de vendas e
  deixa as canceladas de fora); a tarifa vem do próprio pedido (sale_fee) e o frete pago
  pela loja de GET /shipments/{id}/costs, alguns por rodada.
- Shopee: get_order_list por create_time em fatias de 15 dias (o máximo da Shopee), o
  detalhe dos itens em get_order_detail e a tarifa, o frete e o valor a receber em
  get_escrow_detail, alguns por rodada.

O andamento fica em store_settings ("ano_<ano>_ml" / "ano_<ano>_shopee" = até quando já foi
lido), e não em integration_accounts.extra, para não disputar a gravação com a
sincronização de sempre. Depois de ler o ano todo, cada rodada relê só os últimos dias.
"""

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.db import utcnow
from app.core.timeutil import local_day_bounds_utc, local_today
from app.integrations.errors import AuthExpired, IntegrationError, NotConnected, TemporaryError
from app.integrations.mercadolivre.auth import MLTokenProvider, get_ml_account
from app.integrations.mercadolivre.client import MLClient
from app.integrations.mercadolivre.mapping import order_fee_cents
from app.integrations.olist.dates import parse_olist_datetime as parse_datetime
from app.integrations.olist.dates import to_cents
from app.integrations.shopee.auth import ShopeeTokenProvider, get_shopee_account
from app.integrations.shopee.client import ShopeeClient, from_timestamp
from app.integrations.shopee.mapping import NO_ESCROW, income_from
from app.integrations.shopee.mapping import to_cents as shopee_cents
from app.models import AdDaily, AdsBilling, YearSale
from app.sync.ml_ads import apply_metrics
from app.sync.shopee_ads import CAMPAIGN as SHOPEE_ADS_CAMPAIGN
from app.sync.shopee_ads import _parse_day as shopee_ads_day
from app.models.enums import Channel
from app.services.store_settings import get_setting, set_setting

logger = logging.getLogger("sync.ano")

ML_WINDOW = timedelta(days=31)
ML_WINDOWS_PER_RUN = 2
ML_COSTS_PER_RUN = 600  # fretes do ML: uma consulta por envio (alguns minutos por rodada)
SHOPEE_WINDOW = timedelta(days=15)  # máximo aceito pela Shopee
SHOPEE_WINDOWS_PER_RUN = 4
SHOPEE_ESCROW_PER_RUN = 600  # tarifas da Shopee: uma consulta por pedido (alguns minutos por rodada)
REFRESH_BACK = timedelta(days=3)  # ano já lido: relê os últimos dias (vendas novas e mudanças)
ML_SKIP = {"cancelled", "invalid"}
BILLING_EVERY = timedelta(hours=20)  # a doc. da fatura recomenda poucas consultas: 1 por dia basta
BILLING_RETRY = timedelta(minutes=9)  # com erro: tenta de novo a cada rodada (10 min)
BILLING_KEY = "ano_fatura_ml_v2"  # quando a fatura do ML foi lida pela última vez
BILLING_INFO = "ano_fatura_ml_info"  # o que a fatura trouxe (nomes dos encargos e valores), para conferir
ADS_TYPE = "PADS"  # "Campanhas de publicidade - Product Ads" na fatura do ML
SHOPEE_ADS_BACK = timedelta(days=179)  # Shopee Ads: a API só volta 6 meses
SHOPEE_ADS_WINDOW = timedelta(days=29)  # e no máximo 1 mês por consulta
SHOPEE_ADS_KEY = "ano_ads_shopee"  # dia mais antigo de Shopee Ads já lido


def year_bounds(year: int) -> tuple[datetime, datetime]:
    """Início e fim do ano no fuso da loja, em UTC."""
    return local_day_bounds_utc(date(year, 1, 1))[0], local_day_bounds_utc(date(year + 1, 1, 1))[0]


def progress_key(year: int, channel: str) -> str:
    return f"ano_{year}_{'ml' if channel == Channel.ML else 'shopee'}"


def read_progress(db: Session, year: int, channel: str) -> datetime | None:
    value = get_setting(db, progress_key(year, channel))
    return datetime.fromisoformat(value) if value else None


def _windows(start: datetime, end: datetime, size: timedelta, count: int) -> list[tuple[datetime, datetime]]:
    out = []
    while start < end and len(out) < count:
        stop = min(start + size, end)
        out.append((start, stop))
        start = stop
    return out


def _next_windows(db: Session, year: int, channel: str, now: datetime, size: timedelta,
                  count: int) -> list[tuple[datetime, datetime]]:
    """Próximas fatias a ler: do ponto onde parou; ano completo = só os últimos dias."""
    first, last = year_bounds(year)
    end = min(now, last)
    done = read_progress(db, year, channel)
    if done is None:
        done = first
    elif done >= end - REFRESH_BACK:
        done = max(first, min(done, end) - REFRESH_BACK)
    return _windows(done, end, size, count)


def _upsert(db: Session, channel: str, order_ref: str, **fields) -> YearSale:
    row = db.scalar(select(YearSale).where(YearSale.channel == channel, YearSale.order_ref == order_ref))
    if row is None:
        row = YearSale(channel=channel, order_ref=order_ref, items=[], **fields)
        db.add(row)
    else:
        for key, value in fields.items():
            setattr(row, key, value)
    return row


# --- Mercado Livre -----------------------------------------------------------------------

def _ml_items(order: dict) -> list[dict]:
    items = []
    for entry in order.get("order_items") or []:
        item = entry.get("item") or {}
        items.append({"item_id": item.get("id"), "variation_id": item.get("variation_id"),
                      "sku": item.get("seller_sku") or item.get("seller_custom_field"),
                      "title": item.get("title") or "", "qty": int(entry.get("quantity") or 0),
                      "price_cents": to_cents(entry.get("unit_price"))})
    return items


def save_ml_order(db: Session, order: dict) -> bool:
    """Guarda (ou atualiza) um pedido do ML. Cancelado sai da lista. Devolve se guardou."""
    ref = str(order.get("id") or "")
    sold = parse_datetime(order.get("date_created"))
    if not ref or sold is None:
        return False
    if str(order.get("status") or "") in ML_SKIP:
        db.execute(delete(YearSale).where(YearSale.channel == Channel.ML, YearSale.order_ref == ref))
        return False
    items = _ml_items(order)
    shipment = (order.get("shipping") or {}).get("id")
    row = _upsert(db, Channel.ML, ref, pack_ref=str(order.get("pack_id") or ref), sold_at=sold,
                  status=str(order.get("status") or ""),
                  revenue_cents=sum(i["qty"] * i["price_cents"] for i in items),
                  units=sum(i["qty"] for i in items), fee_cents=order_fee_cents(order),
                  shipment_id=str(shipment) if shipment else None)
    row.items = items
    return True


def _seller_cost(costs: dict | None, seller_id: str) -> int:
    senders = (costs or {}).get("senders") or []
    for sender in senders:
        if str(sender.get("user_id")) == seller_id:
            return to_cents(sender.get("cost"))
    return to_cents(senders[0].get("cost")) if senders else 0


def fetch_ml(db: Session, client: MLClient, seller_id: str, year: int, now: datetime) -> dict[str, int]:
    counts = {"ml_pedidos": 0, "ml_fretes": 0}
    for start, end in _next_windows(db, year, Channel.ML, now, ML_WINDOW, ML_WINDOWS_PER_RUN):
        for order in client.iter_orders(seller_id, created_from=start, created_to=end):
            counts["ml_pedidos"] += save_ml_order(db, order)
        set_setting(db, progress_key(year, Channel.ML), end.isoformat())
        db.commit()
    first, last = year_bounds(year)
    pending = list(dict.fromkeys(db.scalars(
        select(YearSale.shipment_id).where(YearSale.channel == Channel.ML, YearSale.shipment_id.is_not(None),
                                           YearSale.shipping_cents.is_(None),
                                           YearSale.sold_at >= first, YearSale.sold_at < last)
        .order_by(YearSale.sold_at).limit(ML_COSTS_PER_RUN * 3))))[:ML_COSTS_PER_RUN]
    for shipment_id in pending:
        cost = _seller_cost(client.get_shipment_costs(shipment_id), seller_id)
        # O frete do envio fica numa linha só (um pacote pode ter vários pedidos no mesmo envio).
        rows = db.scalars(select(YearSale).where(YearSale.channel == Channel.ML,
                                                 YearSale.shipment_id == shipment_id).order_by(YearSale.id)).all()
        for i, row in enumerate(rows):
            row.shipping_cents = cost if i == 0 else 0
        counts["ml_fretes"] += 1
        db.commit()
    return counts


# --- Shopee ------------------------------------------------------------------------------

def _shopee_items(order: dict) -> list[dict]:
    items = []
    for item in order.get("item_list") or []:
        price = shopee_cents(item.get("model_discounted_price"))
        if price is None:
            price = shopee_cents(item.get("model_original_price")) or 0
        items.append({"item_id": str(item.get("item_id") or "") or None,
                      "variation_id": str(item.get("model_id") or "") or None,
                      "sku": item.get("model_sku") or item.get("item_sku"), "title": item.get("item_name") or "",
                      "qty": int(item.get("model_quantity_purchased") or 0), "price_cents": price})
    return items


def save_shopee_order(db: Session, order: dict) -> bool:
    ref = str(order.get("order_sn") or "")
    sold = from_timestamp(order.get("create_time"))
    if not ref or sold is None:
        return False
    status = str(order.get("order_status") or "")
    if status in NO_ESCROW:  # não pago ou cancelado: não é venda
        db.execute(delete(YearSale).where(YearSale.channel == Channel.SHOPEE, YearSale.order_ref == ref))
        return False
    items = _shopee_items(order)
    row = _upsert(db, Channel.SHOPEE, ref, pack_ref=ref, sold_at=sold, status=status,
                  revenue_cents=sum(i["qty"] * i["price_cents"] for i in items),
                  units=sum(i["qty"] for i in items))
    row.items = items
    return True


def fetch_shopee(db: Session, client: ShopeeClient, year: int, now: datetime) -> dict[str, int]:
    counts = {"shopee_pedidos": 0, "shopee_taxas": 0}
    for start, end in _next_windows(db, year, Channel.SHOPEE, now, SHOPEE_WINDOW, SHOPEE_WINDOWS_PER_RUN):
        sns = list(dict.fromkeys(client.iter_order_sns(start, end, field="create_time")))
        for order in client.get_order_details(sns, "item_list,total_amount") if sns else []:
            counts["shopee_pedidos"] += save_shopee_order(db, order)
        set_setting(db, progress_key(year, Channel.SHOPEE), end.isoformat())
        db.commit()
    first, last = year_bounds(year)
    pending = db.scalars(select(YearSale).where(YearSale.channel == Channel.SHOPEE, YearSale.fee_cents.is_(None),
                                                YearSale.sold_at >= first, YearSale.sold_at < last)
                         .order_by(YearSale.sold_at).limit(SHOPEE_ESCROW_PER_RUN)).all()
    for row in pending:
        income = income_from(client.get_escrow_detail(row.order_ref))
        row.fee_cents, row.net_cents = income.fee_cents, income.net_cents
        row.shipping_cents = income.seller_shipping_cents
        counts["shopee_taxas"] += 1
        db.commit()
    return counts


# --- Rodada --------------------------------------------------------------------------------

def _day(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _ads_amount(rows) -> int:
    return sum(round(float(r.get("amount") or 0) * 100) for r in rows or []
               if isinstance(r, dict) and str(r.get("type") or "").upper() == ADS_TYPE)


def fetch_ml_billing(db: Session, client: MLClient, now: datetime) -> dict[str, int]:
    """Publicidade (Product Ads) dos últimos 12 períodos da fatura do ML, uma vez por dia.

    Períodos fechados não mudam: são lidos uma vez só. O período aberto é relido."""
    last = get_setting(db, BILLING_KEY)
    # Depois de um erro (ex.: permissão liberada agora), tenta de novo na rodada seguinte.
    every = BILLING_RETRY if get_setting(db, BILLING_KEY + "_erro") else BILLING_EVERY
    if last and now - datetime.fromisoformat(last) < every:
        return {}
    read = 0
    try:
        periods = client.get_billing_periods(12)
    except (TemporaryError, AuthExpired):
        raise
    except IntegrationError as exc:  # ex.: conta sem permissão de faturamento — tenta de novo amanhã
        logger.warning("Relatório do ano: fatura do Mercado Livre indisponível (%s).", exc)
        set_setting(db, BILLING_KEY, now.isoformat())
        set_setting(db, BILLING_KEY + "_erro", str(exc)[:200])
        db.commit()
        return {"ml_fatura_erro": 1}
    info = get_setting(db, BILLING_INFO) or {}
    seen = {p["key"]: p for p in info.get("periodos") or [] if isinstance(p, dict) and p.get("key")}
    for period in periods:
        dates = period.get("period") or {}
        key = str(period.get("key") or dates.get("key") or "")[:10]
        start, end = _day(dates.get("date_from")), _day(dates.get("date_to"))
        if not key or not start or not end:
            continue
        row = db.scalar(select(AdsBilling).where(AdsBilling.channel == Channel.ML,
                                                 AdsBilling.period_key == key))
        if row is not None and row.closed and key in seen:
            continue
        try:
            summary = client.get_billing_summary(key)
        except (TemporaryError, AuthExpired):
            raise
        except IntegrationError as exc:
            seen[key] = {"key": key, "de": start.isoformat(), "ate": end.isoformat(), "erro": str(exc)[:200]}
            continue
        bill = summary.get("bill_includes") or {}
        cost = _ads_amount(bill.get("charges")) - _ads_amount(bill.get("bonuses"))
        if row is None:
            row = AdsBilling(channel=Channel.ML, period_key=key, date_from=start, date_to=end)
            db.add(row)
        row.date_from, row.date_to, row.cost_cents = start, end, max(cost, 0)
        row.closed = str(period.get("period_status") or "").upper() == "CLOSED"
        # Só os nomes dos encargos e os valores (nada de cliente), para conferir com a fatura do ML.
        seen[key] = {"key": key, "de": start.isoformat(), "ate": end.isoformat(), "publicidade": row.cost_cents,
                     "encargos": [[str(c.get("label") or "")[:80], str(c.get("type") or "")[:20],
                                   round(float(c.get("amount") or 0) * 100)]
                                  for c in (bill.get("charges") or []) + (bill.get("bonuses") or [])
                                  if isinstance(c, dict)][:60]}
        read += 1
    set_setting(db, BILLING_INFO, {"lida_em": now.isoformat(), "total_periodos": len(periods),
                                   "periodos": sorted(seen.values(), key=lambda p: p["key"])[-12:]})
    set_setting(db, BILLING_KEY, now.isoformat())
    set_setting(db, BILLING_KEY + "_erro", None)
    db.commit()
    return {"ml_fatura": read}


def fetch_shopee_ads(db: Session, client: ShopeeClient, windows: int = 2) -> dict[str, int]:
    """Shopee Ads dos últimos 6 meses (o limite da API), 1 mês por consulta, do mais novo
    para o mais antigo. A sincronização de sempre continua cuidando dos dias recentes."""
    today = local_today()
    limit = today - SHOPEE_ADS_BACK
    saved = _day(get_setting(db, SHOPEE_ADS_KEY) or "")
    end = (saved - timedelta(days=1)) if saved else today
    read = 0
    for _ in range(windows):
        if end <= limit:
            break
        start = max(limit, end - SHOPEE_ADS_WINDOW)
        for item in client.get_ads_daily(start, end):
            day = shopee_ads_day(item.get("date"))
            if day is None:
                continue
            row = db.scalar(select(AdDaily).where(AdDaily.channel == Channel.SHOPEE,
                                                  AdDaily.campaign_id == SHOPEE_ADS_CAMPAIGN,
                                                  AdDaily.day == day))
            if row is None:
                row = AdDaily(channel=Channel.SHOPEE, campaign_id=SHOPEE_ADS_CAMPAIGN, day=day)
                db.add(row)
            apply_metrics(row, {"cost": item.get("expense"), "total_amount": item.get("broad_gmv"),
                                "direct_amount": item.get("direct_gmv"), "clicks": item.get("clicks"),
                                "prints": item.get("impression"),
                                "units_quantity": item.get("broad_item_sold"),
                                "advertising_items_quantity": item.get("broad_order")})
            read += 1
        set_setting(db, SHOPEE_ADS_KEY, start.isoformat())
        db.commit()
        end = start - timedelta(days=1)
    return {"shopee_ads": read}


def error_key(year: int, channel: str) -> str:
    return progress_key(year, channel) + "_erro"


def _save_error(session_factory: sessionmaker[Session], year: int, channel: str, exc: Exception | None) -> None:
    """Guarda (ou apaga) o motivo da última parada, para a página do relatório mostrar."""
    with session_factory() as db:
        text = str(exc)[:200] if exc is not None else None
        if get_setting(db, error_key(year, channel)) != text:
            set_setting(db, error_key(year, channel), text)
            db.commit()


def run_year_history(session_factory: sessionmaker[Session], year: int | None = None, *,
                     ml_factory: Callable[[], MLClient] | None = None,
                     shopee_factory: Callable[[str], ShopeeClient] | None = None) -> dict[str, int]:
    """Uma rodada da busca do ano (o worker chama de 10 em 10 minutos). Cada marketplace à parte:
    uma falha num não para o outro, e o que já foi lido fica guardado."""
    year = year or local_today().year
    now = utcnow()
    counts: dict[str, int] = {}
    with session_factory() as db:
        ml = get_ml_account(db)
        shopee = get_shopee_account(db)
        ml_ok = bool(ml and ml.access_token_enc)
        seller_id = str(ml.external_id or "") if ml_ok else ""
        shop_id = shopee.external_id if shopee and shopee.access_token_enc and shopee.external_id else None
    if ml_ok:
        try:
            make = ml_factory or (lambda: MLClient(MLTokenProvider(session_factory)))
            with make() as client, session_factory() as db:
                sid = seller_id or str((client.get_me() or {}).get("id") or "")
                if sid:
                    counts.update(fetch_ml(db, client, sid, year, now))
                    _save_error(session_factory, year, Channel.ML, None)
            with make() as client, session_factory() as db:
                counts.update(fetch_ml_billing(db, client, now))
        except (IntegrationError, NotConnected) as exc:
            logger.warning("Relatório do ano: leitura do Mercado Livre parou (%s). Continua na próxima rodada.", exc)
            counts["ml_erro"] = 1
            _save_error(session_factory, year, Channel.ML, exc)
    if shop_id:
        try:
            make_shopee = shopee_factory or (lambda shop: ShopeeClient(ShopeeTokenProvider(session_factory), shop))
            with make_shopee(shop_id) as client, session_factory() as db:
                counts.update(fetch_shopee(db, client, year, now))
                _save_error(session_factory, year, Channel.SHOPEE, None)
                counts.update(fetch_shopee_ads(db, client))
        except (IntegrationError, NotConnected) as exc:
            logger.warning("Relatório do ano: leitura da Shopee parou (%s). Continua na próxima rodada.", exc)
            counts["shopee_erro"] = 1
            _save_error(session_factory, year, Channel.SHOPEE, exc)
    return counts

