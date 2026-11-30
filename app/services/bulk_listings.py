"""Ações em massa nos anúncios do Mercado Livre e da Shopee — tudo vira proposta com aprovação.

Escolhe os anúncios (busca, marketplace, situação), escolhe a ação e o painel cria uma Ação
proposta por anúncio. Aprovar (uma a uma ou em lote) é que envia ao marketplace, sempre pelo
ActionGateway — e no modo simulação nada sai. Ações:

- pausar / reativar (ML: PUT status; Shopee: unlist_item);
- preço na Shopee: reajuste em % ou preço para uma margem (o preço do ML tem a sua própria tela,
  com as referências oficiais: Precificação → em massa);
- compatibilidade: aceitar os veículos sugeridos pelo ML, ou copiar os veículos de um anúncio
  modelo do mesmo marketplace para os escolhidos;
- título e descrição com IA (ML): entram na fila do agente de Anúncios, que gera a sugestão
  (aparece em Operação → Anúncios para aprovar).
"""

import math
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import actions
from app.core.db import utcnow
from app.models import Action, Listing, ListingCompat, ListingQuality
from app.models.enums import ActionStatus, ActionType, Channel
from app.services.costs import unit_cost
from app.services.pricing_calc import round_up_price
from app.services.search import matches, terms
from app.services.store_settings import get_setting, set_setting

ACTIONS = {
    "pausar": "Pausar",
    "reativar": "Reativar",
    "preco_reajuste": "Preço (Shopee): reajuste em %",
    "preco_margem": "Preço (Shopee): preço para uma margem",
    "compat_aceitar": "Compatibilidade (ML): aceitar veículos sugeridos",
    "compat_copiar": "Compatibilidade: copiar veículos de um anúncio modelo",
    "compat_veiculo": "Compatibilidade: adicionar uma moto (marca, modelo e anos)",
    "texto_ia": "Título e descrição com IA",
}
MAX_ROWS = 300
MAX_SELECT = 200
AI_QUEUE_KEY = "fila_anuncios_ia"
TYPES = (ActionType.LISTING_STATUS, ActionType.LISTING_COMPAT)


@dataclass
class Row:
    listing: Listing
    compat: ListingCompat | None

    @property
    def channel_label(self) -> str:
        return "Shopee" if self.listing.channel == Channel.SHOPEE else "Mercado Livre"


def find(db: Session, *, q: str = "", channel: str = "", status: str = "") -> list[Row]:
    """Anúncios com a compatibilidade lida. Mercado Livre: um por anúncio (sem repetir as
    variações). Shopee: cada variação aparece (o preço é por variação)."""
    stmt = select(Listing).where(Listing.status.in_(["active", "paused"])).order_by(Listing.title)
    if channel in (Channel.ML, Channel.SHOPEE):
        stmt = stmt.where(Listing.channel == channel)
    if status in ("active", "paused"):
        stmt = stmt.where(Listing.status == status)
    compat = {(c.channel, c.item_id): c for c in db.scalars(select(ListingCompat))}
    wanted = terms(q)
    rows, seen = [], set()
    for listing in db.scalars(stmt):
        key = (listing.channel, listing.item_id)
        row_key = (listing.channel, listing.external_id) if listing.channel == Channel.SHOPEE else key
        if row_key in seen:
            continue
        if wanted and not matches(wanted, listing.title, listing.sku, listing.item_id, listing.variation_label):
            continue
        seen.add(row_key)
        rows.append(Row(listing, compat.get(key)))
        if len(rows) >= MAX_ROWS:
            break
    return rows


@dataclass
class Result:
    created: int = 0
    skipped: list[str] = None  # motivos (resumidos)

    def skip(self, why: str) -> None:
        self.skipped = (self.skipped or []) + [why]


def _pending(db: Session, type_: str, target_id: int) -> bool:
    return db.scalar(select(Action.id).where(Action.type == type_, Action.target_id == str(target_id),
                                             Action.status.in_([ActionStatus.PENDING, ActionStatus.FAILED]))) is not None


def _shopee_price(db: Session, listing: Listing, kind: str, value: float, ending_90: bool) -> tuple[int | None, str]:
    from app.services.dashboard import platform_rate

    if not listing.price_cents:
        return None, "sem preço lido (aguarde a próxima leitura dos anúncios)"
    if kind == "preco_reajuste":
        price = round(listing.price_cents * (1 + value / 100))
    else:
        from app.models import Product
        cost = unit_cost(db.get(Product, listing.product_id), db) if listing.product_id else 0
        if not cost:
            return None, "produto sem custo"
        rate, _ = platform_rate(db, Channel.SHOPEE)
        tax = float(get_setting(db, "tax_rate_pct") or 0) / 100
        other = int(get_setting(db, "other_costs_cents") or 0)
        room = 1 - rate - tax - value / 100
        if room <= 0:
            return None, "margem impossível com as taxas da Shopee"
        price = math.ceil((cost + other) / room)
    return (round_up_price(price, True) if ending_90 else price), ""


def propose(db: Session, action: str, listing_ids: list[int], *, value: float = 0.0, ending_90: bool = True,
            from_item_id: str = "", vehicle: dict | None = None) -> Result:
    """Cria as propostas (nada é enviado aqui)."""
    result = Result(skipped=[])
    listings = list(db.scalars(select(Listing).where(Listing.id.in_(listing_ids[:MAX_SELECT]))))
    if action == "texto_ia":
        from app.agents.listings_shopee import queue_add

        ml = [l for l in listings if l.channel == Channel.ML]
        shopee = [l for l in listings if l.channel == Channel.SHOPEE]
        queue = list(dict.fromkeys(list(get_setting(db, AI_QUEUE_KEY) or []) + [l.item_id for l in ml]))
        set_setting(db, AI_QUEUE_KEY, queue[:500])
        queue_add(db, [l.id for l in shopee])
        result.created = len(ml) + len(shopee)
        return result
    done_items: set[tuple[str, str]] = set()
    for listing in listings:
        name = f"{listing.item_id} ({listing.title[:40]})"
        if action not in ("preco_reajuste", "preco_margem"):
            # Pausar, compatibilidade etc. valem para o anúncio inteiro: uma vez só por anúncio.
            if (listing.channel, listing.item_id) in done_items:
                continue
            done_items.add((listing.channel, listing.item_id))
        if action in ("pausar", "reativar"):
            status = "paused" if action == "pausar" else "active"
            if listing.status == status:
                result.skip(f"{name}: já está {'pausado' if status == 'paused' else 'ativo'}")
                continue
            if _pending(db, ActionType.LISTING_STATUS, listing.id):
                result.skip(f"{name}: já tem uma mudança esperando aprovação")
                continue
            actions.propose(db, agent_slug=None, type=ActionType.LISTING_STATUS, channel=listing.channel,
                            target_type="anuncio", target_id=listing.id,
                            payload={"status": status, "item_id": listing.item_id, "title": listing.title},
                            reason="Ação em massa")
            result.created += 1
        elif action in ("preco_reajuste", "preco_margem"):
            if listing.channel != Channel.SHOPEE:
                result.skip(f"{name}: preço do Mercado Livre é em Precificação → em massa")
                continue
            new, why = _shopee_price(db, listing, action, value, ending_90)
            if new is None:
                result.skip(f"{name}: {why}")
                continue
            if new == listing.price_cents or _pending(db, ActionType.UPDATE_PRICE, listing.id):
                result.skip(f"{name}: sem mudança ou já esperando aprovação")
                continue
            model_id = listing.external_id.split("-", 1)[1] if "-" in listing.external_id else 0
            actions.propose(db, agent_slug=None, type=ActionType.UPDATE_PRICE, channel=Channel.SHOPEE,
                            target_type="anuncio", target_id=listing.id,
                            payload={"price_cents": new, "old_price_cents": listing.price_cents,
                                     "item_id": listing.item_id, "model_id": model_id,
                                     "title": listing.title + (f" ({listing.variation_label})"
                                                               if listing.variation_label else "")},
                            reason="Ação em massa")
            result.created += 1
        elif action == "compat_veiculo":
            if not vehicle:
                continue
            if _pending(db, ActionType.LISTING_COMPAT, listing.id):
                result.skip(f"{name}: já tem uma mudança de compatibilidade esperando aprovação")
                continue
            actions.propose(db, agent_slug=None, type=ActionType.LISTING_COMPAT, channel=listing.channel,
                            target_type="anuncio", target_id=listing.id,
                            payload={"mode": "veiculo", **vehicle, "item_id": listing.item_id,
                                     "title": listing.title}, reason="Ação em massa")
            result.created += 1
        elif action in ("compat_aceitar", "compat_copiar"):
            compat = db.scalar(select(ListingCompat).where(ListingCompat.channel == listing.channel,
                                                           ListingCompat.item_id == listing.item_id))
            if action == "compat_aceitar":
                if listing.channel != Channel.ML or not (compat and compat.pending):
                    result.skip(f"{name}: sem veículos sugeridos pelo Mercado Livre")
                    continue
                payload = {"mode": "aceitar", "item_id": listing.item_id, "title": listing.title}
            else:
                source = db.scalar(select(Listing).where(Listing.channel == listing.channel,
                                                         Listing.item_id == from_item_id.strip()))
                if source is None:
                    result.skip(f"{name}: o anúncio modelo {from_item_id} não é do mesmo marketplace")
                    continue
                if source.item_id == listing.item_id:
                    continue
                payload = {"mode": "copiar", "from_item_id": source.item_id, "from_title": source.title,
                           "item_id": listing.item_id, "title": listing.title}
            if _pending(db, ActionType.LISTING_COMPAT, listing.id):
                result.skip(f"{name}: já tem uma mudança de compatibilidade esperando aprovação")
                continue
            actions.propose(db, agent_slug=None, type=ActionType.LISTING_COMPAT, channel=listing.channel,
                            target_type="anuncio", target_id=listing.id, payload=payload, reason="Ação em massa")
            result.created += 1
    return result


def pending(db: Session) -> list[tuple[Action, Listing | None]]:
    """Propostas das ações em massa esperando aprovação (ou que falharam)."""
    rows = db.scalars(select(Action).where(
        Action.status.in_([ActionStatus.PENDING, ActionStatus.FAILED]),
        (Action.type.in_(TYPES)) | ((Action.type.in_([ActionType.UPDATE_PRICE, ActionType.UPDATE_LISTING]))
                                    & (Action.channel == Channel.SHOPEE)))
        .order_by(Action.created_at.desc()).limit(MAX_ROWS))
    return [(a, db.get(Listing, int(a.target_id))) for a in rows]


def take_ai_queue(db: Session, limit: int) -> list[ListingQuality]:
    """Tira da fila (pedida em massa) os próximos anúncios do ML para o agente de Anúncios."""
    queue = list(get_setting(db, AI_QUEUE_KEY) or [])
    taken, rest = queue[:limit], queue[limit:]
    set_setting(db, AI_QUEUE_KEY, rest)
    out = []
    for item_id in taken:
        quality = db.scalar(select(ListingQuality).where(ListingQuality.channel == Channel.ML,
                                                         ListingQuality.item_id == item_id))
        if quality is None:
            listing = db.scalar(select(Listing).where(Listing.channel == Channel.ML, Listing.item_id == item_id))
            quality = ListingQuality(channel=Channel.ML, item_id=item_id, title=listing.title if listing else None,
                                     product_id=listing.product_id if listing else None, pending=[],
                                     checked_at=utcnow())
            db.add(quality)
            db.flush()
        out.append(quality)
    return out
