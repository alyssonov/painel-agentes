"""Leitura dos totais de impostos do XML da NF-e (leiaute nacional 4.00). Só leitura.

Campos do grupo total/ICMSTot (Manual de Orientação do Contribuinte da NF-e, leiaute 4.00):
  vNF (total da nota), vICMS (ICMS próprio), vICMSUFDest (DIFAL do estado de destino),
  vFCPUFDest (fundo de pobreza do destino), vPIS, vCOFINS. Estado: emit/enderEmit/UF e
  dest/enderDest/UF. O XML vem do Olist e é lido com defusedxml (sem entidades externas).
"""

from defusedxml import ElementTree

NS = "{http://www.portalfiscal.inf.br/nfe}"


def _cents(node, tag: str) -> int:
    el = node.find(f"{NS}{tag}") if node is not None else None
    try:
        return round(float(el.text) * 100) if el is not None and el.text else 0
    except ValueError:
        return 0


def parse_taxes(xml: str) -> dict | None:
    """{"total", "icms", "difal", "pis_cofins" (centavos), "dest_uf", "emit_uf"} ou None se não der para ler."""
    if not xml or "<" not in xml:
        return None
    try:
        root = ElementTree.fromstring(xml.strip().encode("utf-8"))
    except Exception:  # noqa: BLE001 - XML quebrado ou suspeito: só ignora esta nota
        return None
    inf = root.find(f".//{NS}infNFe")
    if inf is None:
        return None
    tot = inf.find(f"{NS}total/{NS}ICMSTot")
    if tot is None:
        return None
    dest = inf.find(f"{NS}dest/{NS}enderDest/{NS}UF")
    emit = inf.find(f"{NS}emit/{NS}enderEmit/{NS}UF")
    return {
        "total": _cents(tot, "vNF"),
        "icms": _cents(tot, "vICMS"),
        "difal": _cents(tot, "vICMSUFDest") + _cents(tot, "vFCPUFDest"),
        "pis_cofins": _cents(tot, "vPIS") + _cents(tot, "vCOFINS"),
        "dest_uf": (dest.text or "").strip().upper()[:2] if dest is not None else None,
        "emit_uf": (emit.text or "").strip().upper()[:2] if emit is not None else None,
    }
