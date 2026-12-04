"""Anúncios sem produto ligado e produtos do Olist sem anúncio. Só leitura.

A ligação anúncio → produto é pelo SKU (sem diferenciar maiúsculas nem espaços nas pontas), feita
na leitura dos anúncios (app/sync/ml_sync.py e app/sync/shopee_listings.py). Anúncio sem produto
fica sem custo e sem estoque do Olist (lucro e avisos de estoque erram); aqui a pessoa vê quais são,
o SKU parecido no Olist e o que fazer. O painel não muda SKU em lugar nenhum: corrige-se no
marketplace ou no Olist.
"""

import difflib
import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Listing, Product
from app.models.enums import CHANNEL_LABELS, Channel
from app.services.products import latest_stock
from app.services.search import normalize

MAX_ROWS = 300
SKU_CUTOFF = 0.8     # parecença mínima entre SKUs (0 a 1)
TITLE_CUTOFF = 0.75  # parecença mínima entre o título do anúncio e o nome do produto


def _sku_key(sku: str | None) -> str:
    """SKU só com letras e números, minúsculo: "CAP-01 " e "cap01" viram a mesma chave."""
    return re.sub(r"[^0-9a-z]", "", normalize(sku or ""))


@dataclass
class UnlinkedListing:
    listing: Listing
    suggestion: Product | None
    todo: str

    @property
    def channel_label(self) -> str:
        return CHANNEL_LABELS.get(self.listing.channel, self.listing.channel)


@dataclass
class ProductWithout:
    product: Product
    stock: int
    missing: list[str]  # marketplaces onde falta anúncio

    @property
    def todo(self) -> str:
        where = {"Mercado Livre": "no Mercado Livre", "Shopee": "na Shopee"}
        return "Anunciar " + " e ".join(where.get(m, m) for m in self.missing)


@dataclass
class UnlinkedView:
    listings: list[UnlinkedListing]
    listings_total: int
    products: list[ProductWithout]
    products_total: int
    channels: list[str]


def _sellable(db: Session, demo: bool) -> list[Product]:
    """Produtos que se vendem: ativos e que não são o "pai" de variações."""
    return [p for p in db.scalars(select(Product).where(Product.is_demo.is_(demo), Product.is_active.is_(True)))
            if p.variation_kind != "P"]


def _suggest(listing: Listing, by_lower: dict[str, Product], by_key: dict[str, Product],
             names: dict[str, Product]) -> tuple[Product | None, str]:
    channel = CHANNEL_LABELS.get(listing.channel, listing.channel)
    sku = (listing.sku or "").strip()
    if sku:
        exact = by_lower.get(sku.lower())
        if exact is not None:
            return exact, "Será ligado sozinho na próxima leitura dos anúncios."
        same = by_key.get(_sku_key(sku))
        if same is not None:
            return same, f"O SKU difere do Olist só nos símbolos: deixe igual a {same.sku} no anúncio ou no Olist."
        close = difflib.get_close_matches(_sku_key(sku), list(by_key), n=1, cutoff=SKU_CUTOFF)
        if close:
            p = by_key[close[0]]
            return p, f"Confira se é {p.sku}: se for, corrija o SKU no anúncio ou no Olist."
        found = _by_title(listing, names)
        if found is not None:
            return found, f"Este SKU não existe no Olist. Pelo nome, talvez seja {found.sku}: corrija o SKU."
        return None, "Este SKU não existe no Olist: cadastre o produto no Olist ou corrija o SKU no anúncio."
    found = _by_title(listing, names)
    if found is not None:
        return found, f"Anúncio sem SKU: coloque {found.sku} no anúncio (no {channel})."
    return None, f"Anúncio sem SKU: coloque no anúncio (no {channel}) o SKU do produto no Olist."


def _by_title(listing: Listing, names: dict[str, Product]) -> Product | None:
    title = normalize(f"{listing.title} {listing.variation_label or ''}").strip()
    close = difflib.get_close_matches(title, list(names), n=1, cutoff=TITLE_CUTOFF)
    return names[close[0]] if close else None


def unlinked_view(db: Session, *, demo: bool = False) -> UnlinkedView:
    products = _sellable(db, demo)
    by_key = {}
    for p in products:
        by_key.setdefault(_sku_key(p.sku), p)
    by_key.pop("", None)
    names = {normalize(p.name).strip(): p for p in products}
    by_lower = {p.sku.strip().lower(): p for p in products if p.sku}
    open_listings = list(db.scalars(select(Listing).where(Listing.status != "closed")
                                    .order_by(Listing.channel, Listing.title)))
    channels = [c for c in (Channel.ML, Channel.SHOPEE) if any(li.channel == c for li in open_listings)]

    loose = [li for li in open_listings if li.product_id is None]
    rows = []
    for li in loose[:MAX_ROWS]:
        suggestion, todo = _suggest(li, by_lower, by_key, names)
        rows.append(UnlinkedListing(li, suggestion, todo))

    linked: dict[int, set[str]] = {}
    for li in open_listings:
        if li.product_id:
            linked.setdefault(li.product_id, set()).add(li.channel)
    stock = latest_stock(db)
    without = []
    for p in products:
        missing = [CHANNEL_LABELS[c] for c in channels if c not in linked.get(p.id, set())]
        if missing:
            without.append(ProductWithout(p, stock.get(p.id, 0), missing))
    without.sort(key=lambda r: (-r.stock, r.product.name))
    return UnlinkedView(rows, len(loose), without[:MAX_ROWS], len(without), [CHANNEL_LABELS[c] for c in channels])
