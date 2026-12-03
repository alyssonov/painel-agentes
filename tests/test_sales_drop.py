"""Anúncio que parou de vender e dia de vendas fraco."""

from app.agents.stock_watch import sales_drop_alerts
from app.core.db import utcnow
from app.models import Listing
from app.models.enums import Channel
from app.services.sales_drop import stopped_products, weak_day
from tests.olist_helpers import connect_account
from tests.test_phase4 import product, sale


def _listing(db, p, status, channel=Channel.ML):
    db.add(Listing(channel=channel, external_id=f"X{p.id}{channel}", item_id=f"X{p.id}{channel}", sku=p.sku,
                   product_id=p.id, title=p.name, price_cents=10000, status=status, synced_at=utcnow()))


def test_produto_que_parou_de_vender(logged_client, db):
    connect_account(db)
    parado = product(db, "PAR-1", price=10000)
    vendendo = product(db, "VEN-1", price=10000)
    sem_estoque = product(db, "ZER-1", price=10000)
    for d in (9, 16, 23, 30, 37):
        sale(db, parado, days_ago=d, qty=2)
        sale(db, vendendo, days_ago=d)
        sale(db, sem_estoque, days_ago=d)
    sale(db, vendendo, days_ago=2)
    sale(db, product(db, "RAR-1", price=10000), days_ago=30)  # vendia pouco: não conta
    _listing(db, parado, "paused")
    db.commit()
    rows = stopped_products(db, available={parado.id: 5, vendendo.id: 3, sem_estoque.id: 0})
    assert [r.sku for r in rows] == ["PAR-1"]
    assert rows[0].weeks_selling == 5 and rows[0].units_before == 10 and "pausados" in rows[0].hint
    specs = sales_drop_alerts(db, [])
    assert any("PAR-1" in s.key or "parou de vender" in s.title for s in specs)
    html = logged_client.get("/estoque-precos").text
    assert "Pararam de vender" in html and "PAR-1" in html


def test_dia_fraco(db):
    p = product(db, "DIA-1", price=50000)
    for k in range(1, 7):
        sale(db, p, days_ago=1 + 7 * k)
    sale(db, p, days_ago=1, price=10000)
    db.commit()
    weak = weak_day(db)
    assert weak is not None and weak.usual_cents == 50000 and weak.revenue_cents == 10000
    sale(db, p, days_ago=1, qty=3, price=10000)
    db.commit()
    assert weak_day(db) is None  # 40 mil de 50 mil: dentro do normal
