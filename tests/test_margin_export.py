"""Lucro real: filtro por margem e planilha do lucro por produto."""

from app.models.enums import Channel
from app.services.margin_report import ProductMargin
from app.web.routes.reports import filter_products
from tests.olist_helpers import connect_account
from tests.test_phase4 import product, sale


def _pm(name, revenue, profit):
    return ProductMargin(key=name, name=name, sku=name, units=1, revenue=revenue, profit=profit)


def test_filtro_de_margem():
    items = [_pm("A", 10000, -500), _pm("B", 10000, 800), _pm("C", 10000, 2500)]
    assert [p.name for p in filter_products(items, "abaixo", 10)] == ["A", "B"]
    assert [p.name for p in filter_products(items, "acima", 10)] == ["C"]
    assert len(filter_products(items, "", 10)) == 3
    assert len(filter_products(items, "abaixo", None)) == 3


def test_pagina_e_planilha_com_filtro(logged_client, db):
    connect_account(db)
    barato = product(db, "BAR-1", cost=4800, price=5000)
    bom = product(db, "BOM-1", cost=1000, price=5000)
    sale(db, barato, channel=Channel.ML)
    sale(db, bom, channel=Channel.ML)
    db.commit()
    html = logged_client.get("/margem?periodo=30&filtro=abaixo&pct=10").text
    assert "Produto BAR-1" in html and "Produto BOM-1" not in html.split("Por produto")[1].split("Vendas com prejuízo")[0]
    assert "Baixar planilha (Excel)" in html and "data-imprimir" in html
    r = logged_client.get("/margem/produtos.csv?periodo=30&filtro=abaixo&pct=10")
    assert r.status_code == 200 and "text/csv" in r.headers["content-type"]
    assert "BAR-1" in r.text and "BOM-1" not in r.text and "Margem (%)" in r.text
    assert logged_client.get("/margem?periodo=mes").status_code == 200
