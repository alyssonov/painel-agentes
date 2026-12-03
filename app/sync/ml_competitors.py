"""Concorrentes de olho — leitura dos anúncios de outras lojas no Mercado Livre. Só LEITURA.

GET /items/{id} (anúncio público; doc. oficial "Itens e buscas",
https://developers.mercadolivre.com.br/itens-e-buscas, consultada em 10/11/2026). A cada EVERY,
lê cada anúncio acompanhado e guarda o preço atual e o anterior (para o aviso de baixa de preço).
"""

import logging
import re
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.alerts import AlertSpec, sync_alerts
from app.core.money import format_brl
from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.models import CompetitorWatch, Listing
from app.models.enums import AlertSeverity, Channel
from app.sync.common import get_cursor, set_cursor

logger = logging.getLogger("sync.ml.concorrentes")

EVERY = timedelta(hours=3)
MAX_WATCHES = 60
ALERT_SOURCE = "concorrentes"
ITEM_RE = re.compile(r"MLB-?(\d{6,})", re.IGNORECASE)


def parse_item_id(text: str) -> str | None:
    """'https://produto.mercadolivre.com.br/MLB-123456789-...' ou 'MLB123456789' → 'MLB123456789'.

    Link de catálogo (/p/MLB…) é de produto, não de anúncio: não serve (None)."""
    text = (text or "").strip()
    if "/P/MLB" in text.upper().replace("%2F", "/"):
        return None
    match = ITEM_RE.search(text)
    return f"MLB{match.group(1)}" if match else None


def _cents(value) -> int | None:
    try:
        return round(float(value) * 100) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def apply_item(watch: CompetitorWatch, data: dict, now) -> None:
    shipping = data.get("shipping") or {}
    price = _cents(data.get("price"))
    if price is not None and watch.price_cents is not None and price != watch.price_cents:
        watch.previous_price_cents, watch.price_changed_at = watch.price_cents, now
    watch.price_cents = price if price is not None else watch.price_cents
    watch.original_price_cents = _cents(data.get("original_price"))
    watch.title = (data.get("title") or watch.title or "")[:255] or None
    watch.seller_id = str(data.get("seller_id") or "") or None
    watch.permalink = (data.get("permalink") or watch.permalink or "")[:255] or None
    watch.status = (data.get("status") or "")[:20] or None
    watch.free_shipping = bool(shipping.get("free_shipping")) if shipping else None
    watch.full = (shipping.get("logistic_type") == "fulfillment") if shipping else None
    qty = data.get("available_quantity")
    watch.available = int(qty) if isinstance(qty, (int, float)) else None
    watch.checked_at, watch.error = now, None


def my_price(db: Session, product_id: int | None) -> int | None:
    """Menor preço dos meus anúncios ativos do Mercado Livre para o produto."""
    if not product_id:
        return None
    prices = [li.price_cents for li in db.scalars(select(Listing).where(
        Listing.product_id == product_id, Listing.channel == Channel.ML, Listing.status == "active"))
        if li.price_cents]
    return min(prices) if prices else None


def competitor_alerts(db: Session) -> list[AlertSpec]:
    """Aviso quando um concorrente baixou o preço (nas últimas 24 h) e ficou abaixo do meu."""
    specs = []
    for w in db.scalars(select(CompetitorWatch).where(CompetitorWatch.is_demo.is_(False))):
        if not (w.previous_price_cents and w.price_cents and w.price_cents < w.previous_price_cents):
            continue
        if not w.price_changed_at or w.checked_at and w.checked_at - w.price_changed_at > timedelta(hours=24):
            continue
        mine = my_price(db, w.product_id)
        below = mine is not None and w.price_cents < mine
        specs.append(AlertSpec(
            f"baixou:{w.item_id}:{w.price_cents}", AlertSeverity.WARNING if below else AlertSeverity.INFO,
            f"Concorrente baixou o preço: {format_brl(w.previous_price_cents)} → {format_brl(w.price_cents)}",
            f"{w.title or w.item_id}." + (f" O seu anúncio está a {format_brl(mine)}." if mine else "")
            + " Veja em Precificação → Concorrentes.", "pagina"))
    return specs


def sync_competitors(db: Session, client, account, seller_id: str, started) -> int:
    """Lê os anúncios acompanhados (a cada EVERY). Devolve quantos foram lidos."""
    last = get_cursor(account, "cursor_concorrentes")
    only_new = bool(last and started - last < EVERY)  # fora da hora: só os recém-adicionados
    query = select(CompetitorWatch).where(CompetitorWatch.is_demo.is_(False))
    if only_new:
        query = query.where(CompetitorWatch.checked_at.is_(None))
    read = 0
    for watch in db.scalars(query
                            .order_by(CompetitorWatch.checked_at.is_not(None), CompetitorWatch.checked_at)
                            .limit(MAX_WATCHES)):
        try:
            data = client.get_item(watch.item_id)
        except (AuthExpired, TemporaryError):
            raise
        except IntegrationError as exc:
            watch.error, watch.checked_at = "Não deu para ler este anúncio (removido ou link errado).", started
            logger.info("Concorrente %s não lido: %s", watch.item_id, type(exc).__name__)
            continue
        if isinstance(data, dict) and data.get("id"):
            apply_item(watch, data, started)
            read += 1
    if not only_new:
        sync_alerts(db, ALERT_SOURCE, competitor_alerts(db))
        set_cursor(account, "cursor_concorrentes", started)
    db.commit()
    return read
