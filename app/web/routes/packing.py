"""Conferência de embalagem com leitor de código de barras (Operação → Pedidos → Conferir embalagem)."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.models import Order, Product
from app.models.user import User
from app.services.packing import clean_code, find_order, learn_code, order_payload
from app.web.auth import current_user, verify_csrf
from app.web.templating import render

router = APIRouter(prefix="/envios/conferir")


@router.get("")
def packing_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return render(request, "packing.html", {"can_learn": user.can("editar_produtos")}, db=db)


@router.get("/pedido")
def packing_order(codigo: str = "", db: Session = Depends(get_db), user: User = Depends(current_user)):
    """O pedido da etiqueta bipada e o que precisa ir na caixa."""
    order = find_order(db, codigo)
    if order is None:
        return JSONResponse({"erro": f"Nenhum pedido com o código {clean_code(codigo) or '(vazio)'}."}, status_code=404)
    return JSONResponse(order_payload(db, order), headers={"Cache-Control": "no-store"})


@router.post("/ok", dependencies=[Depends(verify_csrf)])
async def packing_done(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Registra no Histórico que o pedido foi conferido (nada muda no pedido nem nos marketplaces)."""
    data = await request.json()
    order = db.get(Order, int(data.get("pedido_id") or 0))
    if order is None:
        return JSONResponse({"erro": "Pedido não encontrado."}, status_code=404)
    audit.record(db, actor=f"user:{user.id}", event="conferencia.ok", target_type="pedido", target_id=order.id,
                 details={"pedido": order.external_id, "itens": int(data.get("itens") or 0),
                          "bipes_errados": int(data.get("errados") or 0)})
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/codigo", dependencies=[Depends(verify_csrf)])
async def packing_learn(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Ensina ao painel que um código de barras é de um produto (cadastro complementar)."""
    from app.services.products import snapshot, extra_for

    data = await request.json()
    product = db.get(Product, int(data.get("produto_id") or 0))
    code = clean_code(data.get("codigo"))
    if product is None or not code:
        return JSONResponse({"erro": "Produto ou código inválido."}, status_code=400)
    before = snapshot(extra_for(db, product))
    if learn_code(db, product, code):
        audit.record(db, actor=f"user:{user.id}", event="produto.cadastro_alterado", target_type="produto",
                     target_id=product.id, details={**audit.changes(before, snapshot(extra_for(db, product))),
                                                    "codigo_de_barras": code, "origem": "conferência de embalagem"})
        db.commit()
    return JSONResponse({"ok": True})
