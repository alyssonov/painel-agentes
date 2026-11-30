"""Etiquetas de envio: Mercado Livre (GET /shipment_labels) e Shopee (gerar → conferir → baixar). APIs simuladas."""

import io
import json

import httpx
import respx
from pypdf import PdfReader, PdfWriter

from app.core.db import utcnow
from app.integrations.mercadolivre.client import MLClient
from app.integrations.shopee.labels import ShopeeLabels
from app.models import AuditLog, Shipment
from app.services.labels import build_labels, can_print
from tests.test_shopee_auth import shopee_env  # noqa: F401 - fixture
from tests.test_shopee_client import FakeTokens

ML = "https://api.mercadolibre.com"
SP = "https://partner.shopeemobile.com/api/v2/logistics"


def _pdf(pages=1) -> bytes:
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=283, height=425)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def _ship(db, channel, ref, sid, status="ready_to_ship", substatus="ready_to_print", logistic=None):
    row = Shipment(channel=channel, shipment_id=sid, order_ref=ref, status=status, substatus=substatus,
                   logistic_type=logistic, dispatch_deadline=utcnow(), checked_at=utcnow())
    db.add(row)
    db.flush()
    return row


def test_quando_a_etiqueta_pode_sair(db):
    assert can_print(_ship(db, "ml", "1", "10"))
    assert can_print(_ship(db, "ml", "2", "20", substatus="printed"))  # reimpressão
    assert not can_print(_ship(db, "ml", "3", "30", substatus="buffered"))
    assert not can_print(_ship(db, "ml", "4", "40", logistic="fulfillment"))
    assert can_print(_ship(db, "shopee", "SN1", "P1", substatus="printed"))  # PROCESSED (organizado)
    assert not can_print(_ship(db, "shopee", "SN2", "SN2", substatus=None))  # ainda não organizado


@respx.mock
def test_mercado_livre_e_shopee_num_pdf_so(db, shopee_env):  # noqa: F811
    a, b = _ship(db, "ml", "2000001", "4330001"), _ship(db, "ml", "2000002", "4330002")
    s = _ship(db, "shopee", "SN1", "PKG1", substatus="printed")
    not_ready = _ship(db, "ml", "2000003", "4330003", substatus="buffered")
    db.commit()
    ml_route = respx.get(f"{ML}/shipment_labels").mock(return_value=httpx.Response(
        200, content=_pdf(2), headers={"Content-Type": "application/pdf"}))
    respx.get(f"{SP}/get_tracking_number").mock(return_value=httpx.Response(200, json={
        "error": "", "message": "", "response": {"tracking_number": "BR123"}}))
    respx.post(f"{SP}/get_shipping_document_parameter").mock(return_value=httpx.Response(200, json={
        "error": "", "response": {"result_list": [{"order_sn": "SN1", "package_number": "PKG1",
                                                  "suggest_shipping_document_type": "THERMAL_AIR_WAYBILL"}]}}))
    create = respx.post(f"{SP}/create_shipping_document").mock(return_value=httpx.Response(200, json={
        "error": "", "response": {"result_list": [{"order_sn": "SN1"}]}}))
    respx.post(f"{SP}/get_shipping_document_result").mock(return_value=httpx.Response(200, json={
        "error": "", "response": {"result_list": [{"order_sn": "SN1", "status": "READY"}]}}))
    respx.post(f"{SP}/download_shipping_document").mock(return_value=httpx.Response(
        200, content=_pdf(1), headers={"Content-Type": "application/pdf"}))
    result = build_labels(
        db, [a.id, b.id, s.id, not_ready.id],
        ml_factory=lambda: MLClient(FakeTokens(), sleep=lambda _s: None),
        shopee_factory=lambda: ShopeeLabels(FakeTokens(), 54804, sleep=lambda _s: None))
    assert ml_route.calls[0].request.url.params["shipment_ids"] == "4330001,4330002"
    assert ml_route.calls[0].request.url.params["response_type"] == "pdf"
    sent = json.loads(create.calls[0].request.content)["order_list"][0]
    assert sent == {"order_sn": "SN1", "package_number": "PKG1", "tracking_number": "BR123",
                    "shipping_document_type": "THERMAL_AIR_WAYBILL"}
    assert sorted(result.printed) == ["2000001", "2000002", "SN1"]
    assert list(result.failed) == ["2000003"]
    assert len(PdfReader(io.BytesIO(result.pdf)).pages) == 3


@respx.mock
def test_shopee_sem_rastreio_explica_o_motivo(db, shopee_env):  # noqa: F811
    s = _ship(db, "shopee", "SN9", "SN9", substatus="printed")
    db.commit()
    respx.get(f"{SP}/get_tracking_number").mock(return_value=httpx.Response(200, json={
        "error": "", "response": {"tracking_number": ""}}))
    result = build_labels(db, [s.id], shopee_factory=lambda: ShopeeLabels(FakeTokens(), 1, sleep=lambda _s: None))
    assert result.pdf is None and "organizado" in result.failed["SN9"]


@respx.mock
def test_tela_abre_o_pdf_e_registra(logged_client, db, monkeypatch):
    from app.services import labels as service
    row = _ship(db, "ml", "2000001", "4330001")
    db.commit()
    respx.get(f"{ML}/shipment_labels").mock(return_value=httpx.Response(200, content=_pdf(1)))
    monkeypatch.setattr(service, "_ml_labels", lambda rows, factory, result: (
        result.printed.extend(r.order_ref for r in rows), [_pdf(1)])[1])
    r = logged_client.get(f"/envios/etiquetas?envio={row.id}")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert db.query(AuditLog).filter_by(event="etiqueta.impressa").count() == 1
    assert "Nenhum envio" in logged_client.get("/envios/etiquetas").text
