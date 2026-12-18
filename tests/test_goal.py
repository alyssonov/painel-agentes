"""Meta do mês com previsão (Visão geral)."""

from datetime import date, datetime

from app.services.goal import get_goal, goal_view
from tests.conftest import csrf_from


def test_conta_da_meta():
    # 10/11 às 12h (Brasília = 15h UTC): 9,5 dias decorridos, R$ 38 mil vendidos, meta R$ 120 mil
    g = goal_view(12_000_000, 3_800_000, date(2026, 11, 10), datetime(2026, 11, 10, 15, 0))
    assert round(g.pct) == 32
    assert g.projection == round(3_800_000 / 9.5 * 30)  # R$ 120.000
    assert g.on_track and not g.done
    assert g.days_left == 21 and g.per_day_needed == -(-(12_000_000 - 3_800_000) // 21)
    assert goal_view(0, 100, date(2026, 11, 10), datetime(2026, 11, 10, 15)) is None
    done = goal_view(100_00, 150_00, date(2026, 11, 30), datetime(2026, 11, 30, 20))
    assert done.done and done.pct == 100 and done.per_day_needed == 0


def test_definir_meta_na_visao_geral(logged_client, db):
    page = logged_client.get("/")
    assert "Definir meta" in page.text
    r = logged_client.post("/meta", data={"csrf_token": csrf_from(page.text), "meta": "120.000"},
                           follow_redirects=False)
    assert r.status_code == 303
    assert get_goal(db) == 12_000_000
    page = logged_client.get("/")
    assert "goal-target\">R$ 120.000,00<" in page.text and "No ritmo atual, fecha em" in page.text
    logged_client.post("/meta", data={"csrf_token": csrf_from(page.text), "meta": "95.500,50"})
    assert get_goal(db) == 9_550_050
