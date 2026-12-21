"""Ficha do produto no painel (Etapa 1 do plano de trocar o Olist, 21/12/2026)."""

from sqlalchemy import select

from app.core.db import utcnow
from app.integrations.olist.mapping import product_record_fields
from app.models import AuditLog, Product
from app.models.product_record import ProductRecord
from app.services.product_records import apply_olist, differences, gtin_ok, missing, parse_kit, update_from_form
from app.services.products import list_products
from app.sync.olist_sync import sync_brands
from tests.conftest import csrf_from

DETAIL = {
    "descricao": "Kit relação CG 160", "unidade": "KIT", "ncm": "8714.10.00", "gtin": "7891234567895",
    "origem": "0", "categoria": {"nome": "Transmissão", "caminhoCompleto": "Motos > Transmissão"},
    "dimensoes": {"largura": 20, "altura": 8.5, "comprimento": 30, "pesoLiquido": 1.2, "pesoBruto": 1.35},
    "kit": [{"produto": {"id": 1, "sku": "COROA-43"}, "quantidade": 1},
            {"produto": {"id": 2, "sku": "PINHAO-14"}, "quantidade": 2}],
    "descricaoComplementar": "Kit completo.",
}


def test_campos_vindos_do_olist():
    f = product_record_fields(DETAIL)
    assert f["ncm"] == "87141000" and f["gtin"] == "7891234567895" and f["origin"] == "0"
    assert f["weight_gross_g"] == 1350 and f["weight_net_g"] == 1200
    assert (f["width_mm"], f["height_mm"], f["length_mm"]) == (200, 85, 300)
    assert f["kit"] == [{"sku": "COROA-43", "qty": 1}, {"sku": "PINHAO-14", "qty": 2}]
    assert f["category"] == "Motos > Transmissão"
    vazio = product_record_fields({"descricao": "X", "dimensoes": {"largura": 0}, "origem": ""})
    assert vazio["width_mm"] is None and vazio["origin"] is None and vazio["kit"] == []


def test_codigo_de_barras_e_kit():
    assert gtin_ok("7891234567895") and not gtin_ok("7891234567890") and not gtin_ok("123")
    assert parse_kit("2 x A1\n1,5x B2\n\nabc") == ([{"sku": "A1", "qty": 2}, {"sku": "B2", "qty": 1.5}], ["abc"])


def _product(db, sku="KIT-CG160"):
    p = Product(sku=sku, name="Kit relação", olist_id=f"o-{sku}", is_active=True)
    db.add(p)
    db.commit()
    return p


def test_importa_uma_vez_e_depois_so_compara(db):
    p = _product(db)
    now = utcnow()
    rec = apply_olist(db, p, product_record_fields(DETAIL), now)
    db.commit()
    assert rec.imported_at == now and rec.ncm == "87141000" and differences(rec) == []
    # editado no painel
    assert update_from_form(rec, {"name": "Kit relação CG 160 Titan", "ncm": "87141000", "origin": "0",
                                  "weight_gross_g": "1,4", "width_mm": "20", "height_mm": "8,5",
                                  "length_mm": "30", "kit": "1 x COROA-43\n2 x PINHAO-14"}, now) == []
    db.commit()
    # o Olist mudou o NCM: a ficha do painel fica, só a cópia muda
    apply_olist(db, p, product_record_fields({**DETAIL, "ncm": "87141090"}), now)
    db.commit()
    assert rec.ncm == "87141000" and rec.weight_gross_g == 1400
    keys = {d["key"] for d in differences(rec)}
    assert {"name", "ncm", "weight_gross_g", "weight_net_g", "gtin", "category", "description"} <= keys
    assert "kit" not in keys and "width_mm" not in keys
    assert [r.product.sku for r in list_products(db, flt="ficha_diferente")] == ["KIT-CG160"]
    assert list_products(db, flt="ficha_incompleta") == []
    rec.ncm = None
    db.commit()
    assert missing(rec) == ["NCM"]
    assert [r.product.sku for r in list_products(db, flt="ficha_incompleta")] == ["KIT-CG160"]


def test_erros_nao_gravam(db):
    p = _product(db)
    rec = apply_olist(db, p, product_record_fields(DETAIL), utcnow())
    errors = update_from_form(rec, {"name": "", "ncm": "123", "gtin": "7891234567890", "origin": "9",
                                    "weight_gross_g": "abc", "kit": "dois de A"}, utcnow())
    assert len(errors) == 6


class _FakeOlist:
    def get_product(self, olist_id):
        return {**DETAIL, "marca": {"nome": "Riffel"}}


def test_sincronizacao_cria_a_ficha(db):
    p = _product(db)
    sync_brands(db, _FakeOlist(), utcnow())
    rec = db.scalar(select(ProductRecord).where(ProductRecord.product_id == p.id))
    assert rec is not None and rec.unit == "KIT" and p.brand == "Riffel"


def test_tela_salva_e_volta_ao_olist(logged_client, db):
    p = _product(db)
    for sku in ("COROA-43", "PINHAO-14"):
        _product(db, sku)
    apply_olist(db, p, product_record_fields(DETAIL), utcnow())
    db.commit()
    html = logged_client.get(f"/produtos/{p.id}").text
    assert "Ficha do produto" in html and "87141000" in html
    token = csrf_from(html)
    form = {"csrf_token": token, "name": "Kit relação novo", "ncm": "8714.10.00", "unit": "KIT", "origin": "0",
            "gtin": "7891234567895", "category": "Motos > Transmissão", "weight_gross_g": "1,35",
            "weight_net_g": "1,2", "width_mm": "20", "height_mm": "8,5", "length_mm": "30",
            "kit": "1 x COROA-43\n2 x PINHAO-14", "description": "Kit completo."}
    r = logged_client.post(f"/produtos/{p.id}/ficha", data=form)
    assert "Ficha salva" in r.text and "o Olist não foi alterado" in r.text
    assert "1 campo diferente do Olist" in r.text and "No Olist: Kit relação CG 160" in r.text
    log = db.scalars(select(AuditLog).where(AuditLog.event == "produto.ficha_alterada")).one()
    assert log.details["depois"]["Nome"] == "Kit relação novo"
    # SKU do kit que não existe: nada é gravado
    r = logged_client.post(f"/produtos/{p.id}/ficha", data={**form, "kit": "1 x NAO-EXISTE", "name": "Outro"})
    assert "não achei o SKU NAO-EXISTE" in r.text
    db.expire_all()
    rec = db.scalar(select(ProductRecord).where(ProductRecord.product_id == p.id))
    assert rec.name == "Kit relação novo"
    r = logged_client.post(f"/produtos/{p.id}/ficha/olist", data={"csrf_token": token})
    assert "igual ao Olist" in r.text
    db.expire_all()
    assert rec.name == "Kit relação CG 160"
