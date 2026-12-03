"""Foto diária das visitas dos anúncios (para a conversão visitas → vendas). Só LEITURA.

Shopee: v2.product.get_item_extra_info (ver app/integrations/shopee/client.py), uma vez por dia,
para os anúncios ativos. Guarda o contador acumulado de visitas do dia (tabela item_views).
"""

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import local_today
from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.models import ItemViews, Listing
from app.models.enums import Channel
from app.sync.common import set_cursor

logger = logging.getLogger("sync.visitas")


def save_views(db: Session, channel: str, counts: dict[str, int], day) -> int:
    """Grava a foto do dia (substitui a do mesmo dia, se já houver)."""
    existing = {v.item_id: v for v in db.scalars(select(ItemViews).where(
        ItemViews.channel == channel, ItemViews.day == day, ItemViews.item_id.in_(list(counts))))} if counts else {}
    for item_id, views in counts.items():
        row = existing.get(item_id)
        if row is None:
            db.add(ItemViews(channel=channel, item_id=item_id, day=day, views=views))
        else:
            row.views = views
    return len(counts)


def sync_shopee_views(db: Session, client, account, started) -> int:
    """Uma vez por dia: visitas acumuladas dos anúncios ativos da Shopee."""
    today = local_today()
    already = db.scalar(select(ItemViews.id).where(ItemViews.channel == Channel.SHOPEE, ItemViews.day == today)
                        .limit(1))
    if already:
        return 0
    ids = sorted({int(i) for i in db.scalars(select(Listing.item_id).where(
        Listing.channel == Channel.SHOPEE, Listing.status == "active"))
        if str(i).isdigit()})
    if not ids:
        return 0
    try:
        rows = client.get_items_extra(ids)
    except AuthExpired:
        raise
    except TemporaryError:
        return 0
    except IntegrationError as exc:
        logger.warning("Visitas da Shopee indisponíveis: %s", exc)
        return 0
    counts = {str(r["item_id"]): int(r.get("views") or 0) for r in rows if r.get("item_id")}
    n = save_views(db, Channel.SHOPEE, counts, today)
    set_cursor(account, "cursor_visitas", started)
    db.commit()
    return n
