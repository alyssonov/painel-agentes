"""Quadro "Este mês" / "Por marketplace" bate com o "Faturamento hoje"."""

from datetime import timedelta

from app.core.db import utcnow
from app.core.timeutil import local_day_bounds_utc, local_today
from app.models import Order
from app.models.enums import Channel, KanbanStatus
from app.services.dashboard import overview
from app.services.month import month_summary


def test_pedido_com_horario_a_frente_do_relogio_entra_no_mes(db):
    _, end = local_day_bounds_utc(local_today())
    start, _ = local_day_bounds_utc(local_today())
    now = utcnow()
    ahead = min(now + timedelta(hours=2), end - timedelta(minutes=1))
    for i, when in enumerate([max(start, now - timedelta(minutes=5)), ahead]):
        db.add(Order(external_id=f"P{i}", channel=Channel.SHOPEE, ordered_at=when, items_total_cents=10000,
                     customer_short_name="A.", kanban_status=KanbanStatus.TO_PICK))
    db.commit()
    month = month_summary(db)
    assert month.current.revenue == overview(db).revenue_today_cents == 20000
    assert sum(c.totals.revenue for c in month.channels) == 20000
