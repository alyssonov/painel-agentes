"""Busca única do topo (Ctrl+K)."""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.user import User
from app.services.global_search import global_search
from app.web.auth import current_user
from app.web.templating import render

router = APIRouter()


@router.get("/busca")
def search_page(request: Request, q: str = "", db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Página de resultados (Enter na caixa de busca, ou sem JavaScript)."""
    return render(request, "search.html", {"q": q, "groups": global_search(db, user, q)}, db=db)


@router.get("/busca/rapida")
def search_quick(request: Request, q: str = "", db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Resultados enquanto digita (lista que abre embaixo da caixa)."""
    return render(request, "partials/search_results.html", {"q": q, "groups": global_search(db, user, q)})
