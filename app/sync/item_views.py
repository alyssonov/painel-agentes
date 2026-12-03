"""Foto diária das visitas dos anúncios (para a conversão visitas → vendas). Só LEITURA.

Shopee: v2.product.get_item_extra_info (ver app/integrations/shopee/client.py), uma vez por dia,
para os anúncios ativos. Guarda o contador acumulado de visitas do dia (tabela item_views).

Mercado Livre: /visits/items (total acumulado) — 1 anúncio por chamada, então a leitura do dia é
feita em lotes ao longo das sincronizações. Na primeira leitura de um anúncio, lê também as visitas
dos últimos 30 dias (/items/{id}/visits/time_window) e grava uma foto "de 30 dias atrás"
(total − últimos 30 dias): assim a conversão aparece já no primeiro dia. Ver
app/integrations/mercadolivre/client.py.
"""

import logging

from datetime import timedelta

from sqlalchemy import delete, select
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


ML_PER_RUN = 150  # anúncios por sincronização (1 chamada por anúncio; o resto fica para a próxima)
BACKFILL_DAYS = 30
KEEP_DAYS = 120  # fotos mais antigas não entram em conta nenhuma


def sync_ml_views(db: Session, client, account, seller_id, started) -> int:
    """Foto do dia das visitas dos anúncios ativos do Mercado Livre, em lotes."""
    today = local_today()
    active = sorted({i for i in db.scalars(select(Listing.item_id).where(
        Listing.channel == Channel.ML, Listing.status == "active")) if i})
    if not active:
        return 0
    done_today = set(db.scalars(select(ItemViews.item_id).where(
        ItemViews.channel == Channel.ML, ItemViews.day == today)))
    todo = [i for i in active if i not in done_today][:ML_PER_RUN]
    if not todo:
        return 0
    known = set(db.scalars(select(ItemViews.item_id).where(
        ItemViews.channel == Channel.ML, ItemViews.item_id.in_(todo)).distinct()))
    counts: dict[str, int] = {}
    backfill: dict[str, int] = {}
    for item_id in todo:
        try:
            total = client.get_item_visits_total(item_id)
            if total is None:
                continue
            if item_id not in known:
                last = client.get_item_visits_last_days(item_id, BACKFILL_DAYS)
                if last is not None:
                    backfill[item_id] = max(0, total - last)
        except AuthExpired:
            raise
        except TemporaryError as exc:
            logger.warning("Mercado Livre pediu pausa nas visitas (%s); continua na próxima.", exc)
            break
        except IntegrationError as exc:
            logger.warning("Visitas de %s não puderam ser lidas: %s", item_id, exc)
            continue
        counts[item_id] = total
    save_views(db, Channel.ML, backfill, today - timedelta(days=BACKFILL_DAYS))
    n = save_views(db, Channel.ML, counts, today)
    db.execute(delete(ItemViews).where(ItemViews.day < today - timedelta(days=KEEP_DAYS)))
    set_cursor(account, "cursor_visitas", started)
    db.commit()
    return n
