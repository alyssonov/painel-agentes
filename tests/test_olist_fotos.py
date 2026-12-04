"""Foto do produto vinda do Olist (campo "anexos" do detalhe), com a do anúncio como reserva."""

from app.core import images
from app.core.db import utcnow
from app.core.images import image_host, olist_image_url
from app.models import Listing, Product
from app.models.enums import Channel
from app.services.products import product_thumbnails


def test_so_imagens_publicas_em_https():
    assert olist_image_url([{"url": "http://cdn.loja.com.br/a.JPG"}]) == "https://cdn.loja.com.br/a.JPG"
    assert olist_image_url([{"url": "https://x.com/manual.pdf"}, {"url": "https://x.com/f.webp?v=2"}]) \
        == "https://x.com/f.webp?v=2"
    for bad in ("https://192.168.0.10/a.jpg", "https://localhost/a.jpg", "ftp://x.com/a.jpg",
                "javascript:alert(1)//a.jpg", "https://x.com/arquivo.zip", None, 5):
        assert olist_image_url([{"url": bad}]) is None
    assert olist_image_url(None) is None and olist_image_url("x") is None
    assert image_host("https://Cdn.Loja.com.br/a.jpg") == "cdn.loja.com.br"


def _product(db, sku, image=None):
    p = Product(sku=sku, name=f"Produto {sku}", image_url=image)
    db.add(p)
    db.commit()
    return p


def test_foto_do_olist_vem_antes_da_do_anuncio(db):
    com = _product(db, "A1", "https://fotos.olist-exemplo.com.br/a1.jpg")
    sem = _product(db, "B1")
    for p in (com, sem):
        db.add(Listing(channel=Channel.ML, external_id=f"MLB{p.id}", item_id=f"MLB{p.id}", title="x",
                       product_id=p.id, price_cents=1, status="active", synced_at=utcnow(),
                       thumbnail=f"https://http2.mlstatic.com/{p.sku}.jpg"))
    db.commit()
    photos = product_thumbnails(db)
    assert photos[com.id] == "https://fotos.olist-exemplo.com.br/a1.jpg"
    assert photos[sem.id] == "https://http2.mlstatic.com/B1.jpg"


def test_servidor_da_foto_liberado_na_csp(logged_client, db):
    _product(db, "C1", "https://fotos.olist-exemplo.com.br/c1.png")
    images.reset_image_hosts_cache()
    try:
        r = logged_client.get("/produtos")
        assert "https://fotos.olist-exemplo.com.br/c1.png" in r.text
        assert "https://fotos.olist-exemplo.com.br" in r.headers["content-security-policy"]
    finally:
        images.reset_image_hosts_cache()


def test_galeria_e_lista_de_separacao(logged_client, db):
    from app.core.images import olist_image_urls
    from app.models import Product

    anexos = [{"url": "https://img.olist.com/a.jpg"}, {"url": "https://img.olist.com/a.jpg"},
              {"url": "https://img.olist.com/doc.pdf"}, {"url": "http://img.olist.com/b.png"}]
    assert olist_image_urls(anexos) == ["https://img.olist.com/a.jpg", "https://img.olist.com/b.png"]
    p = Product(sku="FOTO-1", name="Produto com fotos", image_url="https://img.olist.com/a.jpg",
                image_urls=["https://img.olist.com/a.jpg", "https://img.olist.com/b.png"])
    db.add(p)
    db.commit()
    html = logged_client.get(f"/produtos/{p.id}").text
    assert 'data-gallery-main' in html and html.count("data-gallery-thumb=") == 2
    assert 'data-gallery-thumb="https://img.olist.com/b.png"' in html
