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


def test_avisos_do_full_da_shopee(db):
    from app.services.shopee_full import shopee_full_alerts

    _listing(db, "1", full=0, sku="LUVA")
    _listing(db, "2", full=5, sku="CAPA")
    _listing(db, "3", full=100, sku="CAPA2")
    _sale(db, "LUVA", 6)
    _sale(db, "CAPA", 30)   # 1 por dia → 5 dias
    _sale(db, "CAPA2", 30)  # 1 por dia → 100 dias
    db.commit()
    specs = {s.key: s for s in shopee_full_alerts(db)}
    assert set(specs) == {"acabou:1", "acabando:2"}
    assert specs["acabou:1"].title == "Acabou no Full da Shopee: Anúncio 1"
    assert "5 dias" in specs["acabando:2"].detail


def test_dias_do_mandar_mais_configuraveis(logged_client, db):
    from tests.conftest import csrf_from
    from app.services.full_stock import send_days

    _listing(db, "2", full=25, sku="CAPA")
    _sale(db, "CAPA", 30)   # 1 por dia → 25 dias: "Em dia" com 20, "Mandar mais" com 30
    db.commit()
    assert shopee_full_view(db).rows[0].situation[0] == "Em dia"
    html = logged_client.get("/estoque-precos/full-shopee").text
    assert 'action="/estoque-precos/full-shopee/dias"' in html
    r = logged_client.post("/estoque-precos/full-shopee/dias", data={"csrf_token": csrf_from(html), "days": "30"}, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert send_days(db, "shopee") == 30 and send_days(db, "ml") == 20
    assert shopee_full_view(db).rows[0].situation[0] == "Mandar mais"
    bad = logged_client.post("/estoque-precos/full/dias", data={"csrf_token": csrf_from(html), "days": "500"}, follow_redirects=False)
    assert bad.status_code == 303
    db.expire_all()
    assert send_days(db, "ml") == 20
    assert logged_client.post("/estoque-precos/xyz/dias", data={"csrf_token": csrf_from(html), "days": "5"}, follow_redirects=False).status_code in (403, 404)


def test_parados_no_full(logged_client, db):
    """Dica 4: unidades no Full sem venda há 60 dias ou mais (Shopee e Mercado Livre)."""
    from app.models import FullStock
    from app.services.full_stock import full_view

    _listing(db, "10", full=5, sku="VELHO")   # última venda há 90 dias
    _listing(db, "11", full=3, sku="NOVO")    # vendeu há 2 dias
    _listing(db, "12", full=2, sku="NUNCA")   # nunca vendeu
    _listing(db, "13", full=0, sku="ZERO")    # sem unidade: não é parado
    old = Order(channel=Channel.SHOPEE, external_id="OLD", ordered_at=utcnow() - timedelta(days=90),
                customer_short_name="Cliente", items_total_cents=1000, kanban_status=KanbanStatus.SHIPPED)
    old.items.append(OrderItem(sku="VELHO", title="x", quantity=1, unit_price_cents=100))
    db.add(old)
    _sale(db, "NOVO", 1)
    ml = Listing(channel=Channel.ML, external_id="MLB1", item_id="MLB1", title="Bota", sku="BOTA", status="active", synced_at=utcnow(),
                 fulfillment=True, inventory_id="INV1")
    db.add(ml)
    db.add(FullStock(inventory_id="INV1", item_id="MLB1", title="Bota", available=4, not_available=1,
                     detail=[], checked_at=utcnow()))
    db.commit()
    parked = shopee_full_view(db).parked
    assert [r.listing.item_id for r in parked] == ["12", "10"]  # nunca vendeu primeiro
    assert parked[1].idle_days == 90
    mlp = full_view(db).parked
    assert [r.s.item_id for r in mlp] == ["MLB1"] and mlp[0].units == 5
    db.query(Order).update({"is_demo": True})  # sem conta real, a página mostra a simulação
    db.query(FullStock).update({"is_demo": True})
    db.commit()
    html = logged_client.get("/estoque-precos/full-shopee").text
    assert "Parados no Full há 60 dias ou mais" in html and "há 90 dias" in html
    assert "nenhuma venda registrada" in logged_client.get("/estoque-precos/full").text
