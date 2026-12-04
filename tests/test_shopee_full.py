"""Estoque no Full da Shopee (aba do Estoque). Só leitura."""

from datetime import timedelta

from app.core.db import utcnow
from app.models import Listing, Order, OrderItem, Product
from app.models.enums import Channel, KanbanStatus
from app.services.shopee_full import shopee_full_view


def _listing(db, item, *, full, seller=0, reserved=0, sku=None, product=None, fulfillment=True):
    li = Listing(channel=Channel.SHOPEE, external_id=item, item_id=item, title=f"Anúncio {item}", sku=sku,
                 product_id=product.id if product else None, status="active", synced_at=utcnow(),
                 fulfillment=fulfillment, full_quantity=full, seller_quantity=seller, reserved_quantity=reserved)
    db.add(li)
    return li


def _sale(db, sku, qty, product=None):
    o = Order(channel=Channel.SHOPEE, external_id=f"S{sku}{qty}", ordered_at=utcnow() - timedelta(days=2),
              customer_short_name="Cliente", items_total_cents=1000, kanban_status=KanbanStatus.SHIPPED)
    o.items.append(OrderItem(sku=sku, title="x", quantity=qty, unit_price_cents=100,
                             product_id=product.id if product else None))
    db.add(o)


def test_situacao_e_quando_acaba(db):
    p = Product(sku="CAPA-1", name="Capa")
    db.add(p)
    db.commit()
    _listing(db, "1", full=10, seller=3, reserved=2, product=p)   # vende 30/30 dias = 1 por dia → 10 dias
    _listing(db, "2", full=0, sku="LUVA")                          # vendia e zerou
    _listing(db, "3", full=50, sku="NADA")                         # parado
    _listing(db, "4", full=0, sku="X", fulfillment=False)          # fora do Full: não entra
    _sale(db, "CAPA-1", 30, p)
    _sale(db, "luva", 6)
    db.commit()
    v = shopee_full_view(db)
    sit = {r.listing.item_id: r.situation[0] for r in v.rows}
    assert sit == {"1": "Mandar mais", "2": "Acabou no Full", "3": "Sem venda em 30 dias"}
    assert [r.listing.item_id for r in v.rows][0] == "2"  # o urgente primeiro
    assert (v.full, v.seller, v.reserved) == (60, 3, 2)
    assert round(v.rows[1].days_left) == 10


def test_aba_no_estoque(logged_client, db):
    _listing(db, "77", full=4)
    db.commit()
    html = logged_client.get("/estoque-precos/full-shopee").text
    assert "Estoque no Full (Shopee)" in html and "Anúncios no Full da Shopee" in html
    assert "Estoque no Full (Shopee)" in logged_client.get("/estoque-precos").text
