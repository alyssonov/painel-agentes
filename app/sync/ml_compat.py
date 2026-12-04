"""Compatibilidade (veículos) dos anúncios do Mercado Livre → banco local. Só LEITURA.

Documentação oficial "Compatibilidades entre itens e produtos de Autopeças", consultada em
30/11/2026 (texto colado pelo usuário):
  https://developers.mercadolivre.com.br/pt_br/compatibilidades-itens-e-produtos-de-autopecas
- GET /items/{id}/compatibilities — veículos do anúncio. Os informados pela loja vêm com
  o nome completo; os do catálogo do ML vêm resumidos por marca (id nulo + "total");
- GET /users/{id}/items/search?tags=incomplete_compatibilities — anúncios em que o ML
  EXIGE compatibilidade e ela falta (risco de o anúncio ser pausado);
- GET /users/{id}/items/search?tags=pending_compatibilities — anúncios com sugestões de
  veículos do ML esperando aceite (aceitar é escrita: fica para as ações com aprovação).

Com os veículos informados pela loja, o painel preenche a compatibilidade do cadastro
complementar do produto QUANDO ELA ESTÁ VAZIA (nunca sobrescreve o que alguém escreveu).
"""

import logging
import re
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.alerts import AlertSpec, sync_alerts
from app.integrations.errors import AuthExpired, IntegrationError, TemporaryError
from app.integrations.mercadolivre.client import MLClient
from app.models import Listing, ListingCompat, Product
from app.models.enums import AlertSeverity, Channel
from app.services.products import BRANDS, extra_for, snapshot
from app.sync.common import get_cursor, set_cursor
from app.core.text import plural

logger = logging.getLogger("sync.ml.compat")

TAGS_EVERY = timedelta(hours=6)
RECHECK = timedelta(days=7)
PER_RUN = 60  # anúncios lidos por rodada (o resto na próxima)
MAX_VEHICLES = 300
ALERT_SOURCE = "compatibilidade"
_YEAR = re.compile(r"\b(19[5-9]\d|20\d\d)\b")


def vehicle_parts(name: str) -> tuple[str, str, int | None] | None:
    """"Honda CG 160 Fan 2018" → ("Honda", "CG 160 Fan", 2018). None se não der para separar."""
    text = " ".join((name or "").split())
    if not text:
        return None
    brand = next((b for b in BRANDS if text.lower().startswith(b.lower() + " ")), None)
    rest = text[len(brand):].strip() if brand else text.partition(" ")[2]
    brand = brand or text.partition(" ")[0]
    match = _YEAR.search(rest)
    year = int(match.group(1)) if match else None
    model = (rest[:match.start()] if match else rest).strip(" -")
    return (brand, model, year) if brand and model else None


def vehicles_to_compat(names: list[str]) -> list[dict]:
    """Junta os veículos por marca e modelo, com o intervalo de anos (formato do cadastro)."""
    groups: dict[tuple[str, str], list[int]] = {}
    for name in names:
        parts = vehicle_parts(name)
        if not parts:
            continue
        brand, model, year = parts
        years = groups.setdefault((brand, model), [])
        if year:
            years.append(year)
    out = []
    for (brand, model), years in sorted(groups.items()):
        item = {"marca": brand, "modelo": model}
        if years:
            item["de"], item["ate"] = min(years), max(years)
        out.append(item)
    return out


def _row(db: Session, item_id: str) -> ListingCompat:
    row = db.scalar(select(ListingCompat).where(ListingCompat.channel == Channel.ML, ListingCompat.item_id == item_id))
    if row is None:
        row = ListingCompat(channel=Channel.ML, item_id=item_id, brands=[], vehicles=[])
        db.add(row)
    return row


def sync_compatibilities(db: Session, client: MLClient, account, seller_id: str, started) -> int:
    """Lê as marcas (avisos) e a compatibilidade de até PER_RUN anúncios. Devolve quantos leu."""
    last_tags = get_cursor(account, "cursor_compat_tags")
    if not last_tags or started - last_tags >= TAGS_EVERY:
        _sync_tags(db, client, seller_id)
        set_cursor(account, "cursor_compat_tags", started)
        db.commit()
    item_ids = list(dict.fromkeys(db.scalars(select(Listing.item_id).where(
        Listing.channel == Channel.ML, Listing.status == "active"))))
    if not item_ids:
        return 0
    known = {r.item_id: r for r in db.scalars(select(ListingCompat).where(ListingCompat.channel == Channel.ML))}
    due = [i for i in item_ids if i not in known or not known[i].checked_at
           or started - known[i].checked_at >= RECHECK]
    read = 0
    for item_id in due[:PER_RUN]:
        try:
            products = client.get_item_compatibilities(item_id)
        except AuthExpired:
            raise
        except TemporaryError as exc:
            logger.warning("Mercado Livre pediu pausa nas compatibilidades (%s).", exc)
            break
        except IntegrationError as exc:  # categoria sem compatibilidade etc.
            products = []
            logger.info("Compatibilidade de %s indisponível: %s", item_id, exc)
        row = _row(db, item_id)
        vehicles, brands = [], {}
        for p in products:
            name = str(p.get("catalog_product_name") or "").strip()
            if not name:
                continue
            if p.get("id") is None and p.get("total") is not None:  # resumo do catálogo do ML
                brands[name] = brands.get(name, 0) + int(p.get("total") or 0)
            else:
                vehicles.append(name)
                brand = (vehicle_parts(name) or (name.split(" ")[0], "", None))[0]
                brands[brand] = brands.get(brand, 0) + 1
        row.vehicles = vehicles[:MAX_VEHICLES]
        row.brands = [{"marca": b, "total": n} for b, n in sorted(brands.items(), key=lambda x: -x[1])]
        row.total = sum(brands.values())
        row.checked_at = started
        _fill_products(db, item_id, vehicles)
        read += 1
        if read % 20 == 0:
            db.commit()
    db.commit()
    _alerts(db)
    db.commit()
    return read


def _sync_tags(db: Session, client: MLClient, seller_id: str) -> None:
    for tag, attr in (("incomplete_compatibilities", "incomplete"), ("pending_compatibilities", "pending")):
        try:
            flagged = set(client.iter_my_item_ids(seller_id, tags=tag))
        except (AuthExpired, TemporaryError):
            raise
        except IntegrationError as exc:
            logger.warning("Busca por %s falhou: %s", tag, exc)
            continue
        for row in db.scalars(select(ListingCompat).where(ListingCompat.channel == Channel.ML,
                                                          getattr(ListingCompat, attr).is_(True))):
            if row.item_id not in flagged:
                setattr(row, attr, False)
        for item_id in flagged:
            setattr(_row(db, item_id), attr, True)


def _fill_products(db: Session, item_id: str, vehicles: list[str]) -> None:
    """Compatibilidade do cadastro vazia → usa a do anúncio (nunca sobrescreve)."""
    compat = vehicles_to_compat(vehicles)
    if not compat:
        return
    product_ids = {pid for pid in db.scalars(select(Listing.product_id).where(
        Listing.channel == Channel.ML, Listing.item_id == item_id, Listing.product_id.is_not(None)))}
    for pid in product_ids:
        product = db.get(Product, pid)
        if product is None:
            continue
        extra = extra_for(db, product)
        if extra.compatibility:
            continue
        before = snapshot(extra)
        extra.compatibility = compat
        audit.record(db, actor="system", event="produto.cadastro_alterado", target_type="produto",
                     target_id=pid, details={**audit.changes(before, snapshot(extra)),
                                             "origem": f"compatibilidade do anúncio {item_id} no Mercado Livre"})


def _alerts(db: Session) -> None:
    incomplete = list(db.scalars(select(ListingCompat).where(ListingCompat.channel == Channel.ML,
                                                             ListingCompat.incomplete.is_(True))))
    pending = db.scalars(select(ListingCompat).where(ListingCompat.channel == Channel.ML,
                                                     ListingCompat.pending.is_(True))).all()
    specs = []
    if incomplete:
        sample = ", ".join(r.item_id for r in incomplete[:6]) + ("…" if len(incomplete) > 6 else "")
        specs.append(AlertSpec("incompleta", AlertSeverity.WARNING,
                               f"{plural(len(incomplete), 'anúncio')} sem a compatibilidade que o Mercado Livre exige",
                               f"Risco de o anúncio ser pausado. {sample}. Veja em Operação → Anúncios.",
                               target_type="anuncio"))
    if pending:
        specs.append(AlertSpec("sugestoes", AlertSeverity.INFO,
                               f"{plural(len(pending), 'anúncio')} com veículos sugeridos pelo Mercado Livre",
                               "O Mercado Livre sugeriu veículos compatíveis. Aceitar ajuda a vender mais "
                               "(por enquanto, no Mercado Livre: editar anúncio → Compatibilidades).",
                               target_type="anuncio"))
    sync_alerts(db, ALERT_SOURCE, specs)

