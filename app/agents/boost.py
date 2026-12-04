"""Agente — Impulsionador da Shopee.

A Shopee deixa impulsionar até 5 anúncios por vez; cada impulso dura 4 horas e depois o anúncio
fica um tempo em espera ("cool down"). Este agente, a cada rodada:

1. Lê os anúncios impulsionados agora (GET get_boosted_list — só leitura).
2. Se há vaga e nenhuma proposta esperando, escolhe os anúncios da Shopee ativos, com estoque,
   que mais venderam nos últimos dias e ainda não estão impulsionados.
3. Cria UMA proposta (ActionType.BOOST_ITEMS) com a lista. No manual espera aprovação no painel
   (Anúncios → Impulsionar na Shopee); no automático o ActionGateway executa sozinho.

Impulsionar não muda preço, estoque nem fala com cliente, mas mexe no anúncio na Shopee:
por isso passa pelo ActionGateway (e no modo simulação nada é enviado).
"""

import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.agents.base import run_agent
from app.agents.config import agent_rules, has_real_data
from app.core import actions
from app.core.db import utcnow
from app.integrations.errors import IntegrationError
from app.models import Action, Listing, Order, OrderItem
from app.models.enums import ActionStatus, ActionType, Channel, KanbanStatus
from app.services.store_settings import get_setting, set_setting
from app.core.text import plural

logger = logging.getLogger("agentes")

SLUG = "impulsionar"
BOOST_HOURS = 4
SLOTS = 5
BOOSTED_SETTING = "shopee_impulsionados"  # última leitura da lista de impulsionados (para a página)


@dataclass
class BoostCandidate:
    item_id: str
    title: str
    units: int  # vendidos na janela
    available: int


def candidates(db: Session, *, days: int = 30, min_stock: int = 1, exclude: set[str] | None = None,
               demo: bool = False) -> list[BoostCandidate]:
    """Anúncios da Shopee ativos e com estoque, dos que mais venderam para os que menos venderam."""
    exclude = exclude or set()
    since = utcnow() - timedelta(days=days)
    rows = db.execute(select(OrderItem.product_id, OrderItem.sku, func.sum(OrderItem.quantity)).join(Order).where(
        Order.channel == Channel.SHOPEE, Order.is_demo.is_(demo), Order.ordered_at >= since,
        Order.kanban_status != KanbanStatus.CANCELLED,
    ).group_by(OrderItem.product_id, OrderItem.sku)).all()
    by_product: dict[int, int] = {}
    by_sku: dict[str, int] = {}
    for pid, sku, qty in rows:
        if pid:
            by_product[pid] = by_product.get(pid, 0) + int(qty or 0)
        if sku:
            by_sku[sku] = by_sku.get(sku, 0) + int(qty or 0)
    items: dict[str, BoostCandidate] = {}
    for li in db.scalars(select(Listing).where(Listing.channel == Channel.SHOPEE, Listing.status == "active")):
        if li.item_id in exclude:
            continue
        cand = items.setdefault(li.item_id, BoostCandidate(li.item_id, li.title, 0, 0))
        cand.available += max(0, li.available_quantity or 0)
        # Liga pelo produto; sem ligação, pelo SKU (variações do mesmo anúncio somam).
        cand.units += by_product.get(li.product_id, 0) if li.product_id else by_sku.get(li.sku or "", 0)
    ranked = [c for c in items.values() if c.available >= min_stock and c.units > 0]
    ranked.sort(key=lambda c: (-c.units, -c.available, c.title))
    return ranked


def pending_boost(db: Session) -> Action | None:
    return db.scalar(select(Action).where(Action.type == ActionType.BOOST_ITEMS,
                                          Action.status == ActionStatus.PENDING).order_by(Action.id.desc()))


def boosted_snapshot(db: Session) -> dict:
    """Última leitura: {"items": [{"item_id", "cool_down_second"}], "read_at": iso} (vazio se nunca leu)."""
    return get_setting(db, BOOSTED_SETTING) or {}


def plan_boost(db: Session, boosted: list[dict], rules: dict) -> Action | None:
    """Cria a proposta de impulso (ou nada, se não há vaga, candidato ou já há uma esperando)."""
    pending = pending_boost(db)
    if pending is not None:
        if pending.created_at and utcnow() - pending.created_at < timedelta(hours=BOOST_HOURS):
            return None
        actions.reject(db, pending, actor=f"agent:{SLUG}", reason="Vencida: passou a janela de 4 horas")
    # Anúncio em espera (cool down) volta na lista com o tempo que falta; não dá para impulsionar de novo.
    active = {str(i.get("item_id")) for i in boosted}
    free = min(int(rules["produtos_por_vez"]), SLOTS - len(active))
    if free <= 0:
        return None
    chosen = candidates(db, days=int(rules["dias_vendas"]), min_stock=int(rules["estoque_minimo"]),
                        exclude=active)[:free]
    if not chosen:
        return None
    return actions.propose(
        db, agent_slug=SLUG, type=ActionType.BOOST_ITEMS, channel=Channel.SHOPEE, target_type="anuncios",
        target_id="shopee", auto_ok=True, confidence="alta",
        payload={"item_ids": [c.item_id for c in chosen], "titles": [c.title for c in chosen],
                 "units": [c.units for c in chosen]},
        reason=f"{plural(len(chosen), 'anúncio')} com estoque que mais venderam nos últimos {int(rules['dias_vendas'])} dias.")


def run_boost_agent(session_factory: sessionmaker[Session], client_factory=None):
    """Rodada do agente (chamada pelo worker a cada 5 minutos)."""
    with session_factory() as db:
        if not has_real_data(db):
            return None
        from app.integrations.shopee.auth import get_shopee_account

        account = get_shopee_account(db)
        if account is None or not account.access_token_enc or not account.external_id:
            return None
        shop_id = account.external_id

        def work(db: Session, agent) -> tuple[int, str]:
            rules = agent_rules(agent)
            factory = client_factory
            if factory is None:
                from app.integrations.shopee.auth import ShopeeTokenProvider
                from app.integrations.shopee.client import ShopeeClient

                factory = lambda: ShopeeClient(ShopeeTokenProvider(session_factory), shop_id)  # noqa: E731
            try:
                with factory() as client:
                    boosted = client.get_boosted_list()
            except IntegrationError as exc:
                return 0, f"Não consegui ler os impulsionados da Shopee: {exc}"
            set_setting(db, BOOSTED_SETTING, {"items": boosted, "read_at": utcnow().isoformat()})
            action = plan_boost(db, boosted, rules)
            db.commit()
            if action is None:
                return 0, f"{plural(len(boosted), 'anúncio impulsionado')} agora; nada novo a propor."
            if action.status == ActionStatus.PENDING:
                return len(action.payload["item_ids"]), (
                    f"Propôs impulsionar {plural(len(action.payload['item_ids']), 'anúncio')}; aguardando aprovação.")
            return len(action.payload["item_ids"]), action.result or "Impulso enviado."

        return run_agent(db, SLUG, work)
