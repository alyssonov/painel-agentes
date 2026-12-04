"""Fotos dos anúncios: só endereços https dos servidores de imagem dos próprios marketplaces.

O painel mostra a miniatura direto do servidor do marketplace (sem baixar nem guardar a imagem).
A política de segurança (CSP, app/web/middleware.py) libera só estes servidores em img-src.
"""

import logging
import time
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

# Servidores de imagem: Mercado Livre (mlstatic.com) e Shopee (susercontent.com / shopee.com.br).
IMAGE_HOSTS = ("mlstatic.com", "susercontent.com", "shopee.com.br")
CSP_IMAGE_SOURCES = "https://*.mlstatic.com https://*.susercontent.com https://*.shopee.com.br"


IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif")


MAX_OLIST_IMAGES = 12


def olist_image_urls(anexos) -> list[str]:
    """Todas as imagens dos anexos do produto no Olist (campo "anexos" do GET /produtos/{id}), na ordem.

    O servidor das imagens do Olist não é fixo (pode ser um endereço externo cadastrado pela loja),
    então aceita qualquer servidor público em https, desde que o arquivo seja imagem (pela extensão;
    PDF e outros anexos ficam de fora). Endereço de IP, "localhost" e afins são recusados.
    """
    out: list[str] = []
    for anexo in anexos if isinstance(anexos, list) else []:
        url = anexo.get("url") if isinstance(anexo, dict) else None
        if not url or not isinstance(url, str):
            continue
        url = url.strip()
        if url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if (parts.scheme != "https" or "." not in host or host.endswith(".local") or host == "localhost"
                or host.replace(".", "").isdigit() or ":" in host or len(url) > 500):
            continue
        if parts.path.lower().endswith(IMAGE_EXTENSIONS) and url not in out:
            out.append(url)
            if len(out) >= MAX_OLIST_IMAGES:
                break
    return out


def olist_image_url(anexos) -> str | None:
    """Primeira imagem dos anexos do produto no Olist (a foto principal)."""
    urls = olist_image_urls(anexos)
    return urls[0] if urls else None


def image_host(url: str | None) -> str | None:
    """Servidor (host) de um endereço de foto, para liberar na política de segurança (CSP)."""
    host = (urlsplit(url).hostname or "").lower() if url else ""
    return host if host and all(c.isalnum() or c in ".-" for c in host) else None


def safe_image_url(url: str | None) -> str | None:
    """Devolve o endereço da foto em https se ele for de um servidor de imagem conhecido; senão None."""
    if not url or not isinstance(url, str):
        return None
    url = url.strip()
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not any(host == h or host.endswith("." + h) for h in IMAGE_HOSTS):
        return None
    return url[:300]


# Servidores das fotos do Olist: liberados na CSP só os que aparecem nos produtos guardados
# (lidos do banco a cada 5 min no processo do painel). No máximo MAX_EXTRA_HOSTS servidores.
HOSTS_TTL_SECONDS = 300
MAX_EXTRA_HOSTS = 20
_hosts_cache: dict = {"at": None, "hosts": ()}


def olist_image_hosts() -> tuple[str, ...]:
    """Servidores das fotos do Olist já guardadas (todas as empresas: a CSP vale para o painel todo)."""
    now = time.monotonic()
    if _hosts_cache["at"] is not None and now - _hosts_cache["at"] < HOSTS_TTL_SECONDS:
        return _hosts_cache["hosts"]
    hosts = _hosts_cache["hosts"]
    try:
        from sqlalchemy import select

        from app.core.db import get_sessionmaker
        from app.models import Product
        with get_sessionmaker()() as db:
            urls = set(db.scalars(select(Product.image_url).where(Product.image_url.is_not(None)).distinct()
                                  .execution_options(all_companies=True)))
            for gallery in db.scalars(select(Product.image_urls).where(Product.image_urls.is_not(None))
                                      .execution_options(all_companies=True)):
                urls.update(u for u in gallery or [] if isinstance(u, str))
            hosts = tuple(sorted({h for h in map(image_host, urls) if h}))[:MAX_EXTRA_HOSTS]
    except Exception:  # banco indisponível: segue com a lista anterior
        logger.warning("Não foi possível ler os servidores das fotos do Olist.")
    _hosts_cache.update(at=now, hosts=hosts)
    return hosts


def reset_image_hosts_cache() -> None:
    """Esquece a lista de servidores (usado depois de ler fotos novas e nos testes)."""
    _hosts_cache.update(at=None, hosts=())
