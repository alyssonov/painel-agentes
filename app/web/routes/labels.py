"""Etiquetas de envio (Mercado Livre e Shopee) num PDF só, a partir do quadro "Envios de hoje"."""

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.integrations.errors import AuthExpired, IntegrationError
from app.models.user import User
from app.services.labels import build_labels
from app.web.auth import current_user
from app.web.templating import render

router = APIRouter(prefix="/envios")
MAX_LABELS = 200


@router.get("/etiquetas")
def labels(request: Request, envio: list[int] = Query(default=[]), pdf: int = 0, db: Session = Depends(get_db),
           user: User = Depends(current_user)):
    """Abre o PDF das etiquetas. Se alguma não puder sair, mostra o motivo (e o PDF das que saíram)."""
    ids = list(dict.fromkeys(envio))[:MAX_LABELS]
    if not ids:
        return render(request, "labels.html", {"result": None, "error": "Nenhum envio escolhido."}, db=db)
    try:
        result = build_labels(db, ids)
    except (AuthExpired, IntegrationError) as exc:
        return render(request, "labels.html", {"result": None, "error": str(exc)}, db=db)
    if result.printed:
        audit.record(db, actor=f"user:{user.id}", event="etiqueta.impressa", target_type="envio",
                     details={"pedidos": result.printed[:200], "nao_sairam": len(result.failed)})
        db.commit()
    if result.pdf and (pdf or not result.failed):
        return Response(result.pdf, media_type="application/pdf",
                        headers={"Content-Disposition": 'inline; filename="etiquetas.pdf"'})
    return render(request, "labels.html", {"result": result, "ids": ids, "error": None}, db=db)
