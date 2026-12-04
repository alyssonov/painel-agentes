"""Dica 7: anúncios do Mercado Livre do mesmo produto que disputam as visitas."""

from datetime import timedelta

from app.core.db import utcnow
from app.core.timeutil import local_today
from app.models import ItemViews, Listing, Order, OrderItem, Product
from app.models.enums import Channel, KanbanStatus
from app.services.rivals import rival_groups


def _listing(db, item, product, *, status="active", variation=None, channel=Channel.ML):
    db.add(Listing(channel=channel, external_id=f"{item}-{variation or 0}", item_id=item, title=f"Capa {item}",
                   product_id=product.id, status=status, synced_at=utcnow(), price_cents=5000,
                   variation_label=variation))


def test_disputam_entre_si(logged_client, db):
    capa, luva = Product(sku="CAPA", name="Capa"), Product(sku="LUVA", name="Luva")
    db.add_all([capa, luva])
    db.commit()
    _listing(db, "MLB1", capa, variation="P")
    _listing(db, "MLB1", capa, variation="G")    # variação do mesmo anúncio: conta uma vez
    _listing(db, "MLB2", capa)
    _listing(db, "MLB3", capa, status="closed")  # encerrado: fora
    _listing(db, "MLB9", luva)                   # um anúncio só: fora
    _listing(db, "S1", luva, channel=Channel.SHOPEE)
    today = local_today()
    for item, before, now in (("MLB1", 100, 400), ("MLB2", 50, 150)):
        db.add(ItemViews(channel=Channel.ML, item_id=item, day=today - timedelta(days=31), views=before))
        db.add(ItemViews(channel=Channel.ML, item_id=item, day=today, views=now))
    o = Order(channel=Channel.ML, external_id="O1", ordered_at=utcnow() - timedelta(days=2),
              customer_short_name="Cliente", items_total_cents=5000, kanban_status=KanbanStatus.SHIPPED)
    o.items.append(OrderItem(sku="CAPA", title="Capa", quantity=2, unit_price_cents=2500, product_id=capa.id))
    db.add(o)
    db.commit()
    groups = rival_groups(db)
    assert len(groups) == 1
    g = groups[0]
    assert [li.item_id for li in g.listings] == ["MLB1", "MLB2"]
    assert (g.listings[0].views, g.listings[1].views, g.units, g.orders) == (300, 100, 2, 1)
    assert g.leader.item_id == "MLB1" and "75% das visitas" in g.tip
    html = logged_client.get("/anuncios/disputa").text
    assert "Disputam entre si" in html and "mais visto" in html
