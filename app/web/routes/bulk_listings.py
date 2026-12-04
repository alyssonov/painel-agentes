"""Ações em massa nos anúncios (Mercado Livre e Shopee): escolher, propor e aprovar em lote."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.core import actions, audit
from app.core.db import get_db
from app.integrations.errors import IntegrationError
from app.models import Action
from app.models.enums import ActionStatus
from app.models.user import User
from app.services.bulk_listings import ACTIONS, MAX_SELECT, find, pending, propose
from app.services.pricing_calc import parse_percent
from app.web.auth import current_user, verify_csrf
from app.web.templating import flash, render
from app.core.text import plural, plural_words

router = APIRouter(prefix="/anuncios/massa")
CHANNELS = [("", "Todos"), ("ml", "Mercado Livre"), ("shopee", "Shopee")]
STATUSES = [("", "Ativos e pausados"), ("active", "Só ativos"), ("paused", "Só pausados")]


@router.get("")
def page(request: Request, busca: str = "", canal: str = "", situacao: str = "", ver: str = "",
         db: Session = Depends(get_db), user: User = Depends(current_user)):
    rows = find(db, q=busca.strip()[:80], channel=canal, status=situacao) if ver else []
    return render(request, "bulk_listings.html", {
        "rows": rows, "shown": bool(ver), "busca": busca, "canal": canal, "situacao": situacao,
        "channels": CHANNELS, "statuses": STATUSES, "actions_list": ACTIONS, "pending": pending(db),
        "max_select": MAX_SELECT,
    }, db=db)


def _vehicle(form) -> tuple[dict | None, str | None]:
    """Moto digitada no formulário: marca, modelo e (opcional) anos de/até."""
    brand = " ".join(str(form.get("marca", "")).split())[:60]
    model = " ".join(str(form.get("modelo_moto", "")).split())[:80]
    if not brand or not model:
        return None, "Informe a marca e o modelo da moto (ex.: Honda e CG 160)."
    try:
        de = int(str(form.get("ano_de", "")).strip()) if str(form.get("ano_de", "")).strip() else None
        ate = int(str(form.get("ano_ate", "")).strip()) if str(form.get("ano_ate", "")).strip() else de
    except ValueError:
        return None, "Use anos com 4 números (ex.: 2016 e 2024)."
    if de and (not 1950 <= de <= 2100 or not ate or ate < de or ate > 2100):
        return None, "Anos inválidos: o “até” precisa ser igual ou depois do “de”."
    if de and ate - de >= 10:
        return None, "No máximo 10 anos por vez (limite do Mercado Livre). Faça em duas partes."
    return {"marca": brand, "modelo": model, "de": de, "ate": ate if de else None}, None


@router.post("/propor", dependencies=[Depends(verify_csrf)])
async def propose_route(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    form = await request.form()
    action = str(form.get("acao", ""))
    ids = [int(v) for v in form.getlist("anuncio") if str(v).isdigit()]
    back = "/anuncios/massa"
    if action not in ACTIONS or not ids:
        flash(request, "Marque os anúncios e escolha a ação.", "erro")
        return RedirectResponse(back, status_code=303)
    value = 0.0
    if action in ("preco_reajuste", "preco_margem"):
        value = parse_percent(str(form.get("valor", "")))
        limits = (-50, 100) if action == "preco_reajuste" else (0, 80)
        if value is None or not limits[0] <= value <= limits[1]:
            flash(request, f"Informe um valor entre {limits[0]}% e {limits[1]}%.", "erro")
            return RedirectResponse(back, status_code=303)
    model = str(form.get("modelo", "")).strip()
    if action == "compat_copiar" and not model:
        flash(request, "Informe o número do anúncio modelo (de onde copiar os veículos).", "erro")
        return RedirectResponse(back, status_code=303)
    vehicle = None
    if action == "compat_veiculo":
        vehicle, error = _vehicle(form)
        if error:
            flash(request, error, "erro")
            return RedirectResponse(back, status_code=303)
    result = propose(db, action, ids, value=value, ending_90=form.get("final90") == "1", from_item_id=model,
                     vehicle=vehicle)
    audit.record(db, actor=f"user:{user.id}", event="anuncios.massa_proposta",
                 details={"acao": ACTIONS[action], "escolhidos": len(ids), "propostas": result.created,
                          "pulados": len(result.skipped or [])})
    db.commit()
    if action == "texto_ia":
        msg = (f"{plural(result.created, 'anúncio')} na fila do agente de Anúncios (algumas sugestões por hora). "
               "Mercado Livre: aprove em Operação → Anúncios. Shopee: aprove aqui embaixo.")
    else:
        msg = f"{plural(result.created, 'mudança criada')} para aprovação. Confira abaixo e aprove."
    if result.skipped:
        msg += f" {len(result.skipped)} ficaram de fora: " + "; ".join(result.skipped[:4]) + \
               ("…" if len(result.skipped) > 4 else "")
    flash(request, msg, "ok" if result.created else "erro")
    return RedirectResponse(back + "#pendentes", status_code=303)


@router.post("/decidir", dependencies=[Depends(verify_csrf)])
async def decide(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Aprova ou descarta várias de uma vez (cada uma passa pelo ActionGateway)."""
    form = await request.form()
    decision = str(form.get("decisao", ""))
    ids = [int(v) for v in form.getlist("acao") if str(v).isdigit()][:MAX_SELECT]
    if decision not in ("aprovar", "descartar") or not ids:
        flash(request, "Marque as mudanças e escolha aprovar ou descartar.", "erro")
        return RedirectResponse("/anuncios/massa#pendentes", status_code=303)
    allowed = {a.id for a, _l in pending(db)}
    done = failed = 0
    for action in db.query(Action).filter(Action.id.in_([i for i in ids if i in allowed])):
        try:
            if decision == "aprovar":
                actions.approve(db, action, actor=f"user:{user.id}")
                failed += action.status == ActionStatus.FAILED
                done += action.status != ActionStatus.FAILED
            else:
                actions.reject(db, action, actor=f"user:{user.id}", reason="Descartada em lote")
                done += 1
        except (actions.ActionNotAllowed, IntegrationError):
            failed += 1
        db.commit()  # uma por vez: se o marketplace falhar no meio, as anteriores ficam registradas
    verb = plural_words(done, "aprovada" if decision == "aprovar" else "descartada")
    msg = f"{plural(done, 'mudança')} {verb}."
    if failed:
        msg += f" {failed} não deu certo (veja o motivo na lista)."
    flash(request, msg, "erro" if failed and not done else "ok")
    return RedirectResponse("/anuncios/massa#pendentes", status_code=303)

