"""Resumo semanal com IA (testes com IA falsa: nada sai para a internet)."""

import json
from datetime import date, datetime, timedelta

from sqlalchemy import select

from app.ai.client import RawResult
from app.ai.models import SONNET
from app.models import Order, OrderItem, Product, Report
from app.models.enums import Channel
from app.reports.weekly import build_numbers, make_weekly, week_bounds
from tests.conftest import csrf_from


def _sale(db, product, qty, when):
    o = Order(channel=Channel.ML, external_id=f"W{when.timestamp()}{qty}", customer_short_name="Ana S.",
              items_total_cents=qty * 5000, ordered_at=when)
    o.items.append(OrderItem(sku=product.sku, title=product.name, quantity=qty, unit_price_cents=5000,
                             product_id=product.id))
    db.add(o)


def test_numeros_e_texto_da_ia(db):
    p = Product(sku="CAPA", name="Capa de Chuva", cost_cents=2000)
    db.add(p)
    db.flush()
    first, last = week_bounds(date(2026, 12, 7))  # segunda 07/12 → semana 30/11 a 06/12
    assert (first, last) == (date(2026, 11, 30), date(2026, 12, 6))
    _sale(db, p, 5, datetime(2026, 12, 2, 15))   # esta semana
    _sale(db, p, 2, datetime(2026, 11, 25, 15))  # semana anterior
    db.commit()
    numbers = build_numbers(db, first, last)
    assert numbers["esta_semana"]["pedidos"] == 1 and numbers["mais_subiram"][0]["diferenca"] == 3
    calls = []

    def transport(model, effort, system, user, schema, max_tokens):
        calls.append((model, user))
        return RawResult(text=json.dumps({"resumo": "Semana boa.", "destaques": ["Capa subiu 3 unidades"],
                                          "atencao": [], "acoes": ["Repor capas"]}),
                         stop_reason="end_turn", input_tokens=500, output_tokens=100)

    report = make_weekly(db, date(2026, 12, 7), send=False, transport=transport)
    assert calls[0][0] == SONNET and "Ana" not in calls[0][1]  # sem nome de cliente para a IA
    assert report.content["analise"]["resumo"] == "Semana boa." and report.status == "gerado"
    make_weekly(db, date(2026, 12, 7), send=False, transport=transport)
    assert len(calls) == 1  # mesmos números: veio do cache, não pagou de novo
    assert db.scalar(select(Report).where(Report.kind == "semanal")).period_start == first


def test_sem_ia_vai_so_com_os_numeros_e_aparece_em_relatorios(logged_client, db):
    page = logged_client.get("/relatorios?aba=email")
    assert "Resumo da semana (IA)" in page.text
    logged_client.post("/relatorios/semanal", data={"csrf_token": csrf_from(page.text)})
    html = logged_client.get("/relatorios?aba=email").text
    assert "Sem o texto da IA" in html and "Semana " in html
