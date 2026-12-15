"""Modo TV do galpão (/tv)."""


def test_modo_tv_mostra_os_envios_sem_valores_nem_clientes(logged_client, db):
    from app.fake_data.seed import seed_demo
    seed_demo(db, rng_seed=1)
    html = logged_client.get("/tv").text
    assert "Envios de hoje" in html and "Próximos a sair" in html and 'hx-get="/tv/parcial"' in html
    assert "R$" not in html  # a TV fica à vista: nada de valores
    assert "asst-fab" not in html and 'class="sidebar"' not in html  # tela cheia, sem menu
    part = logged_client.get("/tv/parcial").text
    assert "já saíram" in part and "<html" not in part
    assert 'href="/tv"' in logged_client.get("/pedidos").text  # o atalho saiu da Visão geral em 15/12/2026
