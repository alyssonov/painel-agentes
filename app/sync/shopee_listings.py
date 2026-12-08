"""Anúncios da Shopee → banco local (título, SKU, preço, estoque, situação e compatibilidade). Só LEITURA.

Documentação: v2.product.get_item_list e v2.product.get_item_base_info (ver
app/integrations/shopee/client.py). No máximo a cada 6 h. Os anúncios entram na mesma
tabela dos anúncios do Mercado Livre (listings, channel="shopee"): o Vigia de estoque
compara com o Olist e as ações em massa usam essa lista.

Compatibilidade: a Shopee devolve só os ids dos veículos (marca/modelo/ano/versão), sem
nomes; o painel guarda a quantidade (listing_compat). Sem nomes, ela não preenche o
cadastro do produto (isso vem do Mercado Livre).
"""

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.alerts import sync_alerts
from app.core.images import safe_image_url
from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.integrations.olist.dates import to_cents
from app.integrations.shopee.client import ShopeeClient
from app.models import Listing, ListingCompat, Product
from app.models.enums import Channel
from app.sync.common import get_cursor, set_cursor

logger = logging.getLogger("sync.shopee.anuncios")

EVERY = timedelta(hours=6)
STATUS = {"NORMAL": "active", "UNLIST": "paused"}


def sync_shopee_listings(db: Session, client: ShopeeClient, account, started) -> int:
    """Lê os anúncios da Shopee. Devolve quantos foram lidos (0 se ainda não está na hora)."""
    last = get_cursor(account, "cursor_anuncios")
    if last and started - last < EVERY:
        return 0
    try:
        ids = list(dict.fromkeys(client.iter_item_ids()))
        items = client.get_items_info(ids) if ids else []
    except AuthExpired:
        raise
    except TemporaryError:
        return 0
    except IntegrationError as exc:
        logger.warning("Anúncios da Shopee indisponíveis: %s", exc)
        set_cursor(account, "cursor_anuncios", started)
        db.commit()
        return 0
    by_sku = {p.sku.strip().lower(): p.id for p in db.scalars(select(Product).where(Product.is_demo.is_(False)))}
    seen = set()
    closed_parents: set[str] = set()  # anúncios com variações gravadas: a linha "inteira" sai
    for item in items:
        item_id = str(item.get("item_id") or "")
        if not item_id:
            continue
        seen.add(item_id)
        row = db.scalar(select(Listing).where(Listing.channel == Channel.SHOPEE, Listing.external_id == item_id))
        if row is None:
            row = Listing(channel=Channel.SHOPEE, external_id=item_id, item_id=item_id, title="", status="active",
                          synced_at=started)
            db.add(row)
        sku = str(item.get("item_sku") or "").strip() or None
        price = (item.get("price_info") or [{}])[0] if item.get("price_info") else {}
        stock, row.full_quantity, row.seller_quantity, row.reserved_quantity = _stock(item)
        row.sku = sku
        row.product_id = by_sku.get(sku.lower()) if sku else row.product_id
        row.title = str(item.get("item_name") or row.title or "Anúncio")[:255]
        # Preço do anúncio = original_price (o de antes do desconto da promoção); current_price é o preço
        # com desconto enquanto a promoção está ativa (price_info em v2.product.get_item_base_info /
        # get_model_list). Com current_price, o painel achava que o preço normal tinha caído na promoção
        # e a Correção de preço e as Planilhas da Shopee se perdiam (dono, 08/12/2026).
        row.price_cents = to_cents(price.get("original_price") or price.get("current_price")) or row.price_cents or 0
        row.available_quantity = int(stock or 0)
        row.status = STATUS.get(str(item.get("item_status") or ""), "closed")
        row.fulfillment = bool(item.get("is_fulfillment_by_shopee"))
        row.thumbnail = _image(item)
        row.synced_at = started
        if item.get("has_model"):
            # Anúncio com variações: cada variação vira uma linha (SKU, preço e estoque próprios),
            # como no Mercado Livre; a linha do anúncio "inteiro" sai da lista.
            try:
                models = _models(client, item_id, row.title, row.status, by_sku, started, db,
                                 thumbnail=row.thumbnail)
            except (AuthExpired, TemporaryError):
                raise
            except IntegrationError as exc:
                logger.warning("Variações do anúncio %s indisponíveis: %s", item_id, exc)
                models = []
            if models:
                row.status = "closed"
                seen.update(models)
                closed_parents.add(item_id)
        vehicles = ((item.get("compatibility_info") or {}).get("vehicle_info_list") or [])
        compat = db.scalar(select(ListingCompat).where(ListingCompat.channel == Channel.SHOPEE,
                                                       ListingCompat.item_id == item_id))
        if vehicles or compat:
            if compat is None:
                compat = ListingCompat(channel=Channel.SHOPEE, item_id=item_id, brands=[], vehicles=[])
                db.add(compat)
            compat.total = len(vehicles)
            compat.vehicle_ids = [{k: v for k, v in veh.items() if k in ("brand_id", "model_id", "year_id",
                                                                         "version_id") and v} for veh in vehicles]
            compat.checked_at = started
    # Anúncio (ou variação) que sumiu da lista (excluído/banido): deixa de contar como ativo.
    for row in db.scalars(select(Listing).where(Listing.channel == Channel.SHOPEE, Listing.status != "closed")):
        if row.external_id not in seen:
            row.status = "closed"
    for row in db.scalars(select(Listing).where(Listing.channel == Channel.SHOPEE, Listing.status != "closed")):
        if "-" not in row.external_id and row.external_id in closed_parents:
            row.status = "closed"
    db.flush()
    from app.services.shopee_full import shopee_full_alerts

    sync_alerts(db, "full_shopee", shopee_full_alerts(db))
    set_cursor(account, "cursor_anuncios", started)
    db.commit()
    return len(items)


MODEL_STATUS = {"MODEL_NORMAL": None, "MODEL_UNAVAILABLE": "paused"}


def _stock(data: dict) -> tuple[int, int, int, int]:
    """Estoque do anúncio/variação a partir de stock_info_v2 (v2.product.get_item_base_info e
    get_model_list; trecho da documentação colado pelo dono em 04/12/2026):
    summary_info.total_available_stock, summary_info.total_reserved_stock (reservado para
    promoção), seller_stock[] (com a loja: location_id, stock, if_saleable) e shopee_stock[]
    (armazém da Shopee: location_id, stock). Devolve (disponível, no Full, com a loja, reservado)."""
    info = data.get("stock_info_v2") or {}
    summary = info.get("summary_info") or {}

    def total(rows) -> int:
        return sum(int(r.get("stock") or 0) for r in rows or [] if isinstance(r, dict))
    return (int(summary.get("total_available_stock") or 0), total(info.get("shopee_stock")),
            total(info.get("seller_stock")), int(summary.get("total_reserved_stock") or 0))


def _image(item: dict) -> str | None:
    """Primeira foto do anúncio: campo image.image_url_list de v2.product.get_item_base_info
    (open.shopee.com/documents/v2/v2.product.get_item_base_info — a página recusou a leitura
    automática em 04/12/2026; sem o campo, fica sem foto)."""
    urls = (item.get("image") or {}).get("image_url_list") or []
    return safe_image_url(urls[0]) if urls else None


def _models(client: ShopeeClient, item_id: str, title: str, item_status: str, by_sku: dict, started,
            db: Session, thumbnail: str | None = None) -> set[str]:
    """Grava as variações do anúncio (external_id "item-model"). Devolve os external_ids gravados."""
    data = client.get_model_list(item_id)
    tiers = data.get("tier_variation") or []
    seen = set()
    for model in data.get("model") or []:
        model_id = str(model.get("model_id") or "")
        if not model_id:
            continue
        external = f"{item_id}-{model_id}"
        seen.add(external)
        row = db.scalar(select(Listing).where(Listing.channel == Channel.SHOPEE, Listing.external_id == external))
        if row is None:
            row = Listing(channel=Channel.SHOPEE, external_id=external, item_id=item_id, title=title,
                          status="active", synced_at=started)
            db.add(row)
        labels = []
        for level, idx in enumerate(model.get("tier_index") or []):
            options = (tiers[level].get("option_list") or []) if level < len(tiers) else []
            if 0 <= int(idx) < len(options) and options[int(idx)].get("option"):
                labels.append(str(options[int(idx)]["option"]))
        price = (model.get("price_info") or [{}])[0] if model.get("price_info") else {}
        stock, row.full_quantity, row.seller_quantity, row.reserved_quantity = _stock(model)
        sku = str(model.get("model_sku") or "").strip() or None
        row.title = title
        row.variation_label = ", ".join(labels)[:120] or None
        row.sku = sku
        row.product_id = by_sku.get(sku.lower()) if sku else row.product_id
        row.price_cents = to_cents(price.get("original_price") or price.get("current_price")) or 0  # ver acima
        row.available_quantity = int(stock or 0)
        row.status = MODEL_STATUS.get(str(model.get("model_status") or ""), None) or item_status
        row.fulfillment = bool(model.get("is_fulfillment_by_shopee"))
        row.thumbnail = thumbnail
        row.synced_at = started
    return seen
