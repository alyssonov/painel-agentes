"""ActionGateway — o ÚNICO caminho para qualquer escrita fora do painel.

Regras (CLAUDE.md):
- toda ação que fala com cliente ou muda preço/anúncio nasce como "aguardando"
  e só é executada depois de aprovada por uma pessoa;
- no modo automático, o agente só aprova sozinho o que passa nas regras dele;
- com DRY_RUN=true nada é enviado de verdade: a ação vira "simulada";
- tudo é registrado no audit_log (o quê, quando, quem aprovou, resultado).
"""

import logging
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core import audit
from app.core.db import get_sessionmaker, utcnow
from app.integrations.errors import IntegrationError
from app.models import Action, Agent, Conversation, Listing, ListingQuality, PriceReference, Question
from app.models.enums import ActionStatus, ActionType, AgentMode, Channel, ConversationStatus, QuestionStatus
from app.core.text import plural

logger = logging.getLogger("acoes")


class ActionNotAllowed(Exception):
    """A ação não pode ser aprovada/executada no estado atual."""


# --- Executores: um por tipo de ação. Os módulos de escrita só são importados aqui. ---

def _execute_answer_question(db: Session, action: Action) -> str:
    question = db.get(Question, int(action.target_id))
    if question is None:
        raise IntegrationError("A pergunta não existe mais.")
    if question.channel != Channel.ML:
        raise IntegrationError("Responder perguntas da Shopee ainda não está disponível.")
    from app.integrations.mercadolivre.auth import MLTokenProvider
    from app.integrations.mercadolivre.writes import MLWriter

    with MLWriter(MLTokenProvider(get_sessionmaker())) as writer:
        writer.answer_question(question.external_id, action.payload["text"])
    return "Resposta publicada no Mercado Livre."


def _execute_send_message(db: Session, action: Action) -> str:
    conversation = db.get(Conversation, int(action.target_id))
    if conversation is None:
        raise IntegrationError("A conversa não existe mais.")
    if conversation.channel != Channel.ML:
        raise IntegrationError("Mensagens da Shopee ainda não estão disponíveis.")
    if conversation.remote_status == "blocked":
        raise IntegrationError("O Mercado Livre bloqueou esta conversa. Veja o pedido no Mercado Livre.")
    from app.integrations.mercadolivre.auth import MLTokenProvider, get_ml_account
    from app.integrations.mercadolivre.writes import MLWriter

    account = get_ml_account(db)
    if account is None or not account.external_id:
        raise IntegrationError("O Mercado Livre não está conectado.")
    with MLWriter(MLTokenProvider(get_sessionmaker())) as writer:
        result = writer.send_message(conversation.pack_ref, account.external_id, action.payload["text"],
                                     conversation.max_chars)
    if str(result.get("status") or "").lower() == "pending_review":
        return "Mensagem enviada. O Mercado Livre está revisando antes de entregar ao comprador."
    return "Mensagem enviada ao comprador."


def _shopee_writer():
    from app.integrations.shopee.auth import ShopeeTokenProvider, get_shopee_account
    from app.integrations.shopee.writes import ShopeeWriter

    sm = get_sessionmaker()
    with sm() as db:
        account = get_shopee_account(db)
        shop = account.external_id if account else None
    if not shop:
        raise IntegrationError("A Shopee não está conectada.")
    return ShopeeWriter(ShopeeTokenProvider(sm), shop)


def _ml_writer():
    from app.integrations.mercadolivre.auth import MLTokenProvider
    from app.integrations.mercadolivre.writes import MLWriter

    return MLWriter(MLTokenProvider(get_sessionmaker()))


def _listing(db: Session, action: Action) -> Listing:
    listing = db.get(Listing, int(action.target_id))
    if listing is None:
        raise IntegrationError("O anúncio não foi encontrado.")
    return listing


def _execute_listing_status(db: Session, action: Action) -> str:
    listing = _listing(db, action)
    status = action.payload["status"]
    if listing.channel == Channel.ML:
        with _ml_writer() as writer:
            writer.update_status(listing.item_id, status)
    elif listing.channel == Channel.SHOPEE:
        with _shopee_writer() as writer:
            writer.set_unlisted(listing.item_id, status == "paused")
    else:
        raise IntegrationError("Canal sem suporte.")
    return "Anúncio " + ("pausado." if status == "paused" else "reativado.")


def _execute_promotion(db: Session, action: Action) -> str:
    """Entra (com o preço aprovado) ou sai de uma campanha tradicional do Mercado Livre."""
    from app.integrations.mercadolivre.auth import MLTokenProvider
    from app.integrations.mercadolivre.writes import MLWriter
    from app.models import PromotionItem

    p = action.payload
    kind = p.get("promotion_type")
    if kind == "PRICE_DISCOUNT":
        return _execute_price_discount(db, action)
    if kind not in ("DEAL", "MARKETPLACE_CAMPAIGN"):
        raise IntegrationError("O painel só entra ou sai de campanhas tradicionais e com co-participação.")
    if kind == "MARKETPLACE_CAMPAIGN" and p["op"] == "sair" and not p.get("offer_id"):
        raise IntegrationError("Falta o número da oferta: aguarde a próxima leitura das promoções e tente de novo.")
    with MLWriter(MLTokenProvider(get_sessionmaker())) as writer:
        if p["op"] == "entrar" and kind == "DEAL":
            writer.join_deal(p["item_id"], p["promotion_id"], int(p["price_cents"]))
        elif p["op"] == "entrar":
            result = writer.join_co_funded(p["item_id"], p["promotion_id"])
            p = {**p, "offer_id": result.get("offer_id")}
        else:
            writer.leave_promotion(p["item_id"], p["promotion_id"], kind, p.get("offer_id"))
    item = db.scalar(select(PromotionItem).where(PromotionItem.promotion_id == p["promotion_id"],
                                                 PromotionItem.item_id == p["item_id"],
                                                 PromotionItem.is_demo.is_(False)))
    if item is not None:  # a próxima leitura confirma; até lá o painel já mostra a mudança
        if p["op"] == "entrar":
            item.status, item.price_cents = "pending", int(p["price_cents"] or 0) or item.price_cents
            item.offer_id = p.get("offer_id") or item.offer_id
        else:
            item.status, item.price_cents, item.offer_id = "candidate", None, None
    from app.core.money import format_brl

    if p["op"] == "entrar":
        return (f"Anúncio colocado na campanha por {format_brl(int(p['price_cents']))}." if p.get("price_cents")
                else "Anúncio colocado na campanha.")
    return "Anúncio tirado da campanha."


def _execute_price_discount(db: Session, action: Action) -> str:
    """Cria o desconto individual do anúncio no Mercado Livre (vale até 14 dias)."""
    from datetime import date

    from app.core.money import format_brl
    from app.integrations.mercadolivre.auth import MLTokenProvider
    from app.integrations.mercadolivre.writes import MLWriter

    p = action.payload
    with MLWriter(MLTokenProvider(get_sessionmaker())) as writer:
        writer.create_price_discount(p["item_id"], int(p["price_cents"]), p["start"], p["finish"])
    finish = date.fromisoformat(p["finish"]).strftime("%d/%m")
    return f"Desconto criado: {format_brl(int(p['price_cents']))} até {finish}."


def _execute_boost(db: Session, action: Action) -> str:
    """Impulsiona na Shopee os anúncios da proposta (até 5, por 4 horas)."""
    ids = [int(i) for i in action.payload.get("item_ids") or []]
    if not ids:
        raise IntegrationError("Nenhum anúncio para impulsionar.")
    with _shopee_writer() as writer:
        ok, failed = writer.boost_items(ids)
    if not ok:
        reason = next(iter(failed.values()), "a Shopee não impulsionou nenhum")
        raise IntegrationError(f"Nenhum anúncio impulsionado: {reason}")
    text = f"{plural(len(ok), 'anúncio impulsionado')} por 4 horas."
    if failed:
        text += f" {len(failed)} não: " + "; ".join(f"{i} ({r})" for i, r in list(failed.items())[:3])
    return text


def _execute_listing_compat(db: Session, action: Action) -> str:
    from app.models import ListingCompat

    listing = _listing(db, action)
    mode = action.payload["mode"]
    compat = db.scalar(select(ListingCompat).where(ListingCompat.channel == listing.channel,
                                                   ListingCompat.item_id == listing.item_id))
    if listing.channel == Channel.ML and mode == "aceitar":
        with _ml_writer() as writer:
            result = writer.accept_compat_suggestions(listing.item_id)
        count = int(result.get("created_compatibilities_count") or 0)
        failed = len(result.get("failed_compatibilities") or [])
        if not count:
            return "Não havia sugestões para aceitar."
        return f"{plural(count, 'veículo sugerido aceito')}" + (f"; {failed} não puderam entrar." if failed else ".")
    if mode == "veiculo":
        return _add_vehicle(db, listing, compat, action.payload)
    source_id = str(action.payload.get("from_item_id") or "")
    if mode != "copiar" or not source_id:
        raise IntegrationError("Pedido de compatibilidade inválido.")
    if listing.channel == Channel.ML:
        with _ml_writer() as writer:
            writer.copy_compatibilities(listing.item_id, source_id, has_existing=bool(compat and compat.total))
        return "Veículos copiados do anúncio " + source_id + "."
    if listing.channel == Channel.SHOPEE:
        source = db.scalar(select(ListingCompat).where(ListingCompat.channel == Channel.SHOPEE,
                                                       ListingCompat.item_id == source_id))
        new = list((source.vehicle_ids if source else None) or [])
        if not new:
            raise IntegrationError("O anúncio modelo não tem veículos na Shopee.")
        current = list((compat.vehicle_ids if compat else None) or [])
        merged, seen = [], set()
        for vehicle in current + new:  # a Shopee substitui a lista: manda a atual + a nova
            key = tuple(sorted(vehicle.items()))
            if key not in seen:
                seen.add(key)
                merged.append(vehicle)
        with _shopee_writer() as writer:
            writer.set_compatibility(listing.item_id, merged)
        return f"{plural(len(merged) - len(current), 'veículo novo copiado')} do anúncio {source_id}."
    raise IntegrationError("Canal sem suporte.")


def _add_vehicle(db: Session, listing: Listing, compat, payload: dict) -> str:
    """Moto digitada (marca/modelo/anos) → veículos do catálogo do marketplace → anúncio."""
    from app.services.vehicles import ml_families, shopee_vehicles

    brand, model = payload["marca"], payload["modelo"]
    de, ate = payload.get("de"), payload.get("ate")
    label = f"{brand} {model}" + (f" {de}" + (f"-{ate}" if ate and ate != de else "") if de else "")
    sm = get_sessionmaker()
    if listing.channel == Channel.ML:
        from app.integrations.mercadolivre.auth import MLTokenProvider
        from app.integrations.mercadolivre.client import MLClient

        with MLClient(MLTokenProvider(sm)) as client:
            families = ml_families(client, listing.item_id, brand, model, de, ate)
        with _ml_writer() as writer:
            created = writer.add_compat_families(listing.item_id, families)
        return f"{label}: {plural(created, 'veículo adicionado')} no Mercado Livre."
    if listing.channel == Channel.SHOPEE:
        from app.integrations.shopee.auth import ShopeeTokenProvider, get_shopee_account
        from app.integrations.shopee.client import ShopeeClient

        account = get_shopee_account(db)
        if account is None or not account.external_id:
            raise IntegrationError("A Shopee não está conectada.")
        with ShopeeClient(ShopeeTokenProvider(sm), account.external_id) as client:
            new = shopee_vehicles(client, brand, model, de, ate)
        current = list((compat.vehicle_ids if compat else None) or [])
        merged, seen = [], set()
        for vehicle in current + new:  # a Shopee substitui a lista: manda a atual + a nova
            key = tuple(sorted(vehicle.items()))
            if key not in seen:
                seen.add(key)
                merged.append(vehicle)
        with _shopee_writer() as writer:
            writer.set_compatibility(listing.item_id, merged)
        return f"{label}: {plural(len(merged) - len(current), 'veículo novo')} na Shopee."
    raise IntegrationError("Canal sem suporte.")


def _execute_update_price(db: Session, action: Action) -> str:
    if action.channel == Channel.SHOPEE:
        listing = _listing(db, action)
        with _shopee_writer() as writer:
            writer.update_price(listing.item_id, int(action.payload["price_cents"]),
                                int(action.payload.get("model_id") or 0))
        return "Preço alterado na Shopee."
    ref = db.get(PriceReference, int(action.target_id))
    if ref is None or ref.channel != Channel.ML:
        raise IntegrationError("O anúncio não foi encontrado.")
    if ref.automated:
        raise IntegrationError("A automatização de preços do Mercado Livre está ligada neste anúncio.")
    if ref.has_variations or ref.promoted:
        raise IntegrationError("Anúncio com variações ou em promoção: ajuste o preço no Mercado Livre.")
    from app.integrations.mercadolivre.auth import MLTokenProvider
    from app.integrations.mercadolivre.writes import MLWriter

    with MLWriter(MLTokenProvider(get_sessionmaker())) as writer:
        writer.update_price(ref.item_id, int(action.payload["price_cents"]))
    return "Preço alterado no Mercado Livre."


def _execute_update_listing(db: Session, action: Action) -> str:
    if action.channel == Channel.SHOPEE:
        listing = _listing(db, action)
        with _shopee_writer() as writer:
            writer.update_text(listing.item_id, action.payload.get("title"), action.payload["description"])
        return "Descrição" + (" e título atualizados" if action.payload.get("title") else " atualizada") + " na Shopee."
    quality = db.get(ListingQuality, int(action.target_id))
    if quality is None or quality.channel != Channel.ML:
        raise IntegrationError("O anúncio não foi encontrado.")
    from app.integrations.mercadolivre.auth import MLTokenProvider
    from app.integrations.mercadolivre.client import MLClient
    from app.integrations.mercadolivre.writes import MLWriter

    title = action.payload.get("title")
    sm = get_sessionmaker()
    if title:
        # Regra do ML: com vendas, o título não pode mudar. Confere na hora, antes de enviar.
        with MLClient(MLTokenProvider(sm)) as client:
            sold = int((client.get_item(quality.item_id) or {}).get("sold_quantity") or 0)
        if sold:
            title = None
    with MLWriter(MLTokenProvider(sm)) as writer:
        writer.update_description(quality.item_id, action.payload["description"])
        if title:
            writer.update_title(quality.item_id, title)
    if action.payload.get("title") and not title:
        return "Descrição atualizada. O título não mudou porque o anúncio já tem vendas."
    return "Descrição" + (" e título atualizados" if title else " atualizada") + " no Mercado Livre."


EXECUTORS: dict[str, Callable[[Session, Action], str]] = {
    ActionType.UPDATE_LISTING: _execute_update_listing,
    ActionType.ANSWER_QUESTION: _execute_answer_question,
    ActionType.SEND_MESSAGE: _execute_send_message,
    ActionType.UPDATE_PRICE: _execute_update_price,
    ActionType.LISTING_STATUS: _execute_listing_status,
    ActionType.LISTING_COMPAT: _execute_listing_compat,
    ActionType.BOOST_ITEMS: _execute_boost,
    ActionType.PROMOTION: _execute_promotion,
}


def _after_answer(db: Session, action: Action) -> None:
    """Atualiza a pergunta depois que a resposta saiu (ou foi simulada)."""
    question = db.get(Question, int(action.target_id))
    if question is None:
        return
    question.answer_text = action.payload.get("text")
    question.answered_at = utcnow()
    question.status = QuestionStatus.SIMULATED if action.status == ActionStatus.SIMULATED else QuestionStatus.ANSWERED


def _after_message(db: Session, action: Action) -> None:
    """Conversa sai da fila depois que a mensagem saiu (ou foi simulada)."""
    conversation = db.get(Conversation, int(action.target_id))
    if conversation is None:
        return
    simulated = action.status == ActionStatus.SIMULATED
    conversation.status = ConversationStatus.SIMULATED if simulated else ConversationStatus.ANSWERED
    if not simulated:
        conversation.last_from_buyer = False


def _after_price(db: Session, action: Action) -> None:
    if action.channel == Channel.SHOPEE:
        listing = db.get(Listing, int(action.target_id))
        if listing is not None and action.status != ActionStatus.SIMULATED:
            listing.price_cents = int(action.payload["price_cents"])
        return
    ref = db.get(PriceReference, int(action.target_id))
    if ref is None:
        return
    if action.status == ActionStatus.SIMULATED:
        ref.verdict = "simulado"
        return
    new = int(action.payload["price_cents"])
    ref.verdict, ref.current_cents, ref.listed_cents = "aplicado", new, new
    for listing in db.scalars(select(Listing).where(Listing.channel == ref.channel, Listing.item_id == ref.item_id)):
        listing.price_cents = new


def _after_status(db: Session, action: Action) -> None:
    listing = db.get(Listing, int(action.target_id))
    if listing is not None and action.status != ActionStatus.SIMULATED:
        listing.status = action.payload["status"]


AFTER_SUCCESS: dict[str, Callable[[Session, Action], None]] = {
    ActionType.LISTING_STATUS: _after_status,
    ActionType.ANSWER_QUESTION: _after_answer,
    ActionType.SEND_MESSAGE: _after_message,
    ActionType.UPDATE_PRICE: _after_price,
}


# --- API do gateway -----------------------------------------------------------------

def propose(db: Session, *, agent_slug: str | None, type: str, channel: str | None, target_type: str,
            target_id: str | int, payload: dict, confidence: str | None = None, topic: str | None = None,
            reason: str | None = None, needs_human: bool = False, auto_ok: bool = False) -> Action:
    """Cria uma ação "aguardando". Se o agente está no automático e auto_ok, aprova e executa."""
    action = Action(agent_slug=agent_slug, type=type, channel=channel, target_type=target_type,
                    target_id=str(target_id), payload=dict(payload), original_payload=dict(payload),
                    confidence=confidence, topic=topic, reason=reason, needs_human=needs_human,
                    status=ActionStatus.PENDING, dry_run=get_settings().dry_run)
    db.add(action)
    db.flush()
    audit.record(db, actor=f"agent:{agent_slug}" if agent_slug else "system", event="acao.proposta",
                 target_type=target_type, target_id=target_id,
                 details={"acao": action.id, "tipo": type, "confianca": confidence, "humano": needs_human})
    if agent_slug and auto_ok and not needs_human:
        agent = db.scalar(select(Agent).where(Agent.slug == agent_slug))
        if agent is not None and agent.mode == AgentMode.AUTO:
            approve(db, action, actor=f"agent:{agent_slug}")
    return action


def approve(db: Session, action: Action, *, actor: str, edited_payload: dict | None = None) -> Action:
    """Aprova (opcionalmente com o texto editado) e executa na hora.

    Também serve para tentar de novo uma ação que falhou no envio.
    """
    if action.status not in (ActionStatus.PENDING, ActionStatus.FAILED):
        raise ActionNotAllowed("Esta ação já foi resolvida.")
    edited = edited_payload is not None and edited_payload != action.payload
    details: dict = {"acao": action.id}
    if edited:
        details.update(audit.changes(dict(action.payload or {}), dict(edited_payload)))  # sugerido → enviado
    if edited_payload is not None:
        action.payload = dict(edited_payload)
    action.decided_by = actor
    action.decided_at = utcnow()
    audit.record(db, actor=actor, event="acao.aprovada_editada" if edited else "acao.aprovada",
                 target_type=action.target_type, target_id=action.target_id, details=details)
    return _execute(db, action)


def reject(db: Session, action: Action, *, actor: str, reason: str | None = None) -> Action:
    if action.status not in (ActionStatus.PENDING, ActionStatus.FAILED):
        raise ActionNotAllowed("Esta ação já foi resolvida.")
    action.status = ActionStatus.REJECTED
    action.decided_by = actor
    action.decided_at = utcnow()
    action.result = reason
    audit.record(db, actor=actor, event="acao.descartada", target_type=action.target_type,
                 target_id=action.target_id, details={"acao": action.id, "motivo": reason})
    return action


def _execute(db: Session, action: Action) -> Action:
    if get_settings().dry_run:
        # MODO SIMULAÇÃO: nada sai do painel.
        action.status = ActionStatus.SIMULATED
        action.executed_at = utcnow()
        action.result = "Modo simulação: nada foi enviado de verdade."
    else:
        executor = EXECUTORS.get(action.type)
        if executor is None:
            raise ActionNotAllowed(f"Tipo de ação desconhecido: {action.type}")
        try:
            action.result = executor(db, action)
            action.status = ActionStatus.EXECUTED
            action.executed_at = utcnow()
        except IntegrationError as exc:
            # Falhou: volta para a fila para alguém tentar de novo (nada foi enviado).
            action.status = ActionStatus.FAILED
            action.result = str(exc)
    if action.status in (ActionStatus.EXECUTED, ActionStatus.SIMULATED):
        hook = AFTER_SUCCESS.get(action.type)
        if hook:
            hook(db, action)
    audit.record(db, actor="system", event=f"acao.{action.status}", target_type=action.target_type,
                 target_id=action.target_id, details={"acao": action.id, "resultado": action.result})
    return action
