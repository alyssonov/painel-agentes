"""Agente de Anúncios — sugestões de título e descrição para a SHOPEE (pedidas em Ações em massa).

Lê o anúncio pela API oficial (v2.product.get_item_base_info: nome, descrição e atributos),
pede à IA um texto melhor (mesmo prompt do Mercado Livre) e cria uma Ação proposta
"melhorar_anuncio" no canal Shopee. Nada é publicado sem aprovação: aprovar envia pelo
ActionGateway (v2.product.update_item com item_name e description).
"""

import hashlib
import logging

from sqlalchemy.orm import Session

from app.agents.questions import CONTACT_RE
from app.ai.client import AIClient, AIRefused
from app.core import actions
from app.integrations.errors import IntegrationError
from app.models import Listing, Product
from app.models.enums import ActionType, Channel
from app.services.store_settings import get_setting, set_setting

logger = logging.getLogger("agents.anuncios.shopee")

QUEUE_KEY = "fila_anuncios_ia_shopee"
PER_RUN = 5
MAX_TITLE = 100  # cabe no limite da Shopee e mantém o título objetivo
MAX_DESCRIPTION = 3000
MAX_ATTRIBUTES = 40


def queue_add(db: Session, listing_ids: list[int]) -> None:
    queue = list(dict.fromkeys(list(get_setting(db, QUEUE_KEY) or []) + listing_ids))
    set_setting(db, QUEUE_KEY, queue[:500])


def queue_take(db: Session, limit: int = PER_RUN) -> list[int]:
    queue = list(get_setting(db, QUEUE_KEY) or [])
    set_setting(db, QUEUE_KEY, queue[limit:])
    return queue[:limit]


def context(info: dict, product: Product | None) -> str:
    lines = [f"TÍTULO ATUAL: {info.get('item_name') or ''}"]
    if product:
        lines.append(f"NOME DO PRODUTO NO SISTEMA: {product.name}")
    attrs = []
    for a in info.get("attribute_list") or []:
        values = ", ".join(str(v.get("original_value_name")) for v in a.get("attribute_value_list") or []
                           if v.get("original_value_name"))
        if values:
            attrs.append(f"- {a.get('original_attribute_name')}: {values}")
    if attrs:
        lines += ["FICHA TÉCNICA:"] + attrs[:MAX_ATTRIBUTES]
    lines.append(f"DESCRIÇÃO ATUAL: {(info.get('description') or '(vazia)')[:2000]}")
    lines.append("MARKETPLACE: Shopee (título de até 100 caracteres).")
    return "\n".join(lines)


def process(db: Session, listing: Listing, info: dict, ai: AIClient, store_name: str):
    """Gera a sugestão para um anúncio da Shopee e cria a Ação proposta."""
    from app.agents.listings import _NO_EMOJI, SCHEMA, SLUG, system_prompt

    product = db.get(Product, listing.product_id) if listing.product_id else None
    ctx = context(info, product)
    try:
        result = ai.complete_json(task="melhorar_anuncio", agent_slug=SLUG, system=system_prompt(db, store_name, True),
                                  user=ctx, schema=SCHEMA,
                                  cache_key_parts=["shopee", hashlib.sha256(ctx.encode()).hexdigest()],
                                  max_tokens=3000)
    except AIRefused as exc:
        logger.warning("IA recusou o anúncio Shopee %s: %s", listing.item_id, exc)
        return None
    description = _NO_EMOJI.sub("", (result.get("descricao") or "").strip())[:MAX_DESCRIPTION]
    title = " ".join(_NO_EMOJI.sub("", result.get("titulo") or "").split())
    if len(title) > MAX_TITLE or title == (info.get("item_name") or "").strip():
        title = ""
    if not description or CONTACT_RE.search(description) or CONTACT_RE.search(title):
        return None
    changes = [str(c)[:200] for c in (result.get("o_que_mudou") or [])[:5]]
    return actions.propose(
        db, agent_slug=SLUG, type=ActionType.UPDATE_LISTING, channel=Channel.SHOPEE, target_type="anuncio",
        target_id=listing.id,
        payload={"item_id": listing.item_id, "title": title or None, "description": description,
                 "old_title": info.get("item_name"), "old_description": (info.get("description") or "")[:MAX_DESCRIPTION],
                 "changes": changes},
        confidence=result.get("confianca", "media"), topic="anuncio",
        reason="; ".join(changes) or "Descrição reorganizada com a ficha técnica.", auto_ok=False)


def run_queue(db: Session, ai: AIClient, store_name: str, client_factory=None) -> int:
    """Atende a fila da Shopee (pedida em Ações em massa). Devolve quantas sugestões criou."""
    ids = queue_take(db)
    if not ids:
        return 0
    db.commit()
    listings = [l for l in (db.get(Listing, i) for i in ids) if l is not None and l.channel == Channel.SHOPEE]
    if not listings:
        return 0
    if client_factory is None:
        from app.core.db import get_sessionmaker
        from app.integrations.shopee.auth import ShopeeTokenProvider, get_shopee_account
        from app.integrations.shopee.client import ShopeeClient

        account = get_shopee_account(db)
        if account is None or not account.external_id:
            return 0
        client_factory = lambda: ShopeeClient(ShopeeTokenProvider(get_sessionmaker()), account.external_id)  # noqa: E731
    with client_factory() as client:
        infos = {str(i.get("item_id")): i for i in client.get_items_info([int(l.item_id) for l in listings])}
    done = 0
    for listing in listings:
        info = infos.get(listing.item_id)
        if not info:
            continue
        try:
            if process(db, listing, info, ai, store_name):
                done += 1
            db.commit()
        except IntegrationError as exc:
            db.rollback()
            logger.warning("Anúncio Shopee %s ficou de fora: %s", listing.item_id, exc)
    return done
