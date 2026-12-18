"""Coleta do Mercado Livre: o pedido só atrasa depois do FIM da janela (pedido do dono, 18/12/2026)."""

from datetime import date, datetime

from app.models import Shipment
from app.models.enums import Channel
from app.sync import ml_sync


def test_coleta_vale_o_fim_da_janela():
    sla = {"status": "on_time", "expected_date": "2026-12-18T12:00:00-03:00"}
    window = {"lead_time": {"pickup_promise": {"from": "2026-12-18T12:00:00-03:00", "to": "2026-12-18T14:00:00-03:00"}}}
    assert ml_sync._deadline(sla, window) == datetime(2026, 12, 18, 17, 0)  # 14:00 em Brasília = 17:00 UTC
    # sem janela (ou janela nula, como no exemplo da documentação): fica o SLA
    assert ml_sync._deadline(sla, {"lead_time": {"pickup_promise": {"from": None, "to": None}}}) == datetime(2026, 12, 18, 15, 0)
    assert ml_sync._deadline(sla, None) == datetime(2026, 12, 18, 15, 0)


def test_prazo_relido_no_dia_do_despacho(monkeypatch):
    monkeypatch.setattr(ml_sync, "local_today", lambda: date(2026, 12, 18))
    row = Shipment(channel=Channel.ML, shipment_id="1", order_ref="1", status="ready_to_ship",
                   dispatch_deadline=datetime(2026, 12, 18, 15, 0), checked_at=datetime(2026, 12, 17, 22, 0))
    assert ml_sync._needs_deadline(row, None)  # primeira conferência do dia do despacho
    row.checked_at = datetime(2026, 12, 18, 11, 0)  # já conferido hoje (08:00 em Brasília)
    assert not ml_sync._needs_deadline(row, None)
    row.dispatch_deadline, row.checked_at = datetime(2026, 12, 20, 15, 0), datetime(2026, 12, 17, 22, 0)
    assert not ml_sync._needs_deadline(row, None)  # despacho só depois: não precisa reler ainda
    assert ml_sync._needs_deadline(None, None)


def test_prazo_vencido_e_relido(monkeypatch):
    """Envio que parece atrasado é conferido de novo (ex.: a coleta vai até 14:00, não 12:00)."""
    monkeypatch.setattr(ml_sync, "local_today", lambda: date(2026, 12, 18))
    row = Shipment(channel=Channel.ML, shipment_id="1", order_ref="1", status="ready_to_ship",
                   dispatch_deadline=datetime(2026, 12, 18, 15, 0), checked_at=datetime(2026, 12, 18, 14, 0))
    assert ml_sync._needs_deadline(row, datetime(2026, 12, 18, 15, 30))
    assert not ml_sync._needs_deadline(row, datetime(2026, 12, 18, 14, 30))


def test_mercado_livre_diz_a_tempo_nao_e_atraso():
    """Coleta 12h–14h que o ML informa como 12h: às 12h30, com o SLA "on_time" lido há pouco, não é atraso."""
    from app.services.dashboard import is_late
    now = datetime(2026, 12, 18, 15, 30)  # 12:30 em Brasília
    row = Shipment(channel=Channel.ML, shipment_id="1", order_ref="1", status="ready_to_ship",
                   dispatch_deadline=datetime(2026, 12, 18, 15, 0), checked_at=datetime(2026, 12, 18, 15, 20),
                   sla_status="on_time")
    assert not is_late(row, now)
    row.sla_status = "delayed"
    assert is_late(row, now)
    row.sla_status, row.checked_at = "on_time", datetime(2026, 12, 18, 14, 0)  # leitura antiga: vale o horário
    assert is_late(row, now)
    row.sla_status, row.checked_at = None, datetime(2026, 12, 18, 15, 20)
    assert is_late(row, now)
    row.dispatch_deadline = datetime(2026, 12, 18, 17, 0)  # prazo ainda não chegou
    assert not is_late(row, now)
