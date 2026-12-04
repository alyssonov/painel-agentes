"""Onix (loja física): leitura de custo, marca, qtd. mínima — só leitura, sem rede real."""

import inspect
from datetime import datetime

import httpx
import pytest
import respx
from sqlalchemy import select

from app.config import get_settings
from app.core.db import get_sessionmaker
from app.integrations.onix.client import OnixClient
from app.integrations.onix.mapping import parse, to_cents
from app.models import AuditLog, Product
from app.models.enums import SyncStatus
from app.models.product_extra import ProductExtra
from app.services.products import list_products
from app.sync.onix_sync import run_onix_sync
from tests.conftest import csrf_from

BASE = "http://onix.teste:8020"
URL = f"{BASE}/api-produto/get-produto-por-id"

# Como o Onix devolve (exemplo real do fornecedor, só os campos usados + alguns extras).
SEMI_KIT = {"cod_prod": 1550, "descr_prod": "SEMI KIT T.150 ", "marca_prod": "ALLEN", "custo_prod": "24.700000",
            "vlmedio_prod": "25.49", "custoatac_prod": "24.700000", "qtdminima_prod": "20.00",
            "codfab_prod": "81730", "local_prod": "", "ultcomp_prod": "2023-02-07", "sku": None,
            "cod_cfiscal": {"codfiscal_cfiscal": "8714.10.00"}}


@pytest.fixture
def onix_env(monkeypatch):
    monkeypatch.setenv("ONIX_API_URL", BASE)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _fake(router, products):
    def handler(request):
        data = products.get(request.url.params["id"])
        return httpx.Response(200, json=data) if data else httpx.Response(404)
    return router.get(URL).mock(side_effect=handler)


def test_leitura_dos_campos():
    p = parse(SEMI_KIT)
    assert (p.code, p.brand, p.cost_cents, p.min_qty, p.factory_code) == ("1550", "ALLEN", 2470, 20, "81730")
    assert parse(SEMI_KIT, "vlmedio_prod").cost_cents == 2549 and parse(SEMI_KIT, "inventado").cost_cents == 2470
    assert to_cents("0.000000") is None and to_cents("null") is None and to_cents("abc") is None


def test_cliente_so_tem_leitura():
    public = [n for n, _ in inspect.getmembers(OnixClient, inspect.isfunction) if not n.startswith("_")]
    assert public == ["get_product"]


@respx.mock
def test_sincronizacao_preenche_sem_sobrescrever(db, onix_env):
    semi = Product(sku="1550", name="Semi kit", cost_cents=2200)
    manual = Product(sku="2000", name="Retentor", cost_cents=500, brand="Sabó")
    missing = Product(sku="9999", name="Só no Olist", cost_cents=100)
    db.add_all([semi, manual, missing])
    db.flush()
    db.add(ProductExtra(product_id=manual.id, min_stock=3, supplier_code="X-1", compatibility=[]))
    db.commit()
    other = dict(SEMI_KIT, cod_prod=2000, marca_prod="SABO", custo_prod="5.10", qtdminima_prod="50", codfab_prod="F2")
    route = _fake(respx, {"1550": SEMI_KIT, "2000": other})
    run = run_onix_sync(get_sessionmaker(), client=OnixClient(BASE, pause=0, retry_wait=0))
    assert run.status == SyncStatus.OK
    assert run.counts == {"consultados": 3, "atualizados": 2, "custos_mudaram": 2, "nao_encontrados": 1, "kits": 0}
    assert all(c.request.method == "GET" for c in route.calls)
    extras = {e.product_id: e for e in db.scalars(select(ProductExtra))}
    e1, e2 = extras[semi.id], extras[manual.id]
    assert (e1.onix_cost_cents, e1.onix_brand, e1.min_stock, e1.supplier_code) == (2470, "ALLEN", 20, "81730")
    assert (e2.onix_cost_cents, e2.min_stock, e2.supplier_code) == (510, 3, "X-1")  # o que já existia ficou
    # "Cód. Fábrica" do Onix fica guardado à parte, sempre atualizado (coluna "Código" em Produtos)
    assert e1.onix_factory_code == "81730"
    db.refresh(semi)
    assert semi.cost_cents == 2200  # o Olist nunca é alterado (o lucro passa a usar o custo do Onix)
    rows = {r.product.sku: r for r in list_products(db)}
    assert (rows["1550"].brand, rows["1550"].brand_source) == ("ALLEN", "Onix")
    assert rows["2000"].brand == "Sabó"  # marca do Olist vale mais que a do Onix
    log = db.scalars(select(AuditLog).where(AuditLog.event == "produto.cadastro_alterado")).first()
    assert log.details["origem"] == "Onix" and log.details["depois"]["custo_onix"] == "R$ 24,70"
    # 2ª leitura sem mudança: não grava histórico de novo
    run2 = run_onix_sync(get_sessionmaker(), client=OnixClient(BASE, pause=0, retry_wait=0))
    assert run2.counts["atualizados"] == 0


@respx.mock
def test_onix_desligado_para_logo(db, onix_env):
    for i in range(8):
        db.add(Product(sku=str(100 + i), name=f"P{i}", cost_cents=1))
    db.commit()
    route = respx.get(URL).mock(side_effect=httpx.ConnectError("sem rede"))
    run = run_onix_sync(get_sessionmaker(), client=OnixClient(BASE, pause=0, retry_wait=0))
    assert run.status == SyncStatus.ERROR and "não respondeu" in run.error
    assert route.call_count <= 5 * 3  # para depois de 5 produtos seguidos sem resposta (3 tentativas cada)


def test_sem_endereco_nao_faz_nada(db):
    assert run_onix_sync(get_sessionmaker()) is None


def test_tela_contas_conectadas(logged_client, db, onix_env, monkeypatch):
    html = logged_client.get("/integracoes").text
    assert "Onix" in html and "Atualizar custos" in html and "aberta na internet sem senha" in html
    called = []
    monkeypatch.setattr("app.web.routes.integrations._onix_sync_in_background", lambda: called.append(1))
    r = logged_client.post("/integracoes/onix/sincronizar", data={"csrf_token": csrf_from(html)})
    assert "Leitura do Onix iniciada" in r.text and called == [1]


def test_tela_sem_configurar(logged_client):
    assert "ONIX_API_URL" in logged_client.get("/integracoes").text


@respx.mock
def test_leitura_do_onix_nao_trava_o_banco(db, onix_env, db_url):
    """Enquanto o Onix responde (devagar), o painel precisa conseguir gravar (ex.: conectar o Olist)."""
    import sqlite3
    if not db_url.startswith("sqlite"):
        pytest.skip("conferência específica do banco do computador (SQLite)")
    for i in range(3):
        db.add(Product(sku=str(500 + i), name=f"P{i}", cost_cents=1))
    db.commit()
    path = db_url.split("///", 1)[1]
    writes = []

    def handler(request):
        # Outra conexão grava no meio da leitura, sem paciência nenhuma (timeout 0).
        with sqlite3.connect(path, timeout=0) as other:
            other.execute("UPDATE products SET name = name WHERE id = 1")
        writes.append(1)
        return httpx.Response(200, json=dict(SEMI_KIT, cod_prod=int(request.url.params["id"])))

    respx.get(URL).mock(side_effect=handler)
    run = run_onix_sync(get_sessionmaker(), client=OnixClient(BASE, pause=0, retry_wait=0))
    assert run.status == SyncStatus.OK and len(writes) == 3


def test_sqlite_espera_a_vez_e_usa_wal(db, db_url):
    from sqlalchemy import text
    if not db_url.startswith("sqlite"):
        pytest.skip("só vale para o banco do computador (SQLite)")
    from app.core.db import get_engine
    with get_engine().connect() as conn:
        assert conn.execute(text("PRAGMA journal_mode")).scalar().lower() == "wal"


@respx.mock
def test_cartao_mostra_o_andamento_da_leitura(logged_client, db, onix_env):
    from app.models import SyncRun
    from app.models.enums import SyncStatus as S
    for i in range(2):
        db.add(Product(sku=str(700 + i), name=f"P{i}", cost_cents=1))
    db.commit()
    seen = []

    def handler(request):
        with get_sessionmaker()() as other:  # outra conexão (o painel) vê o andamento no meio da leitura
            seen.append(other.scalars(select(SyncRun).order_by(SyncRun.id.desc())).first().counts)
        return httpx.Response(404)

    respx.get(URL).mock(side_effect=handler)
    run_onix_sync(get_sessionmaker(), client=OnixClient(BASE, pause=0, retry_wait=0))
    assert [(c["feitos"], c["total"]) for c in seen] == [(0, 2), (1, 2)]
    from app.core.db import utcnow
    db.add(SyncRun(provider="onix", status=S.RUNNING, started_at=utcnow(),
                   counts={"feitos": 320, "total": 1480, "em": utcnow().isoformat()}))
    db.commit()
    page = logged_client.get("/integracoes").text
    assert "320 de 1480 produtos" in page and "interrompida" not in page


@respx.mock
def test_leitura_interrompida_continua_de_onde_parou(logged_client, db, onix_env):
    """O painel religa (atualização automática) no meio: a próxima leitura não recomeça do zero."""
    from app.models import SyncRun
    from app.models.enums import SyncStatus as S
    from app.services.store_settings import get_setting
    from app.sync.onix_sync import RESUME_KEY
    for i in range(4):
        db.add(Product(sku=str(800 + i), name=f"P{i}", cost_cents=1))
    db.commit()
    asked = []

    def handler(request):
        asked.append(request.url.params["id"])
        if len(asked) == 3:  # o painel "desliga" no 3º produto
            raise KeyboardInterrupt
        return httpx.Response(404)

    respx.get(URL).mock(side_effect=handler)
    with pytest.raises(KeyboardInterrupt):
        run_onix_sync(get_sessionmaker(), client=OnixClient(BASE, pause=0, retry_wait=0))
    assert asked == ["800", "801", "802"]
    stuck = db.scalars(select(SyncRun).where(SyncRun.provider == "onix")).one()
    assert stuck.status == S.RUNNING
    # o cartão percebe que parou (sem notícia há mais de 10 min)
    stuck.counts = {**stuck.counts, "em": datetime(2026, 1, 1).isoformat()}
    db.commit()
    assert "interrompida" in logged_client.get("/integracoes").text
    # próxima leitura: continua do 802 (o último que não terminou), não do 800
    asked.clear()
    respx.get(URL).mock(side_effect=lambda r: asked.append(r.url.params["id"]) or httpx.Response(404))
    run = run_onix_sync(get_sessionmaker(), client=OnixClient(BASE, pause=0, retry_wait=0))
    assert run.status == S.OK and asked == ["802", "803"]
    db.expire_all()
    assert db.get(SyncRun, stuck.id).status == S.ERROR  # a antiga ficou marcada como interrompida
    assert get_setting(db, RESUME_KEY) is None  # terminou: a próxima começa do início


def test_quando_ler_o_onix_de_novo(db):
    """Deu certo: espera o ciclo (6 h). Falhou (computador do Onix desligado): tenta em 1 hora."""
    from datetime import timedelta

    from app.models import SyncRun
    from app.models.enums import SyncStatus as S
    from app.sync.onix_sync import onix_due
    now = datetime(2026, 11, 27, 12, 0)
    factory = get_sessionmaker()
    assert onix_due(factory, hours=6, now=now)  # nunca leu
    run = SyncRun(provider="onix", status=S.ERROR, started_at=now - timedelta(minutes=40),
                  finished_at=now - timedelta(minutes=40), counts={})
    db.add(run)
    db.commit()
    assert not onix_due(factory, hours=6, now=now)
    assert onix_due(factory, hours=6, now=now + timedelta(minutes=25))  # 1 h depois da falha
    run.status = S.OK
    db.commit()
    assert not onix_due(factory, hours=6, now=now + timedelta(hours=3))
    assert onix_due(factory, hours=6, now=now + timedelta(hours=6))
    run.status, run.counts = S.RUNNING, {"em": (now - timedelta(minutes=2)).isoformat()}
    db.commit()
    assert not onix_due(factory, hours=6, now=now)  # lendo agora: não começa outra
    assert onix_due(factory, hours=6, now=now + timedelta(minutes=30))  # parou no meio: retoma
    # Horário da loja (8h às 18h em Brasília): de madrugada nem tenta.
    night = datetime(2026, 11, 28, 5, 0)  # 2h da manhã em Brasília
    assert not onix_due(factory, hours=6, now=night, open_hour=8, close_hour=18)
    assert onix_due(factory, hours=6, now=datetime(2026, 11, 28, 12, 0), open_hour=8, close_hour=18)  # 9h


@respx.mock
def test_pai_de_variacoes_nao_e_consultado_no_onix(db, onix_env):
    """Ex.: anúncio "capachuvadelta" com variações 9112 e 9113: só as variações existem no Onix."""
    pai = Product(sku="capachuvadelta", name="Capa de chuva Delta", cost_cents=0, variation_kind="P")
    v1 = Product(sku="9112", name="Capa de chuva Delta P", cost_cents=0, variation_kind="V")
    v2 = Product(sku="9113", name="Capa de chuva Delta M", cost_cents=0, variation_kind="V")
    db.add_all([pai, v1, v2])
    db.commit()
    route = _fake(respx, {"9112": dict(SEMI_KIT, cod_prod=9112)})
    run = run_onix_sync(get_sessionmaker(), client=OnixClient(BASE, pause=0, retry_wait=0))
    asked = [c.request.url.params["id"] for c in route.calls]
    assert "capachuvadelta" not in asked and run.counts["nao_encontrados"] == 1  # só o 9113
    rows = {r.product.sku: r for r in list_products(db)}
    assert rows["capachuvadelta"].is_variation_parent and not rows["capachuvadelta"].missing_cost
    assert not rows["9112"].missing_cost  # custo veio do Onix
    assert rows["9113"].missing_cost
    assert [r.product.sku for r in list_products(db, flt="nao_achado_onix")] == ["9113"]
    assert [r.product.sku for r in list_products(db, flt="sem_custo")] == ["9113"]


@respx.mock
def test_kit_codigo_barra_quantidade_usa_o_custo_do_item_vezes_a_quantidade(db, onix_env):
    """13914/2 no Olist/ML = 2 caixas do 13914 do Onix."""
    kit = Product(sku="13914/2", name="Kit 4 setas", cost_cents=0)
    db.add(kit)
    db.commit()
    route = _fake(respx, {"13914": dict(SEMI_KIT, cod_prod=13914, custo_prod="30.00")})
    run = run_onix_sync(get_sessionmaker(), client=OnixClient(BASE, pause=0, retry_wait=0))
    assert [c.request.url.params["id"] for c in route.calls] == ["13914/2", "13914"]
    extra = db.scalar(select(ProductExtra).where(ProductExtra.product_id == kit.id))
    assert extra.onix_cost_cents == 6000 and extra.onix_found and run.counts["kits"] == 1
    assert extra.min_stock is None and extra.supplier_code is None  # do item avulso não vale para o kit


@respx.mock
def test_nao_achado_vira_aviso_e_custo_informado_na_tela(logged_client, db, onix_env):
    from app.models import Alert
    from app.models.enums import AlertStatus
    p = Product(sku="XYZ-9", name="Peça sem código no Onix", cost_cents=0)
    db.add(p)
    db.commit()
    _fake(respx, {})
    run_onix_sync(get_sessionmaker(), client=OnixClient(BASE, pause=0, retry_wait=0))
    alert = db.scalar(select(Alert).where(Alert.source == "onix", Alert.status == AlertStatus.OPEN))
    assert "1 produto(s) sem custo" in alert.title and "XYZ-9" in alert.detail
    page = logged_client.get("/produtos/custos")
    assert page.status_code == 200 and "XYZ-9" in page.text
    r = logged_client.post("/produtos/custos", data={"csrf_token": csrf_from(page.text), f"custo_{p.id}": "18,90"},
                           follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert db.scalar(select(ProductExtra).where(ProductExtra.product_id == p.id)).onix_cost_cents == 1890
    # próxima leitura: continua não achado, mas já tem custo → o aviso some
    run_onix_sync(get_sessionmaker(), client=OnixClient(BASE, pause=0, retry_wait=0))
    db.expire_all()
    assert db.scalar(select(Alert).where(Alert.source == "onix", Alert.status == AlertStatus.OPEN)) is None


def test_formatos_de_kit():
    from app.sync.onix_sync import kit_parts
    assert kit_parts("13914/2") == [("13914", 2)]
    assert kit_parts("13299(2)") == [("13299", 2)]
    assert kit_parts("2x1626") == [("1626", 2)]
    assert kit_parts("1x1626") == [("1626", 1)]
    assert kit_parts("1x1627/1x1626") == [("1627", 1), ("1626", 1)]
    assert kit_parts("2x1627/2x1626") == [("1627", 2), ("1626", 2)]
    assert kit_parts("040-BRT-01300") is None and kit_parts("AMARELO") is None and kit_parts("13914/1") is None


@respx.mock
def test_kit_de_dois_codigos_e_custo_digitado_vale_mais(db, onix_env):
    combo = Product(sku="1x1627/1x1626", name="Seta 1 lado de cada", cost_cents=0)
    manual = Product(sku="2x1626", name="Seta 2 lados direitos", cost_cents=0)
    db.add_all([combo, manual])
    db.flush()
    db.add(ProductExtra(product_id=manual.id, onix_cost_cents=5664, cost_manual=True, compatibility=[]))
    db.commit()
    _fake(respx, {"1627": dict(SEMI_KIT, custo_prod="10.00"), "1626": dict(SEMI_KIT, custo_prod="12.00")})
    run_onix_sync(get_sessionmaker(), client=OnixClient(BASE, pause=0, retry_wait=0))
    extras = {e.product_id: e for e in db.scalars(select(ProductExtra))}
    assert extras[combo.id].onix_cost_cents == 2200
    assert extras[manual.id].onix_cost_cents == 5664  # digitado: o cálculo do kit (24,00) não passa por cima


def test_planilha_com_sku_repetido_vale_para_todos(logged_client, db):
    a = Product(sku="AMARELO", name="Suporte celular amarelo", cost_cents=0)
    b = Product(sku="Amarelo ", name="Suporte mini amarelo", cost_cents=0)
    db.add_all([a, b])
    db.commit()
    page = logged_client.get("/produtos")
    r = logged_client.post("/produtos/planilha", data={"csrf_token": csrf_from(page.text)},
                           files={"arquivo": ("custos.csv", "sku;custo_onix\nAMARELO;15,96\n".encode(), "text/csv")},
                           follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    costs = {e.product_id: (e.onix_cost_cents, e.cost_manual) for e in db.scalars(select(ProductExtra))}
    assert costs[a.id] == (1596, True) and costs[b.id] == (1596, True)


def test_codigo_de_fabrica_sem_pontuacao_solta():
    # Códigos da Smartfox vinham do Onix como ".53200-DF0-AZ24" e ":53200-DF0-BZ01" (04/12/2026).
    from app.integrations.onix.mapping import clean_code, parse
    assert clean_code(".53200-DF0-AZ24") == "53200-DF0-AZ24"
    assert clean_code(":53200-DF0-BZ01") == "53200-DF0-BZ01"
    assert clean_code(" ;53200-DF0-PO01. ") == "53200-DF0-PO01"
    assert clean_code("ABC-12") == "ABC-12" and clean_code(":") is None and clean_code(None) is None
    assert parse({"cod_prod": "1", "codfab_prod": ".53200-DF0-CG07"}).factory_code == "53200-DF0-CG07"
