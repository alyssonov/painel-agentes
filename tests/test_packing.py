"""Conferência de embalagem com leitor de código de barras."""

from datetime import timedelta

from sqlalchemy import select

from app.core.db import utcnow
from app.models import AuditLog, Order, OrderItem, Product, ProductExtra, Shipment
from app.models.enums import Channel
from app.services.packing import find_order, learn_code, order_payload
from tests.conftest import csrf_from
from tests.test_permissions import _add


def _order(db):
    capa = Product(sku="CAP-DELTA", name="Capa de Chuva Delta", cost_cents=100)
    db.add(capa)
    db.flush()
    o = Order(channel=Channel.ML, external_id="2000016378303111", olist_number="12077", customer_short_name="A.",
              items_total_cents=100, ordered_at=utcnow() - timedelta(hours=1))
    o.items.append(OrderItem(sku="CAP-DELTA", title="Capa", quantity=2, unit_price_cents=50, product_id=capa.id))
    db.add_all([o, Shipment(channel=Channel.ML, shipment_id="48691518592", order_ref="2000016378303111",
                            status="ready_to_ship", checked_at=utcnow())])
    db.commit()
    return o, capa


def test_acha_o_pedido_pela_etiqueta_numero_ou_olist(db):
    o, capa = _order(db)
    for code in ("48691518592", "2000016378303111", " 12077 "):
        assert find_order(db, code).id == o.id
    assert find_order(db, "999") is None
    data = order_payload(db, o)
    assert data["linhas"][0]["qtd"] == 2 and data["linhas"][0]["sku_c"] == "capdelta"
    assert learn_code(db, capa, "7891234567895") and not learn_code(db, capa, "7891234567895")
    db.commit()
    assert order_payload(db, o)["linhas"][0]["codigos"] == ["7891234567895"]


def test_tela_registra_conferencia_e_aprende_codigo(logged_client, db, user):
    o, capa = _order(db)
    page = logged_client.get("/envios/conferir")
    assert "Conferir embalagem" in page.text and "conferencia.js" in page.text
    token = csrf_from(page.text)
    r = logged_client.get("/envios/conferir/pedido", params={"codigo": "48691518592"})
    assert r.json()["numero"] == "2000016378303111" and r.json()["ja_conferido"] is None
    assert logged_client.get("/envios/conferir/pedido", params={"codigo": "xx"}).status_code == 404
    r = logged_client.post("/envios/conferir/codigo", json={"produto_id": capa.id, "codigo": "789123"},
                           headers={"X-CSRF-Token": token})
    assert r.status_code == 200
    assert db.scalar(select(ProductExtra).where(ProductExtra.product_id == capa.id)).barcodes == ["789123"]
    logged_client.post("/envios/conferir/ok", json={"pedido_id": o.id, "itens": 1, "errados": 0},
                       headers={"X-CSRF-Token": token})
    entry = db.scalar(select(AuditLog).where(AuditLog.event == "conferencia.ok"))
    assert entry.actor == f"user:{user.id}" and entry.target_id == str(o.id)
    assert logged_client.get("/envios/conferir/pedido", params={"codigo": "12077"}).json()["ja_conferido"]
    assert "/envios/conferir" in logged_client.get("/pedidos").text


def test_ensinar_codigo_exige_permissao_de_produtos(client, db):
    from tests.conftest import login
    _o, capa = _order(db)
    _add(db, "op@loja.com", "atendimento")
    login(client, "op@loja.com")
    token = csrf_from(client.get("/envios/conferir").text)
    r = client.post("/envios/conferir/codigo", json={"produto_id": capa.id, "codigo": "1"},
                    headers={"X-CSRF-Token": token})
    assert r.status_code == 403
