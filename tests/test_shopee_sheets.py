"""Planilhas da Shopee: preço sobe (abaixo da margem) e desconto no preço recomendado (acima)."""

import io
import re
import zipfile
from types import SimpleNamespace as NS

from app.core.db import utcnow
from app.models import AuditLog, Listing, Product
from app.models.enums import Channel
from app.services import shopee_sheets as ss
from tests.conftest import csrf_from

HEAD = ["ID do Produto", "Nome do Produto", "Variante Identificador", "Nome", "SKU de referência", "SKU", "Preço",
        "GTIN (EAN)", "Estoque do Vendedor", "Motivo da Falha"]


def shopee_sales_xlsx(products: list[tuple]) -> bytes:
    """Imita o "Informações de vendas" da Shopee (08/12/2026): textos compartilhados, linhas 1–6 de
    controle/instrução, produtos a partir da 7 e o pane "bottom_left" que o openpyxl recusa."""
    strings: list[str] = []

    def s(text: str) -> int:
        strings.append(text)
        return len(strings) - 1

    rows = [["et_title_product_id"] + ["x"] * 9, ["sales_info", "abc"], HEAD, ["", "", "", "", "", "", "Obrigatório"],
            [""], ["", "", "", "", "", "", "Insira de 1.00 a 100000.00"]]
    rows += [[pid, name, vid, vname, "PAI", "SKU", price, "789", stock, ""] for pid, name, vid, vname, price, stock in products]
    xml_rows = []
    for n, values in enumerate(rows, start=1):
        cells = "".join(f'<c r="{"ABCDEFGHIJ"[i]}{n}" s="{i % 6}" t="s"><v>{s(str(v))}</v></c>' for i, v in enumerate(values))
        xml_rows.append(f'<row r="{n}">{cells}</row>')
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet '
             'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetViews><sheetView workbookViewId="0">'
             '<pane activePane="bottom_left" state="frozen" topLeftCell="A5" ySplit="4"></pane></sheetView></sheetViews>'
             f'<sheetData>{"".join(xml_rows)}</sheetData><sheetProtection sheet="true"></sheetProtection></worksheet>')
    shared = ('<?xml version="1.0" encoding="UTF-8"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              + "".join(f"<si><t>{t}</t></si>" for t in strings) + "</sst>")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)
        z.writestr("xl/sharedStrings.xml", shared)
        z.writestr("xl/workbook.xml", "<workbook/>")
    return out.getvalue()


def _cells(xlsx: bytes) -> dict[str, str]:
    """Valores por célula (lendo textos compartilhados e em linha)."""
    z = zipfile.ZipFile(io.BytesIO(xlsx))
    strings = re.findall(r"<si><t>(.*?)</t></si>", z.read("xl/sharedStrings.xml").decode()) \
        if "xl/sharedStrings.xml" in z.namelist() else []
    out = {}
    for ref, attrs, body in re.findall(r'<c r="([A-Z]+\d+)"([^>]*)>(.*?)</c>', z.read("xl/worksheets/sheet1.xml").decode()):
        inline = re.search(r"<t>(.*?)</t>", body)
        value = re.search(r"<v>(.*?)</v>", body)
        out[ref] = inline.group(1) if inline else (strings[int(value.group(1))] if 't="s"' in attrs else value.group(1))
    return out


def _fix(external: str, price: int, ideal: int | None, step: int | None = None, margin=10.0, done=False):
    return NS(listing=NS(external_id=external, channel=Channel.SHOPEE, id=hash(external) % 1000),
              current_cents=price, ideal_cents=ideal, margin_pct=margin,
              this_week=NS(price_cents=step) if step else None, done_this_week=[1] if done else [])


SHEET = shopee_sales_xlsx([
    ("100", "Guidão", "900", "", "50.00", "7"),           # sem variação, abaixo da margem → sobe
    ("200", "Lâmpada", "901", "2 unidades", "30.00", "3"),  # variação, acima da margem → desconto
    ("200", "Lâmpada", "902", "4 unidades", "40.00", "0"),  # sem custo → fora
    ("300", "Retrovisor", "903", "", "20.00", "1"),       # não está no painel → fora
])
FIXES = [_fix("100", 5000, 5590, step=5150), _fix("200-901", 3000, 2590), _fix("200-902", 4000, None, margin=None)]


def test_le_a_planilha_da_shopee():
    rows, cols = ss.read_sales_sheet(SHEET)
    assert cols["price"] == "G" and len(rows) == 4
    assert (rows[1].product_id, rows[1].variation_id, rows[1].variation_name, rows[1].price_cents) == ("200", "901", "2 unidades", 3000)
    assert rows[0].row_number == 7 and rows[0].stock == 7 and rows[2].stock == 0
    try:
        ss.read_sales_sheet(b"nao e xlsx")
        raise AssertionError("deveria recusar")
    except ss.SheetError as exc:
        assert "Informações de vendas" in str(exc)


def test_decide_sobe_desconta_e_deixa_de_fora():
    rows, _ = ss.read_sales_sheet(SHEET)
    plan = ss.decide(rows, FIXES)
    assert [(d.row.product_id, d.new_cents) for d in plan.prices] == [("100", 5150)]   # passo da semana, não o ideal
    assert [(d.row.variation_id, d.new_cents) for d in plan.discounts] == [("901", 2590)]
    assert round(plan.discounts[0].discount_pct) == 14
    reasons = dict(plan.skipped_by_reason())
    assert reasons == {"Produto sem custo (não dá para calcular)": 1,
                       "Anúncio não encontrado no painel (pausado ou ainda não lido)": 1}
    # Desconto máximo: 10% de R$ 30,00 → R$ 27,00, arredondado para R$ 27,90 (ainda acima do recomendado).
    capped = ss.decide(rows, FIXES, max_discount_pct=10)
    assert capped.discounts[0].new_cents == 2790
    # Preço diferente do lido pelo painel, ou já subiu nesta semana: fica de fora.
    other = ss.decide(rows, [_fix("100", 4900, 5590, step=5050), _fix("200-901", 3000, 2590)])
    assert other.prices == [] and "diferente do lido" in other.skipped[0].reason
    # ...mas direto ao ideal e desconto usam o preço da planilha (o painel relê a cada 6 h).
    stale = [_fix("100", 4900, 5590, step=5050), _fix("200-901", 2900, 2590)]
    assert [d.new_cents for d in ss.decide(rows, stale, direct=True).prices] == [5590]
    assert [d.new_cents for d in ss.decide(rows, stale).discounts] == [2590]
    direct = ss.decide(rows, FIXES, direct=True)  # sem a regra dos 3%: direto ao ideal
    assert [(d.row.product_id, d.new_cents) for d in direct.prices] == [("100", 5590)]
    assert ss.decide(rows, [_fix("100", 5000, 5590, done=True)], direct=True).prices[0].new_cents == 5590
    sold_out = ss.decide(rows, [_fix("200-902", 4000, 3590)])  # estoque 0 na planilha: sem desconto
    assert sold_out.discounts == [] and "Sem estoque" in sold_out.skipped[2].reason
    done = ss.decide(rows, [_fix("100", 5000, 5590, done=True)])
    assert done.prices == [] and "Já subiu esta semana" in done.skipped[0].reason


def test_planilha_de_precos_so_com_as_linhas_que_mudam():
    rows, _ = ss.read_sales_sheet(SHEET)
    out = ss.build_price_sheet(SHEET, ss.decide(rows, FIXES))
    cells = _cells(out)
    assert cells["C3"] == "Variante Identificador" and cells["G6"].startswith("Insira")  # cabeçalho intacto
    assert (cells["A7"], cells["G7"], cells["I7"]) == ("100", "51.50", "7")  # preço novo, estoque como veio
    assert "A8" not in cells  # só a linha que muda
    xml = zipfile.ZipFile(io.BytesIO(out)).read("xl/worksheets/sheet1.xml").decode()
    assert 'activePane="bottom_left"' in xml and "<sheetProtection" in xml  # o resto do arquivo igual


def test_planilha_de_descontos_no_modelo_da_shopee():
    rows, _ = ss.read_sales_sheet(SHEET)
    plan = ss.decide(rows, FIXES)
    cells = _cells(ss.build_discount_sheet(plan))
    assert [cells[f"{c}1"] for c in "ABCDEFGHI"] == ss.DISCOUNT_HEADER
    assert (cells["A2"], cells["D2"], cells["E2"], cells["G2"], cells["H2"]) == ("200", "901", "2 unidades", "30.0", "25.9")
    no_variation = ss.decide(rows, [_fix("100", 5000, 4490)])
    assert _cells(ss.build_discount_sheet(no_variation))["D2"] == "900"  # sem variação: o ID da planilha (não 0)


def test_pagina_envia_e_baixa(logged_client, db):
    p = Product(sku="GUI", name="Guidão", cost_cents=4000)
    db.add(p)
    db.flush()
    db.add(Listing(channel=Channel.SHOPEE, external_id="100", item_id="100", title="Guidão", price_cents=5000,
                   status="active", product_id=p.id, synced_at=utcnow()))
    db.commit()
    page = logged_client.get("/precificacao/shopee-planilhas")
    assert "Planilhas da Shopee" in page.text and 'name="desconto_max"' in page.text
    r = logged_client.post("/precificacao/shopee-planilhas", data={"csrf_token": csrf_from(page.text)},
                           files={"arquivo": ("vendas.xlsx", SHEET, "application/octet-stream")})
    assert r.status_code == 200 and "Preço sobe" in r.text and "Ficam de fora" in r.text
    link = re.search(r'href="(/precificacao/shopee-planilhas/[0-9a-f]{32}/precos)"', r.text).group(1)
    sheet = logged_client.get(link)
    assert sheet.status_code == 200 and _cells(sheet.content)["A7"] == "100"
    assert db.query(AuditLog).filter_by(event="precificacao.planilhas_shopee").count() == 1
    assert logged_client.get(link.replace("precos", "desconto-9")).status_code == 404
    bad = logged_client.post("/precificacao/shopee-planilhas", data={"csrf_token": csrf_from(page.text)},
                             files={"arquivo": ("x.xlsx", b"lixo", "application/octet-stream")}, follow_redirects=True)
    assert "Informações de vendas" in bad.text


def _discount_xlsx(rows: list[tuple]) -> bytes:
    """Imita o "Baixar informações do produto" da promoção (mesmas colunas do modelo de desconto)."""
    plan = ss.Plan([ss.Decision(ss.SheetRow(0, pid, vid, "x", "", "", "", 100), "desconto", cents)
                    for pid, vid, cents in rows])
    return ss.build_discount_sheet(plan)


def test_conferir_margens_no_preco_final():
    rows, _ = ss.read_sales_sheet(SHEET)
    discounts = ss.read_discount_sheet(_discount_xlsx([("200", "901", 2590)]))
    assert discounts == {("200", "901"): 2590}
    fixes = [NS(listing=NS(external_id="100", channel=Channel.SHOPEE), margin_at=lambda p: p / 1000),
             NS(listing=NS(external_id="200-901", channel=Channel.SHOPEE), margin_at=lambda p: p / 100 - 20),
             NS(listing=NS(external_id="200-902", channel=Channel.SHOPEE), margin_at=lambda p: None)]
    checks = ss.check_margins(rows, discounts, fixes)
    by_id = {(c.row.product_id, c.row.variation_id): c for c in checks}
    assert by_id[("200", "901")].final_cents == 2590 and round(by_id[("200", "901")].margin_pct, 2) == 5.9  # com desconto
    assert by_id[("100", "900")].margin_pct == 5.0                                                 # preço normal
    assert by_id[("200", "902")].reason == "Produto sem custo" and by_id[("300", "903")].reason.startswith("Anúncio")
    assert [round(c.margin_pct, 2) for c in checks[:2]] == [5.0, 5.9] and checks[-1].margin_pct is None    # menor primeiro
    try:
        ss.read_discount_sheet(SHEET)
        raise AssertionError("deveria recusar")
    except ss.SheetError as exc:
        assert "Preço de desconto" in str(exc)


def test_pagina_conferir_margens(logged_client, db):
    p = Product(sku="GUI", name="Guidão", cost_cents=4000)
    db.add(p)
    db.flush()
    db.add(Listing(channel=Channel.SHOPEE, external_id="100", item_id="100", title="Guidão", price_cents=5000,
                   status="active", product_id=p.id, synced_at=utcnow()))
    db.commit()
    page = logged_client.get("/precificacao/shopee-planilhas")
    assert "Conferir margens" in page.text
    r = logged_client.post("/precificacao/shopee-planilhas/conferir", data={"csrf_token": csrf_from(page.text)},
                           files={"vendas": ("vendas.xlsx", SHEET, "application/octet-stream"),
                                  "desconto": ("promo.xlsx", _discount_xlsx([("100", "900", 4590)]), "application/octet-stream")})
    assert r.status_code == 200 and "Margem de cada produto" in r.text and "· abaixo" in r.text  # custo alto: abaixo
    assert "R$ 45,90" in r.text
    assert db.query(AuditLog).filter_by(event="precificacao.margens_shopee_conferidas").count() == 1
    only_sales = logged_client.post("/precificacao/shopee-planilhas/conferir", data={"csrf_token": csrf_from(page.text)},
                                    files={"vendas": ("vendas.xlsx", SHEET, "application/octet-stream")})
    assert only_sales.status_code == 200 and "Margem de cada produto" in only_sales.text
