"""Avisos "Preço abaixo do custo" e "Volta muito" (dicas 3 e 9)."""

from datetime import timedelta

from app.core.db import utcnow
from app.models import Claim, Order, OrderItem, Product
from app.models.enums import Channel, KanbanStatus
from app.models.product_extra import ProductExtra
from app.services import watch_alerts as wa


def test_preco_abaixo_do_custo(db):
    db.add_all([
        Product(sku="A", name="Capa", cost_cents=5000, price_cents=4000),
        Product(sku="B", name="Luva", cost_cents=1000, price_cents=3000),
        Product(sku="C", name="Pai", cost_cents=5000, price_cents=1000, variation_kind="P"),
        Product(sku="D", name="Inativo", cost_cents=5000, price_cents=1000, is_active=False),
        Product(sku="E", name="Sem preço", cost_cents=5000, price_cents=0),
    ])
    onix = Product(sku="F", name="Bota", cost_cents=1000, price_cents=2000)
    db.add(onix)
    db.commit()
    db.add(ProductExtra(product_id=onix.id, onix_cost_cents=2500))  # o custo do Onix vale mais
    db.commit()
    specs = wa.below_cost_alerts(db)
    assert [s.title for s in specs] == ["Preço abaixo do custo: Capa", "Preço abaixo do custo: Bota"]
    assert "R$ 40,00" in specs[0].detail and "R$ 50,00" in specs[0].detail


def test_preco_abaixo_resumo(db):
    db.add_all([Product(sku=f"P{i}", name=f"P{i}", cost_cents=5000, price_cents=1000) for i in range(9)])
    db.commit()
    specs = wa.below_cost_alerts(db)
    assert len(specs) == wa.MAX_ALERTS + 1
    assert specs[-1].title == "Mais 3 produtos com preço abaixo do custo"


def _sale(db, sku, i):
    o = Order(channel=Channel.ML, external_id=f"O{sku}{i}", ordered_at=utcnow() - timedelta(days=3),
              customer_short_name="Cliente", items_total_cents=1000, kanban_status=KanbanStatus.SHIPPED)
    o.items.append(OrderItem(sku=sku, title=sku, quantity=1, unit_price_cents=1000))
    db.add(o)
    return o


def _claim(db, order, sku):
    db.add(Claim(channel=Channel.ML, external_id=f"C{order.external_id}", order_ref=order.external_id,
                 status="closed", reason_id="PDD9939", seller_actions=[], opened_at=utcnow() - timedelta(days=2),
                 checked_at=utcnow(), items=[{"sku": sku, "name": sku}]))


def test_volta_muito(db):
    db.add_all([Product(sku="RUIM", name="Capa ruim"), Product(sku="BOM", name="Luva")])
    for i in range(10):
        o = _sale(db, "RUIM", i)
        if i < 4:
            _claim(db, o, "RUIM")
    for i in range(60):
        o = _sale(db, "BOM", i)
        if i < 3:
            _claim(db, o, "BOM")  # 5%: abaixo do limite
    db.commit()
    rows, avg = wa.returns_too_much(db)
    assert [r.sku for r in rows] == ["RUIM"]
    assert rows[0].pct == 40.0
    spec = wa.returns_alerts(db)[0]
    assert spec.title == "Volta muito: Capa ruim"
    assert "4 devoluções em 10 vendas" in spec.detail and "Motivo mais comum" in spec.detail


def test_sem_devolucao_sem_aviso(db):
    assert wa.returns_alerts(db) == []
