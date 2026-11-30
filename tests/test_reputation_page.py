"""Reputação: indicadores do ML e da Shopee, metas e avisos."""

from sqlalchemy import select

from app.agents.reputation import run_reputation_check, shopee_alerts
from app.core.db import get_sessionmaker
from app.integrations.tokens import TokenSet, store_tokens
from app.models import Alert, IntegrationAccount
from app.models.enums import AlertStatus, Provider
from app.services.reputation import shopee_state

METRICS = {"1": {"nome": "Atraso no envio", "atual": 12.5, "meta": 10, "comparador": "<", "unidade": 2},
           "11": {"nome": "Resposta do chat", "atual": 85, "meta": 70, "comparador": ">=", "unidade": 2},
           "3": {"nome": "Pedidos não cumpridos", "atual": None, "meta": 10, "comparador": "<", "unidade": 2}}


def test_meta_da_shopee():
    assert [shopee_state(m) for m in METRICS.values()] == ["ruim", "ok", "sem_dado"]
    specs = shopee_alerts({"performance_metrics": METRICS, "performance_level": 2,
                           "performance_label": "Precisa melhorar"})
    assert [s.key for s in specs] == ["shopee:1", "shopee:geral"]


def test_tela_e_aviso(logged_client, db):
    account = IntegrationAccount(provider=Provider.SHOPEE, account_name="Loja", external_id="1", is_demo=False,
                                 extra={"rating": 4.7, "performance_level": 3, "performance_label": "Boa",
                                        "performance_metrics": METRICS})
    store_tokens(account, TokenSet("a", "r", 14400))
    db.add(account)
    db.commit()
    html = logged_client.get("/reputacao").text
    assert "Atraso no envio" in html and "12,5%" in html and "Fora" in html and "4,7 ★" in html
    run_reputation_check(get_sessionmaker())
    alert = db.scalar(select(Alert).where(Alert.source == "reputacao", Alert.status == AlertStatus.OPEN,
                                          Alert.target_id == "shopee:1"))
    assert alert and "Atraso no envio na Shopee" in alert.title
