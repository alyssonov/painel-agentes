"""Fechamento do mês por e-mail (dica 11). Nada sai para a internet: o envio é trocado por um falso."""

from datetime import date, datetime

from sqlalchemy import select

from app.models import AuditLog, Order, OrderItem, Product, Report
from app.models.enums import Channel
from app.reports import monthly
from tests.conftest import csrf_from


def _sale(db, product, qty, when, price=5000, n=[0]):
    n[0] += 1
    o = Order(channel=Channel.ML, external_id=f"M{n[0]}", customer_short_name="Ana S.",
              items_total_cents=qty * price, ordered_at=when)
    o.items.append(OrderItem(sku=product.sku, title=product.name, quantity=qty, unit_price_cents=price,
                             product_id=product.id))
    db.add(o)


def test_numeros_do_mes(db):
    capa = Product(sku="CAPA", name="Capa de Chuva", cost_cents=2000)
    ruim = Product(sku="RUIM", name="Luva cara", cost_cents=9000)
    db.add_all([capa, ruim])
    db.flush()
    _sale(db, capa, 5, datetime(2026, 11, 10, 15))
    _sale(db, ruim, 1, datetime(2026, 11, 12, 15))
    _sale(db, capa, 2, datetime(2026, 10, 10, 15))
    _sale(db, capa, 9, datetime(2026, 12, 2, 15))  # mês atual: fora
    db.commit()
    assert monthly.previous_month(date(2026, 12, 1)) == date(2026, 11, 1)
    n = monthly.build_numbers(db, date(2026, 11, 1))
    assert n["mes"] == "novembro/2026" and n["pedidos"] == 2 and n["pedidos_antes"] == 1
    assert [c[0] for c in n["campeoes"]] == ["Capa de Chuva"]
    assert [c[0] for c in n["prejuizo"]] == ["Luva cara"]
    text = monthly.render_text(n)
    assert "Fechamento de novembro/2026" in text and "DRE do mês" in text and "Ana" not in text


def test_envia_no_dia_1(db, monkeypatch):
    sent = []
    monkeypatch.setattr(monthly, "send_email", lambda to, subject, text, html: sent.append((to, subject)))
    monkeypatch.setattr(monthly, "recipients", lambda db: ["dono@exemplo.com"])
    report = monthly.make_monthly(db, date(2026, 12, 1))
    assert report.status == "enviado" and sent and "Fechamento de novembro/2026" in sent[0][1]
    assert db.scalar(select(AuditLog).where(AuditLog.event == "relatorio.mensal_enviado")) is not None


def test_worker_so_no_dia_1(db):
    from app.core.db import get_sessionmaker

    assert monthly.run_monthly_report(get_sessionmaker(), now_local=datetime(2026, 12, 2, 9)) is None
    assert monthly.run_monthly_report(get_sessionmaker(), now_local=datetime(2026, 12, 1, 7)) is None


def test_aparece_em_relatorios(logged_client, db):
    page = logged_client.get("/relatorios?aba=email")
    assert "Fechamento do mês" in page.text
    r = logged_client.post("/relatorios/mensal", data={"csrf_token": csrf_from(page.text)}, follow_redirects=False)
    assert r.status_code == 303
    html = logged_client.get("/relatorios?aba=email").text
    assert "DRE: lucro bruto" in html
    assert db.scalar(select(Report).where(Report.kind == "mensal")) is not None
