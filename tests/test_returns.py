"""Atendimento → Devoluções: motivos, produtos que mais voltam e taxa de devolução."""

from datetime import timedelta

from app.core.db import utcnow
from app.models import Claim, ClaimReason
from app.models.enums import Channel
from app.services.returns import reason_label, returns_view
from tests.olist_helpers import connect_account
from tests.test_phase4 import product, sale


def _claim(channel, ext, order_ref, reason, status="closed", days=2, **kw):
    return Claim(channel=channel, external_id=ext, order_ref=order_ref, status=status, reason_id=reason,
                 seller_actions=[], opened_at=utcnow() - timedelta(days=days), checked_at=utcnow(), **kw)


def test_motivos_em_portugues():
    assert reason_label(_claim(Channel.SHOPEE, "1", None, "WRONG_ITEM"), {}) == "Item errado"
    assert reason_label(_claim(Channel.SHOPEE, "1", None, "BIG_SIZE_ISSUE"), {}) == "Não serviu (tamanho)"
    assert reason_label(_claim(Channel.SHOPEE, "1", None, "ITEM_NOT_FIT"), {}) == "Não serviu"
    assert reason_label(_claim(Channel.SHOPEE, "1", None, "SUSPICIOUS_PARCEL"), {}) == "Pacote suspeito (violado ou vazio)"
    assert reason_label(_claim(Channel.ML, "1", None, "PNR9501"), {}) == "Não recebeu"
    assert reason_label(_claim(Channel.ML, "1", None, "PDD9939"), {"PDD9939": "Chegou diferente"}) == "Chegou diferente"


def test_pagina_de_devolucoes(logged_client, db):
    connect_account(db)
    a, b = product(db, "BAU-1"), product(db, "ARO-2")
    o1 = sale(db, a, channel=Channel.ML)
    o2 = sale(db, b, channel=Channel.SHOPEE)
    sale(db, a, channel=Channel.ML, days_ago=3)
    db.add(ClaimReason(reason_id="PDD9939", name="Diferente", detail="Chegou diferente do anunciado"))
    db.add_all([
        _claim(Channel.ML, "C1", o1.external_id, "PDD9939", status="opened", type="mediations"),
        _claim(Channel.ML, "C2", o1.external_id, "X", type="cancel_purchase"),  # cancelamento: fora
        _claim(Channel.SHOPEE, "R1", o2.external_id, "WRONG_ITEM", status="accepted", type="return",
               refund_cents=4321, items=[{"sku": "ARO-2", "name": "Aro", "qty": 1}]),
        _claim(Channel.SHOPEE, "R2", o2.external_id, "WRONG_ITEM", status="cancelled", type="return",
               refund_cents=1000, items=[{"sku": "ARO-2", "name": "Aro", "qty": 1}]),
        _claim(Channel.SHOPEE, "R-velha", o2.external_id, "WRONG_ITEM", days=200, type="return"),
    ])
    db.commit()
    v = returns_view(db, days=30)
    assert v.total == 3 and v.open == 1 and v.tab_counts["recusadas"] == 1
    assert v.value == o1.items_total_cents + 4321 + 1000
    assert v.reasons[0] == ("Item errado", 2) and v.products[0].sku == "ARO-2" and v.products[0].count == 2
    assert {c.label: (c.returns, c.orders) for c in v.channels} == {"Mercado Livre": (1, 2), "Shopee": (2, 1)}
    only = returns_view(db, days=30, reason="Item errado", tab="abertas")
    assert [p.sku for p in only.products] == ["ARO-2"] and only.rows == []
    html = logged_client.get("/devolucoes").text
    assert "Por que voltam" in html and "Produtos que mais voltam" in html and "Item errado" in html
    assert "Chegou diferente do anunciado" in html and "Devoluções" in html
    assert logged_client.get("/devolucoes?periodo=xx&canal=zz&aba=yy&motivo=Item%20errado").status_code == 200


def test_pagina_na_simulacao(logged_client):
    html = logged_client.get("/devolucoes").text
    assert "Por que voltam" in html
