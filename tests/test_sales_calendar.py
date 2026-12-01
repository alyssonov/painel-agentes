"""Calendário de datas fortes."""

from datetime import date, datetime

from app.agents.stock_watch import calendar_alerts
from app.models import Order, OrderItem, Product, StockSnapshot
from app.models.enums import Channel
from app.services.sales_calendar import _black_friday, dates_for, upcoming


def test_datas_do_ano():
    assert _black_friday(2026) == date(2026, 11, 27)
    names = {name: d for d, name, _ in dates_for(2027)}
    assert names["Dia dos Pais"] == date(2027, 8, 8) and names["Dia das Mães"] == date(2027, 5, 9)
    assert names["Cyber Monday"] == date(2027, 11, 29)


def test_o_que_vendeu_no_ano_passado_e_o_aviso(logged_client, db):
    p = Product(sku="CAPA", name="Capa de Chuva", cost_cents=1000)
    db.add(p)
    db.flush()
    o = Order(channel=Channel.SHOPEE, external_id="A1", customer_short_name="A.", items_total_cents=1000,
              ordered_at=datetime(2025, 12, 5, 15))  # 1 ano antes do 12.12 de 2026, dentro da janela
    o.items.append(OrderItem(sku="CAPA", title="Capa", quantity=30, unit_price_cents=1000, product_id=p.id))
    db.add_all([o, StockSnapshot(product_id=p.id, quantity=10, reserved=0, captured_at=datetime(2026, 12, 1))])
    db.commit()
    dates = {d.name: d for d in upcoming(db, date(2026, 12, 1))}
    sd = dates["12.12 (Shopee)"]
    assert sd.days_until == 11 and sd.soon and sd.history
    assert sd.last_year[0].sold == 30 and sd.last_year[0].stock == 10 and sd.last_year[0].short
    html = logged_client.get("/calendario").text
    assert "Datas fortes" in html and "12.12" in html and "Pode faltar" in html
    assert 'href="/calendario"' in html  # no menu


def test_aviso_so_perto_da_data(db, monkeypatch):
    import app.core.timeutil as tu
    monkeypatch.setattr(tu, "local_today", lambda: date(2026, 12, 1))
    titles = [s.title for s in calendar_alerts(db)]
    assert any(t.startswith("12.12 (Shopee) em 11 dias") for t in titles)
    assert not any("Dia do Consumidor" in t for t in titles)
