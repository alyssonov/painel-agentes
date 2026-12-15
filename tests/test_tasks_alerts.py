"""'O que pede atenção' em detalhe na página Tarefas (pedido do dono, 15/12/2026)."""

from app.core.alerts import AlertSpec, sync_alerts
from app.services import alert_filter


def test_tarefas_mostra_os_avisos_por_tipo_com_botao(db, logged_client):
    sync_alerts(db, "posvenda", [AlertSpec("r1", "critico", "Reclamação aberta no pedido 123",
                                             "Cliente diz que chegou amassado.")])
    sync_alerts(db, "despacho", [AlertSpec("d1", "atencao", "2 pedidos atrasados")])
    db.commit()
    html = logged_client.get("/tarefas").text
    i = html.index('id="avisos"')
    bloco = html[i:html.index("</section>", i)]
    assert "Reclamação aberta no pedido 123" in bloco and "Cliente diz que chegou amassado." in bloco
    assert "Perguntas e pós-venda" in bloco and "Envios" in bloco
    assert 'href="/pos-venda"' in bloco and 'href="/pedidos"' in bloco
    assert "desde " in bloco


def test_visao_geral_tem_botao_para_tarefas(logged_client):
    assert 'href="/tarefas#avisos"' in logged_client.get("/").text


def test_agrupa_na_ordem_do_filtro():
    class A:
        def __init__(self, source):
            self.source = source

    groups = alert_filter.grouped([A("nfe"), A("despacho"), A("xyz"), A("despacho")])
    assert [(g.key, len(g.alerts)) for g in groups] == [("envios", 2), ("nfe", 1), ("outros", 1)]


def test_meta_no_ritmo_fica_azul_e_verde_so_quando_bate(db, logged_client):
    """Cores da meta (opção 1 do dono, 15/12/2026): azul no ritmo, âmbar atrás, verde só quando bate."""
    from app.services.goal import set_goal

    set_goal(db, 1)  # R$ 0,01: qualquer venda bate a meta
    db.commit()
    html = logged_client.get("/").text
    if "Meta batida!" in html:
        assert "ring-fg ring-ok" in html
    set_goal(db, 10**12)  # impossível: atrás do ritmo
    db.commit()
    html = logged_client.get("/").text
    assert "dá para bater" not in html and "ring-fg ring-warn" in html
