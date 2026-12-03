"""Devoluções e reembolsos da Shopee → tabela de reclamações (claims). Só LEITURA.

Documentação oficial: v2.returns.get_return_list (ver app/integrations/shopee/client.py,
consultada em 04/12/2026). Lê as devoluções criadas nos últimos 90 dias, no máximo a cada
6 horas. Guarda motivo, situação, valor do reembolso e os itens devolvidos — o nome, e-mail
e foto do comprador NÃO são guardados. Aparecem em Atendimento → Devoluções.
"""

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.integrations.shopee.client import ShopeeClient, from_timestamp
from app.models import Claim
from app.models.enums import Channel
from app.sync.common import get_cursor, set_cursor

logger = logging.getLogger("sync.shopee.devolucoes")

EVERY = timedelta(hours=6)
DAYS = 90


def _cents(value) -> int | None:
    try:
        return round(float(value) * 100)
    except (TypeError, ValueError):
        return None


def _items(data: dict) -> list[dict]:
    out = []
    for item in data.get("item") or []:
        if not isinstance(item, dict):
            continue
        out.append({"item_id": str(item.get("item_id") or ""), "model_id": str(item.get("model_id") or ""),
                    "sku": str(item.get("variation_sku") or item.get("item_sku") or "")[:64],
                    "name": str(item.get("name") or "")[:200], "qty": int(item.get("amount") or 1)})
    return out


def save_return(db: Session, data: dict, started) -> Claim | None:
    """Grava (ou atualiza) uma devolução. Devolve a linha, ou None se não tiver número."""
    external_id = str(data.get("return_sn") or "")
    if not external_id:
        return None
    row = db.scalar(select(Claim).where(Claim.channel == Channel.SHOPEE, Claim.external_id == external_id))
    if row is None:
        row = Claim(channel=Channel.SHOPEE, external_id=external_id[:32], seller_actions=[], checked_at=started)
        db.add(row)
    row.order_ref = str(data.get("order_sn") or "") or row.order_ref
    row.status = str(data.get("status") or "requested").lower()[:20]
    row.type = "return"
    reason = data.get("reassessed_request_reason")
    if not reason or reason == "NONE":
        reason = data.get("reason")
    row.reason_id = (str(reason) if reason else None) and str(reason)[:40]
    row.title = (str(data.get("text_reason") or "").strip()[:255]) or None
    row.refund_cents = _cents(data.get("refund_amount"))
    row.items = _items(data)
    row.opened_at = from_timestamp(data.get("create_time")) or row.opened_at
    row.due_date = from_timestamp(data.get("due_date"))
    row.remote_updated = str(data.get("update_time") or "")[:40] or None
    row.checked_at = started
    return row


def sync_shopee_returns(db: Session, client: ShopeeClient, account, started) -> int:
    """Lê as devoluções dos últimos 90 dias (no máximo a cada 6 h). Devolve quantas foram lidas."""
    last = get_cursor(account, "cursor_devolucoes")
    if last and started - last < EVERY:
        return 0
    seen: set[str] = set()
    try:
        for data in client.iter_returns(started - timedelta(days=DAYS), started):
            row = save_return(db, data, started)
            if row is not None:
                seen.add(row.external_id)
                db.flush()
    except AuthExpired:
        raise
    except TemporaryError:
        db.commit()
        return len(seen)  # tenta de novo na próxima leitura
    except IntegrationError as exc:
        # Ex.: o app ainda não tem acesso ao módulo de devoluções. Não derruba a leitura da Shopee.
        logger.warning("Devoluções da Shopee indisponíveis: %s", exc)
    set_cursor(account, "cursor_devolucoes", started)
    db.commit()
    return len(seen)
