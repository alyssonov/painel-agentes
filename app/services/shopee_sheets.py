"""Planilhas da Shopee preenchidas com os preços do Gerente do Ano (Correção de preço).

A pessoa baixa na Shopee a planilha "Informações de vendas" (Meus Produtos → Editar em Massa) e
envia aqui. O painel devolve dois arquivos para ela mesma enviar na Shopee:

1. **Preços** (o mesmo modelo de "Informações de vendas", só com as linhas que mudam): anúncios
   ABAIXO da margem desejada sobem para o passo desta semana do plano (no máximo 3% por semana;
   sem venda em 30 dias, direto ao ideal) — ou direto ao preço ideal, se a pessoa marcar a opção — sem desconto, porque inventar um "preço cheio" só
   para dar desconto é propaganda enganosa (CDC art. 37) e a Shopee barra.
2. **Descontos** (modelo de "Editar Descontos em Massa" da promoção): anúncios ACIMA da margem
   entram com o preço de desconto = preço recomendado (o da margem desejada), opcionalmente
   limitado a um desconto máximo em %. Até 1.000 produtos por arquivo (limite da Shopee).

Nada é enviado à Shopee e nenhum preço muda aqui: o painel só preenche o arquivo. O estoque não é
tocado (a coluna fica como veio da Shopee — por isso a planilha de preços só leva as linhas que
mudam e deve ser enviada logo depois de baixada).

Formato conferido nos arquivos baixados pelo dono em 08/12/2026: "Informações de vendas" tem as
linhas 1–2 de controle, a 3 com os nomes ("ID do Produto", "Variante Identificador", "Preço"...),
4–6 de instruções e os produtos a partir da 7, tudo como texto (preço "32.90"). O modelo de
desconto tem uma linha só de cabeçalho com 9 colunas (DISCOUNT_HEADER). O arquivo da Shopee tem
um XML que o openpyxl recusa (activePane="bottom_left"), então lemos e reescrevemos o XML direto,
mexendo só nas linhas de produto e na célula do preço.
"""

import io
import math
import re
import zipfile
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from defusedxml import ElementTree

from app.services.pricing_calc import round_up_price

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
MAX_UPLOAD = 10_000_000          # a Shopee aceita até 5 MB; folga para não recusar à toa
MAX_PART = 30_000_000            # descompactado (proteção contra arquivo "bomba")
DISCOUNT_LIMIT = 1000            # produtos por planilha de desconto (limite da Shopee)
DISCOUNT_HEADER = ["ID do produto", "Nome do Produto. (Opcional)", "Nº de Ref. Parent SKU. (Opcional)",
                   "ID de variação", "Variação de nome. (Opcional)", "Nº de Ref. SKU. (Opcional)",
                   "Preço original (opcional)", "Preço de desconto", "Limite de compra (Opcional)"]
# Nomes da linha 3 do modelo "Informações de vendas" → campo.
COLUMNS = {"ID do Produto": "product_id", "Nome do Produto": "name", "Variante Identificador": "variation_id",
           "Nome": "variation_name", "SKU de referência": "parent_sku", "SKU": "sku", "Preço": "price",
           "Estoque do Vendedor": "stock"}


class SheetError(ValueError):
    """Arquivo que não é a planilha "Informações de vendas" da Shopee (mensagem para a pessoa)."""


@dataclass
class SheetRow:
    row_number: int
    product_id: str
    variation_id: str
    name: str
    variation_name: str
    parent_sku: str
    sku: str
    price_cents: int | None
    stock: int | None = None  # "Estoque do Vendedor" na hora do download (None = não veio)


@dataclass
class Decision:
    row: SheetRow
    kind: str                 # "preco", "desconto" ou "fora"
    new_cents: int | None = None
    reason: str = ""
    listing_id: int | None = None

    @property
    def discount_pct(self) -> float | None:
        if self.kind != "desconto" or not self.row.price_cents or not self.new_cents:
            return None
        return (1 - self.new_cents / self.row.price_cents) * 100


@dataclass
class Plan:
    decisions: list[Decision] = field(default_factory=list)

    @property
    def prices(self) -> list[Decision]:
        return [d for d in self.decisions if d.kind == "preco"]

    @property
    def discounts(self) -> list[Decision]:
        return [d for d in self.decisions if d.kind == "desconto"]

    @property
    def skipped(self) -> list[Decision]:
        return [d for d in self.decisions if d.kind == "fora"]

    @property
    def discount_parts(self) -> int:
        return math.ceil(len(self.discounts) / DISCOUNT_LIMIT)

    def skipped_by_reason(self) -> list[tuple[str, int]]:
        counts: dict[str, int] = {}
        for d in self.skipped:
            counts[d.reason] = counts.get(d.reason, 0) + 1
        return sorted(counts.items(), key=lambda kv: -kv[1])


# ---------------------------------------------------------------- leitura


def _read_part(z: zipfile.ZipFile, name: str) -> bytes:
    info = z.getinfo(name)
    if info.file_size > MAX_PART:
        raise SheetError("Arquivo grande demais.")
    return z.read(name)


SALES_HELP = "Baixe de novo em Meus Produtos → Editar em Massa → Informações de vendas."
DISCOUNT_HELP = ("Baixe de novo em Central de Marketing → Desconto → a promoção → Editar Descontos em Massa → "
                 "Baixar informações do produto.")


def _open(raw: bytes, help_text: str = SALES_HELP) -> zipfile.ZipFile:
    if len(raw) > MAX_UPLOAD:
        raise SheetError("Arquivo grande demais (a Shopee gera planilhas de até 5 MB).")
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
        z.getinfo("xl/worksheets/sheet1.xml")
    except (zipfile.BadZipFile, KeyError):
        raise SheetError(f"Não parece a planilha .xlsx da Shopee. {help_text}") from None
    return z


def _shared_strings(z: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    root = ElementTree.fromstring(_read_part(z, "xl/sharedStrings.xml"))
    return ["".join(t.text or "" for t in si.iter(f"{NS}t")) for si in root.findall(f"{NS}si")]


def _cell_value(cell, strings: list[str]) -> str:
    kind = cell.get("t")
    if kind == "inlineStr":
        return "".join(t.text or "" for t in cell.iter(f"{NS}t"))
    v = cell.find(f"{NS}v")
    if v is None or v.text is None:
        return ""
    if kind == "s":
        idx = int(v.text)
        return strings[idx] if 0 <= idx < len(strings) else ""
    return v.text


def _col(ref: str) -> str:
    return re.match(r"[A-Z]+", ref).group(0)


def _parse_price(text: str) -> int | None:
    text = (text or "").strip().replace(",", ".")
    try:
        value = float(text)
    except ValueError:
        return None
    return round(value * 100) if value > 0 else None


def read_sales_sheet(raw: bytes) -> tuple[list[SheetRow], dict[str, str]]:
    """Lê os produtos da planilha "Informações de vendas". Devolve as linhas e as colunas achadas."""
    z = _open(raw)
    strings = _shared_strings(z)
    root = ElementTree.fromstring(_read_part(z, "xl/worksheets/sheet1.xml"))
    data = root.find(f"{NS}sheetData")
    columns: dict[str, str] = {}
    rows: list[SheetRow] = []
    for row in data.findall(f"{NS}row") if data is not None else []:
        values = {_col(c.get("r", "A")): _cell_value(c, strings).strip() for c in row.findall(f"{NS}c")}
        if not columns:
            found = {COLUMNS[v]: col for col, v in values.items() if v in COLUMNS}
            if {"product_id", "variation_id", "price"} <= set(found):
                columns = found
            continue
        pid = values.get(columns["product_id"], "")
        if not pid.isdigit():
            continue  # linhas de instrução
        get = lambda key: values.get(columns.get(key, ""), "")  # noqa: E731
        rows.append(SheetRow(int(row.get("r")), pid, get("variation_id"), get("name"), get("variation_name"),
                             get("parent_sku"), get("sku"), _parse_price(get("price")),
                             int(get("stock")) if get("stock").isdigit() else None))
    if not columns:
        raise SheetError("Não achei as colunas \"ID do Produto\", \"Variante Identificador\" e \"Preço\". Use o "
                         "modelo \"Informações de vendas\" de Meus Produtos → Editar em Massa.")
    return rows, columns


def read_discount_sheet(raw: bytes) -> dict[tuple[str, str], int]:
    """Preços de desconto da promoção ("Baixar informações do produto"): (produto, variação) → centavos.

    Acha o cabeçalho pelos nomes ("ID do produto", "ID de variação", "Preço de desconto"), em qualquer
    linha; linhas sem preço de desconto ficam de fora.
    """
    z = _open(raw, DISCOUNT_HELP)
    strings = _shared_strings(z)
    root = ElementTree.fromstring(_read_part(z, "xl/worksheets/sheet1.xml"))
    data = root.find(f"{NS}sheetData")
    cols: dict[str, str] = {}
    prices: dict[tuple[str, str], int] = {}
    for row in data.findall(f"{NS}row") if data is not None else []:
        values = {_col(c.get("r", "A")): _cell_value(c, strings).strip() for c in row.findall(f"{NS}c")}
        if not cols:
            names = {v.lower(): col for col, v in values.items()}
            pid = names.get("id do produto")
            vid = next((col for name, col in names.items() if name.startswith("id de variação")), None)
            price = next((col for name, col in names.items() if name.startswith("preço de desconto")), None)
            if pid and vid and price:
                cols = {"pid": pid, "vid": vid, "price": price}
            continue
        product = values.get(cols["pid"], "")
        cents = _parse_price(values.get(cols["price"], ""))
        if product.isdigit() and cents:
            prices[(product, values.get(cols["vid"], "") or "0")] = cents
    if not cols:
        raise SheetError(f"Não achei as colunas \"ID do produto\", \"ID de variação\" e \"Preço de desconto\". {DISCOUNT_HELP}")
    return prices


# ---------------------------------------------------------------- regra


def decide(sheet_rows: list[SheetRow], fix_rows: list, *, max_discount_pct: float | None = None,
           ending_90: bool = True, direct: bool = False) -> Plan:
    """Para cada linha da planilha: sobe o preço (abaixo da margem), dá desconto (acima) ou fica fora.

    fix_rows: linhas da Correção de preço (``price_fix.build``) — só as da Shopee são usadas.
    direct: sobe direto ao preço ideal, sem a regra dos 3% por semana (escolha da pessoa nesta tela —
    pedido do dono em 08/12/2026; a Correção de preço continua com os 3%).
    """
    from app.models.enums import Channel

    by_external = {r.listing.external_id: r for r in fix_rows if r.listing.channel == Channel.SHOPEE}
    plan = Plan()
    for s in sheet_rows:
        fix = by_external.get(f"{s.product_id}-{s.variation_id}") or by_external.get(s.product_id)
        d = Decision(s, "fora", listing_id=fix.listing.id if fix else None)
        plan.decisions.append(d)
        if fix is None:
            d.reason = "Anúncio não encontrado no painel (pausado ou ainda não lido)"
        elif not s.price_cents:
            d.reason = "Sem preço na planilha"
        elif fix.margin_pct is None:
            d.reason = "Produto sem custo (não dá para calcular)"
        elif not fix.ideal_cents:
            d.reason = "Sem preço recomendado (taxas altas demais para a margem)"
        elif fix.ideal_cents > s.price_cents and direct:
            # O preço ideal não depende do preço atual: vale o da planilha (acabou de sair da Shopee),
            # mesmo que o painel ainda não tenha relido os anúncios (leitura a cada 6 h).
            d.kind, d.new_cents = "preco", fix.ideal_cents
        elif fix.ideal_cents > s.price_cents and abs(fix.current_cents - s.price_cents) > 1:
            # Os 3% por semana partem do preço que o painel conhece: aqui precisa estar igual.
            d.reason = "Preço na Shopee diferente do lido pelo painel (espere a próxima leitura)"
        elif fix.ideal_cents > s.price_cents:
            step = fix.this_week
            if step and step.price_cents > s.price_cents:
                d.kind, d.new_cents = "preco", step.price_cents
            elif fix.done_this_week:
                d.reason = "Já subiu esta semana (o próximo passo é na semana que vem)"
            else:
                d.reason = "Próximo passo de preço só na semana que vem"
        elif fix.ideal_cents < s.price_cents and s.stock == 0:
            # A Shopee recusa desconto em produto esgotado ("Esgotado" no relatório, 08/12/2026).
            d.reason = "Sem estoque na Shopee (a Shopee não aceita desconto em produto esgotado)"
        elif fix.ideal_cents < s.price_cents:
            new = fix.ideal_cents
            if max_discount_pct:
                floor = round_up_price(math.ceil(s.price_cents * (1 - max_discount_pct / 100)), ending_90)
                new = max(new, floor)
            if new >= s.price_cents:
                d.reason = "Desconto pequeno demais"
            else:
                d.kind, d.new_cents = "desconto", new
        else:
            d.reason = "Já está no preço recomendado"
    return plan


@dataclass
class MarginCheck:
    row: SheetRow
    price_cents: int | None           # preço normal na Shopee (planilha de vendas)
    discount_cents: int | None        # preço com desconto na promoção (se estiver nela)
    margin_pct: float | None          # margem no preço final (com desconto, quando tiver)
    reason: str = ""                  # por que não deu para calcular

    @property
    def final_cents(self) -> int | None:
        return self.discount_cents or self.price_cents


def check_margins(sheet_rows: list[SheetRow], discounts: dict[tuple[str, str], int], fix_rows: list,
                  ) -> list[MarginCheck]:
    """Margem de cada produto no preço que o cliente paga hoje (desconto, quando houver), com a mesma
    conta da Correção de preço (custo, taxa da Shopee na faixa do preço, imposto, outros e publicidade).
    Ordem: menor margem primeiro; sem cálculo no fim."""
    from app.models.enums import Channel

    by_external = {r.listing.external_id: r for r in fix_rows if r.listing.channel == Channel.SHOPEE}
    out = []
    for s in sheet_rows:
        fix = by_external.get(f"{s.product_id}-{s.variation_id}") or by_external.get(s.product_id)
        disc = discounts.get((s.product_id, s.variation_id)) or discounts.get((s.product_id, "0"))
        item = MarginCheck(s, s.price_cents, disc, None)
        final = item.final_cents
        if fix is None:
            item.reason = "Anúncio não encontrado no painel"
        elif not final:
            item.reason = "Sem preço na planilha"
        elif fix.margin_at(final) is None:
            item.reason = "Produto sem custo"
        else:
            item.margin_pct = fix.margin_at(final)
        out.append(item)
    out.sort(key=lambda c: (c.margin_pct is None, c.margin_pct if c.margin_pct is not None else 0))
    return out


# ---------------------------------------------------------------- escrita


def _money(cents: int) -> str:
    return f"{cents / 100:.2f}"


ROW_RE = re.compile(r"<row\b[^>]*?/>|<row\b[^>]*>.*?</row>", re.S)


def build_price_sheet(raw: bytes, plan: Plan) -> bytes:
    """O mesmo arquivo da Shopee, só com as linhas cujo preço muda (o resto do arquivo fica igual)."""
    z = _open(raw)
    _rows, columns = read_sales_sheet(raw)
    price_col = columns["price"]
    xml = _read_part(z, "xl/worksheets/sheet1.xml").decode("utf-8")
    changes = {d.row.row_number: d.new_cents for d in plan.prices}
    first_data = min((d.row.row_number for d in plan.decisions), default=10**9)
    kept: list[str] = []
    number = 0
    for match in ROW_RE.finditer(xml):
        block = match.group(0)
        old = int(re.search(r'\br="(\d+)"', block).group(1))
        if old < first_data:  # controle, nomes e instruções: ficam como vieram
            kept.append(block)
            number = old
        elif old in changes:
            number += 1
            kept.append(_price_row(block, old, number, price_col, changes[old]))
    start = xml.index(">", xml.index("<sheetData")) + 1
    end = xml.index("</sheetData>")
    xml = xml[:start] + "".join(kept) + xml[end:]
    return _rezip(z, {"xl/worksheets/sheet1.xml": xml.encode("utf-8")})


def _price_row(block: str, old: int, new: int, price_col: str, cents: int) -> str:
    """Renumera a linha (old → new) e troca a célula do preço pelo valor novo, mantendo o estilo."""
    block = re.sub(r'(<row\b[^>]*?\br=")\d+(")', rf"\g<1>{new}\2", block, count=1)
    block = re.sub(rf'(<c\b[^>]*?\br="[A-Z]+){old}(")', rf"\g<1>{new}\2", block)
    ref = f"{price_col}{new}"
    found = re.search(rf'<c\b(?P<attrs>[^>]*?\br="{ref}"[^>]*?)(?:/>|>.*?</c>)', block, re.S)
    style = re.search(r'\bs="(\d+)"', found.group("attrs")) if found else None
    style_attr = f' s="{style.group(1)}"' if style else ""
    cell = f'<c r="{ref}"{style_attr} t="inlineStr"><is><t>{_money(cents)}</t></is></c>'
    if found:
        return block[:found.start()] + cell + block[found.end():]
    return block.replace("</row>", cell + "</row>")  # célula ausente (não acontece no modelo)


def _rezip(z: zipfile.ZipFile, replace: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for info in z.infolist():
            data = replace.get(info.filename)
            new.writestr(info, data if data is not None else _read_part(z, info.filename))
    return out.getvalue()


def _cell(ref: str, value) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"><v>{value}</v></c>'
    return f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'


def build_discount_sheet(plan: Plan, part: int = 1) -> bytes:
    """Planilha no modelo "Editar Descontos em Massa" (até 1.000 produtos por parte).

    ID de variação: sempre o "Variante Identificador" da planilha de vendas — a Shopee dá um a todo
    produto, mesmo sem variação. (Com "0" nos sem variação, a Shopee só aceitou os com variação —
    relato do dono em 08/12/2026.)
    """
    items = plan.discounts[(part - 1) * DISCOUNT_LIMIT: part * DISCOUNT_LIMIT]
    rows = [[d.row.product_id, d.row.name, d.row.parent_sku, d.row.variation_id, d.row.variation_name, d.row.sku,
             float(_money(d.row.price_cents)), float(_money(d.new_cents)), None] for d in items]
    return simple_xlsx(DISCOUNT_HEADER, rows)


def simple_xlsx(header: list[str], rows: list[list]) -> bytes:
    """Planilha .xlsx mínima (uma aba, textos e números, sem estilos) — abre no Excel e no LibreOffice."""
    letters = [chr(65 + i) for i in range(len(header))]
    lines = ["<row r=\"1\">" + "".join(_cell(f"{letters[i]}1", h) for i, h in enumerate(header)) + "</row>"]
    for n, values in enumerate(rows, start=2):
        lines.append(f'<row r="{n}">' + "".join(_cell(f"{letters[i]}{n}", v) for i, v in enumerate(values)) + "</row>")
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             f'<dimension ref="A1:{letters[-1]}{len(rows) + 1}"/><sheetData>{"".join(lines)}</sheetData></worksheet>')
    parts = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>',
        "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet 1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '</Relationships>',
        "xl/worksheets/sheet1.xml": sheet,
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, text)
    return out.getvalue()
