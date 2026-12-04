"""Anúncios sem produto ligado e produtos sem anúncio. Só leitura."""

from app.core.db import utcnow
from app.models import Listing, Product
from app.models.enums import Channel
from app.services.unlinked import unlinked_view


def _li(db, ext, channel=Channel.ML, sku=None, title="Anúncio", product=None, status="active"):
    li = Listing(channel=channel, external_id=ext, item_id=ext, title=title, sku=sku, status=status,
                 synced_at=utcnow(), product_id=product.id if product else None)
    db.add(li)
    return li


def test_sugestoes_e_produtos_sem_anuncio(db):
    capa = Product(sku="CAP-001", name="Capa de banco moto preta", is_demo=False)
    luva = Product(sku="LUVA-X", name="Luva de couro", is_demo=False)
    pai = Product(sku="PAI", name="Pai de variações", variation_kind="P", is_demo=False)
    velho = Product(sku="VELHO", name="Inativo", is_active=False, is_demo=False)
    db.add_all([capa, luva, pai, velho])
    db.commit()
    _li(db, "1", sku="cap-001 ")                     # só maiúsculas: liga na próxima leitura
    _li(db, "2", sku="CAP001")                       # só símbolos
    _li(db, "3", sku="LUVA-Y")                       # parecido
    _li(db, "4", title="Capa de banco moto preta")   # sem SKU, pelo nome
    _li(db, "5", sku="ZZZ", title="Outra coisa")     # nada parecido
    _li(db, "6", sku="X", status="closed")           # encerrado: fora
    _li(db, "7", channel=Channel.SHOPEE, sku="LUVA-X", product=luva)
    _li(db, "8", channel=Channel.ML, sku="LUVA-X", product=luva)
    db.commit()
    v = unlinked_view(db)
    rows = {r.listing.external_id: r for r in v.listings}
    assert set(rows) == {"1", "2", "3", "4", "5"} and v.listings_total == 5
    assert rows["1"].suggestion is capa and "próxima leitura" in rows["1"].todo
    assert rows["2"].suggestion is capa and "símbolos" in rows["2"].todo
    assert rows["3"].suggestion is luva
    assert rows["4"].suggestion is capa and "sem SKU" in rows["4"].todo
    assert rows["5"].suggestion is None and "não existe no Olist" in rows["5"].todo
    # Produto sem anúncio: só os vendáveis; a luva tem nos dois, a capa falta nos dois.
    assert [(r.product.sku, r.missing) for r in v.products] == [("CAP-001", ["Mercado Livre", "Shopee"])]
    assert v.products[0].todo == "Anunciar no Mercado Livre e na Shopee"


def test_pagina(logged_client, db):
    _li(db, "9", sku="ABC", title="Retrovisor")
    db.commit()
    html = logged_client.get("/anuncios/sem-ligacao").text
    assert "Anúncio sem produto" in html and "Retrovisor" in html and "Sem ligação" in html
    assert "Produto sem anúncio" in logged_client.get("/anuncios/sem-ligacao?aba=produto").text


def test_sku_do_ml_sem_diferenciar_maiusculas(db):
    from types import SimpleNamespace

    from app.sync.ml_sync import sync_listings

    p = Product(sku="CAP-001", name="Capa", is_demo=False)
    db.add(p)
    db.commit()

    class FakeML:
        def iter_my_item_ids(self, seller_id):
            return ["MLB1"]

        def get_items_full(self, ids):
            return [{"id": "MLB1", "title": "Capa", "price": 10, "status": "active", "available_quantity": 2,
                     "seller_custom_field": " cap-001 "}]

    account = SimpleNamespace(extra={})
    sync_listings(db, FakeML(), account, "1", utcnow())
    li = db.query(Listing).one()
    assert li.product_id == p.id
