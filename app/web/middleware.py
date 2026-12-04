"""Cabeçalhos de segurança aplicados a todas as respostas."""

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.config import get_settings
from app.core.images import CSP_IMAGE_SOURCES, olist_image_hosts

# Só arquivos do próprio painel: nada de scripts ou estilos de terceiros. Imagens: também as
# miniaturas dos anúncios, direto dos servidores de imagem do Mercado Livre e da Shopee, e as fotos
# dos produtos no Olist (só os servidores que aparecem nas fotos guardadas, app/core/images.py).
def _csp(extra_hosts: tuple[str, ...]) -> str:
    extra = "".join(f" https://{h}" for h in extra_hosts)
    return ("default-src 'self'; script-src 'self'; style-src 'self'; "
            f"img-src 'self' data: {CSP_IMAGE_SOURCES}{extra}; "
            "font-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'self'")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", _csp(olist_image_hosts()))
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if get_settings().session_cookie_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.url.path not in ("/saude",) and not request.url.path.startswith("/static"):
            # Páginas com dados da loja não devem ficar em cache do navegador.
            response.headers.setdefault("Cache-Control", "no-store")
        return response
