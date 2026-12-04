"""Dica 8: tempo de resposta das perguntas (média, % acima de 2 h, perguntas por hora)."""

from datetime import timedelta

from app.core.db import utcnow
from app.core.timeutil import to_local
from app.models import Question
from app.models.enums import Channel, QuestionStatus
from app.services.question_times import duration_text, question_times


def _q(db, n, asked, minutes, status=QuestionStatus.ANSWERED, demo=False):
    db.add(Question(channel=Channel.ML, external_id=f"Q{n}", text="Serve?", asked_at=asked, status=status,
                    answered_at=asked + timedelta(minutes=minutes) if minutes is not None else None, is_demo=demo))


def test_duracao_em_texto():
    assert duration_text(12) == "12 min"
    assert duration_text(65) == "1 h 05 min"
    assert duration_text(120) == "2 h"
    assert duration_text(3 * 1440) == "3 dias"
    assert duration_text(None) == "—"


def test_tempo_de_resposta(logged_client, db):
    base = utcnow() - timedelta(days=2)
    _q(db, 1, base, 10)
    _q(db, 2, base, 20)
    _q(db, 3, base, 30)
    _q(db, 4, base + timedelta(hours=5), 180)   # passou de 2 h
    _q(db, 5, base, None, QuestionStatus.NEW)  # sem resposta: fora
    _q(db, 6, utcnow() - timedelta(days=40), 5)  # fora do período
    db.commit()
    t = question_times(db)
    assert t.answered == 4 and t.avg_minutes == 60 and t.median_minutes == 25
    assert t.slow == 1 and t.slow_pct == 25
    assert t.peak_hour == to_local(base).hour and t.per_hour[t.peak_hour] == 3
    assert t.slowest_hour == t.peak_hour and t.hour_avg_text(t.peak_hour) == "20 min"
    db.query(Question).update({"is_demo": True})
    db.commit()
    html = logged_client.get("/perguntas").text
    assert "Tempo de resposta" in html and "1 h" in html and "Passaram de 2 h" in html
