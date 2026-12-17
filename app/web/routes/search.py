"""Busca geral do topo (pedido do dono, 17/12/2026): páginas do menu, produtos, anúncios e pedidos.

Só leitura. Usa a mesma busca do resto do painel (`app/services/search.py`: palavras em
qualquer ordem, sem acento) e só mostra o que a pessoa pode abrir.
"""

from urllib.parse import quote_plus

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.money import format_brl
from app.core.permissions import required_permission
from app.models.user import User
from app.services.orders import OrderFilter, list_orders
from app.services.products import list_products
from app.services.search import terms
from app.services.search_index import find_pages, find_records
from app.web.auth import current_user
from app.web.routes.listings import search_listings
from app.web.templating import render

router = APIRouter()

PER_GROUP = 8  # quantos itens de cada tipo aparecem; o resto fica em "Ver todos"


def _can_open(user: User, path: str) -> bool:
    return user.can(required_permission("GET", path))


def find(db: Session, user: User, q: str, limit: int) -> dict:
    """Páginas, produtos, anúncios e pedidos com as palavras buscadas (até `limit` de cada tipo)."""
    wanted = terms(q)
    out = {"pages": [], "records": [], "products": [], "listings": [], "orders": [],
           "total": {"produtos": 0, "anuncios": 0, "pedidos": 0}}
    if not wanted:
        return out
    out["pages"] = [page for page in find_pages(wanted) if _can_open(user, page[0])][:max(limit, 4)]
    out["records"] = find_records(db, wanted, lambda path: _can_open(user, path), limit, user.company_id)
    if _can_open(user, "/produtos"):
        found = list_products(db, q)
        out["total"]["produtos"], out["products"] = len(found), found[:limit]
    if _can_open(user, "/anuncios"):
        found = search_listings(db, q)
        out["total"]["anuncios"], out["listings"] = len(found), found[:limit]
    if _can_open(user, "/pedidos"):
        result = list_orders(db, OrderFilter(period="90", q=q), paginate=False)
        out["total"]["pedidos"], out["orders"] = result.total, result.rows[:limit]
    return out


@router.get("/busca")
def search_page(request: Request, q: str = "", db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    q = q.strip()[:80]
    found = find(db, user, q, PER_GROUP)
    anything = found["pages"] or found["records"] or found["products"] or found["listings"] or found["orders"]
    return render(request, "search.html", {"q": q, **found, "nothing": bool(terms(q)) and not anything}, db=db)


SUGGEST_PER_GROUP = 3  # sugestões enquanto digita: poucas de cada tipo


@router.get("/busca/sugestoes")
def search_suggestions(q: str = "", db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Sugestões da caixa do topo enquanto a pessoa digita (JSON; o app.js monta a lista)."""
    q = q.strip()[:80]
    if len(q) < 2:
        return {"items": []}
    found = find(db, user, q, SUGGEST_PER_GROUP)
    items = [{"group": "Páginas", "label": label, "sub": where, "href": href} for href, label, where, _i in found["pages"]]
    items += [{"group": "Produtos", "label": r.product.name, "sub": r.product.sku or "",
               "href": f"/produtos/{r.product.id}"} for r in found["products"]]
    items += [{"group": "Anúncios", "label": i["l"].title,
               "sub": ("Mercado Livre" if i["l"].channel == "ml" else "Shopee") + " · " + format_brl(i["l"].price_cents),
               "href": f"/anuncios?busca={quote_plus(i['l'].item_id or i['l'].title)}"} for i in found["listings"]]
    items += [{"group": "Pedidos", "label": f"{o.channel_label} · {o.number}",
               "sub": f"{o.customer} · {format_brl(o.total_cents)}",
               "href": f"/pedidos?periodo=90&busca={quote_plus(o.number)}"} for o in found["orders"]]
    items += [{"group": r.group, "label": r.label, "sub": r.sub, "href": r.href} for r in found["records"]]
    return {"items": items, "all": f"/busca?q={quote_plus(q)}"}
