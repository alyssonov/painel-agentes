"""Imposto por estado: leitura do XML das notas (Olist), cálculo por estado e página."""

from datetime import timedelta

import httpx
import pytest
import respx
from sqlalchemy import select

from app.core.db import get_sessionmaker, utcnow
from app.integrations.olist.client import BASE_URL
from app.integrations.olist.nfe_xml import parse_taxes
from app.models import Invoice
from app.services import state_taxes as st
from app.services.store_settings import get_setting, set_setting
from app.sync.olist_taxes import sync_company_fiscal, sync_invoice_taxes
from tests import olist_fake
from tests.conftest import csrf_from
from tests.olist_helpers import connect_account, no_sleep_client_factory
from tests.test_phase4 import product, sale


def nfe(dest="BA", total="100.00", icms="7.00", difal="11.50", fcp="2.00", pis="1.00", cofins="4.60"):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00"><NFe><infNFe Id="NFe1" versao="4.00">
<emit><enderEmit><UF>SP</UF></enderEmit></emit><dest><enderDest><UF>{dest}</UF></enderDest></dest>
<total><ICMSTot><vICMS>{icms}</vICMS><vFCPUFDest>{fcp}</vFCPUFDest><vICMSUFDest>{difal}</vICMSUFDest>
<vPIS>{pis}</vPIS><vCOFINS>{cofins}</vCOFINS><vNF>{total}</vNF></ICMSTot></total></infNFe></NFe></nfeProc>"""


def test_le_os_impostos_do_xml():
    t = parse_taxes(nfe())
    assert t == {"total": 10000, "icms": 700, "difal": 1350, "pis_cofins": 560, "dest_uf": "BA", "emit_uf": "SP"}
    assert parse_taxes("") is None and parse_taxes("não é xml") is None and parse_taxes("<a>") is None
    # Entidades externas são recusadas (defusedxml): a nota é só ignorada.
    evil = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>'
    assert parse_taxes(evil) is None


def test_calculo_por_estado():
    cfg = st.TaxConfig(regime="real", origin="SP", pis_cofins=9.25)
    same = st.state_tax(cfg, "SP")
    assert same.interstate is None and same.icms == 18 and same.difal == 0
    ba = st.state_tax(cfg, "BA")  # Sudeste -> Nordeste: 7% + DIFAL (20,5 - 7)
    assert ba.interstate == 7 and ba.difal == pytest.approx(13.5) and ba.icms == pytest.approx(20.5)
    assert ba.pis_cofins == pytest.approx(9.25 * (1 - 0.205))
    rj = st.state_tax(cfg, "RJ")  # Sudeste -> Sudeste: 12% + DIFAL com FCP (20 + 2 - 12)
    assert rj.interstate == 12 and rj.difal == pytest.approx(10)
    # Origem fora do Sul/Sudeste: sempre 12%. Importado: 4%.
    assert st.interstate_rate("GO", "BA") == 12 and st.interstate_rate("SP", "BA", imported=True) == 4
    # Benefício (TARE): a parte do seu estado vira a carga do benefício; o DIFAL continua.
    tare = st.TaxConfig(regime="real", origin="GO", benefit=True, benefit_inter=3.0, benefit_intra=None, pis_cofins=0)
    sp = st.state_tax(tare, "SP")
    assert sp.origin_part == 3 and sp.benefit_applied and sp.difal == pytest.approx(6) and sp.total == pytest.approx(9)
    go = st.state_tax(tare, "GO")  # sem carga interna informada: alíquota cheia
    assert go.icms == 19 and not go.benefit_applied
    # Ajuste da tabela pela pessoa.
    tare.rates = {"SP": [20.0, 0.0]}
    assert st.state_tax(tare, "SP").difal == pytest.approx(8)


def test_simples_pela_faixa_do_anexo_i():
    assert st.simples_rate(10_000_000) == 4.0  # R$ 100 mil
    assert st.simples_rate(50_000_000) == pytest.approx((500_000 * 0.095 - 13_860) / 500_000 * 100)
    row = st.state_tax(st.TaxConfig(regime="simples", origin="SP", pis_cofins=0), "BA", simples=6.73)
    assert row.total == pytest.approx(6.73) and row.difal == 0


@respx.mock
def test_le_empresa_e_impostos_das_notas(db, olist_env):
    connect_account(db)
    olist_fake.install(respx.mock)
    respx.get(f"{BASE_URL}/info").mock(return_value=httpx.Response(200, json={
        **olist_fake.INFO, "enderecoEmpresa": {"uf": "go"}}))
    xml = respx.get(url__regex=r".*/notas/\d+/xml$").mock(side_effect=lambda r: httpx.Response(200, json={
        "xmlNfe": nfe() if "/7001/" in str(r.url) else "", "xmlCancelamento": None}))
    now = utcnow()
    for oid, code, days in (("7001", 6, 5), ("7002", 6, 1), ("7003", 6, 10), ("7004", 3, 5), ("7005", 6, 200)):
        db.add(Invoice(olist_id=oid, status_code=code, status_label="x", issued_at=now - timedelta(days=days),
                       total_cents=9000))
    db.commit()
    client = no_sleep_client_factory()()
    assert sync_company_fiscal(db, client, now) is True
    assert get_setting(db, "empresa_fiscal")["uf"] == "GO" and get_setting(db, "empresa_fiscal")["regime"] == "normal"
    assert sync_company_fiscal(db, client, now) is False  # uma vez por dia
    assert sync_invoice_taxes(db, client, now) == 1
    assert all(c.request.method == "GET" for c in xml.calls) and xml.call_count == 3  # canceladas/antigas fora
    by_id = {i.olist_id: i for i in db.scalars(select(Invoice))}
    a = by_id["7001"]
    assert (a.dest_uf, a.icms_cents, a.difal_cents, a.pis_cofins_cents, a.total_cents) == ("BA", 700, 1350, 560, 10000)
    # Nota recente sem XML: tenta de novo depois; antiga sem XML: marcada como lida, sem números.
    assert by_id["7002"].taxes_read_at is None and by_id["7003"].taxes_read_at is not None
    assert by_id["7003"].dest_uf is None


def test_media_ponderada_e_notas_reais(db):
    connect_account(db)
    set_setting(db, st.KEY, {"regime": "real", "origin": "SP", "pis_cofins": 0})
    p = product(db, "IMP-1", price=10000)
    for i, uf in enumerate(("SP", "SP", "SP", "BA")):
        sale(db, p, hours_ago=i + 1).state_uf = uf
    now = utcnow()
    for n in range(5):  # 5 notas para a Bahia: o número real passa a valer
        db.add(Invoice(olist_id=f"N{n}", status_code=6, status_label="x", issued_at=now - timedelta(days=1),
                       total_cents=10000, dest_uf="BA", icms_cents=700, difal_cents=1000, pis_cofins_cents=0,
                       taxes_read_at=now))
    db.commit()
    v = st.tax_view(db)
    ba = next(r for r in v.rows if r.uf == "BA")
    assert ba.share == pytest.approx(25) and ba.invoices == 5 and v.invoices_read == 5
    assert ba.real_total == pytest.approx(17) and ba.difal_gap == pytest.approx(10 - 13.5)
    assert v.average_table == pytest.approx(0.75 * 18 + 0.25 * 20.5)
    assert v.average == pytest.approx(0.75 * 18 + 0.25 * 17)
    # Sem estado de origem: não dá para saber o que é venda interna, nada de média.
    set_setting(db, st.KEY, {"regime": "real", "origin": ""})
    db.commit()
    assert st.tax_view(db).average is None


def test_pagina_salvar_e_usar(logged_client, db):
    connect_account(db)
    p = product(db, "IMP-2", price=10000)
    sale(db, p, hours_ago=1).state_uf = "BA"
    db.commit()
    page = logged_client.get("/precificacao/impostos")
    assert page.status_code == 200 and "Imposto por estado" in page.text and "Escolha o estado de onde sai" in page.text
    token = csrf_from(page.text)
    r = logged_client.post("/precificacao/impostos", data={
        "csrf_token": token, "regime": "real", "origem": "go", "beneficio": "1", "carga_inter": "3",
        "carga_intra": "", "pis_cofins": "0", "tabela": "1", "interna_BA": "20,5", "fcp_BA": "1"}, follow_redirects=False)
    assert r.status_code == 303
    cfg = st.load_config(db)
    assert (cfg.origin, cfg.benefit, cfg.benefit_inter, cfg.benefit_intra, cfg.pis_cofins) == ("GO", True, 3.0, None, 0.0)
    assert cfg.rates == {"BA": [20.5, 1.0]}
    r = logged_client.post("/precificacao/impostos/usar", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert get_setting(db, "tax_rate_pct") == pytest.approx(3 + (21.5 - 12))
    # Sem CSRF: recusado.
    assert logged_client.post("/precificacao/impostos/usar", data={}).status_code in (400, 403)


def test_simulacao_mostra_a_tabela(logged_client):
    html = logged_client.get("/precificacao/impostos").text
    assert "São Paulo" in html and "DIFAL" in html


def test_formulario_em_vendas_por_estado(logged_client, db):
    connect_account(db)
    set_setting(db, "empresa_fiscal", {"cnpj": "11.222.333/0001-44", "uf": "GO", "regime": "normal"})
    set_setting(db, st.KEY, {"regime": "real", "origin": "GO", "rates": {"BA": [21.0, 0.0]}})
    p = product(db, "IMP-3", price=10000)
    sale(db, p, hours_ago=1).state_uf = "BA"
    db.commit()
    page = logged_client.get("/margem/estados")
    assert "Imposto por estado" in page.text and "11.222.333/0001-44" in page.text and "imposto 9" not in page.text
    assert "· imposto " in page.text  # % de cada estado no ranking
    r = logged_client.post("/precificacao/impostos", data={
        "csrf_token": csrf_from(page.text), "voltar": "/margem/estados", "regime": "real", "origem": "GO",
        "cnpj": "99888777000166", "beneficio": "1", "carga_inter": "7,24", "carga_intra": "7,24", "pis_cofins": "0"},
        follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/margem/estados"
    cfg = st.load_config(db)
    assert cfg.cnpj == "99.888.777/0001-66" and cfg.benefit_inter == 7.24 and cfg.rates == {"BA": [21.0, 0.0]}
    # Endereço de volta fora da lista: vai para a página do imposto.
    r = logged_client.post("/precificacao/impostos/usar", data={
        "csrf_token": csrf_from(page.text), "voltar": "https://exemplo.com"}, follow_redirects=False)
    assert r.headers["location"] == "/precificacao/impostos"
    db.expire_all()
    assert get_setting(db, "tax_rate_pct") == pytest.approx(7.24 + (21 - 12))
    assert st.format_cnpj("123") == ""
