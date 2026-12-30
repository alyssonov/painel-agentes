"""Layout simplificado e dinâmico (pacotes A, B e C de 03/12/2026)."""


def test_visao_geral_resumida(logged_client):
    html = logged_client.get("/").text
    # Meta e ponto de equilíbrio no mesmo cartão; sem "—" quando não há comparação.
    # (0% de variação é válido e fica neutro desde 14/12/2026; o que não pode é selo com "—".)
    import re
    assert "goals-card" in html and not re.search(r'class="delta[^"]*"[^>]*>(<span[^>]*>[^<]*</span>)?\s*—', html)
    # Sem "Agentes agora" (fica em /agentes); comparação com filtro dia / semana / mês.
    assert "agents-sum" not in html and "?comparar=semana" in html
    # Atualização sozinha (blocos data-auto).
    assert html.count("data-auto") >= 4


def test_agentes_esperando_voce(logged_client, db):
    from app.services.dashboard import overview
    ov = overview(db)
    waiting = [a for a in ov.agents if a.needs_you]
    html = logged_client.get("/parciais/agentes").text
    assert "agentes ativos" in html
    for a in waiting:
        assert a.name in html
    for a in ov.agents:
        if not a.needs_you:
            assert f'<p class="agent-name">{a.name}</p>' not in html


def test_precificacao_em_grupos_com_subabas(logged_client):
    html = logged_client.get("/precificacao").text
    for group in ("Preços", "Concorrência", "Promoções", "Impostos e taxas"):
        assert group in html
    assert 'class="subtab is-active" href="/precificacao"' in html and "Sugestões de preço" in html
    assert "Como funciona?" in html and "Como é calculado?" in html
    catalog = logged_client.get("/precificacao/catalogo").text
    assert 'class="subtab is-active" href="/precificacao/catalogo"' in catalog and "Concorrentes" in catalog


def test_sugestoes_de_preco_sairam_do_estoque(logged_client):
    stock = logged_client.get("/estoque-precos").text
    assert "<title>Estoque" in stock and "/estoque-precos/preco/" not in stock
    page = logged_client.get("/precificacao/sugestoes")
    assert page.status_code == 200 and "Sugestões de preço" in page.text and "data-card" in page.text


def test_pedidos_com_botoes_rapidos_e_dias(logged_client):
    html = logged_client.get("/pedidos?periodo=30").text
    assert 'class="quick-chips"' in html and "situacao=a_enviar" in html
    assert 'class="day-sep"' in html and "Hoje · " in html
    assert "table-wrap is-tall" in html


def test_titulos_iguais_ao_menu(logged_client):
    for path, title in (("/margem", "Lucro real"), ("/financeiro/despesas", "Despesas"),
                        ("/calendario", "Datas fortes"), ("/margem/recebimentos", "Recebimentos")):
        html = logged_client.get(path).text
        # O título vem depois do ícone da seção (sugestão 11, 04/12/2026).
        assert f'</svg></span>{title}</h1>' in html and 'class="page-title has-icon"' in html, path


# --- Melhorias de 03/12/2026 (itens 2 a 8 e 10) ---

def test_menu_sem_grupos_recolhiveis(logged_client):
    # Grupos recolhíveis foram desfeitos a pedido do dono (04/12/2026): o menu mostra tudo.
    html = logged_client.get("/pedidos").text
    assert '<p class="nav-group-title">Financeiro</p>' in html and "is-closed" not in html


def test_aviso_amigavel_e_passos_em_contas_conectadas(logged_client, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "anthropic_api_key", "", raising=False)
    agents = logged_client.get("/agentes").text
    assert "setup-notice" in agents and "/integracoes#ligar-ia" in agents
    integ = logged_client.get("/integracoes").text
    assert 'id="ligar-ia"' in integ and 'id="ligar-email"' in integ


def test_agentes_por_area(logged_client):
    html = logged_client.get("/agentes").text
    for area in ("Atendimento", "Preços e anúncios", "Estoque e envio"):
        assert f'class="agent-area">{area}' in html
    assert "agent-today" in html and "Só lê" in html and "Pede aprovação" in html
    # Faixa de situação no topo: Perguntas sem Mercado Livre conectado fica âmbar; os outros ativos, verdes.
    assert "agent-card tone-warn" in html and "agent-card tone-ok" in html


def test_anuncios_e_pos_venda_em_abas(logged_client):
    for path in ("/anuncios", "/anuncios/conversao", "/anuncios/tendencias"):
        html = logged_client.get(path).text
        assert "listing-tabs" in html and '</svg></span>Anúncios</h1>' in html, path
    for path in ("/pos-venda", "/pos-venda/avaliacoes"):
        html = logged_client.get(path).text
        assert "Mensagens e reclamações" in html and 'aria-current="page"' in html, path
        assert '</svg></span>Pós-venda</h1>' in html, path


def test_tempo_relativo():
    from datetime import datetime, timedelta
    from app.core.timeutil import time_ago
    now = datetime(2026, 12, 3, 12, 0)
    assert time_ago(None) == ""
    assert time_ago(now, now) == "agora"
    assert time_ago(now - timedelta(minutes=12), now) == "há 12 min"
    assert time_ago(now - timedelta(hours=3, minutes=5), now) == "há 3 h"
    assert time_ago(now - timedelta(days=1, hours=2), now) == "há 1 dia"
    assert time_ago(now - timedelta(days=4), now) == "há 4 dias"


def test_caixa_previsto_grafico_e_dias_agrupados():
    from datetime import date, timedelta
    from app.services.cashflow import CashDay, CashFlow, CashGroup, balance_chart, table_rows
    d0 = date(2026, 12, 3)
    days = [CashDay(d0 + timedelta(days=i), inflow=100, balance=1000 + 100 * i) for i in range(6)]
    days[3].outflow, days[3].outflow_names, days[3].balance = 5000, ["Aluguel"], -2000
    flow = CashFlow(start_balance=1000, balance_date=d0, days=days, total_in=600, total_out=5000, overdue_in=0)
    rows = table_rows(flow)
    # 3 dias tranquilos juntos, o dia da despesa sozinho, depois os 2 restantes juntos.
    assert isinstance(rows[0], CashGroup) and len(rows[0].days) == 3
    assert rows[1] is days[3]
    assert isinstance(rows[2], CashGroup) and rows[2].end_balance == days[5].balance
    chart = balance_chart(flow)
    assert chart.path.startswith("M") and len(chart.points) == 6
    assert len(chart.negatives) == 1 and len(chart.outflows) == 1
    empty = CashFlow(start_balance=None, balance_date=None, days=days, total_in=0, total_out=0, overdue_in=0)
    assert balance_chart(empty) is None


def test_respondidas_hoje_mostra_5(logged_client, db):
    from datetime import timedelta
    from app.core.db import utcnow
    from app.models import Question
    from app.models.enums import QuestionStatus
    now = utcnow()
    for i in range(7):
        db.add(Question(channel="mercado_livre", external_id=f"lay-{i}", text=f"Pergunta {i}",
                        asked_at=now - timedelta(minutes=30), answered_at=now - timedelta(minutes=i),
                        answer_text="Sim", status=QuestionStatus.ANSWERED))
    db.commit()
    html = logged_client.get("/perguntas").text
    assert "data-show-more" in html and "Ver todas as" in html and html.count("data-more hidden") >= 2


# --- Rodada de 04/12/2026 ---

def test_subtitulos_curtos_com_como_funciona(logged_client):
    for path in ("/produtos", "/compras", "/financeiro/dre", "/publicidade", "/reputacao", "/devolucoes"):
        assert 'class="howto"' in logged_client.get(path).text, path


def test_produtos_escolha_de_colunas(logged_client):
    html = logged_client.get("/produtos").text
    assert 'data-col-picker="produtos"' in html and 'data-col-table="produtos"' in html
    for col in ("codigo", "estoque", "marca", "custo"):
        assert f'value="{col}"' in html and f'data-col="{col}"' in html


def test_tarefas_e_equipe_recolhiveis(logged_client):
    tasks = logged_client.get("/tarefas").text
    assert "+ Nova tarefa" in tasks and "fold-card" in tasks
    team = logged_client.get("/equipe").text
    assert team.index("Pessoas (") < team.index("Adicionar pessoa") < team.index("O que cada papel pode fazer")
    assert "fold-card" in team
    assert 'class="person"' in team and 'data-abrir="nova-pessoa"' in team and 'id="nova-pessoa"' in team


def test_compras_vazia_com_sugestao(logged_client):
    html = logged_client.get("/compras?situacao=aberto").text
    assert "Novo pedido com a sugestão" in html


def test_cores_escolhidas_por_pessoa(logged_client, db, user):
    """Escolha de cores (17/12/2026): fica no usuário, troca o tema e o símbolo; padrão Azul-noite."""
    from tests.conftest import csrf_from
    html = logged_client.get("/pedidos").text
    assert "data-theme" not in html and 'action="/aparencia"' in html
    assert 'class="brand-logo"' not in html  # o robô saiu do menu (30/12/2026); fica no login, na aba e no atalho
    token = csrf_from(html)
    r = logged_client.post("/aparencia", data={"csrf_token": token, "tema": "roxo", "voltar": "/pedidos?periodo=30"},
                          follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/pedidos?periodo=30"
    db.refresh(user)
    assert user.theme == "roxo"
    roxo = logged_client.get("/").text
    assert '<html lang="pt-BR" data-theme="roxo">' in roxo
    # Tema que não existe e endereço de fora não passam.
    r = logged_client.post("/aparencia", data={"csrf_token": token, "tema": "xyz", "voltar": "//site.com"},
                          follow_redirects=False)
    assert r.headers["location"] == "/"
    db.refresh(user)
    assert user.theme == "roxo"
    logged_client.post("/aparencia", data={"csrf_token": token, "tema": "azul", "voltar": "/"})
    db.refresh(user)
    assert user.theme is None
    # Sem CSRF não muda.
    assert logged_client.post("/aparencia", data={"tema": "claro"}).status_code in (400, 403)


def test_cada_tema_tem_cores_e_simbolo():
    from pathlib import Path
    from app.core.themes import DEFAULT_THEME, THEMES
    css = Path("app/web/static/css/app.css").read_text(encoding="utf-8")
    for key in THEMES:
        assert f".mini-{key} " in css  # painelzinho de prévia na escolha
        if key != DEFAULT_THEME:
            assert f'html[data-theme="{key}"]' in css and Path(f"app/web/static/img/robo-{key}.svg").exists()


def test_data_de_hoje_no_topo_da_visao_geral():
    """Pílula "QUA 30 DEZ" (pedido do dono, 30/12/2026): partes certas e por extenso para leitor de tela."""
    from datetime import date

    from app.core.timeutil import today_parts

    t = today_parts(date(2026, 12, 30))
    assert (t["weekday"], t["day"], t["month"]) == ("QUA", 30, "DEZ")
    assert t["label"] == "Quarta-feira, 30 de dezembro de 2026"
    s = today_parts(date(2027, 3, 6))
    assert (s["weekday"], s["month"]) == ("SÁB", "MAR")
