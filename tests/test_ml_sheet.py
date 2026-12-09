"""Planilha do Mercado Livre: preço sobe ao ideal (abaixo da margem); acima só desce se pedir."""

import io
import re
import zipfile
from types import SimpleNamespace as NS

from app.core.db import utcnow
from app.models import AuditLog, Listing, Product
from app.models.enums import Channel
from app.services import ml_sheet as ms
from tests.conftest import csrf_from

COLS = "ABCDEFGHIJK"
NAMES = ["FAMILY_ID", "ITEM_ID", "PRODUCT_NUMBER", "VARIATION_ID", "SKU", "TITLE", "VARIATIONS", "QUANTITY",
         "PRICE", "SALE_PRICE", "CURRENCY_ID"]


def ml_xlsx(items: list[tuple]) -> bytes:
    """Imita a planilha "Alterar pelo Excel" do ML (08/12/2026): abas Ajuda/hidden/Anúncios, linha 1 com
    os nomes internos, 2–6 de títulos e instruções, anúncios da 7 em diante, preço numérico."""
    def cell(ref: str, v) -> str:
        if isinstance(v, float):
            return f'<c r="{ref}" s="111" t="n"><v>{v}</v></c>'
        return f'<c r="{ref}" s="109" t="inlineStr"><is><t>{v}</t></is></c>'

    rows = [NAMES, ["Anúncios"], ["Código do anúncio", "Preço"], [""], ["", "Obrigatório"], ["Instruções"]]
    rows += [["", item, "", "", sku, title, "-", 5.0, price, "-", "R$"] for item, sku, title, price in items]
    xml_rows = "".join(f'<row r="{n}">' + "".join(cell(f"{COLS[i]}{n}", v) for i, v in enumerate(values)) + "</row>"
                       for n, values in enumerate(rows, start=1))
    sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/'
             f'spreadsheetml/2006/main"><dimension ref="A1:K{len(rows)}"/><sheetData>{xml_rows}</sheetData></worksheet>')
    book = ('<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/'
            '2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
            '<sheet name="Ajuda" sheetId="1" r:id="rId4"/><sheet name="Anúncios" r:id="rId7" sheetId="4"/></sheets></workbook>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/'
            '2006/relationships"><Relationship Id="rId4" Target="worksheets/sheet1.xml" Type="w"/>'
            '<Relationship Id="rId7" Target="worksheets/sheet4.xml" Type="w"/></Relationships>')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("xl/workbook.xml", book)
        z.writestr("xl/_rels/workbook.xml.rels", rels)
        z.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"/>')
        z.writestr("xl/worksheets/sheet4.xml", sheet)
    return out.getvalue()


def _cells(xlsx: bytes) -> dict[str, str]:
    z = zipfile.ZipFile(io.BytesIO(xlsx))
    out = {}
    for ref, body in re.findall(r'<c r="([A-Z]+\d+)"[^>]*>(.*?)</c>', z.read("xl/worksheets/sheet4.xml").decode()):
        found = re.search(r"<t>(.*?)</t>|<v>(.*?)</v>", body)
        out[ref] = (found.group(1) or found.group(2)) if found else ""
    return out


def _fix(item: str, ideal: int | None):
    return NS(listing=NS(item_id=item, channel=Channel.ML), ideal_cents=ideal,
              margin_at=lambda p: round(p / 100, 1))


SHEET = ml_xlsx([
    ("MLB1", "S1", "Guidão", 39.2),      # abaixo → sobe para 45,90
    ("MLB2", "S2", "Capacete", 166.12),  # acima → só desce com a opção
    ("MLB3", "S3", "10x Vela", 199.9),   # cairia mais de 50% → fora (custo de 1 vela?)
    ("MLB4", "S4", "Capa chuva", 150.0),  # variações (2 linhas) → fora
    ("MLB4", "S4", "Capa chuva", 150.0),
    ("MLB5", "S5", "Seta", 66.99),       # sem custo → fora
    ("MLB6", "S6", "Pausado", 115.19),   # fora da Correção → fora
])
FIXES = [_fix("MLB1", 4590), _fix("MLB2", 13090), _fix("MLB3", 1890), _fix("MLB4", 9990), _fix("MLB5", None)]


def test_le_e_decide():
    rows, cols = ms.read_ml_sheet(SHEET)
    assert cols["PRICE"] == "I" and cols["ITEM_ID"] == "B" and len(rows) == 7
    assert (rows[0].row_number, rows[0].item_id, rows[0].price_cents) == (7, "MLB1", 3920)
    plan = ms.decide(rows, FIXES)
    kinds = {d.row.item_id: (d.kind, d.reason) for d in plan.decisions}
    assert kinds["MLB1"][0] == "sobe" and kinds["MLB2"] == ("fora", "Acima da margem (fica como está)")
    assert "variações" in kinds["MLB4"][1] and "Sem custo" in kinds["MLB5"][1] and "fora da Correção" in kinds["MLB6"][1]
    lower = {d.row.item_id: d for d in ms.decide(rows, FIXES, lower=True).decisions}
    assert lower["MLB2"].kind == "desce" and lower["MLB2"].new_cents == 13090
    assert lower["MLB3"].kind == "fora" and "50%" in lower["MLB3"].reason


def test_arquivo_so_com_o_que_muda():
    rows, _ = ms.read_ml_sheet(SHEET)
    out = ms.build_ml_sheet(SHEET, ms.decide(rows, FIXES, lower=True))
    cells = _cells(out)
    assert cells["B1"] == "ITEM_ID" and cells["A6"] == "Instruções"
    assert (cells["B7"], cells["I7"], cells["H7"]) == ("MLB1", "45.90", "5.0")  # estoque como veio
    assert (cells["B8"], cells["I8"]) == ("MLB2", "130.90")
    assert "B9" not in cells  # só as duas linhas que mudam
    assert "<dimension" not in zipfile.ZipFile(io.BytesIO(out)).read("xl/worksheets/sheet4.xml").decode()


def test_pagina_envia_e_baixa(logged_client, db):
    p = Product(sku="GUI", name="Guidão", cost_cents=4000)
    db.add(p)
    db.flush()
    db.add(Listing(channel=Channel.ML, external_id="MLB1", item_id="MLB1", title="Guidão", price_cents=3920,
                   status="active", product_id=p.id, synced_at=utcnow()))
    db.commit()
    page = logged_client.get("/precificacao/ml-planilha")
    assert "Planilha do ML" in page.text and 'name="acima"' in page.text
    r = logged_client.post("/precificacao/ml-planilha", data={"csrf_token": csrf_from(page.text)},
                           files={"arquivo": ("anuncios.xlsx", SHEET, "application/octet-stream")})
    assert r.status_code == 200 and "Preço sobe" in r.text and "Ficam como estão" in r.text
    link = re.search(r'href="(/precificacao/ml-planilha/[0-9a-f]{32})"', r.text).group(1)
    sheet = logged_client.get(link)
    assert sheet.status_code == 200 and _cells(sheet.content)["B7"] == "MLB1"
    assert db.query(AuditLog).filter_by(event="precificacao.planilha_ml").count() == 1
    assert 'action="' + link + '/propor"' in r.text
    sent = logged_client.post(link + "/propor", data={"csrf_token": csrf_from(page.text)}, follow_redirects=True)
    assert sent.status_code == 200 and "para aprovar" in sent.text
    assert db.query(AuditLog).filter_by(event="precificacao.planilha_ml_propor").count() == 1
    assert logged_client.get("/precificacao/ml-planilha/" + "0" * 32).status_code == 404
    bad = logged_client.post("/precificacao/ml-planilha", data={"csrf_token": csrf_from(page.text)},
                             files={"arquivo": ("x.xlsx", b"lixo", "application/octet-stream")}, follow_redirects=True)
    assert "Alterar pelo Excel" in bad.text


def test_taxa_estimada_nao_desce():
    rows, _ = ms.read_ml_sheet(SHEET)
    fixes = [_fix("MLB1", 4590), NS(listing=NS(item_id="MLB2", channel=Channel.ML), ideal_cents=13090,
                                    estimated_fee=True, margin_at=lambda p: 10.0)]
    plan = {d.row.item_id: d for d in ms.decide(rows, fixes, lower=True).decisions}
    assert plan["MLB1"].kind == "sobe"
    assert plan["MLB2"].kind == "mantem" and plan["MLB2"].new_cents == 16612 and "estimados" in plan["MLB2"].reason
    out = _cells(ms.build_ml_sheet(SHEET, ms.decide(rows, fixes, lower=True)))
    assert (out["B8"], out["I8"]) == ("MLB2", "166.12")  # vai com o preço de antes (desfaz a queda)


def test_libera_quedas_grandes_so_na_busca():
    rows, _ = ms.read_ml_sheet(SHEET)
    plan = {d.row.item_id: d for d in ms.decide(rows, FIXES, lower=True, big=True, query="vela").decisions}
    assert plan["MLB3"].kind == "desce" and plan["MLB3"].new_cents == 1890
    assert plan["MLB1"].kind == "fora" and plan["MLB1"].reason == "Fora da busca"


def test_preco_de_antes_para_desconto():
    rows, _ = ms.read_ml_sheet(SHEET)
    plan = {d.row.item_id: d for d in ms.decide(rows, FIXES, restore=True).decisions}
    assert plan["MLB1"].kind == "sobe"  # abaixo da margem: sobe, sem desconto
    assert plan["MLB2"].kind == "mantem" and plan["MLB2"].new_cents == 16612  # volta ao preço da planilha
    assert plan["MLB3"].kind == "mantem"  # sem trava de 50%: o preço não cai


def test_manda_direto_pelo_painel_cria_propostas(logged_client, db):
    from app.core.db import utcnow
    from app.models import Action, Listing
    from app.models.enums import ActionType, Channel
    from app.services.ml_sheet import propose_prices

    db.add(Listing(channel=Channel.ML, external_id="MLB50", item_id="MLB50", title="Kit", price_cents=14390,
                   status="active", synced_at=utcnow()))
    db.add(Listing(channel=Channel.ML, external_id="MLB51", item_id="MLB51", title="Igual", price_cents=5000,
                   status="active", synced_at=utcnow()))
    db.commit()
    assert propose_prices(db, {"MLB50": 20000, "MLB51": 5000, "MLB99": 1000}, actor="user:1") == (1, 1)
    db.commit()
    action = db.query(Action).filter(Action.type == ActionType.UPDATE_PRICE, Action.topic == "massa").one()
    assert action.topic == "massa" and action.payload["price_cents"] == 20000 and action.payload["old_cents"] == 14390
    # De novo: troca a proposta antiga, não duplica.
    propose_prices(db, {"MLB50": 20000}, actor="user:1")
    db.commit()
    assert db.query(Action).filter(Action.topic == "massa", Action.status == "aguardando").count() == 1
