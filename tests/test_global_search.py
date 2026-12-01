"""Busca única do topo (Ctrl+K)."""

from datetime import timedelta

from app.core.db import utcnow
from app.models import Listing, Order, OrderItem, Product
from app.models.enums import Channel
from app.services.global_search import global_search
from tests.test_permissions import _add


def _data(db):
    p = Product(sku="CAP-DELTA", name="Capa de Chuva Delta Motoqueiro", cost_cents=1000)
    db.add(p)
    o = Order(channel=Channel.SHOPEE, external_id="261201Q36WTBPH", customer_short_name="Ana S.",
              items_total_cents=5000, ordered_at=utcnow() - timedelta(days=2))
    o.items.append(OrderItem(sku="CAP-DELTA", title="Capa de Chuva Delta", quantity=1, unit_price_cents=5000))
    db.add_all([o, Listing(channel=Channel.ML, item_id="MLB123", external_id="MLB123", title="Capa Chuva Delta Moto",
                           status="active", sku="CAP-DELTA", synced_at=utcnow())])
    db.commit()


def test_acha_pedido_produto_anuncio_e_tela(db, user):
    _data(db)
    groups = {g.label: g for g in global_search(db, user, "delta capa")}
    assert list(groups) == ["Produtos", "Anúncios", "Pedidos (90 dias)"]
    assert groups["Produtos"].hits[0].url.startswith("/produtos/")
    assert "261201Q36WTBPH" in groups["Pedidos (90 dias)"].hits[0].title
    assert {g.label for g in global_search(db, user, "261201q36")} == {"Pedidos (90 dias)"}
    assert [h.url for h in global_search(db, user, "despesas")[0].hits] == ["/financeiro/despesas"]
    assert global_search(db, user, "a") == []  # curto demais


def test_respeita_permissoes(client, db, user):
    _data(db)
    atendimento = _add(db, "at@loja.com", "atendimento")
    labels = {h.title for g in global_search(db, atendimento, "lucro despesas dre") for h in g.hits}
    assert not labels  # telas do financeiro não aparecem para quem não pode abrir


def test_caixa_no_topo_e_resultados(logged_client, db):
    _data(db)
    html = logged_client.get("/").text
    assert 'data-busca-global' in html and 'hx-get="/busca/rapida"' in html
    quick = logged_client.get("/busca/rapida?q=delta").text
    assert "Capa de Chuva Delta Motoqueiro" in quick and "MLB123" in quick
    assert "Nada encontrado" in logged_client.get("/busca/rapida?q=xyzxyz").text
    assert "Capa de Chuva Delta Motoqueiro" in logged_client.get("/busca?q=delta").text
