"""Modo Apple em teste (pedido do dono, 15/12/2026): só muda a sessão de quem ligou."""

from datetime import date

from app.services.overview_extras import long_date
from tests.conftest import csrf_from

CSS = "/static/css/modo-apple.css"


def _token(client):
    return csrf_from(client.get("/pedidos").text)


def test_liga_claro_escuro_e_desliga(logged_client):
    assert CSS not in logged_client.get("/").text
    token = _token(logged_client)
    r = logged_client.post("/modo-apple", data={"csrf_token": token, "modo": "claro", "voltar": "/pedidos"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/pedidos"
    page = logged_client.get("/").text
    assert CSS in page and 'data-apple="claro"' in page and "Resumo" in page and "Sair do modo Apple" in page
    logged_client.post("/modo-apple", data={"csrf_token": token, "modo": "escuro", "voltar": "/"})
    assert 'data-apple="escuro"' in logged_client.get("/").text
    logged_client.post("/modo-apple", data={"csrf_token": token, "modo": "", "voltar": "/"})
    page = logged_client.get("/").text
    assert CSS not in page and "data-apple" not in page and "Modo Apple" in page


def test_valor_estranho_desliga_e_nao_vai_para_outro_site(logged_client):
    token = _token(logged_client)
    r = logged_client.post("/modo-apple", data={"csrf_token": token, "modo": "roxo", "voltar": "https://exemplo.com/x"}, follow_redirects=False)
    assert r.headers["location"] == "/x"
    assert "data-apple" not in logged_client.get("/").text
    r = logged_client.post("/modo-apple", data={"csrf_token": token, "modo": "claro", "voltar": "//exemplo.com"}, follow_redirects=False)
    assert r.headers["location"] == "/"


def test_exige_csrf(logged_client):
    r = logged_client.post("/modo-apple", data={"modo": "claro"}, follow_redirects=False)
    assert r.status_code in (400, 403)


def test_data_por_extenso():
    assert long_date(date(2026, 12, 15)) == "Terça-feira, 15 de dezembro"
    assert long_date(date(2026, 12, 19)) == "Sábado, 19 de dezembro"


def test_acao_de_cada_aviso_leva_a_uma_pagina_do_painel():
    from app.services.overview_extras import alert_action

    assert alert_action("posvenda") == ("/pos-venda", "Responder")
    assert alert_action("despacho")[0] == "/pedidos"
    assert alert_action("ml") == ("/integracoes", "Ver conta")
    assert alert_action("desconhecido") is None
    assert alert_action(None) is None



def test_linha_de_tendencia_dos_cartoes():
    from app.services.overview_extras import _spark

    s = _spark([1000, 0, 3000, 6000])
    assert s.up is True and s.path == "M0.0,20.7 L33.3,24.0 L66.7,14.0 L100.0,4.0"
    assert _spark([5, 5]).up is None
    assert _spark([3000, 1000]).up is False
    assert _spark([0, 0, 0]) is None  # sem vendas: sem linha
    assert _spark([7]) is None


def test_linhas_dos_cartoes_e_faixa_aparecem_so_no_modo_apple(db, logged_client):
    from app.core.timeutil import local_today
    from app.services.overview_extras import day_sparks

    sparks = day_sparks(db, local_today())
    assert set(sparks) == {"revenue", "orders", "ticket"}
    assert all(s is None or len(s.values) == 8 for s in sparks.values())
    assert 'class="spark' not in logged_client.get("/").text
    csrf = csrf_from(logged_client.get("/pedidos").text)
    logged_client.post("/modo-apple", data={"modo": "claro", "voltar": "/", "csrf_token": csrf})
    html = logged_client.get("/").text
    assert "apple-hour-sub" in html


def test_faixa_dos_agentes(db):
    from datetime import datetime

    from app.models import Action, Agent, AgentRun
    from app.models.enums import ActionStatus
    from app.services.overview_extras import agents_strip

    db.query(Agent).delete()
    a = Agent(slug="perguntas", name="Perguntas", description="", enabled=True, position=1)
    b = Agent(slug="estoque", name="Estoque", description="", enabled=True, position=2)
    c = Agent(slug="nfe", name="Notas", description="", enabled=True, position=3)
    off = Agent(slug="margem", name="Margem", description="", enabled=False, position=4)
    db.add_all([a, b, c, off])
    db.flush()
    now = datetime(2026, 12, 15, 12)
    db.add_all([
        AgentRun(agent_id=a.id, started_at=now, status="ok", summary="3 perguntas respondidas"),
        AgentRun(agent_id=b.id, started_at=now, status="ok", summary="Estoque em dia"),
        AgentRun(agent_id=c.id, started_at=now, status="erro"),
        AgentRun(agent_id=off.id, started_at=now, status="erro"),
        Action(agent_slug="estoque", type="preco", target_type="anuncio", target_id="MLB1",
               status=ActionStatus.PENDING),
    ])
    db.flush()
    strip = agents_strip(db)
    assert [(s.name, s.state) for s in strip] == [("Notas", "erro"), ("Estoque", "atencao"), ("Perguntas", "ok")]
    assert strip[1].summary == "1 item esperando aprovação"
    assert strip[2].summary == "3 perguntas respondidas"
    db.rollback()


def test_meta_e_ponto_de_equilibrio_no_mesmo_quadro(logged_client):
    html = logged_client.get("/").text
    assert 'class="ov-grid"' in html
    i = html.index('id="meta"')
    assert "goal-combo" in html[i - 80:i]
    assert html.count('class="card goal-pane') == 1


def test_por_marketplace_em_unidades(logged_client):
    html = logged_client.get("/?canais_por=unidades").text
    i = html.index('id="marketplaces"')
    bloco = html[i:html.index("</section>", i)]
    assert 'aria-label="Medida"' in bloco and "das unidades" in bloco or "Nenhuma venda" in bloco
    assert "do faturamento" in logged_client.get("/").text or "Nenhuma venda" in logged_client.get("/").text
