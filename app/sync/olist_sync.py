"""Sincronização Olist → banco local (somente leitura no Olist).

Ordem: produtos → estoque → pedidos → notas fiscais. Cada etapa grava no banco
assim que termina, então uma falha no meio não perde o que já foi lido.

Para gastar poucas requisições, depois da primeira vez só buscamos o que
mudou desde a última sincronização (com 10 minutos de folga).
"""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.core.db import utcnow
from app.core.images import olist_image_urls
from app.integrations.errors import IntegrationError, NotConnected
from app.integrations.olist.auth import OlistTokenProvider, get_olist_account
from app.integrations.olist.client import OlistClient
from app.integrations.olist.dates import parse_olist_datetime, to_cents
from app.integrations.olist.mapping import (
    channel_for,
    invoice_status_label,
    kanban_for,
    order_status_label,
    problem_note_for,
    product_cost,
    product_record_fields,
    short_customer_name,
    state_of,
    to_int,
)
from app.models import Invoice, MarketplaceFee, Order, OrderItem, Product, ProductCostChange, StockSnapshot, SyncRun
from app.models.enums import Provider, SyncStatus
from app.services.product_records import apply_olist
from app.sync.ml_payments import link_net_received
from app.sync.olist_taxes import sync_company_fiscal, sync_invoice_taxes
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

logger = logging.getLogger("sync.olist")

# Folga ao buscar "o que mudou desde": evita perder algo por diferença de relógio.
CURSOR_OVERLAP = timedelta(minutes=10)
# Notas são relidas desta janela a cada vez (a situação muda depois de criada).
INVOICE_WINDOW_DAYS = 7

ClientFactory = Callable[[], OlistClient]
_cursor, _set_cursor = get_cursor, set_cursor


def _default_client_factory(session_factory: sessionmaker[Session]) -> ClientFactory:
    return lambda: OlistClient(OlistTokenProvider(session_factory))


def run_olist_sync(session_factory: sessionmaker[Session],
                   client_factory: ClientFactory | None = None) -> SyncRun | None:
    """Executa uma sincronização completa. Retorna o registro da execução (ou None se não conectado)."""
    with session_factory() as db:
        account = get_olist_account(db)
        if account is None or not account.access_token_enc:
            return None
        try:
            run = start_run(db, Provider.OLIST)
        except SyncAlreadyRunning:
            logger.info("Sincronização do Olist já em andamento; pulando.")
            return None

    started = utcnow()
    counts: dict[str, int] = {}
    factory = client_factory or _default_client_factory(session_factory)
    try:
        with factory() as client, session_factory() as db:
            account = get_olist_account(db)
            first_sync = account.last_ok_at is None
            counts["produtos"] = sync_products(db, client, account, started)
            counts["marcas"] = sync_brands(db, client, started)
            counts["estoque"] = sync_stock(db, client, account, started)
            counts["pedidos"] = sync_orders(db, client, account, started)
            counts["notas"] = sync_invoices(db, client, first_sync=first_sync)
            if not first_sync:
                try:
                    counts["estados"] = sync_states(db, client, started)
                except NotConnected:
                    raise
                except IntegrationError as exc:
                    db.rollback()
                    account = get_olist_account(db)
                    logger.warning("Estado dos pedidos antigos ficou para depois: %s", exc)
                try:
                    counts["historico"] = sync_history(db, client, account, started)
                except NotConnected:
                    raise
                except IntegrationError as exc:
                    # Histórico é complementar: falhou, tenta de novo na próxima rodada.
                    db.rollback()
                    account = get_olist_account(db)
                    logger.warning("Histórico de pedidos do Olist ficou para depois: %s", exc)
                # Imposto por estado: dados fiscais da empresa e impostos das notas (complementar).
                try:
                    sync_company_fiscal(db, client, started)
                    counts["impostos_notas"] = sync_invoice_taxes(db, client, started)
                except NotConnected:
                    raise
                except IntegrationError as exc:
                    db.rollback()
                    account = get_olist_account(db)
                    logger.warning("Impostos das notas ficaram para depois: %s", exc)
            mark_ok(db, account)
            db.commit()
        status, error = SyncStatus.OK, None
    except (IntegrationError, NotConnected) as exc:
        status, error = SyncStatus.ERROR, str(exc)
        record_failure(session_factory, Provider.OLIST, exc)
    except Exception as exc:  # noqa: BLE001 - qualquer erro vira alerta, nunca derruba o worker
        logger.exception("Erro inesperado na sincronização do Olist")
        status, error = SyncStatus.ERROR, f"Erro inesperado ao ler o Olist: {describe_unexpected(exc)}"
        record_failure(session_factory, Provider.OLIST, IntegrationError(error))

    return finish_run(session_factory, run.id, Provider.OLIST, status, counts, error)


# --- Etapas --------------------------------------------------------------------

def sync_products(db: Session, client: OlistClient, account, started: datetime) -> int:
    since = _cursor(account, "cursor_produtos")
    # Produtos lidos antes de o painel guardar o tipo de variação: lê tudo de novo uma vez.
    if since and db.scalar(select(Product.id).where(Product.is_demo.is_(False), Product.olist_id.is_not(None),
                                                    Product.variation_kind.is_(None)).limit(1)):
        since = None
    count = 0
    for item in client.iter_products(changed_since=since - CURSOR_OVERLAP if since else None):
        if item.get("situacao") == "E" or not item.get("id"):  # excluído no Olist
            continue
        olist_id = str(item["id"])
        product = db.scalar(select(Product).where(Product.olist_id == olist_id))
        sku = (item.get("sku") or "").strip() or f"olist-{olist_id}"
        if product is None:
            # Se já existir um produto com o mesmo SKU (sem id do Olist), aproveita.
            product = db.scalar(select(Product).where(Product.sku == sku, Product.is_demo.is_(False)))
            if product is None:
                product = Product(sku=sku, name=item.get("descricao") or sku)
                db.add(product)
            product.olist_id = olist_id
        precos = item.get("precos") or {}
        product.sku = sku
        product.name = item.get("descricao") or product.name
        product.price_cents = to_cents(precos.get("preco"))
        cost = product_cost(precos)
        if cost is not None:
            new_cost = to_cents(cost)
            if product.id is not None and product.cost_cents and new_cost and new_cost != product.cost_cents:
                # Guarda a mudança: o lucro de meses passados usa o custo da época.
                db.add(ProductCostChange(product_id=product.id, old_cost_cents=product.cost_cents,
                                         new_cost_cents=new_cost, changed_at=utcnow()))
            product.cost_cents = new_cost
        product.is_active = item.get("situacao", "A") == "A"
        product.variation_kind = (item.get("tipoVariacao") or "N")[:1]
        product.is_demo = False
        product.brand_checked_at = None  # mudou no Olist: lê a marca de novo
        count += 1
        if count % 200 == 0:
            db.flush()
    _set_cursor(account, "cursor_produtos", started)
    db.commit()
    return count


BRAND_BATCH = 60  # detalhes por sincronização (respeita o limite de consultas do Olist)


def sync_brands(db: Session, client: OlistClient, started: datetime, limit: int = BRAND_BATCH) -> int:
    """Marca, foto e ficha dos produtos: lê o detalhe (GET /produtos/{id}) aos poucos, só de quem ainda não
    foi lido ou mudou no Olist. A lista de produtos do Olist não traz a marca nem as imagens."""
    pending = list(db.scalars(select(Product).where(
        Product.olist_id.is_not(None), Product.is_demo.is_(False), Product.is_active.is_(True),
        Product.brand_checked_at.is_(None)).limit(limit)))
    for product in pending:
        detail = client.get_product(product.olist_id) or {}
        marca = detail.get("marca") or {}
        name = str(marca.get("nome") or "").strip() if isinstance(marca, dict) else ""
        product.brand = name[:80] or None
        photos = olist_image_urls(detail.get("anexos"))
        product.image_url = photos[0] if photos else None
        product.image_urls = photos or None
        product.brand_checked_at = started
        if detail:
            # Ficha do produto (Etapa 1, 21/12/2026): a 1ª leitura cria a ficha; as próximas só
            # guardam a cópia do Olist para comparar (o que foi cadastrado no painel não muda).
            apply_olist(db, product, product_record_fields(detail), started)
    db.commit()
    return len(pending)


def sync_stock(db: Session, client: OlistClient, account, started: datetime) -> int:
    since = _cursor(account, "cursor_estoque")
    by_olist_id = dict(db.execute(select(Product.olist_id, Product.id).where(Product.olist_id.is_not(None))).all())
    count = 0
    for item in client.iter_stock(changed_since=since - CURSOR_OVERLAP if since else None):
        product_id = by_olist_id.get(str(item.get("idProduto")))
        if product_id is None:
            continue
        db.add(StockSnapshot(
            product_id=product_id,
            quantity=int(float(item.get("saldo") or 0)),
            reserved=int(float(item.get("reservado") or 0)),
            captured_at=started,
        ))
        count += 1
    _set_cursor(account, "cursor_estoque", started)
    db.commit()
    return count


def sync_orders(db: Session, client: OlistClient, account, started: datetime) -> int:
    since = _cursor(account, "cursor_pedidos")
    if since:
        listing = client.iter_orders(updated_since=since - CURSOR_OVERLAP)
    else:
        days = get_settings().olist_initial_days
        listing = client.iter_orders(created_since=started - timedelta(days=days))
    products = dict(db.execute(select(Product.olist_id, Product.id).where(Product.olist_id.is_not(None))).all())
    count = 0
    for summary in listing:
        order_id = summary.get("id")
        if not order_id:
            continue
        detail = client.get_order(order_id)
        if not detail:
            continue
        upsert_order(db, summary, detail, products)
        count += 1
        db.commit()  # grava pedido a pedido: se cair no meio, o que foi lido fica salvo
    # Pedido do Mercado Livre que chegou agora no Olist: liga o valor recebido (já lido no Mercado Pago).
    link_net_received(db)
    _set_cursor(account, "cursor_pedidos", started)
    db.commit()
    return count


STATES_DAYS = 120
MAX_STATES_PER_RUN = 60  # pedidos antigos sem estado relidos por rodada (não disputa o limite do Olist)


def sync_states(db: Session, client: OlistClient, started: datetime) -> int:
    """Preenche o estado (UF) dos pedidos lidos antes de o painel guardar o estado, aos poucos.

    Só leitura (GET /pedidos/{id}). Pedidos novos já chegam com o estado em upsert_order.
    """
    pending = list(db.scalars(select(Order).where(
        Order.state_uf.is_(None), Order.olist_id.is_not(None), Order.is_demo.is_(False),
        Order.ordered_at >= started - timedelta(days=STATES_DAYS))
        .order_by(Order.ordered_at.desc()).limit(MAX_STATES_PER_RUN)))
    for order in pending:
        detail = client.get_order(order.olist_id) or {}
        order.state_uf = state_of(detail)
        db.commit()
    return len(pending)


HISTORY_CHUNK_DAYS = 7
MAX_HISTORY_ORDERS_PER_RUN = 150  # ~1 consulta por pedido: não disputa o limite com a leitura normal


def sync_history(db: Session, client: OlistClient, account, started: datetime) -> int:
    """Importa vendas antigas, uma semana por vez, voltando até OLIST_HISTORY_DAYS.

    Só leitura. Serve para "produtos parados", curva ABC e gráficos. Pedidos que já
    estão no banco são pulados sem consultar o detalhe.
    """
    target = started - timedelta(days=get_settings().olist_history_days)
    boundary = _cursor(account, "historico_ate")
    if boundary is None:
        oldest = db.scalar(select(func.min(Order.ordered_at)).where(Order.is_demo.is_(False)))
        boundary = oldest or started - timedelta(days=get_settings().olist_initial_days)
    if boundary <= target:
        return 0
    chunk_start = max(boundary - timedelta(days=HISTORY_CHUNK_DAYS), target)
    known = set(db.scalars(select(Order.olist_id).where(Order.olist_id.is_not(None))))
    products = dict(db.execute(select(Product.olist_id, Product.id).where(Product.olist_id.is_not(None))).all())
    imported, finished = 0, True
    for summary in client.iter_orders(created_since=chunk_start, created_until=boundary):
        order_id = summary.get("id")
        if not order_id or str(order_id) in known:
            continue
        if imported >= MAX_HISTORY_ORDERS_PER_RUN:
            finished = False  # continua desta mesma semana na próxima rodada
            break
        detail = client.get_order(order_id)
        if not detail:
            continue
        upsert_order(db, summary, detail, products)
        known.add(str(order_id))
        imported += 1
        db.commit()
    if finished:
        _set_cursor(account, "historico_ate", chunk_start)
    db.commit()
    return imported


def upsert_order(db: Session, summary: dict, detail: dict, products: dict[str, int]) -> Order:
    """Cria ou atualiza um pedido a partir da listagem + detalhe do Olist."""
    olist_id = str(detail.get("id") or summary.get("id"))
    order = db.scalar(select(Order).where(Order.olist_id == olist_id))
    if order is None:
        order = Order(olist_id=olist_id)
        db.add(order)

    ecommerce = detail.get("ecommerce") or summary.get("ecommerce") or {}
    situacao = detail.get("situacao", summary.get("situacao"))
    number = detail.get("numeroPedido") or summary.get("numeroPedido")
    order.channel = channel_for(ecommerce)
    order.external_id = str(ecommerce.get("numeroPedidoEcommerce") or ecommerce.get("numeroPedidoCanalVenda")
                            or f"olist-{number}")
    order.olist_number = str(number) if number is not None else None
    invoice_id = to_int(detail.get("idNotaFiscal")) or to_int((detail.get("notaFiscal") or {}).get("id")
                                                              if isinstance(detail.get("notaFiscal"), dict) else None)
    order.invoice_olist_id = str(invoice_id) if invoice_id else None  # 0/vazio = sem nota
    order.customer_short_name = short_customer_name((detail.get("cliente") or summary.get("cliente") or {}).get("nome"))
    order.state_uf = state_of(detail)
    order.olist_status = order_status_label(situacao)
    order.kanban_status = kanban_for(situacao)
    order.problem_note = problem_note_for(situacao)
    order.items_total_cents = to_cents(detail.get("valorTotalProdutos"))
    # Frete pago pela loja (campo informativo do Olist).
    order.shipping_cost_cents = to_cents(detail.get("valorFretePagoEmpresa"))
    # Taxa do marketplace já lida (Mercado Livre), se houver.
    with db.no_autoflush:  # o pedido ainda está incompleto: não gravar antes da hora
        fee = db.scalar(select(MarketplaceFee).where(MarketplaceFee.channel == order.channel,
                                                      MarketplaceFee.order_ref == order.external_id))
    if fee is not None:
        order.marketplace_fee_cents, order.fees_known = fee.fee_cents, True
        if fee.net_cents is not None:  # Shopee: valor líquido veio junto com a taxa
            order.net_received_cents = fee.net_cents
    else:
        order.marketplace_fee_cents = order.marketplace_fee_cents or 0
    order.ordered_at = (parse_olist_datetime(detail.get("dataCriacao") or summary.get("dataCriacao"))
                        or parse_olist_datetime(detail.get("data")) or utcnow())
    if fee is not None and fee.sold_at is not None:
        order.ordered_at = fee.sold_at  # hora da venda no marketplace (o Olist pode mandar só a data)
    order.is_demo = False

    # Itens: substitui todos (o detalhe do Olist é a versão atual do pedido).
    order.items.clear()
    for item in detail.get("itens") or []:
        produto = item.get("produto") or {}
        if produto.get("tipo") == "S":  # serviço não entra no custo de mercadoria
            continue
        order.items.append(OrderItem(
            product_id=products.get(str(produto.get("id"))),
            sku=produto.get("sku") or "",
            title=produto.get("descricao") or "Item",
            quantity=int(float(item.get("quantidade") or 0)),
            unit_price_cents=to_cents(item.get("valorUnitario")),
        ))
    if not order.items_total_cents:
        order.items_total_cents = sum(i.quantity * i.unit_price_cents for i in order.items)
    return order


def sync_invoices(db: Session, client: OlistClient, *, first_sync: bool) -> int:
    days = get_settings().olist_initial_days if first_sync else INVOICE_WINDOW_DAYS
    since = utcnow() - timedelta(days=days)
    count = 0
    for item in client.iter_invoices(created_since=since):
        if not item.get("id"):
            continue
        olist_id = str(item["id"])
        # Consultas primeiro, antes de criar a nota (evita gravar uma nota incompleta).
        invoice = db.scalar(select(Invoice).where(Invoice.olist_id == olist_id))
        origem = item.get("origem") or {}
        order_olist_id = str(origem["id"]) if origem.get("tipo") == "venda" and origem.get("id") else None
        order_id = (db.scalar(select(Order.id).where(Order.olist_id == order_olist_id))
                    if order_olist_id else None)
        if invoice is None:
            invoice = Invoice(olist_id=olist_id)
            db.add(invoice)
        if order_olist_id:
            invoice.order_olist_id = order_olist_id
            invoice.order_id = order_id
        invoice.number = item.get("numero")
        invoice.series = item.get("serie")
        invoice.access_key = item.get("chaveAcesso")
        invoice.status_code = to_int(item.get("situacao")) or 0
        invoice.status_label = invoice_status_label(item.get("situacao"))
        invoice.issued_at = parse_olist_datetime(item.get("dataEmissao"))
        invoice.total_cents = to_cents(item.get("valor"))
        count += 1
    db.commit()
    return count
