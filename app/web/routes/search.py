"""Busca geral do topo (pedido do dono, 17/12/2026): páginas do menu, produtos, anúncios e pedidos.

Só leitura. Usa a mesma busca do resto do painel (`app/services/search.py`: palavras em
qualquer ordem, sem acento) e só mostra o que a pessoa pode abrir.
"""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.permissions import required_permission
from app.models.user import User
from app.services.orders import OrderFilter, list_orders
from app.services.products import list_products
from app.services.search import matches, terms
from app.web.auth import current_user
from app.web.routes.listings import search_listings
from app.web.templating import NAV_ITEMS, render

router = APIRouter()

PER_GROUP = 8  # quantos itens de cada tipo aparecem; o resto fica em "Ver todos"


def _can_open(user: User, path: str) -> bool:
    return user.can(required_permission("GET", path))


@router.get("/busca")
def search_page(request: Request, q: str = "", db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    q = q.strip()[:80]
    wanted = terms(q)
    pages, products, listings, orders = [], [], [], []
    total = {"produtos": 0, "anuncios": 0, "pedidos": 0}
    if wanted:
        pages = [(href, label, icon) for href, label, icon in NAV_ITEMS
                 if matches(wanted, label) and _can_open(user, href)]
        if _can_open(user, "/produtos"):
            found = list_products(db, q)
            total["produtos"], products = len(found), found[:PER_GROUP]
        if _can_open(user, "/anuncios"):
            found = search_listings(db, q)
            total["anuncios"], listings = len(found), found[:PER_GROUP]
        if _can_open(user, "/pedidos"):
            result = list_orders(db, OrderFilter(period="90", q=q), paginate=False)
            total["pedidos"], orders = result.total, result.rows[:PER_GROUP]
    return render(request, "search.html", {
        "q": q, "pages": pages, "products": products, "listings": listings, "orders": orders,
        "total": total, "nothing": bool(wanted) and not (pages or products or listings or orders),
    }, db=db)
