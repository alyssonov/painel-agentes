"""Atendimento → Devoluções: quantas, quanto, por quê e quais produtos mais voltam (só leitura)."""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.agents.config import has_real_data
from app.core.db import get_db
from app.models.user import User
from app.services.returns import PERIODS, TABS, returns_view
from app.web.auth import current_user
from app.web.templating import render

router = APIRouter()
CHANNELS = [("", "Todos"), ("ml", "Mercado Livre"), ("shopee", "Shopee")]


@router.get("/devolucoes")
def returns_page(request: Request, periodo: str = "30", canal: str = "", aba: str = "todas", motivo: str = "",
                 db: Session = Depends(get_db), user: User = Depends(current_user)):
    periodo = periodo if periodo in PERIODS else "30"
    canal = canal if canal in dict(CHANNELS) else ""
    aba = aba if aba in TABS else "todas"
    view = returns_view(db, days=int(periodo), channel=canal, tab=aba, reason=motivo[:200],
                        demo=not has_real_data(db))
    return render(request, "returns.html", {
        "v": view, "periodo": periodo, "periods": PERIODS, "canal": canal, "channels": CHANNELS,
        "aba": aba, "tabs": TABS, "motivo": motivo[:200],
    }, db=db)
