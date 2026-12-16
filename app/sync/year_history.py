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
from app.integrations.errors import IntegrationError, NotConnected
from app.integrations.mercadolivre.auth import MLTokenProvider, get_ml_account
from app.integrations.mercadolivre.client import MLClient
from app.integrations.mercadolivre.mapping import order_fee_cents
from app.integrations.olist.dates import parse_olist_datetime as parse_datetime
from app.integrations.olist.dates import to_cents
from app.integrations.shopee.auth import ShopeeTokenProvider, get_shopee_account
from app.integrations.shopee.client import ShopeeClient, from_timestamp
from app.integrations.shopee.mapping import NO_ESCROW, income_from
from app.integrations.shopee.mapping import to_cents as shopee_cents
from app.models import YearSale
from app.models.enums import Channel
from app.services.store_settings import get_setting, set_setting

logger = logging.getLogger("sync.ano")

ML_WINDOW = timedelta(days=31)
ML_WINDOWS_PER_RUN = 2
ML_COSTS_PER_RUN = 200  # fretes do ML: uma consulta por envio
SHOPEE_WINDOW = timedelta(days=15)  # máximo aceito pela Shopee
SHOPEE_WINDOWS_PER_RUN = 4
SHOPEE_ESCROW_PER_RUN = 120  # tarifas da Shopee: uma consulta por pedido
REFRESH_BACK = timedelta(days=3)  # ano já lido: relê os últimos dias (vendas novas e mudanças)
ML_SKIP = {"cancelled", "invalid"}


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
        except (IntegrationError, NotConnected) as exc:
            logger.warning("Relatório do ano: leitura do Mercado Livre parou (%s). Continua na próxima rodada.", exc)
            counts["ml_erro"] = 1
    if shop_id:
        try:
            make_shopee = shopee_factory or (lambda shop: ShopeeClient(ShopeeTokenProvider(session_factory), shop))
            with make_shopee(shop_id) as client, session_factory() as db:
                counts.update(fetch_shopee(db, client, year, now))
        except (IntegrationError, NotConnected) as exc:
            logger.warning("Relatório do ano: leitura da Shopee parou (%s). Continua na próxima rodada.", exc)
            counts["shopee_erro"] = 1
    return counts

