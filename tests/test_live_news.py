"""Avisos com som no navegador: novidades desde a última consulta."""

from datetime import timedelta

from app.core.db import utcnow
from app.models import Alert, Order, Question
from app.models.enums import AlertSeverity, Channel, QuestionStatus
from app.services.live_news import news_since


def test_novidades_desde_a_ultima_consulta(logged_client, db):
    first = logged_client.get("/avisos/novidades").json()
    assert first["itens"] == [] and first["agora"]  # primeira consulta só marca o ponto de partida
    since = utcnow() - timedelta(seconds=1)
    db.add(Order(channel=Channel.ML, external_id="X1", customer_short_name="Ana S.", items_total_cents=100,
                 ordered_at=utcnow()))
    db.add(Question(channel=Channel.ML, external_id="Q1", text="Serve na CG?", asked_at=utcnow(),
                    status=QuestionStatus.NEW))
    db.add(Alert(source="ml", severity=AlertSeverity.CRITICAL, title="Mercado Livre desconectado"))
    db.commit()
    kinds = {i["tipo"]: i["titulo"] for i in news_since(db, since).items}
    assert kinds == {"venda": "1 venda(s) nova(s)", "pergunta": "1 pergunta(s) nova(s) de cliente",
                     "urgente": "Mercado Livre desconectado"}
    assert "Ana" not in str(kinds)  # sem nome de cliente
    r = logged_client.get("/avisos/novidades", params={"desde": since.isoformat()})
    assert len(r.json()["itens"]) == 3 and r.headers["cache-control"] == "no-store"
    assert news_since(db, utcnow()).items == []
    assert 'data-avisos' in logged_client.get("/").text
