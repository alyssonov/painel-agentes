"""Avaliações dos compradores na Shopee → banco local (mesma análise do Mercado Livre). Só LEITURA.

Documentação oficial: v2.product.get_comment (ver app/integrations/shopee/client.py).
A Shopee entrega as avaliações mais recentes da loja (até 500). Com elas o painel monta,
por anúncio, a média e quantas são de 1 a 3 estrelas (ItemRating) e guarda o texto das
negativas (ProductReview) — que aparecem em Pós-venda → Avaliações e devoluções e
alimentam o agente de Avaliações. O nome do comprador NÃO é guardado.

O produto de cada avaliação vem do pedido (order_sn): quando o pedido tem um produto só,
a avaliação é dele; o anúncio (item_id) aprende esse produto e vale para as outras
avaliações do mesmo anúncio.
"""

import logging
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.integrations.shopee.client import ShopeeClient, from_timestamp
from app.models import ItemRating, Order, ProductReview
from app.models.enums import Channel
from app.sync.common import get_cursor, set_cursor

logger = logging.getLogger("sync.shopee.avaliacoes")

EVERY = timedelta(hours=6)
LOW_RATE = 3


def sync_shopee_reviews(db: Session, client: ShopeeClient, account, started) -> int:
    """Lê as avaliações da loja (no máximo a cada 6 h). Devolve quantas foram lidas."""
    last = get_cursor(account, "cursor_avaliacoes")
    if last and started - last < EVERY:
        return 0
    try:
        comments = list(client.iter_comments())
    except AuthExpired:
        raise
    except TemporaryError:
        return 0  # tenta de novo na próxima leitura
    except IntegrationError as exc:
        logger.warning("Avaliações da Shopee indisponíveis: %s", exc)
        set_cursor(account, "cursor_avaliacoes", started)
        return 0

    order_sns = {str(c.get("order_sn")) for c in comments if c.get("order_sn")}
    orders = {o.external_id: o for o in db.scalars(
        select(Order).where(Order.channel == Channel.SHOPEE, Order.external_id.in_(order_sns))
        .options(selectinload(Order.items)))} if order_sns else {}

    def product_of(comment: dict) -> int | None:
        order = orders.get(str(comment.get("order_sn") or ""))
        products = {i.product_id for i in order.items if i.product_id} if order else set()
        return products.pop() if len(products) == 1 else None

    by_item: dict[str, list[dict]] = defaultdict(list)
    item_product: dict[str, int] = {}
    for c in comments:
        item_id = str(c.get("item_id") or "")
        if not item_id or c.get("hidden"):
            continue
        by_item[item_id].append(c)
        product = product_of(c)
        if product:
            item_product.setdefault(item_id, product)

    for item_id, rows in by_item.items():
        stars = [int(c.get("rating_star") or 0) for c in rows if int(c.get("rating_star") or 0) > 0]
        rating = db.scalar(select(ItemRating).where(ItemRating.channel == Channel.SHOPEE, ItemRating.item_id == item_id))
        if rating is None:
            rating = ItemRating(channel=Channel.SHOPEE, item_id=item_id, checked_at=started)
            db.add(rating)
        rating.product_id = item_product.get(item_id)
        rating.average = sum(stars) / len(stars) if stars else None
        rating.total = len(stars)
        rating.low = sum(1 for s in stars if s <= LOW_RATE)
        rating.checked_at = started
        for c in rows:
            rate = int(c.get("rating_star") or 0)
            created = from_timestamp(c.get("create_time"))
            if not c.get("comment_id") or not created or rate <= 0 or rate > LOW_RATE:
                continue
            review_id = str(c["comment_id"])
            row = db.scalar(select(ProductReview).where(ProductReview.channel == Channel.SHOPEE,
                                                        ProductReview.review_id == review_id))
            if row is None:
                db.add(ProductReview(channel=Channel.SHOPEE, review_id=review_id, item_id=item_id,
                                     product_id=product_of(c) or item_product.get(item_id), rate=rate,
                                     content=(str(c.get("comment") or ""))[:2000] or None, created_at=created))
    set_cursor(account, "cursor_avaliacoes", started)
    db.commit()
    return len(comments)
