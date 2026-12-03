"""Leitura das promoções do Mercado Livre (central de promoções). Só LEITURA.

Documentação oficial "Gerenciar promoções" (texto colado pelo usuário em 03/12/2026):
  https://developers.mercadolivre.com.br/pt-br/gerenciar-ofertas
Campanhas da loja (/seller-promotions/users/{id}) e, de cada uma, os anúncios convidados
(candidate), agendados (pending) e participando (started), com preço e preço original.
Roda a cada 6 horas. Campanha que sumiu da lista é apagada daqui (acabou ou o convite expirou).
"""

import logging
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.integrations.olist.dates import parse_olist_datetime as parse_datetime
from app.models import Promotion, PromotionItem
from app.models.enums import Channel
from app.sync.common import get_cursor, set_cursor

logger = logging.getLogger("sync.ml.promocoes")

EVERY = timedelta(hours=6)
ENDED = {"finished", "expired", "inactive", "deleted", "rejected"}


def _cents(value) -> int | None:
    try:
        return round(float(value) * 100) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _pct(value) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _save_items(db: Session, promotion_id: str, items: list[dict], started) -> int:
    db.execute(delete(PromotionItem).where(PromotionItem.promotion_id == promotion_id))
    seen = set()
    for it in items:
        item_id = str(it.get("id") or it.get("item_id") or "")
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        db.add(PromotionItem(
            promotion_id=promotion_id, item_id=item_id, status=(it.get("status") or "").lower() or None,
            price_cents=_cents(it.get("price")) or None, original_price_cents=_cents(it.get("original_price")),
            suggested_cents=_cents(it.get("suggested_discounted_price")),
            min_cents=_cents(it.get("min_discounted_price")), max_cents=_cents(it.get("max_discounted_price")),
            meli_pct=_pct(it.get("meli_percentage")), seller_pct=_pct(it.get("seller_percentage")),
            boost_cents=_cents(it.get("discount_meli_boost_amount")) if it.get("boosted_offer") else None,
            offer_id=str(it.get("offer_id"))[:80] if it.get("offer_id") else None,
            checked_at=started))
    return len(seen)


def sync_promotions(db: Session, client, account, seller_id: str, started) -> int:
    last = get_cursor(account, "cursor_promocoes")
    if last and started - last < EVERY:
        return 0
    keep, total = set(), 0
    for data in list(client.iter_seller_promotions(seller_id)):
        pid, ptype = str(data.get("id") or ""), str(data.get("type") or "")
        status = (data.get("status") or "").lower()
        if not pid or not ptype or status in ENDED:
            continue
        try:
            items = list(client.iter_promotion_items(pid, ptype))
        except AuthExpired:
            raise
        except TemporaryError as exc:
            logger.warning("Mercado Livre pediu pausa nas promoções (%s); continua na próxima.", exc)
            db.rollback()
            return total
        except IntegrationError as exc:
            logger.warning("Anúncios da promoção %s não puderam ser lidos: %s", pid, exc)
            continue
        keep.add(pid)
        row = db.scalar(select(Promotion).where(Promotion.channel == Channel.ML, Promotion.external_id == pid))
        if row is None:
            row = Promotion(channel=Channel.ML, external_id=pid, type=ptype, checked_at=started)
            db.add(row)
        row.type, row.status, row.name = ptype, status or None, (data.get("name") or "")[:255] or None
        row.start_date = parse_datetime(data.get("start_date"))
        row.finish_date = parse_datetime(data.get("finish_date"))
        row.deadline_date = parse_datetime(data.get("deadline_date"))
        row.benefits, row.checked_at = data.get("benefits") or None, started
        total += _save_items(db, pid, items, started)
    gone = [p for p in db.scalars(select(Promotion.external_id).where(
        Promotion.channel == Channel.ML, Promotion.is_demo.is_(False))) if p not in keep]
    if gone:
        db.execute(delete(PromotionItem).where(PromotionItem.promotion_id.in_(gone)))
        db.execute(delete(Promotion).where(Promotion.channel == Channel.ML, Promotion.external_id.in_(gone)))
    set_cursor(account, "cursor_promocoes", started)
    db.commit()
    return total
