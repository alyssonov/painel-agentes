"""Busca única do topo (Ctrl+K): telas, pedidos, produtos e anúncios de uma vez.

Mesma regra de busca do painel (``app/services/search.py``: palavras em qualquer ordem, sem
acento). Só leitura, e só mostra o que a pessoa pode abrir (permissões da tabela ROUTE_RULES).
"""

from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.permissions import required_permission
from app.core.timeutil import local_day_bounds_utc, local_today, to_local
from app.models import Listing, Order, Product
from app.models.enums import CHANNEL_LABELS, Channel
from app.services.search import matches, terms

PER_GROUP = 6
ORDER_DAYS = 90


@dataclass
class Hit:
    title: str
    detail: str
    url: str


@dataclass
class Group:
    label: str
    hits: list[Hit] = field(default_factory=list)
    more_url: str | None = None  # "ver todos" na tela própria


def _channel(value: str) -> str:
    try:
        return CHANNEL_LABELS[Channel(value)]
    except ValueError:
        return value or "Outro canal"


def global_search(db: Session, user, query: str) -> list[Group]:
    from app.web.templating import NAV_ITEMS

    wanted = terms(query)
    if not wanted or len("".join(wanted)) < 2:
        return []
    can = (lambda path: user.can(required_permission("GET", path))) if user is not None else (lambda _p: True)
    groups: list[Group] = []

    pages = Group("Telas", [Hit(label, "Abrir a tela", path) for path, label, _icon in NAV_ITEMS
                            if can(path) and matches(wanted, label)][:PER_GROUP])
    if pages.hits:
        groups.append(pages)

    q = quote(query.strip())
    if can("/produtos"):
        found = [Hit(p.name, f"SKU {p.sku}", f"/produtos/{p.id}") for p in db.scalars(select(Product).order_by(Product.name))
                 if matches(wanted, p.name, p.sku)]
        if found:
            groups.append(Group("Produtos", found[:PER_GROUP], f"/produtos?busca={q}" if len(found) > PER_GROUP else None))

    if can("/anuncios"):
        found, seen = [], set()
        for listing in db.scalars(select(Listing).where(Listing.status.in_(["active", "paused"])).order_by(Listing.title)):
            key = (listing.channel, listing.item_id)
            if key in seen or not matches(wanted, listing.title, listing.item_id, listing.sku):
                continue
            seen.add(key)
            state = "ativo" if listing.status == "active" else "pausado"
            found.append(Hit(listing.title, f"{_channel(listing.channel)} · {listing.item_id} · {state}",
                             f"/anuncios?busca={quote(listing.item_id)}"))
        if found:
            groups.append(Group("Anúncios", found[:PER_GROUP], f"/anuncios?busca={q}" if len(found) > PER_GROUP else None))
    if can("/pedidos"):
        since = local_day_bounds_utc(local_today() - timedelta(days=ORDER_DAYS - 1))[0]
        found = []
        for o in db.scalars(select(Order).where(Order.ordered_at >= since).options(selectinload(Order.items))
                            .order_by(Order.ordered_at.desc())):
            if matches(wanted, o.external_id, o.olist_number, o.customer_short_name,
                       *(i.title for i in o.items), *(i.sku for i in o.items)):
                items = ", ".join(f"{i.quantity}× {i.title}" for i in o.items[:2])
                found.append(Hit(f"{_channel(o.channel)} · {o.external_id}",
                                 f"{to_local(o.ordered_at):%d/%m %H:%M} · {o.customer_short_name or ''} · {items}",
                                 f"/pedidos?periodo={ORDER_DAYS}&busca={quote(o.external_id)}"))
                if len(found) > PER_GROUP:
                    break
        if found:
            groups.append(Group("Pedidos (90 dias)", found[:PER_GROUP],
                                f"/pedidos?periodo={ORDER_DAYS}&busca={q}" if len(found) > PER_GROUP else None))

    return groups
