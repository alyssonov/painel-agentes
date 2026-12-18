"""Shopee → banco local (somente leitura).

- Mantém a autorização viva: o access_token vale 4 horas e o refresh_token 30 dias
  (uso único); renovar com frequência evita "Conectar de novo".
- Lê os pedidos alterados (situação e prazo de despacho) e as taxas de cada venda
  (`run_shopee_sync`). Os pedidos em si vêm do Olist; ver o docstring da função.
"""

import logging
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.db import utcnow
from app.integrations.errors import AuthExpired, IntegrationError, NotConnected, TemporaryError
from app.integrations.shopee.auth import ShopeeTokenProvider, get_shopee_account
from app.integrations.shopee.client import ShopeeClient, from_timestamp
from app.integrations.shopee.labels import ShopeeLabels
from app.integrations.shopee.mapping import DETAIL_FIELDS, NO_ESCROW, income_from, shipment_from
from app.models import MarketplaceFee, Order, Shipment, SyncRun
from app.models.enums import Channel, IntegrationStatus, Provider, SyncStatus
from app.sync.shopee_ads import sync_shopee_ads
from app.sync.shopee_listings import sync_shopee_listings
from app.sync.item_views import sync_shopee_views
from app.sync.shopee_returns import sync_shopee_returns
from app.sync.shopee_reviews import sync_shopee_reviews
from app.sync.common import (
    SyncAlreadyRunning,
    describe_unexpected,
    finish_run,
    get_cursor,
    mark_ok,
    record_failure,
    set_cursor,
    start_run,
)

logger = logging.getLogger("painel.shopee")


def keep_shopee_alive(session_factory: sessionmaker[Session]) -> bool:
    """Renova o acesso da Shopee se estiver perto de vencer. True = conexão ok."""
    with session_factory() as db:
        account = get_shopee_account(db)
        if account is None or not account.refresh_token_enc:
            return False
    try:
        ShopeeTokenProvider(session_factory).get_token()
    except NotConnected:
        return False
    except IntegrationError as exc:  # AuthExpired já marca a conta com erro
        logger.warning("Shopee: não foi possível renovar o acesso: %s", exc)
        return False
    with session_factory() as db:
        account = get_shopee_account(db)
        if account is not None:
            account.status = IntegrationStatus.OK
            account.last_error = None
            account.last_ok_at = utcnow()
            db.commit()
    return True


# --- Pedidos, envios e taxas (somente leitura) ------------------------------------

FIRST_DAYS = 15                 # primeira leitura: últimos 15 dias
CURSOR_OVERLAP = timedelta(minutes=15)
MAX_ESCROW_PER_RUN = 80         # taxas: uma consulta por pedido; o resto fica para a próxima rodada


def run_shopee_sync(session_factory: sessionmaker[Session],
                    client_factory: Callable[[str], ShopeeClient] | None = None,
                    labels_factory: Callable[[str], "ShopeeLabels"] | None = None) -> SyncRun | None:
    """Lê da Shopee: dados da loja, pedidos alterados (situação e prazo de envio) e taxas.

    Os PEDIDOS em si continuam vindo do Olist (fonte da verdade); daqui saem o prazo de
    despacho (quadro "Envios de hoje") e a taxa/valor líquido de cada venda (lucro real),
    ligados ao pedido do Olist pelo número da Shopee (order_sn).
    """
    with session_factory() as db:
        account = get_shopee_account(db)
        if account is None or not account.access_token_enc or not account.external_id:
            return None
        shop_id = account.external_id
        try:
            run = start_run(db, Provider.SHOPEE)
        except SyncAlreadyRunning:
            logger.info("Sincronização da Shopee já em andamento; pulando.")
            return None

    started = utcnow()
    counts: dict[str, int] = {}
    factory = client_factory or (lambda shop: ShopeeClient(ShopeeTokenProvider(session_factory), shop))
    try:
        with factory(shop_id) as client, session_factory() as db:
            account = get_shopee_account(db)
            _sync_shop_info(client, account)
            _sync_performance(client, account, started)
            counts["avaliacoes"] = sync_shopee_reviews(db, client, account, started)
            counts["devolucoes"] = sync_shopee_returns(db, client, account, started)
            cursor = get_cursor(account, "cursor_pedidos")
            since = cursor - CURSOR_OVERLAP if cursor else started - timedelta(days=FIRST_DAYS)
            order_sns = list(dict.fromkeys(client.iter_order_sns(since, started)))
            counts["pedidos"] = len(order_sns)
            details = client.get_order_details(order_sns, DETAIL_FIELDS) if order_sns else []
            counts["envios"] = _save_shipments(db, details, started)
            db.commit()
            labels = (labels_factory or (lambda shop: ShopeeLabels(ShopeeTokenProvider(session_factory), shop)))(shop_id)
            counts["documentos"] = _sync_documents(db, labels)
            db.commit()
            counts["taxas"] = _sync_fees(db, client, details)
            counts["publicidade"] = sync_shopee_ads(db, client, account, started)
            counts["anuncios"] = sync_shopee_listings(db, client, account, started)
            counts["visitas"] = sync_shopee_views(db, client, account, started)
            set_cursor(account, "cursor_pedidos", started)
            mark_ok(db, account)
            db.commit()
        status, error = SyncStatus.OK, None
    except (IntegrationError, NotConnected) as exc:
        status, error = SyncStatus.ERROR, str(exc)
        record_failure(session_factory, Provider.SHOPEE, exc)
    except Exception as exc:  # noqa: BLE001 - qualquer erro vira alerta, nunca derruba o worker
        logger.exception("Erro inesperado na sincronização da Shopee")
        status, error = SyncStatus.ERROR, f"Erro inesperado ao ler a Shopee: {describe_unexpected(exc)}"
        record_failure(session_factory, Provider.SHOPEE, IntegrationError(error))
    return finish_run(session_factory, run.id, Provider.SHOPEE, status, counts, error)


def _sync_shop_info(client: ShopeeClient, account) -> None:
    info = client.get_shop_info()
    if info.get("shop_name"):
        account.account_name = str(info["shop_name"])[:120]
    expires = from_timestamp(info.get("expire_time"))
    account.extra = {**(account.extra or {}), "shop_status": info.get("status"),
                     "auth_expires_at": expires.isoformat() if expires else None}


PERFORMANCE_EVERY = timedelta(hours=1)
PERFORMANCE_LABELS = {1: "Ruim", 2: "Precisa melhorar", 3: "Boa", 4: "Excelente"}
# Indicadores mostrados (metric_id da documentação → nome no painel).
PERFORMANCE_METRICS = {1: "Atraso no envio", 3: "Pedidos não cumpridos", 11: "Resposta do chat",
                       42: "Cancelamentos", 43: "Devoluções"}


def _number(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _sync_performance(client: ShopeeClient, account, started) -> None:
    """Saúde da loja (nota da loja e situação geral), no máximo de hora em hora.

    Complementar: se a Shopee recusar (ex.: permissão), anota e segue com os pedidos.
    """
    last = get_cursor(account, "cursor_saude")
    if last and started - last < PERFORMANCE_EVERY:
        return
    try:
        data = client.get_shop_performance()
    except AuthExpired:
        raise
    except TemporaryError:
        return  # tenta de novo na próxima leitura
    except IntegrationError as exc:
        logger.warning("Saúde da loja Shopee indisponível: %s", exc)
        account.extra = {**(account.extra or {}), "performance_error": str(exc)[:200]}
        set_cursor(account, "cursor_saude", started)
        return
    overall = data.get("overall_performance") or {}
    metrics = {}
    rating = None
    for m in data.get("metric_list") or []:
        mid = m.get("metric_id")
        if mid == 22:
            rating = _number(m.get("current_period"))
        if mid in PERFORMANCE_METRICS:
            target = m.get("target") or {}
            metrics[str(mid)] = {"nome": PERFORMANCE_METRICS[mid], "atual": _number(m.get("current_period")),
                                 "meta": _number(target.get("value")), "comparador": target.get("comparator"),
                                 "unidade": m.get("unit")}
    level = overall.get("rating")
    failed = sum(int(overall.get(k) or 0) for k in ("fulfillment_failed", "listing_failed", "custom_service_failed"))
    account.extra = {**(account.extra or {}), "rating": rating,
                     "performance_level": level if level in PERFORMANCE_LABELS else None,
                     "performance_label": PERFORMANCE_LABELS.get(level), "performance_failed": failed,
                     "performance_metrics": metrics, "performance_error": None}
    set_cursor(account, "cursor_saude", started)


def _save_shipments(db: Session, orders: list[dict], started) -> int:
    saved = 0
    for order in orders:
        info = shipment_from(order)
        row = db.scalar(select(Shipment).where(Shipment.channel == Channel.SHOPEE,
                                               Shipment.order_ref == info.order_sn))
        if row is None:
            row = Shipment(channel=Channel.SHOPEE, shipment_id=info.shipment_id, order_ref=info.order_sn,
                           status=info.status, checked_at=started)
            db.add(row)
        row.shipment_id = info.shipment_id
        # Documento já gerado ("printed") continua assim ao reler o pedido; quem muda é o _sync_documents.
        keep = row.substatus == "printed" and info.substatus == "arranged" and info.status == row.status
        row.status, row.substatus = info.status, (row.substatus if keep else info.substatus)
        row.logistic_type = info.logistic_type
        row.dispatch_deadline = info.dispatch_deadline or row.dispatch_deadline
        if row.shipped_at is None and info.status in ("shipped", "delivered"):
            row.shipped_at = info.shipped_at or started
        row.checked_at = started
        saved += 1
    return saved


DOCUMENTS_AHEAD = timedelta(days=3)  # confere o documento dos envios com prazo até 3 dias à frente
MAX_DOCUMENTS = 300


def _sync_documents(db: Session, labels: "ShopeeLabels") -> int:
    """Documento de envio já gerado? ("Envios em massa → Gerar documento": Em aberto × Concluído)

    Para os envios organizados (PROCESSED) ainda não despachados: READY → "printed" (vai para
    Embalado no quadro); não gerado → "arranged" (fica Em aberto). Só consulta; uma falha aqui
    não derruba o resto da leitura.
    """
    limit = utcnow() + DOCUMENTS_AHEAD
    rows = list(db.scalars(select(Shipment).where(
        Shipment.channel == Channel.SHOPEE, Shipment.status == "ready_to_ship",
        Shipment.substatus.in_(["arranged", "printed"]),
        (Shipment.dispatch_deadline.is_(None)) | (Shipment.dispatch_deadline <= limit))
        .order_by(Shipment.dispatch_deadline).limit(MAX_DOCUMENTS)))
    if not rows:
        return 0
    orders = [{"order_sn": r.order_ref, **({"package_number": r.shipment_id} if r.shipment_id != r.order_ref else {})}
              for r in rows]
    try:
        status = labels.document_status(orders)
    except AuthExpired:
        raise
    except (TemporaryError, IntegrationError) as exc:
        logger.warning("Situação dos documentos de envio da Shopee indisponível agora: %s", exc)
        return 0
    summary: dict[str, int] = {}
    for value in status.values():
        summary[value] = summary.get(value, 0) + 1
    logger.info("Documentos de envio da Shopee: %s conferidos, %s.", len(rows), summary or "sem resposta")
    for row in rows:
        found = status.get(row.order_ref)
        if found == "READY":
            row.substatus = "printed"
        elif found is not None:
            if row.substatus == "printed":
                logger.info("Pedido %s da Shopee voltou para Em aberto (documento: %s).", row.order_ref, found)
            row.substatus = "arranged"
    return len(status)


def _sync_fees(db: Session, client: ShopeeClient, orders: list[dict]) -> int:
    """Taxa e valor líquido de cada pedido alterado (pagos e não cancelados)."""
    wanted = [str(o["order_sn"]) for o in orders if str(o.get("order_status")) not in NO_ESCROW]
    created = {str(o["order_sn"]): from_timestamp(o.get("create_time")) for o in orders}
    done = 0
    for order_sn in wanted[:MAX_ESCROW_PER_RUN]:
        try:
            escrow = client.get_escrow_detail(order_sn)
        except AuthExpired:
            raise
        except TemporaryError as exc:
            logger.warning("Shopee pediu pausa ao ler taxas (%s). Continua na próxima rodada.", exc)
            break
        except IntegrationError as exc:
            logger.warning("Taxa do pedido %s não pôde ser lida: %s", order_sn, exc)
            continue
        income = income_from(escrow)
        row = db.scalar(select(MarketplaceFee).where(MarketplaceFee.channel == Channel.SHOPEE,
                                                     MarketplaceFee.order_ref == order_sn))
        if row is None:
            row = MarketplaceFee(channel=Channel.SHOPEE, order_ref=order_sn)
            db.add(row)
        row.fee_cents, row.net_cents = income.fee_cents, income.net_cents
        row.sold_at = created.get(order_sn) or row.sold_at
        # Liga ao pedido do Olist, se ele já chegou (senão liga quando chegar).
        for order in db.scalars(select(Order).where(Order.channel == Channel.SHOPEE,
                                                    Order.external_id == order_sn)):
            order.marketplace_fee_cents, order.fees_known = income.fee_cents, True
            if row.sold_at:
                order.ordered_at = row.sold_at  # hora da venda na Shopee (o Olist pode mandar só a data)
            if income.net_cents is not None:
                order.net_received_cents = income.net_cents
        done += 1
        db.commit()  # grava aos poucos: uma pausa no meio não perde o que já foi lido
    if len(wanted) > MAX_ESCROW_PER_RUN:
        logger.info("Shopee: %s taxas ficam para a próxima rodada.", len(wanted) - MAX_ESCROW_PER_RUN)
    return done
