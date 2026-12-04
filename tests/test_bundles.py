"""Produtos que vendem juntos."""

from datetime import timedelta

from app.core.db import utcnow
from app.models import Order, OrderItem, Product
from app.models.enums import Channel
from app.services.bundles import pairs


def _order(db, n, *prods):
    o = Order(channel=Channel.ML, external_id=f"O{n}", customer_short_name="A.", items_total_cents=100,
              ordered_at=utcnow() - timedelta(days=3))
    for p in prods:
        o.items.append(OrderItem(sku=p.sku, title=p.name, quantity=1, unit_price_cents=100, product_id=p.id))
    db.add(o)


def test_pares_que_saem_juntos(logged_client, db):
    capa, trava, luva = (Product(sku=s, name=n, cost_cents=100, price_cents=5000)
                         for s, n in (("CAPA", "Capa"), ("TRAVA", "Trava"), ("LUVA", "Luva")))
    db.add_all([capa, trava, luva])
    db.flush()
    for i in range(4):
        _order(db, i, capa, trava)
    _order(db, 10, capa, luva)
    _order(db, 11, capa)
    db.commit()
    found = pairs(db, min_times=3)
    assert len(found) == 1 and {found[0].a.sku, found[0].b.sku} == {"CAPA", "TRAVA"}
    assert found[0].times == 4 and found[0].share_pct == 100  # toda trava saiu com capa
    html = logged_client.get("/produtos/juntos").text
    assert "Produtos que vendem juntos" in html
    assert "/produtos/juntos" in logged_client.get("/produtos").text


def test_kits_sugeridos(logged_client, db):
    """Dica 6: par forte vira kit com preço sugerido (soma − 8%) e sobra antes das taxas."""
    from app.services.bundles import kit_suggestions

    capa, trava = Product(sku="CAPA", name="Capa", cost_cents=2000, price_cents=5000), \
        Product(sku="TRAVA", name="Trava", cost_cents=1000, price_cents=5000)
    db.add_all([capa, trava])
    db.flush()
    for i in range(4):
        _order(db, i, capa, trava)
    db.commit()
    kits = kit_suggestions(db, pairs(db, min_times=3))
    assert len(kits) == 1
    k = kits[0]
    assert (k.separate_cents, k.price_cents, k.cost_cents, k.gross_cents) == (10000, 9200, 3000, 6200)
    db.query(Order).update({"is_demo": True})
    db.query(Product).update({"is_demo": True})
    db.commit()
    html = logged_client.get("/produtos/juntos").text
    assert "Kits sugeridos" in html and "Kit Capa + Trava" in html and "R$ 92,00" in html
