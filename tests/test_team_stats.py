"""Produtividade da equipe."""

from app.core import actions, audit
from app.core.db import utcnow
from app.models.enums import ActionType, Channel
from app.services.team_stats import team_stats


def test_conta_o_que_cada_pessoa_fez(logged_client, db, user):
    a1 = actions.propose(db, agent_slug=None, type=ActionType.ANSWER_QUESTION, channel=Channel.ML,
                         target_type="pergunta", target_id=1, payload={"text": "Sim"})
    a2 = actions.propose(db, agent_slug=None, type=ActionType.UPDATE_PRICE, channel=Channel.ML,
                         target_type="anuncio", target_id=2, payload={"price_cents": 100})
    db.commit()
    actions.reject(db, a2, actor=f"user:{user.id}")
    a1.status, a1.decided_by, a1.decided_at = "simulada", f"user:{user.id}", utcnow()
    audit.record(db, actor=f"user:{user.id}", event="etiqueta.impressa", details={"pedidos": ["A", "B", "C"]})
    audit.record(db, actor=f"user:{user.id}", event="produto.cadastro_alterado", target_type="produto", target_id=1)
    db.commit()
    me = next(p for p in team_stats(db, 7) if p.user_id == user.id)
    assert me.counts["respostas"] == 1 and me.counts["descartadas"] == 1 and me.counts["etiquetas"] == 3
    assert me.counts["produtos"] == 1 and me.counts["dias"] == 1 and me.total == 6
    html = logged_client.get("/equipe/produtividade?dias=30").text
    assert "Respostas a clientes" in html and "Etiquetas impressas" in html
    assert "/equipe/produtividade" in logged_client.get("/equipe").text
