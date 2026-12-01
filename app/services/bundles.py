"""Produtos que vendem juntos: pares que aparecem no mesmo pedido, para sugerir kits.

Olha os pedidos dos últimos ``DAYS`` dias (sem cancelados) com 2 ou mais produtos diferentes
e conta quantas vezes cada par saiu junto. Kits já cadastrados no Olist aparecem como um
produto só, então não entram como par. Só leitura.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import timedelta
from itertools import combinations

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.db import utcnow
from app.models import Order, Product
from app.models.enums import KanbanStatus

DAYS = 180
MIN_TIMES = 3  # par precisa sair junto pelo menos 3 vezes


@dataclass
class Pair:
    a: Product
    b: Product
    times: int        # pedidos com os dois
    a_orders: int     # pedidos com o produto A
    b_orders: int

    @property
    def share_pct(self) -> float:
        """Em quantos % dos pedidos do produto que vende menos o outro também foi junto."""
        base = min(self.a_orders, self.b_orders)
        return self.times / base * 100 if base else 0.0


def pairs(db: Session, *, days: int = DAYS, min_times: int = MIN_TIMES, demo: bool = False,
          limit: int = 50) -> list[Pair]:
    since = utcnow() - timedelta(days=days)
    together: Counter = Counter()
    per_product: Counter = Counter()
    for order in db.scalars(select(Order).where(Order.ordered_at >= since, Order.is_demo.is_(demo),
                                                Order.kanban_status != KanbanStatus.CANCELLED)
                            .options(selectinload(Order.items))):
        ids = sorted({i.product_id for i in order.items if i.product_id})
        for pid in ids:
            per_product[pid] += 1
        for a, b in combinations(ids, 2):
            together[(a, b)] += 1
    top = [(k, n) for k, n in together.most_common() if n >= min_times][:limit]
    if not top:
        return []
    ids = {pid for (a, b), _ in top for pid in (a, b)}
    products = {p.id: p for p in db.scalars(select(Product).where(Product.id.in_(ids)))}
    return [Pair(products[a], products[b], n, per_product[a], per_product[b])
            for (a, b), n in top if a in products and b in products]
