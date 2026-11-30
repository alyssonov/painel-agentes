"""Shopee Ads → banco local (gasto e retorno da loja toda, dia a dia). Só LEITURA.

Documentação: v2.ads.get_all_cpc_ads_daily_performance (ver app/integrations/shopee/client.py).
No máximo a cada 3 h. Primeira vez: 30 dias; depois, os últimos 8 (o número de um dia
ainda muda por causa da janela de 7 dias de atribuição). O gasto de cada dia é dividido
entre as vendas da Shopee do mesmo dia (app/services/ads_allocation.py) e entra no lucro.
"""

import logging
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import local_today
from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.integrations.shopee.client import ShopeeClient
from app.models import AdDaily
from app.services.ads_allocation import allocate_ads
from app.sync.common import get_cursor, set_cursor
from app.sync.ml_ads import apply_metrics

logger = logging.getLogger("sync.shopee.ads")

ADS_EVERY = timedelta(hours=3)
FIRST_DAYS = 30
RECENT_DAYS = 8
CAMPAIGN = "shopee"  # a Shopee informa a loja toda (não por campanha)


def _parse_day(value) -> date | None:
    try:
        d, m, y = str(value).split("-")
        return date(int(y), int(m), int(d))
    except (ValueError, TypeError):
        return None


def sync_shopee_ads(db: Session, client: ShopeeClient, account, started) -> int:
    """Lê o Shopee Ads e divide o gasto pelas vendas. Devolve quantos dias foram lidos."""
    last = get_cursor(account, "cursor_ads")
    if last and started - last < ADS_EVERY:
        today = local_today()
        allocate_ads(db, today - timedelta(days=1), today)  # vendas novas de hoje e ontem levam a sua parte
        db.commit()
        return 0
    first = get_cursor(account, "cursor_ads_diario") is None
    today = local_today()
    start = today - timedelta(days=(FIRST_DAYS if first else RECENT_DAYS) - 1)
    try:
        rows = client.get_ads_daily(start, today)
    except AuthExpired:
        raise
    except TemporaryError:
        return 0
    except IntegrationError as exc:
        status = "sem_permissao" if "permiss" in str(exc).lower() else "erro"
        logger.warning("Shopee Ads indisponível: %s", exc)
        account.extra = {**(account.extra or {}), "ads_status": status, "ads_error": str(exc)[:200]}
        set_cursor(account, "cursor_ads", started)
        db.commit()
        return 0
    read = 0
    for item in rows:
        day = _parse_day(item.get("date"))
        if day is None:
            continue
        row = db.scalar(select(AdDaily).where(AdDaily.channel == "shopee", AdDaily.campaign_id == CAMPAIGN,
                                              AdDaily.day == day))
        if row is None:
            row = AdDaily(channel="shopee", campaign_id=CAMPAIGN, day=day)
            db.add(row)
        apply_metrics(row, {"cost": item.get("expense"), "total_amount": item.get("broad_gmv"),
                            "direct_amount": item.get("direct_gmv"), "clicks": item.get("clicks"),
                            "prints": item.get("impression"), "units_quantity": item.get("broad_item_sold"),
                            "advertising_items_quantity": item.get("broad_order")})
        read += 1
    db.flush()
    allocate_ads(db, start, today)
    account.extra = {**(account.extra or {}), "ads_status": "ok", "ads_error": None}
    set_cursor(account, "cursor_ads", started)
    set_cursor(account, "cursor_ads_diario", started)
    db.commit()
    return read
