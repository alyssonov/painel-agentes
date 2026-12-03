"""Imposto por estado (fica em Vendas por estado): salvar os dados da empresa e a tabela de
alíquotas, e usar a média na precificação. Só muda regras da própria loja (nada externo)."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.agents.config import has_real_data
from app.core import audit
from app.core.db import get_db
from app.models.user import User
from app.services import state_taxes as st
from app.services.pricing_calc import parse_percent
from app.services.store_settings import get_setting, set_setting
from app.web.auth import current_user, verify_csrf
from app.web.templating import flash

router = APIRouter(prefix="/margem/estados/imposto")

BACK = "/margem/estados#uf-imposto"


def fmt_pct(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")


@router.post("", dependencies=[Depends(verify_csrf)])
async def taxes_save(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    form = await request.form()
    cfg = st.load_config(db)
    before = st.TaxConfig(**vars(cfg))
    regime = str(form.get("regime") or "")
    cfg.regime = regime if regime in dict(st.REGIMES) else cfg.regime
    origin = str(form.get("origem") or "").upper()
    cfg.origin = origin if origin in st.RATES else ""
    cfg.cnpj = st.format_cnpj(str(form.get("cnpj") or ""))
    cfg.benefit = form.get("beneficio") == "1"
    cfg.benefit_inter = max(0.0, parse_percent(str(form.get("carga_inter") or "")) or 0.0)
    intra = parse_percent(str(form.get("carga_intra") or ""))
    cfg.benefit_intra = max(0.0, intra) if intra is not None else None
    pis = parse_percent(str(form.get("pis_cofins") or ""))
    cfg.pis_cofins = max(0.0, pis) if pis is not None else st.PIS_COFINS_DEFAULT[cfg.regime]
    cfg.imported = form.get("importado") == "1"
    rates = {}
    for uf, (internal, fcp) in st.RATES.items():
        new_internal = parse_percent(str(form.get(f"interna_{uf}") or ""))
        new_fcp = parse_percent(str(form.get(f"fcp_{uf}") or ""))
        current = cfg.rate(uf)
        pair = [new_internal if new_internal is not None else current[0],
                new_fcp if new_fcp is not None else current[1]]
        if (pair[0], pair[1]) != (internal, fcp):
            rates[uf] = pair
    cfg.rates = rates
    st.save_config(db, cfg)
    audit.record(db, actor=f"user:{user.id}", event="precificacao.imposto_estado",
                 details={"antes": {k: v for k, v in vars(before).items() if k != "rates"},
                          "depois": {k: v for k, v in vars(cfg).items() if k != "rates"},
                          "ajustes_tabela": sorted(rates)})
    db.commit()
    flash(request, "Salvo. O imposto de cada estado foi recalculado.")
    return RedirectResponse(BACK, status_code=303)


@router.post("/usar", dependencies=[Depends(verify_csrf)])
def taxes_use(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Grava a média ponderada como alíquota de impostos da loja (usada no lucro e na precificação)."""
    demo = not has_real_data(db)
    view = st.tax_view(db, demo=demo)
    if view.average is None:
        flash(request, "Ainda não há vendas com estado para calcular a média.", "erro")
        return RedirectResponse(BACK, status_code=303)
    before = float(get_setting(db, "tax_rate_pct") or 0)
    value = round(view.average, 2)
    set_setting(db, "tax_rate_pct", value)
    set_setting(db, "tax_rate_is_demo", demo)
    audit.record(db, actor=f"user:{user.id}", event="loja.imposto", target_type="regra", target_id="tax_rate_pct",
                 details={"antes": before, "depois": value, "origem": "imposto_por_estado"})
    db.commit()
    flash(request, f"Pronto: a alíquota de impostos da loja agora é {fmt_pct(value)}%.")
    return RedirectResponse(BACK, status_code=303)
