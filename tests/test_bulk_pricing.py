"""Precificação em massa: prévia, propostas (sem enviar) e aprovação em lote."""

from sqlalchemy import select

from app.models import Action, AuditLog, PriceReference, Product
from app.models.enums import ActionStatus, ActionType
from app.services.bulk_pricing import Rule, preview, propose_selected
from app.services.store_settings import set_setting
from tests.conftest import csrf_from, login
from tests.test_permissions import _add
from tests.test_prices import ref


def _setup(db):
    set_setting(db, "tax_rate_pct", 2.5)
    p1 = Product(sku="CAN-01", name="Caneca", cost_cents=3460)
    p2 = Product(sku="SEM-CUSTO", name="Sem custo", cost_cents=0)
    db.add_all([p1, p2])
    db.flush()
    refs = [ref(item_id="MLB1", title="Caneca térmica", product_id=p1.id),
            ref(item_id="MLB2", title="Caneca automática", product_id=p1.id, automated=True),
            ref(item_id="MLB3", title="Caneca promo", product_id=p1.id, current_cents=5990),
            ref(item_id="MLB4", title="Sem custo", product_id=p2.id)]
    db.add_all(refs)
    db.commit()
    return refs


def test_previa_por_margem_com_final_90(db):
    _setup(db)
    rows, floor = preview(db, Rule("margem", 20, True))
    by = {r.ref.item_id: r for r in rows}
    r1 = by["MLB1"]
    assert r1.selectable and r1.new_cents % 100 == 90 and r1.margin_new >= 20
    assert by["MLB2"].blocked.startswith("Automatização") and by["MLB3"].blocked.startswith("Em promoção")
    assert by["MLB4"].blocked == "Sem custo (nem no Onix nem no Olist)" and not by["MLB4"].selectable


def test_reajuste_e_avisos(db):
    _setup(db)
    r = {x.ref.item_id: x for x in preview(db, Rule("reajuste", -40, False))[0]}["MLB1"]
    assert r.new_cents == 4080 and "dá prejuízo" in r.warnings and "muda mais de 30%" in r.warnings
    assert not r.preselected and r.selectable
    up = {x.ref.item_id: x for x in preview(db, Rule("reajuste", 5, False))[0]}["MLB1"]
    assert up.new_cents == 7140 and up.preselected


def test_propor_nao_envia_e_troca_proposta_antiga(db):
    refs = _setup(db)
    first = propose_selected(db, Rule("reajuste", 5, False), {refs[0].id, refs[1].id}, actor="user:1")
    db.commit()
    assert first == 1  # o anúncio com automatização do ML não entra
    again = propose_selected(db, Rule("reajuste", 10, False), {refs[0].id}, actor="user:1")
    db.commit()
    acts = list(db.scalars(select(Action).where(Action.type == ActionType.UPDATE_PRICE).order_by(Action.id)))
    assert again == 1 and [a.status for a in acts] == [ActionStatus.REJECTED, ActionStatus.PENDING]
    assert acts[1].payload["price_cents"] == 7480 and acts[1].topic == "massa"
    db.refresh(refs[0])
    assert refs[0].current_cents == 6800  # nada mudou ainda


def test_tela_propor_e_aprovar_em_lote(logged_client, db):
    refs = _setup(db)
    html = logged_client.get("/precificacao/massa?ver=1&regra=reajuste&valor=5&final90=0").text
    assert "Prévia" in html and "Caneca térmica" in html and 'name="ref"' in html
    token = csrf_from(html)
    r = logged_client.post("/precificacao/massa/propor", data={"csrf_token": token, "regra": "reajuste",
                                                               "valor": "5", "ref": [str(refs[0].id)]})
    assert "1 mudança de preço criada" in r.text and "Caneca térmica" in r.text
    action = db.scalar(select(Action).where(Action.status == ActionStatus.PENDING, Action.topic == "massa"))
    r = logged_client.post("/precificacao/massa/decidir", data={"csrf_token": token, "decisao": "aprovar",
                                                                "acao": [str(action.id)]})
    assert "1 mudança aprovada" in r.text
    db.expire_all()
    assert action.status == ActionStatus.SIMULATED  # modo simulação: nada foi enviado ao ML
    assert db.scalars(select(AuditLog).where(AuditLog.event == "precificacao.massa_proposta")).one()
    approved = db.scalars(select(AuditLog).where(AuditLog.event == "acao.aprovada")).one()
    assert approved.actor.startswith("user:") and approved.target_id == str(refs[0].id)


def test_descartar_em_lote_e_valor_invalido(logged_client, db):
    refs = _setup(db)
    propose_selected(db, Rule("reajuste", 5, False), {refs[0].id}, actor="user:1")
    db.commit()
    token = csrf_from(logged_client.get("/precificacao/massa").text)
    action = db.scalar(select(Action).where(Action.target_id == str(refs[0].id)))
    r = logged_client.post("/precificacao/massa/decidir", data={"csrf_token": token, "decisao": "descartar",
                                                                "acao": [str(action.id)]})
    assert "1 mudança descartada" in r.text
    assert "entre -50% e +100%" in logged_client.get("/precificacao/massa?ver=1&regra=reajuste&valor=500").text


def test_sem_permissao_de_precos(client, db, user):
    _setup(db)
    _add(db, "fin@loja.com", "financeiro")
    login(client, "fin@loja.com")
    assert client.get("/precificacao/massa").status_code == 403
    assert "Preços em massa" not in client.get("/precificacao").text


def test_regra_preco_ideal_da_correcao(db):
    from app.core.db import utcnow
    from app.core.db import utcnow
    from app.models import Listing
    from app.models.enums import Channel

    low = Product(sku="BAIXO", name="Baixo", cost_cents=6000)
    high = Product(sku="ALTO", name="Alto", cost_cents=1000)
    db.add_all([low, high])
    db.flush()
    for item, p in (("MLB9", low), ("MLB8", high)):
        db.add(Listing(channel=Channel.ML, external_id=item, item_id=item, title=p.name, price_cents=6800,
                       status="active", product_id=p.id, synced_at=utcnow()))
        db.add(ref(item_id=item, title=p.name, product_id=p.id, current_cents=6800))
    db.commit()
    by = {r.ref.item_id: r for r in preview(db, Rule("ideal", 0, True))[0]}
    assert by["MLB9"].selectable and by["MLB9"].new_cents > 6800 and by["MLB9"].new_cents % 100 == 90
    assert by["MLB8"].blocked.startswith("Já está na margem") and not by["MLB8"].selectable


def test_regra_desconto_ate_o_ideal(logged_client, db):
    from app.core.db import utcnow
    from app.core.db import utcnow
    from app.models import Listing
    from app.models.enums import Channel

    high = Product(sku="ALTO", name="Alto", cost_cents=1000)
    low = Product(sku="BAIXO", name="Baixo", cost_cents=6000)
    db.add_all([high, low])
    db.flush()
    refs = {}
    for item, p in (("MLB8", high), ("MLB9", low)):
        db.add(Listing(channel=Channel.ML, external_id=item, item_id=item, title=p.name, price_cents=6800,
                       status="active", product_id=p.id, synced_at=utcnow()))
        refs[item] = ref(item_id=item, title=p.name, product_id=p.id, current_cents=6800)
        db.add(refs[item])
    db.commit()
    by = {r.ref.item_id: r for r in preview(db, Rule("desconto", 0, True))[0]}
    assert by["MLB8"].selectable and by["MLB8"].new_cents < 6800 and by["MLB8"].margin_new >= 9.9
    assert by["MLB9"].blocked.startswith("Abaixo da margem")
    page = logged_client.get("/precificacao/massa?regra=desconto&ver=1")
    assert "Preço com desconto" in page.text
    token = csrf_from(page.text)
    logged_client.post("/precificacao/massa/propor", data={"csrf_token": token, "regra": "desconto", "valor": "0",
                                                           "final90": "1", "ref": str(refs["MLB8"].id)})
    action = db.scalar(select(Action).where(Action.type == ActionType.PROMOTION))
    assert action.payload["promotion_type"] == "PRICE_DISCOUNT" and action.payload["price_cents"] == by["MLB8"].new_cents
    from datetime import date
    days = (date.fromisoformat(action.payload["finish"]) - date.fromisoformat(action.payload["start"])).days
    assert days == 13
    html = logged_client.get("/precificacao/massa").text
    assert "badge-info\">Desconto</span>" in html and "Desconto individual até" in html
    r = logged_client.post("/precificacao/massa/decidir", data={"csrf_token": token, "decisao": "aprovar",
                                                                "acao": str(action.id)})
    db.refresh(action)
    assert action.status == ActionStatus.SIMULATED and r.status_code == 200

    # Desconto recusado pelo ML → vira mudança do preço do anúncio para o mesmo preço final.
    action.status = ActionStatus.FAILED
    db.commit()
    logged_client.post("/precificacao/massa/decidir", data={"csrf_token": token, "decisao": "preco",
                                                            "acao": str(action.id)})
    db.refresh(action)
    swap = db.scalar(select(Action).where(Action.type == ActionType.UPDATE_PRICE, Action.topic == "massa"))
    assert action.status == ActionStatus.REJECTED
    assert swap.status == ActionStatus.PENDING and swap.payload["price_cents"] == by["MLB8"].new_cents
    assert swap.payload["old_cents"] == 6800


def test_ideal_exato_desce_e_lista_sem_propostas_do_agente(db):
    from app.core import actions as gateway
    from app.core.db import utcnow
    from app.core.db import utcnow
    from app.models import Listing
    from app.models.enums import Channel
    from app.services.bulk_pricing import pending_prices

    high = Product(sku="ALTO", name="Alto", cost_cents=1000)
    db.add(high)
    db.flush()
    db.add(Listing(channel=Channel.ML, external_id="MLB8", item_id="MLB8", title="Alto", price_cents=6800,
                   status="active", product_id=high.id, synced_at=utcnow()))
    r = ref(item_id="MLB8", title="Alto", product_id=high.id, current_cents=6800)
    db.add(r)
    db.commit()
    assert {x.ref.item_id: x for x in preview(db, Rule("ideal", 0, True))[0]}["MLB8"].blocked
    row = {x.ref.item_id: x for x in preview(db, Rule("ideal_exato", 0, True))[0]}["MLB8"]
    assert row.selectable and row.new_cents < 6800
    gateway.propose(db, agent_slug="precos", type=ActionType.UPDATE_PRICE, channel="ml", target_type="anuncio",
                    target_id=r.id, payload={"price_cents": 6100, "old_cents": 6800, "item_id": "MLB8"})
    db.commit()
    assert pending_prices(db) == []  # a do Agente de Preços não aparece (nem é aprovada) aqui


def test_correcao_alcanca_anuncio_sem_referencia_e_promocao_vira_aviso(db):
    from app.core.db import utcnow
    from app.core.db import utcnow
    from app.models import Listing
    from app.models.enums import Channel

    p = Product(sku="SEMREF", name="Sem ref", cost_cents=1000)
    db.add(p)
    db.flush()
    db.add(Listing(channel=Channel.ML, external_id="MLB77", item_id="MLB77", title="Sem ref", price_cents=1500,
                   status="active", product_id=p.id, synced_at=utcnow()))
    db.add(Listing(channel=Channel.ML, external_id="MLB78", item_id="MLB78", title="Promo", price_cents=1500,
                   status="active", product_id=p.id, synced_at=utcnow()))
    promo = ref(item_id="MLB78", title="Promo", product_id=p.id, current_cents=1200)
    promo.listed_cents = 1500
    db.add(promo)
    db.commit()
    rows = {x.ref.item_id: x for x in preview(db, Rule("ideal_exato", 0, True))[0]}
    assert rows["MLB77"].selectable and rows["MLB77"].ref.status is None  # linha criada para o anúncio
    # O preço do anúncio (lido de hora em hora) substitui o da referência, que é lida a cada 12 h.
    assert rows["MLB78"].selectable and rows["MLB78"].ref.current_cents == 1500
    assert rows["MLB78"].blocked is None
    # O agente de Preços ignora a linha criada (sem referência do ML).
    assert db.scalar(select(PriceReference).where(PriceReference.item_id == "MLB77")).verdict is None


def test_previa_esconde_anuncio_encerrado_e_referencia_sem_titulo(db):
    from app.core.db import utcnow
    from app.models import Listing
    from app.models.enums import Channel
    _setup(db)
    db.add(ref(item_id="MLB90", title="", product_id=None))  # referência sem anúncio nem título
    db.add(ref(item_id="MLB91", title="Encerrado", product_id=None))
    db.add(Listing(channel=Channel.ML, external_id="MLB91", item_id="MLB91", title="Encerrado",
                   price_cents=1000, status="closed", synced_at=utcnow()))
    db.add(Listing(channel=Channel.ML, external_id="MLB1", item_id="MLB1", title="Caneca térmica",
                   price_cents=1000, status="active", synced_at=utcnow()))
    db.commit()
    items = {r.ref.item_id for r in preview(db, Rule("margem", 20, True))[0]}
    assert "MLB1" in items and "MLB90" not in items and "MLB91" not in items
