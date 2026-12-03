"""Leituras do Mercado Livre por anúncio, todas só LEITURA:

- Catálogo: GET /items/{id}/price_to_win?version=v2 para cada anúncio de catálogo da loja
  (doc. "Competição", https://developers.mercadolivre.com.br/pt-br/concorrencia-em-catalogo,
  texto colado pelo usuário em 03/12/2026). Guarda a situação (ganhando, competindo…), o preço
  para ganhar, o vencedor e os motivos. Avisa quando a loja perde o 1º lugar.
- Full: GET /inventories/{inventory_id}/stock/fulfillment (doc. "Envios Fulfillment",
  https://developers.mercadolivre.com.br/pt-br/envios-fulfillment, colada em 03/12/2026).
  Guarda o disponível e o não disponível (com o motivo). Avisa quando está acabando no Full.
- Tendências: GET /trends/MLB e /trends/MLB/{categoria} (doc. "Tendências",
  https://developers.mercadolivre.com.br/pt-br/tendencias, colada em 03/12/2026), 1 vez por semana.
"""

import logging
from collections import Counter
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.alerts import sync_alerts
from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.models import CatalogCompetition, FullStock, Listing
from app.models.enums import Channel
from app.services.store_settings import set_setting
from app.sync.common import get_cursor, set_cursor

logger = logging.getLogger("sync.ml.catalogo")

CATALOG_EVERY = timedelta(hours=3)
FULL_EVERY = timedelta(hours=1)
TRENDS_EVERY = timedelta(days=7)  # a doc. diz que as tendências mudam toda semana
MAX_CATALOG = 100
MAX_FULL = 300
MAX_TREND_CATEGORIES = 8
TRENDS_SETTING = "ml_tendencias"


def _cents(value) -> int | None:
    try:
        return round(float(value) * 100) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


# --- Catálogo --------------------------------------------------------------------------

def apply_price_to_win(row: CatalogCompetition, data: dict, now) -> None:
    status = data.get("status") or None
    if row.status and status and status != row.status:
        row.previous_status, row.status_changed_at = row.status, now
    row.status = status
    row.catalog_product_id = data.get("catalog_product_id") or row.catalog_product_id
    row.price_cents = _cents(data.get("current_price"))
    row.price_to_win_cents = _cents(data.get("price_to_win"))
    winner = data.get("winner") or {}
    row.winner_item_id = winner.get("item_id") or None
    row.winner_price_cents = _cents(winner.get("price"))
    row.visit_share = data.get("visit_share") or None
    sharing = data.get("competitors_sharing_first_place")
    row.sharing = int(sharing) if isinstance(sharing, (int, float)) else None
    row.reasons = [str(r) for r in data.get("reason") or []]
    row.boosts = [{"id": b.get("id"), "status": b.get("status")} for b in data.get("boosts") or []
                  if isinstance(b, dict)]
    row.checked_at, row.error = now, None


def sync_catalog(db: Session, client, account, seller_id: str, started) -> int:
    """Disputa do catálogo dos anúncios da loja (a cada CATALOG_EVERY). Devolve quantos leu."""
    from app.services.catalog import catalog_alerts

    last = get_cursor(account, "cursor_catalogo")
    if last and started - last < CATALOG_EVERY:
        return 0
    titles: dict[str, str] = {}
    for li in db.scalars(select(Listing).where(Listing.channel == Channel.ML, Listing.catalog_listing.is_(True),
                                               Listing.status == "active")):
        titles.setdefault(li.item_id, li.title)
    existing = {r.item_id: r for r in db.scalars(select(CatalogCompetition).where(
        CatalogCompetition.is_demo.is_(False)))}
    read = 0
    for item_id in list(titles)[:MAX_CATALOG]:
        row = existing.get(item_id)
        if row is None:
            row = CatalogCompetition(item_id=item_id, reasons=[], boosts=[])
            db.add(row)
        row.title = titles[item_id][:255]
        try:
            data = client.get_price_to_win(item_id)
        except (AuthExpired, TemporaryError):
            raise
        except IntegrationError as exc:
            row.error, row.checked_at = "O Mercado Livre não informou a disputa deste anúncio.", started
            logger.info("Catálogo %s não lido: %s", item_id, type(exc).__name__)
            continue
        if isinstance(data, dict) and data.get("status"):
            apply_price_to_win(row, data, started)
            read += 1
    for item_id, row in existing.items():
        if item_id not in titles:
            db.delete(row)  # saiu do catálogo (ou foi pausado)
    db.flush()
    sync_alerts(db, "catalogo", catalog_alerts(db))
    set_cursor(account, "cursor_catalogo", started)
    db.commit()
    return read


# --- Full ------------------------------------------------------------------------------

def apply_full_stock(row: FullStock, data: dict, now) -> None:
    row.total = int(data.get("total") or 0)
    row.available = int(data.get("available_quantity") or 0)
    row.not_available = int(data.get("not_available_quantity") or 0)
    row.detail = [{"status": d.get("status"), "quantity": int(d.get("quantity") or 0),
                   "conditions": [{"condition": c.get("condition"), "quantity": int(c.get("quantity") or 0)}
                                  for c in d.get("conditions") or [] if isinstance(c, dict)]}
                  for d in data.get("not_available_detail") or [] if isinstance(d, dict)]
    for ref in data.get("external_references") or []:
        if isinstance(ref, dict) and ref.get("type") == "item":
            row.item_id = ref.get("id") or row.item_id
            row.variation_id = str(ref.get("variation_id")) if ref.get("variation_id") else None
    row.checked_at, row.error = now, None


def sync_full_stock(db: Session, client, account, seller_id: str, started) -> int:
    """Estoque no Full de cada anúncio Full (a cada FULL_EVERY). Devolve quantos leu."""
    from app.services.full_stock import full_alerts

    last = get_cursor(account, "cursor_full")
    if last and started - last < FULL_EVERY:
        return 0
    wanted: dict[str, Listing] = {}
    # Todos os anúncios Full, inclusive os pausados: no Full, pausa costuma ser estoque zerado lá.
    for li in db.scalars(select(Listing).where(Listing.channel == Channel.ML, Listing.fulfillment.is_(True),
                                               Listing.inventory_id.is_not(None))):
        wanted.setdefault(li.inventory_id, li)
    existing = {r.inventory_id: r for r in db.scalars(select(FullStock).where(FullStock.is_demo.is_(False)))}
    read = 0
    for inventory_id in list(wanted)[:MAX_FULL]:
        listing = wanted[inventory_id]
        row = existing.get(inventory_id)
        if row is None:
            row = FullStock(inventory_id=inventory_id, detail=[])
            db.add(row)
        row.item_id = row.item_id or listing.item_id
        label = f" ({listing.variation_label})" if listing.variation_label else ""
        row.title = (listing.title + label)[:255]
        try:
            data = client.get_full_stock(inventory_id)
        except (AuthExpired, TemporaryError):
            raise
        except IntegrationError as exc:
            row.error, row.checked_at = "O Mercado Livre não informou o estoque deste anúncio no Full.", started
            logger.info("Full %s não lido: %s", inventory_id, type(exc).__name__)
            continue
        if isinstance(data, dict):
            apply_full_stock(row, data, started)
            read += 1
    for inventory_id, row in existing.items():
        if inventory_id not in wanted:
            db.delete(row)
    db.flush()
    sync_alerts(db, "full", full_alerts(db))
    set_cursor(account, "cursor_full", started)
    db.commit()
    return read


# --- Tendências ------------------------------------------------------------------------

def store_categories(db: Session, limit: int = MAX_TREND_CATEGORIES) -> list[tuple[str, int, str]]:
    """Categorias com mais anúncios ativos da loja no ML: (categoria, anúncios, um título de exemplo)."""
    count: Counter[str] = Counter()
    example: dict[str, str] = {}
    seen: set[str] = set()
    for li in db.scalars(select(Listing).where(Listing.channel == Channel.ML, Listing.status == "active",
                                               Listing.category_id.is_not(None))):
        if li.item_id in seen:
            continue
        seen.add(li.item_id)
        count[li.category_id] += 1
        example.setdefault(li.category_id, li.title)
    return [(cat, n, example[cat]) for cat, n in count.most_common(limit)]


def _keywords(items: list[dict]) -> list[str]:
    return [str(i.get("keyword")).strip() for i in items if isinstance(i, dict) and i.get("keyword")]


def sync_trends(db: Session, client, account, seller_id: str, started) -> int:
    """Buscas em alta no ML: gerais e das categorias da loja (1 vez por semana)."""
    last = get_cursor(account, "cursor_tendencias")
    if last and started - last < TRENDS_EVERY:
        return 0
    try:
        general = _keywords(client.get_trends())
    except (AuthExpired, TemporaryError):
        raise
    except IntegrationError as exc:
        logger.info("Tendências gerais não lidas: %s", type(exc).__name__)
        general = []
    categories = []
    for cat, listings, example in store_categories(db):
        try:
            words = _keywords(client.get_trends(cat))
        except (AuthExpired, TemporaryError):
            raise
        except IntegrationError as exc:
            logger.info("Tendências da categoria %s não lidas: %s", cat, type(exc).__name__)
            continue
        if words:
            categories.append({"id": cat, "listings": listings, "example": example[:80], "keywords": words})
    set_setting(db, TRENDS_SETTING, {"read_at": started.isoformat(), "general": general, "categories": categories})
    set_cursor(account, "cursor_tendencias", started)
    db.commit()
    return len(general) + sum(len(c["keywords"]) for c in categories)
