"""Leitura das referências de preço do Mercado Livre (agente de Preços). Só LEITURA.

Documentação oficial consultada em 11/11/2026:
  https://developers.mercadolivre.com.br/pt_br/referencias-de-precos
  https://developers.mercadolivre.com.br/pt_br/automatizacoes-de-precos
Formato confirmado com 40 anúncios reais da loja (11/11/2026): os custos
(selling_fees, shipping_fees) correspondem ao PREÇO SUGERIDO; current_price é o
preço de venda atual (com promoção, quando houver).
"""

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.integrations.mercadolivre.client import MLClient
from app.integrations.olist.dates import to_cents
from app.models import Listing, PriceReference
from app.models.enums import Channel
from app.sync.common import get_cursor, set_cursor

logger = logging.getLogger("sync.ml.precos")

EVERY = timedelta(hours=12)
MAX_ITEMS = 300


def _amount(data: dict, key: str) -> int:
    return to_cents((data.get(key) or {}).get("amount"))


def sync_price_references(db: Session, client: MLClient, account, seller_id: str, started) -> int:
    last = get_cursor(account, "cursor_precos")
    if last and started - last < EVERY:
        return 0
    automated: set[str] = set()
    try:
        for entry in client.iter_automated_price_items(seller_id):
            item = entry.get("item_id") or entry.get("id") if isinstance(entry, dict) else entry
            if item:
                automated.add(str(item))
    except (AuthExpired, TemporaryError):
        raise
    except IntegrationError as exc:
        logger.warning("Não foi possível ler as automatizações de preço: %s", exc)

    seen = 0
    for item_id in client.get_price_suggestion_items(seller_id)[:MAX_ITEMS]:
        try:
            data = client.get_price_suggestion(item_id)
        except AuthExpired:
            raise
        except TemporaryError as exc:
            logger.warning("Mercado Livre pediu pausa nas referências de preço (%s).", exc)
            break
        except IntegrationError as exc:
            logger.warning("Referência de preço de %s não pôde ser lida: %s", item_id, exc)
            continue
        if not isinstance(data, dict) or not data.get("status"):
            continue
        row = db.scalar(select(PriceReference).where(PriceReference.channel == Channel.ML,
                                                     PriceReference.item_id == item_id))
        if row is None:
            row = PriceReference(channel=Channel.ML, item_id=item_id, checked_at=started)
            db.add(row)
        listings = list(db.scalars(select(Listing).where(Listing.channel == Channel.ML, Listing.item_id == item_id)))
        costs = data.get("costs") or {}
        row.status = data.get("status")
        row.applicable = bool(data.get("applicable_suggestion"))
        row.current_cents = _amount(data, "current_price")
        row.suggested_cents = _amount(data, "suggested_price")
        row.lowest_cents = _amount(data, "lowest_price")
        row.selling_fee_cents = to_cents(costs.get("selling_fees"))
        row.shipping_fee_cents = to_cents(costs.get("shipping_fees"))
        row.compared = int((data.get("metadata") or {}).get("compared_values") or 0)
        row.automated = item_id in automated
        row.has_variations = len(listings) > 1 or any(lst.variation_label for lst in listings)
        if listings:
            row.title = listings[0].title
            row.listed_cents = listings[0].price_cents
            row.product_id = listings[0].product_id if not row.has_variations else None
        row.checked_at = started
        seen += 1
        if seen % 20 == 0:
            db.commit()
    set_cursor(account, "cursor_precos", started)
    db.commit()
    return seen


# --- Custos reais de cada anúncio (09/12/2026) ------------------------------------------
# Sem venda nos últimos 30 dias, a Correção de preço não sabia a taxa nem o frete do anúncio e travava
# o desconto. Aqui o painel lê, só com GET, a tarifa de venda (/sites/MLB/listing_prices) e o frete que o
# ML cobra da loja (/users/{id}/shipping_options/free) no preço de hoje de cada anúncio ativo.

COSTS_EVERY = timedelta(hours=12)
COSTS_MAX_ITEMS = 400


def _ship_cost(data) -> int | None:
    """coverage.all_country.list_cost → centavos (None quando o ML não informa)."""
    if not isinstance(data, dict):
        return None
    value = ((data.get("coverage") or {}).get("all_country") or {}).get("list_cost")
    return None if value is None else to_cents(value)


def _fee(data) -> tuple[float, int] | None:
    if not isinstance(data, dict):
        return None
    details = data.get("sale_fee_details") or {}
    fixed = round(float(details.get("fixed_fee") or 0) * 100)
    pct = details.get("percentage_fee")
    if pct is None:
        total = data.get("sale_fee_amount")
        price = data.get("price") or 0
        if total is None or not price:
            return None
        pct = (float(total) * 100 - fixed) / (float(price) * 100) * 100
    return float(pct), fixed


def sync_listing_costs(db: Session, client: MLClient, account, seller_id: str, started) -> int:
    """Guarda tarifa e frete reais de cada anúncio ativo (relê a cada 12 h ou quando o preço muda)."""
    listings = list(db.scalars(select(Listing).where(Listing.channel == Channel.ML, Listing.status == "active")))
    by_item: dict[str, list[Listing]] = {}
    for listing in listings:
        by_item.setdefault(listing.item_id, []).append(listing)
    refs = {r.item_id: r for r in db.scalars(select(PriceReference).where(PriceReference.channel == Channel.ML))}
    due = []
    for item_id, group in by_item.items():
        ref = refs.get(item_id)
        fresh = (ref is not None and ref.costs_checked_at is not None and started - ref.costs_checked_at < COSTS_EVERY
                 and ref.costs_price_cents == group[0].price_cents)
        if not fresh:
            due.append(item_id)
    due = due[:COSTS_MAX_ITEMS]
    if not due:
        return 0
    seen = 0
    for item in client.get_items_full(due):
        item_id = str(item.get("id") or "")
        group = by_item.get(item_id)
        price = to_cents(item.get("price"))
        if not group or not price:
            continue
        shipping = item.get("shipping") or {}
        try:
            fee = _fee(client.get_listing_prices(price, item.get("listing_type_id") or "gold_special",
                                                 category_id=item.get("category_id"),
                                                 logistic_type=shipping.get("logistic_type")))
            ship = _ship_cost(client.get_free_shipping_cost(seller_id, item_id))
        except AuthExpired:
            raise
        except TemporaryError as exc:
            logger.warning("Mercado Livre pediu pausa na leitura dos custos dos anúncios (%s).", exc)
            break
        except IntegrationError as exc:
            logger.warning("Custos do anúncio %s não puderam ser lidos: %s", item_id, exc)
            continue
        if fee is None or ship is None:
            continue
        ref = refs.get(item_id)
        if ref is None:
            main = group[0]
            ref = PriceReference(channel=Channel.ML, item_id=item_id, checked_at=started, title=main.title,
                                 listed_cents=main.price_cents, current_cents=main.price_cents,
                                 product_id=main.product_id, is_demo=False,
                                 has_variations=len(group) > 1 or any(g.variation_label for g in group))
            db.add(ref)
            refs[item_id] = ref
        ref.fee_pct, ref.fee_fixed_cents = fee
        ref.ship_cost_cents = ship
        ref.costs_price_cents = group[0].price_cents
        ref.costs_checked_at = started
        seen += 1
        if seen % 20 == 0:
            db.commit()
    db.commit()
    return seen
