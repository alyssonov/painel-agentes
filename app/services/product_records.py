"""Ficha do produto no painel (Etapa 1 do plano de trocar o Olist, aprovada em 21/12/2026).

A ficha nasce da leitura do Olist (só leitura) e depois é editada aqui. O Olist não recebe
nada: cada leitura só atualiza a cópia `olist_data`, usada para mostrar o que está diferente.
"""

import re
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.catalog import Product
from app.models.product_record import ProductRecord

# Campos da ficha, na ordem da tela.
FIELDS: list[tuple[str, str]] = [
    ("name", "Nome"),
    ("unit", "Unidade"),
    ("gtin", "Código de barras (EAN)"),
    ("ncm", "NCM"),
    ("origin", "Origem"),
    ("category", "Categoria"),
    ("weight_net_g", "Peso líquido"),
    ("weight_gross_g", "Peso bruto"),
    ("width_mm", "Largura"),
    ("height_mm", "Altura"),
    ("length_mm", "Comprimento"),
    ("kit", "Composição do kit"),
    ("description", "Descrição"),
]
LABELS = dict(FIELDS)
WEIGHTS = ("weight_net_g", "weight_gross_g")
SIZES = ("width_mm", "height_mm", "length_mm")
# Sem isso não dá para emitir nota nem calcular frete (usado no filtro "Ficha incompleta").
REQUIRED = ("ncm", "origin", "weight_gross_g", "width_mm", "height_mm", "length_mm")

# Origem da mercadoria (tabela da Receita, a mesma do Olist).
ORIGINS = {
    "0": "0 · Nacional",
    "1": "1 · Estrangeira, importação direta",
    "2": "2 · Estrangeira, comprada no Brasil",
    "3": "3 · Nacional, mais de 40% importado",
    "4": "4 · Nacional, processo produtivo básico",
    "5": "5 · Nacional, até 40% importado",
    "6": "6 · Estrangeira direta, sem similar nacional",
    "7": "7 · Estrangeira no Brasil, sem similar nacional",
    "8": "8 · Nacional, mais de 70% importado",
}


# --- Mostrar -------------------------------------------------------------------------

def _decimal(value: float, places: int) -> str:
    text = f"{value:.{places}f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def kit_text(kit: list[dict[str, Any]] | None) -> str:
    """Kit como texto, uma peça por linha: "2 x 12901"."""
    return "\n".join(f"{_decimal(float(p['qty']), 3)} x {p['sku']}" for p in (kit or []))


def show(key: str, value: Any) -> str:
    """Valor pronto para a tela ("—" quando vazio)."""
    if value in (None, "", []):
        return "—"
    if key in WEIGHTS:
        return f"{_decimal(value / 1000, 3)} kg"
    if key in SIZES:
        return f"{_decimal(value / 10, 1)} cm"
    if key == "origin":
        return ORIGINS.get(str(value), str(value))
    if key == "kit":
        return " · ".join(kit_text(value).splitlines())
    return str(value)


def form_values(record: ProductRecord | None) -> dict[str, str]:
    """Valores do formulário (kg e cm com vírgula, kit uma peça por linha)."""
    out: dict[str, str] = {}
    for key, _label in FIELDS:
        value = getattr(record, key, None) if record else None
        if value in (None, "", []):
            out[key] = ""
        elif key in WEIGHTS:
            out[key] = _decimal(value / 1000, 3)
        elif key in SIZES:
            out[key] = _decimal(value / 10, 1)
        elif key == "kit":
            out[key] = kit_text(value)
        else:
            out[key] = str(value)
    return out


# --- Comparar com o Olist --------------------------------------------------------------

def _same(key: str, a: Any, b: Any) -> bool:
    if key == "kit":
        norm = lambda k: sorted((str(p.get("sku")), float(p.get("qty") or 0)) for p in (k or []))  # noqa: E731
        return norm(a) == norm(b)
    if isinstance(a, str) or isinstance(b, str):
        return (str(a or "").strip()) == (str(b or "").strip())
    return (a or None) == (b or None)


def differences(record: ProductRecord | None) -> list[dict[str, str]]:
    """Campos em que a ficha do painel e o Olist não batem (vazio se ainda não leu o Olist)."""
    if record is None or not record.olist_data:
        return []
    out = []
    for key, label in FIELDS:
        mine, theirs = getattr(record, key), record.olist_data.get(key)
        if not _same(key, mine, theirs):
            out.append({"key": key, "label": label, "panel": show(key, mine), "olist": show(key, theirs)})
    return out


def missing(record: ProductRecord | None) -> list[str]:
    """O que falta na ficha para emitir nota e calcular frete."""
    if record is None:
        return [LABELS[k] for k in REQUIRED]
    return [LABELS[k] for k in REQUIRED if getattr(record, k) in (None, "")]


def records_by_product(db: Session) -> dict[int, ProductRecord]:
    return {r.product_id: r for r in db.scalars(select(ProductRecord))}


# --- Importar do Olist -----------------------------------------------------------------

def _fill(record: ProductRecord, data: dict[str, Any]) -> None:
    for key, _label in FIELDS:
        value = data.get(key)
        setattr(record, key, list(value) if key == "kit" else value)


def apply_olist(db: Session, product: Product, data: dict[str, Any], now: datetime) -> ProductRecord:
    """Guarda o que o Olist tem hoje. Sem ficha ainda: cria a ficha com esses valores (importação).

    Com ficha: NÃO muda o que foi cadastrado no painel; só atualiza a cópia para comparar.
    """
    record = db.scalar(select(ProductRecord).where(ProductRecord.product_id == product.id))
    if record is None:
        record = ProductRecord(product_id=product.id, kit=[])
        _fill(record, data)
        record.imported_at = now
        db.add(record)
    record.olist_data = dict(data)
    record.olist_read_at = now
    return record


def copy_from_olist(record: ProductRecord, now: datetime) -> bool:
    """Põe na ficha tudo o que o Olist tem (botão "Usar o do Olist"). True se algo mudou."""
    if not record.olist_data:
        return False
    before = snapshot(record)
    _fill(record, record.olist_data)
    if snapshot(record) == before:
        return False
    record.edited_at = now
    return True


def snapshot(record: ProductRecord) -> dict[str, Any]:
    """Valores da ficha em texto, para o histórico (audit_log)."""
    return {LABELS[k]: show(k, getattr(record, k)) for k, _label in FIELDS}


# --- Ler o formulário -----------------------------------------------------------------

_NUMBER = re.compile(r"^\d+(?:[.,]\d+)?$")
_KIT_LINE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*[xX×*]\s*(\S+)\s*$")


def _parse_scaled(raw: str, factor: int) -> int | None:
    """"0,350" kg → 350 g; "12,5" cm → 125 mm. None = inválido. Vazio vira 0 (sem valor)."""
    raw = raw.strip().replace(" ", "")
    if not raw:
        return 0
    if not _NUMBER.match(raw):
        return None
    value = round(float(raw.replace(",", ".")) * factor)
    return value if value <= 100_000_000 else None


def gtin_ok(code: str) -> bool:
    """Código de barras válido (8, 12, 13 ou 14 dígitos, com o dígito verificador certo)."""
    if len(code) not in (8, 12, 13, 14) or not code.isdigit():
        return False
    digits = [int(c) for c in code]
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits[:-1])))
    return (10 - total % 10) % 10 == digits[-1]


def parse_kit(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Uma peça por linha: "2 x 12901". Devolve (peças, linhas que não entendeu)."""
    parts, bad = [], []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = _KIT_LINE.match(line)
        if not match:
            bad.append(line.strip()[:40])
            continue
        qty = float(match.group(1).replace(",", "."))
        if qty <= 0:
            bad.append(line.strip()[:40])
            continue
        parts.append({"sku": match.group(2)[:64], "qty": int(qty) if qty.is_integer() else qty})
    return parts, bad


def update_from_form(record: ProductRecord, form, now: datetime) -> list[str]:
    """Aplica o formulário na ficha. Devolve os erros (com erro, nada deve ser gravado)."""
    get = lambda k: str(form.get(k, "") or "").strip()  # noqa: E731
    errors: list[str] = []
    name = get("name")
    if not name:
        errors.append("O nome não pode ficar vazio.")
    record.name = name[:255] or record.name
    record.unit = get("unit").upper()[:10] or None
    record.category = get("category")[:255] or None
    record.description = get("description")[:10000] or None
    ncm = re.sub(r"\D", "", get("ncm"))
    if ncm and len(ncm) != 8:
        errors.append("NCM: são 8 números (ex.: 8714.10.00).")
    record.ncm = ncm or None
    gtin = re.sub(r"\D", "", get("gtin"))
    if gtin and not gtin_ok(gtin):
        errors.append("Código de barras: confira os números (8, 12, 13 ou 14, com o último dígito certo).")
    record.gtin = gtin or None
    origin = get("origin")
    if origin and origin not in ORIGINS:
        errors.append("Origem: escolha uma da lista.")
    record.origin = origin or None
    for keys, factor, unit in ((WEIGHTS, 1000, "kg, ex.: 0,350"), (SIZES, 10, "cm, ex.: 12,5")):
        for key in keys:
            value = _parse_scaled(get(key), factor)
            if value is None:
                errors.append(f"{LABELS[key]}: use um número em {unit}.")
            else:
                setattr(record, key, value or None)
    kit, bad = parse_kit(get("kit"))
    if bad:
        errors.append("Kit: não entendi " + "; ".join(bad[:3]) + ". Use uma peça por linha: 2 x SKU.")
    else:
        record.kit = kit
    if not errors:
        record.edited_at = now
    return errors
