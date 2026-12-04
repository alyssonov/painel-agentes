"""Fotos dos anúncios: só endereços https dos servidores de imagem dos próprios marketplaces.

O painel mostra a miniatura direto do servidor do marketplace (sem baixar nem guardar a imagem).
A política de segurança (CSP, app/web/middleware.py) libera só estes servidores em img-src.
"""

from urllib.parse import urlsplit

# Servidores de imagem: Mercado Livre (mlstatic.com) e Shopee (susercontent.com / shopee.com.br).
IMAGE_HOSTS = ("mlstatic.com", "susercontent.com", "shopee.com.br")
CSP_IMAGE_SOURCES = "https://*.mlstatic.com https://*.susercontent.com https://*.shopee.com.br"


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
