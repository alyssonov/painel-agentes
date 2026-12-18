"""Alerta de despacho e Termômetro da reputação (Mercado Livre)."""

from datetime import datetime, timedelta

import respx
from sqlalchemy import select

from app.agents.dispatch import build_alerts as dispatch_alerts
from app.agents.dispatch import run_dispatch_alerts
from app.agents.registry import ensure_agents
from app.agents.reputation import build_alerts as reputation_alerts
from app.agents.reputation import run_reputation_check
from app.core.db import get_sessionmaker, utcnow
from app.integrations.mercadolivre.mapping import reputation_metrics
from app.models import Agent, Alert, Order, Shipment
from app.models.enums import Channel
from tests import ml_fake
from tests.test_ml import connect_ml, ml_env, sync  # noqa: F401 - fixture


def enable(db, *slugs):
    ensure_agents(db)
    for agent in db.scalars(select(Agent).where(Agent.slug.in_(slugs))):
        agent.enabled = True
    db.commit()


def shipment(db, sid, deadline, status="ready_to_ship", logistic="xd_drop_off", ref=None):
    db.add(Shipment(channel=Channel.ML, shipment_id=sid, order_ref=ref or f"P{sid}", status=status,
                    logistic_type=logistic, dispatch_deadline=deadline, checked_at=utcnow()))
    db.flush()


# --- Leitura -----------------------------------------------------------------------

@respx.mock
def test_sincronizacao_le_envios_e_reputacao(db, ml_env):
    connect_ml(db)
    ml_fake.install(respx.mock)
    run = sync()
    assert run.status == "ok", run.error
    rows = {s.shipment_id: s for s in db.scalars(select(Shipment))}
    assert rows["4100001"].status == "ready_to_ship"
    assert rows["4100001"].dispatch_deadline == datetime(2026, 11, 10, 18, 0)  # 15:00 Brasília = 18:00 UTC
    assert rows["4100001"].sla_status == "on_time"  # situação do prazo dita pelo ML (18/12/2026)
    assert rows["4100002"].logistic_type == "fulfillment" and rows["4100002"].dispatch_deadline is None
    from app.integrations.mercadolivre.auth import get_ml_account
    metrics = get_ml_account(db).extra["reputation_metrics"]
    assert metrics["reclamacoes"] == 1.75 and metrics["atrasos"] == 3.0 and metrics["cancelamentos"] == 0.2


def test_metricas_sem_dados():
    assert reputation_metrics({})["reclamacoes"] is None


# --- Despacho ---------------------------------------------------------------------------

def test_alertas_de_despacho(db):
    now = utcnow()
    db.add(Order(channel=Channel.ML, external_id="P1", olist_id="o1", olist_number="5001", customer_short_name="A",
                 ordered_at=now))
    shipment(db, "1", now - timedelta(hours=3), ref="P1")  # atrasado
    shipment(db, "2", now + timedelta(hours=5))  # vence em 5 h
    shipment(db, "3", now + timedelta(days=5))  # longe
    shipment(db, "4", now - timedelta(hours=1), logistic="fulfillment")  # Full: não é com a loja
    shipment(db, "5", now - timedelta(hours=1), status="shipped")  # já saiu
    specs, late, soon = dispatch_alerts(db, warn_hours=24)
    assert (late, soon) == (1, 1)
    by_key = {s.key: s for s in specs}
    assert by_key["envio:1"].severity == "critico" and "Pedido 5001" in by_key["envio:1"].title
    assert "venceu há 3 h" in by_key["envio:1"].title
    assert by_key["envio:2"].severity == "atencao" and "despachar" in by_key["envio:2"].title


def test_agente_de_despacho(db, ml_env):
    connect_ml(db)
    enable(db, "despacho")
    shipment(db, "9", utcnow() - timedelta(hours=2))
    db.commit()
    run = run_dispatch_alerts(get_sessionmaker())
    assert run.summary == "0 para enviar hoje · 0 já enviados · 1 atrasado"
    assert db.scalar(select(Alert).where(Alert.source == "despacho")).severity == "critico"
    # Despachou: o alerta some sozinho.
    db.scalar(select(Shipment)).status = "shipped"
    db.commit()
    run = run_dispatch_alerts(get_sessionmaker())
    db.expire_all()
    assert db.scalar(select(Alert).where(Alert.source == "despacho")).status == "resolvido"


# --- Reputação ----------------------------------------------------------------------------

RULES = {"limite_reclamacoes": 2, "limite_atrasos": 10, "limite_cancelamentos": 1.5, "aviso_pct": 80}


def test_termometro_avisa_antes_de_passar_do_limite():
    specs, parts = reputation_alerts({"reclamacoes": 1.75, "atrasos": 3.0, "cancelamentos": 1.6,
                                      "periodo": "60 days"}, RULES)
    by_key = {s.key: s for s in specs}
    assert by_key["reclamacoes"].severity == "atencao" and "perto do limite" in by_key["reclamacoes"].title
    assert by_key["cancelamentos"].severity == "critico" and "acima do limite" in by_key["cancelamentos"].title
    assert "atrasos" not in by_key
    assert "últimos 60 dias" in by_key["reclamacoes"].detail
    assert len(parts) == 3


@respx.mock
def test_agente_de_reputacao(db, ml_env):
    connect_ml(db)
    enable(db, "reputacao")
    ml_fake.install(respx.mock)
    sync()
    run = run_reputation_check(get_sessionmaker())
    assert "Reclamações 1,75%" in run.summary
    alert = db.scalar(select(Alert).where(Alert.source == "reputacao"))
    assert alert.severity == "atencao"  # 1,75% é mais de 80% do limite de 2%


def test_agentes_novos_aparecem_em_agentes(logged_client):
    html = logged_client.get("/agentes").text
    assert "Alerta de despacho" in html and "Termômetro da reputação" in html
    assert "Limite do verde para reclamações" in html


# --- Quadro "Envios de hoje" (pelo prazo de despacho) ----------------------------------------

def test_quadro_mostra_o_que_precisa_sair_hoje(db, ml_env):
    from app.core.timeutil import local_day_bounds_utc, local_today
    from app.services.dashboard import dispatch_day, kanban
    connect_ml(db)  # conta real: o quadro passa a ser "Envios de hoje"
    start, end = local_day_bounds_utc(local_today())
    now = utcnow()
    later_today = min(now + timedelta(hours=1), end - timedelta(minutes=1))
    db.add(Order(channel=Channel.ML, external_id="P1", olist_id="o1", olist_number="5001",
                 customer_short_name="Ana S.", ordered_at=now - timedelta(days=2), items_total_cents=5000))
    shipment(db, "1", later_today, ref="P1")  # vendido há 2 dias, sai hoje → A separar
    db.add(Shipment(channel=Channel.ML, shipment_id="2", order_ref="P2", status="ready_to_ship",
                    substatus="printed", dispatch_deadline=later_today, checked_at=now))  # etiqueta impressa
    shipment(db, "3", start + timedelta(minutes=1), status="shipped")  # já saiu hoje
    shipment(db, "4", start - timedelta(hours=5))  # de ontem, ainda não saiu → atrasado
    shipment(db, "5", end + timedelta(hours=10))  # só amanhã: fora do quadro
    shipment(db, "6", later_today, logistic="fulfillment")  # Full: fora
    db.commit()
    cols = {c.status: c for c in kanban(db)}
    # atrasado fica na coluna do marketplace (Em aberto), marcado como atrasado — 18/12/2026
    assert sorted(o.external_id for o in cols["a_separar"].orders) == ["P1", "P4"]
    assert [o.external_id for o in cols["embalado"].orders] == ["P2"]
    assert [o.external_id for o in cols["enviado"].orders] == ["P3"]
    assert cols["problema"].orders == []
    labels = {o.external_id: o.time_label for o in cols["a_separar"].orders}
    assert labels["P4"].startswith("atrasado") and labels["P1"].startswith("até ")
    day = dispatch_day(db)
    assert (day.to_ship, day.shipped, day.late) == (2, 1, 1)
    assert kanban(db, "shopee")[0].orders == []  # a Shopee ainda não informa prazo


def test_envios_de_hoje_saiu_da_visao_geral_e_fica_no_modo_tv(logged_client, db, ml_env):
    connect_ml(db)
    assert "Envios de hoje" not in logged_client.get("/").text  # pedido do dono, 15/12/2026
    assert "Envios de hoje" in logged_client.get("/tv").text


# --- Regressões do primeiro uso real: 54 enviados, painel mostrava 44 "prazo venceu" ---------

def test_enviado_no_olist_nao_aparece_como_atrasado(db, ml_env):
    """O Mercado Livre ainda não atualizou, mas o pedido já está "Enviado" no Olist."""
    from app.models.enums import KanbanStatus
    from app.services.dashboard import dispatch_day, kanban
    connect_ml(db)
    now = utcnow()
    db.add(Order(channel=Channel.ML, external_id="P1", olist_id="o1", customer_short_name="A",
                 ordered_at=now - timedelta(days=1), kanban_status=KanbanStatus.SHIPPED))
    shipment(db, "1", now - timedelta(hours=2), ref="P1")  # ML ainda diz "ready_to_ship"
    db.commit()
    cols = {c.status: c for c in kanban(db)}
    assert [o.external_id for o in cols["enviado"].orders] == ["P1"] and not cols["problema"].orders
    assert dispatch_day(db).late == 0
    specs, late, _ = dispatch_alerts(db, warn_hours=24)
    assert late == 0 and specs == []


def test_despachado_hoje_com_prazo_amanha_conta_como_enviado(db, ml_env):
    from app.core.timeutil import local_day_bounds_utc, local_today
    from app.services.dashboard import dispatch_day
    connect_ml(db)
    start, end = local_day_bounds_utc(local_today())
    db.add(Shipment(channel=Channel.ML, shipment_id="7", order_ref="P7", status="shipped",
                    dispatch_deadline=end + timedelta(hours=10), shipped_at=start + timedelta(hours=1),
                    checked_at=utcnow()))
    db.commit()
    assert dispatch_day(db).shipped == 1


@respx.mock
def test_um_envio_com_erro_nao_trava_os_outros(db, ml_env):
    import httpx
    connect_ml(db)
    # Dois envios já conhecidos, ainda "pronto para enviar" desde a leitura anterior.
    for sid in ("4100001", "4100002"):
        db.add(Shipment(channel=Channel.ML, shipment_id=sid, order_ref=f"P{sid}", status="ready_to_ship",
                        logistic_type="xd_drop_off", checked_at=utcnow()))
    db.commit()
    routes = ml_fake.install(respx.mock)
    routes["shipment"].mock(side_effect=lambda r, sid: httpx.Response(403, json={"message": "forbidden"})
                            if sid == "4100002" else httpx.Response(200, json={
                                "id": 4100001, "status": "shipped",
                                "status_history": {"date_shipped": "2026-11-10T11:30:00.000-03:00"}}))
    run = sync()
    assert run.status == "ok", run.error
    rows = {s.shipment_id: s for s in db.scalars(select(Shipment))}
    assert rows["4100001"].status == "shipped"
    assert rows["4100001"].shipped_at == datetime(2026, 11, 10, 14, 30)  # 11:30 Brasília
    assert rows["4100002"].status == "ready_to_ship"  # este falhou, mas não travou o outro


@respx.mock
def test_limite_de_consultas_nao_perde_o_que_ja_foi_lido(db, ml_env, monkeypatch):
    """Com muitos envios, o Mercado Livre pode pedir pausa (429): o que foi lido fica gravado."""
    import httpx
    monkeypatch.setattr("app.integrations.http.MAX_ATTEMPTS", 1)
    connect_ml(db)
    for i in range(15):
        db.add(Shipment(channel=Channel.ML, shipment_id=f"9{i:03d}", order_ref=f"R{i}", status="ready_to_ship",
                        logistic_type="xd_drop_off", dispatch_deadline=utcnow(), checked_at=utcnow() - timedelta(hours=i)))
    db.commit()
    calls = {"n": 0}

    def answer(request, sid):
        calls["n"] += 1
        if calls["n"] > 12:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"status": "shipped", "status_history": {"date_shipped": "2026-11-09T09:00:00.000-03:00"}})

    routes = ml_fake.install(respx.mock)
    routes["shipment"].mock(side_effect=answer)
    run = sync()
    assert run.status == "ok", run.error
    shipped = db.query(Shipment).filter(Shipment.status == "shipped").count()
    assert shipped >= 12  # o que deu tempo de ler ficou salvo; o resto vai na próxima rodada


@respx.mock
def test_diagnostico_de_envios(db, ml_env, capsys):
    from app.cli import cmd_diag_envios
    connect_ml(db)
    db.add(Shipment(channel=Channel.ML, shipment_id="4100001", order_ref="P1", status="ready_to_ship",
                    logistic_type="xd_drop_off", dispatch_deadline=utcnow() - timedelta(hours=5),
                    checked_at=utcnow() - timedelta(hours=20)))
    db.commit()
    ml_fake.install(respx.mock)
    assert cmd_diag_envios(None) == 0
    out = capsys.readouterr().out
    assert "Aguardando despacho com prazo vencido: 1" in out
    assert "Envio 4100001" in out and "status=ready_to_ship" in out


# --- Regressão: coleta (cross_docking) continua "ready_to_ship" depois de coletada ---------

def test_coletado_conta_como_enviado_e_nao_como_atrasado(db, ml_env):
    """Formato real visto no diagnóstico: ready_to_ship + picked_up/in_hub, Olist "Faturado"."""
    from app.services.dashboard import dispatch_day, kanban
    connect_ml(db)
    now = utcnow()
    for sid, sub in (("1", "picked_up"), ("2", "in_hub"), ("3", "in_packing_list")):
        db.add(Shipment(channel=Channel.ML, shipment_id=sid, order_ref=f"P{sid}", status="ready_to_ship",
                        substatus=sub, logistic_type="cross_docking", dispatch_deadline=now - timedelta(hours=1),
                        shipped_at=now - timedelta(minutes=30), checked_at=now))
    shipment(db, "4", now - timedelta(hours=1), logistic="cross_docking")  # este não foi coletado
    db.commit()
    cols = {c.status: c for c in kanban(db)}
    assert sorted(o.external_id for o in cols["enviado"].orders) == ["P1", "P2", "P3"]
    assert [o.external_id for o in cols["a_separar"].orders] == ["P4"]  # atrasado, na coluna Em aberto
    assert cols["a_separar"].orders[0].time_label.startswith("atrasado")
    day = dispatch_day(db)
    assert (day.shipped, day.late) == (3, 1)
    _, late, _ = dispatch_alerts(db, warn_hours=24)
    assert late == 1


def test_coletado_ontem_nao_entra_no_quadro_de_hoje(db, ml_env):
    from app.services.dashboard import dispatch_day
    connect_ml(db)
    now = utcnow()
    db.add(Shipment(channel=Channel.ML, shipment_id="1", order_ref="P1", status="ready_to_ship",
                    substatus="in_hub", logistic_type="cross_docking", dispatch_deadline=now - timedelta(days=2),
                    shipped_at=now - timedelta(days=2), checked_at=now))
    db.commit()
    day = dispatch_day(db)
    assert (day.shipped, day.late, day.to_ship) == (0, 0, 0)


@respx.mock
def test_sincronizacao_reconhece_coleta(db, ml_env):
    """Envio esperando coleta passa a "picked_up": vira enviado, com a hora da coleta."""
    import httpx
    connect_ml(db)
    db.add(Shipment(channel=Channel.ML, shipment_id="4100001", order_ref="P1", status="ready_to_ship",
                    substatus="ready_for_pickup", logistic_type="cross_docking",
                    dispatch_deadline=utcnow(), checked_at=utcnow()))
    db.commit()
    routes = ml_fake.install(respx.mock)
    routes["shipment"].mock(return_value=httpx.Response(200, json={
        "id": 4100001, "status": "ready_to_ship", "substatus": "picked_up", "logistic_type": "cross_docking",
        "status_history": {"date_ready_to_ship": "2026-11-09T14:51:18.000-04:00"},
        "substatus_history": [{"substatus": "picked_up", "date": "2026-11-10T10:15:00.000-03:00"}]}))
    run = sync()
    assert run.status == "ok", run.error
    row = db.scalar(select(Shipment).where(Shipment.shipment_id == "4100001"))
    assert row.substatus == "picked_up"
    assert row.shipped_at == datetime(2026, 11, 10, 13, 15)  # 10:15 Brasília


def test_busca_vendas_mais_antigas_para_achar_envios(db, ml_env):
    """Venda de 6+ dias atrás pode ter prazo hoje: a cada 15 min a busca volta 15 dias."""
    from app.sync.common import set_cursor
    from app.sync.ml_sync import sync_fees
    account = connect_ml(db)
    started = utcnow()
    seen = []

    class Client:
        def iter_orders(self, seller_id, created_from):
            seen.append((started - created_from).days)
            return iter(())

    set_cursor(account, "cursor_taxas", started)
    set_cursor(account, "cursor_envios", started - timedelta(minutes=5))
    sync_fees(db, Client(), account, "1", started, {})
    set_cursor(account, "cursor_envios", started - timedelta(minutes=20))
    sync_fees(db, Client(), account, "1", started, {})
    assert seen == [5, 15]


def test_reputacao_mostra_a_loja_ficticia_na_simulacao(db, logged_client):
    from app.fake_data.seed import seed_demo
    seed_demo(db, rng_seed=1)
    page = logged_client.get("/reputacao").text
    assert "Números de exemplo da simulação" in page
    assert "Conecte o Mercado Livre" not in page and "Conecte a Shopee" not in page
    assert "Reclamações" in page and "Envio com atraso" in page
