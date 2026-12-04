"""ML × Shopee por produto e aviso de "margem caiu" (mês atual × anterior)."""

from datetime import timedelta

from app.core.db import utcnow
from app.models import Order, OrderItem, Product, ProductCostChange
from app.models.enums import Channel, KanbanStatus
from app.services import product_compare as pc


def _order(db, channel, product, *, qty=1, price=10000, fee=1000, when=None, n=[0]):
    n[0] += 1
    o = Order(channel=channel, external_id=f"X{n[0]}", ordered_at=when or utcnow() - timedelta(hours=1),
              customer_short_name="Cliente", items_total_cents=qty * price, marketplace_fee_cents=fee,
              kanban_status=KanbanStatus.SHIPPED)
    o.items.append(OrderItem(sku=product.sku, title=product.name, quantity=qty, unit_price_cents=price,
                             product_id=product.id))
    db.add(o)


def test_melhor_lugar(db):
    a = Product(sku="A", name="Capa", cost_cents=5000)
    b = Product(sku="B", name="Luva", cost_cents=1000)
    db.add_all([a, b])
    db.commit()
    _order(db, Channel.ML, a, fee=1000)       # margem 40%
    _order(db, Channel.SHOPEE, a, fee=3000)   # margem 20%
    _order(db, Channel.SHOPEE, b)
    db.commit()
    rows = {r.stats.sku: r for r in pc.channel_compare(db)}
    assert rows["A"].best == ("Mercado Livre", "ok") and rows["A"].both
    assert rows["B"].best == ("Só na Shopee", "info")
    assert [r.stats.sku for r in pc.channel_compare(db)][0] == "A"  # os que vendem nos dois primeiro


def test_margem_caiu_com_motivo(db, monkeypatch):
    now = utcnow()
    month_start, prev_start = now - timedelta(days=5), now - timedelta(days=40)
    monkeypatch.setattr(pc, "_month_bounds", lambda: (prev_start, month_start, now))
    p = Product(sku="A", name="Capa", cost_cents=4000)
    ok = Product(sku="B", name="Luva", cost_cents=1000)
    db.add_all([p, ok])
    db.commit()
    for _ in range(3):
        _order(db, Channel.ML, p, fee=1000, when=now - timedelta(days=20))
        _order(db, Channel.ML, ok, when=now - timedelta(days=20))
    db.commit()
    # O custo subiu no Olist (a sincronização guarda a mudança): o mês passado usa o custo antigo.
    db.add(ProductCostChange(product_id=p.id, old_cost_cents=4000, new_cost_cents=6000,
                             changed_at=now - timedelta(days=3)))
    p.cost_cents = 6000
    db.commit()
    for _ in range(3):
        _order(db, Channel.ML, p, fee=3000, when=now - timedelta(days=1))
        _order(db, Channel.ML, ok, when=now - timedelta(days=1))
    db.commit()
    drops = pc.margin_drops(db)
    assert [d.stats.sku for d in drops] == ["A"]
    assert any("taxa" in r for r in drops[0].reasons)
    assert any("custo no Olist subiu de R$ 40,00 para R$ 60,00" in r for r in drops[0].reasons)
    specs = pc.margin_drop_alerts(db)
    assert specs[0].title == "Margem caiu: Capa" and "taxa" in specs[0].detail
    # Só o custo mudou (mesma taxa): o motivo é o custo.
    assert pc._reasons(pc.Stat(1, 10000, 1000, 4000, 0), pc.Stat(1, 10000, 1000, 6000, 0)) == [
        "o custo no Olist subiu de R$ 40,00 para R$ 60,00 por unidade"]


def test_pagina(logged_client, db):
    p = Product(sku="A", name="Capa Especial", cost_cents=100)
    db.add(p)
    db.commit()
    _order(db, Channel.ML, p)
    db.commit()
    db.query(Order).update({"is_demo": True})  # sem conta conectada, a tela mostra a simulação
    db.commit()
    html = logged_client.get("/margem/marketplaces").text
    assert "Mercado Livre × Shopee por produto" in html and "Capa Especial" in html and "Margem caiu neste mês" in html
    assert "/margem/marketplaces" in logged_client.get("/margem").text


def test_frete_que_come_a_margem(db, logged_client):
    a = Product(sku="A", name="Lampada", cost_cents=1000)
    b = Product(sku="B", name="Kit relação", cost_cents=5000)
    db.add_all([a, b])
    db.commit()
    for _ in range(2):
        _order(db, Channel.ML, a, price=3000, fee=1500)   # 50% da venda
        _order(db, Channel.ML, b, price=20000, fee=3000)  # 15%
    db.commit()
    rows, sold = pc.heavy_fees(db)
    assert [r.stats.sku for r in rows] == ["A"] and sold == 2
    assert rows[0].st.platform_pct == 50 and rows[0].lost_cents == 1500
    assert "Preço mínimo estimado" in rows[0].todo or "kit" in rows[0].todo
    db.query(Order).update({"is_demo": True})
    db.commit()
    html = logged_client.get("/margem/frete").text
    assert "Taxa + frete pesando demais" in html and "Lampada" in html
    from tests.conftest import csrf_from
    r = logged_client.post("/margem/frete", data={"csrf_token": csrf_from(html), "limite": "60"}, follow_redirects=False)
    assert r.status_code == 303 and pc.heavy_fees_pct(db) == 60


def test_preco_diferente_entre_lojas(db, logged_client):
    from app.models import Listing

    p = Product(sku="A", name="Retrovisor", cost_cents=1000)
    q = Product(sku="B", name="Manete", cost_cents=1000)
    db.add_all([p, q])
    db.commit()
    for pid, ch, ext, price in [(p.id, Channel.ML, "1", 10000), (p.id, Channel.SHOPEE, "2", 7500),
                                (q.id, Channel.ML, "3", 10000), (q.id, Channel.SHOPEE, "4", 10500)]:
        db.add(Listing(channel=ch, external_id=ext, item_id=ext, title="x", status="active", price_cents=price,
                       product_id=pid, synced_at=utcnow()))
    db.commit()
    rows = pc.price_gaps(db)
    assert [r.product.sku for r in rows] == ["A"] and round(rows[0].gap_pct) == -25
    html = logged_client.get("/precificacao/diferenca").text
    assert "Retrovisor" in html and "Preço entre lojas" in html


def test_melhor_dia_e_hora(logged_client, db):
    """Dica 5: mapa de calor dia da semana × hora com o pico em texto."""
    from app.core.timeutil import to_local
    from app.services.charts import sales_heatmap

    p = Product(sku="A", name="Capa", cost_cents=1000)
    db.add(p)
    db.commit()
    for _ in range(3):
        _order(db, Channel.ML, p, when=utcnow() - timedelta(hours=1))
    _order(db, Channel.ML, p, when=utcnow() - timedelta(days=3, hours=5))
    db.commit()
    h = sales_heatmap(db)
    assert h.total == 4
    local = to_local(utcnow() - timedelta(hours=1))
    cell = h.rows[local.weekday()][1][local.hour]
    assert cell.orders == 3 and cell.level == 4
    assert h.peak and h.best_day
    db.query(Order).update({"is_demo": True})
    db.commit()
    html = logged_client.get("/margem/graficos").text
    assert "Melhor dia e hora para vender" in html and "Seu pico:" in html
