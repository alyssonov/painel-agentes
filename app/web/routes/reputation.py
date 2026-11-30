"""Reputação: indicadores do Mercado Livre e da Shopee lado a lado (só leitura)."""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.user import User
from app.services.reputation import reputation_view
from app.web.auth import current_user
from app.web.templating import render

router = APIRouter()


@router.get("/reputacao")
def reputation_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return render(request, "reputation.html", reputation_view(db), db=db)
