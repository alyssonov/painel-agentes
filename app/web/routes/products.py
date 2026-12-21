"""Produtos (Operação): dados do Olist (só leitura) + cadastro complementar do Gerente do Ano."""

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.permissions import FINANCE, PRODUCTS
from app.core.timeutil import local_today, to_local
from app.models import Listing, Product
from app.models.product_extra import ProductExtra
from app.models.product_record import ProductRecord
from app.core.db import utcnow
from app.models.user import User
from app.services.pricing_calc import parse_money
from app.services.product_records import (
    FIELDS,
    ORIGINS,
    copy_from_olist,
    differences,
    form_values,
    missing,
)
from app.services.product_records import show as show_record
from app.services.product_records import snapshot as record_snapshot
from app.services.product_records import update_from_form
from app.services.products import (
    COST_DIFF_PCT,
    FILTERS,
    NO_BRAND,
    PAGE,
    brand_options,
    export_csv,
    extra_for,
    format_compatibility,
    import_csv,
    latest_stock,
    list_products,
    listing_brands,
    parse_compatibility,
    set_cost,
    snapshot,
    template_csv,
    to_int,
)
from app.web.auth import current_user, verify_csrf
from app.web.templating import flash, render
from app.core.text import plural, plural_words

router = APIRouter(prefix="/produtos")


def _csv(content: str, name: str) -> Response:
    return Response(content, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/juntos")
def bundles_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Produtos que vendem juntos (sugestão de kits)."""
    from app.agents.config import has_real_data
    from app.services.bundles import DAYS, KIT_DISCOUNT, MIN_TIMES, kit_suggestions, pairs

    found = pairs(db, demo=not has_real_data(db), min_times=MIN_TIMES)
    return render(request, "bundles.html", {"pairs": found, "kits": kit_suggestions(db, found),
                                            "kit_discount": round(KIT_DISCOUNT * 100),
                                            "days": DAYS, "min_times": MIN_TIMES}, db=db)


@router.get("")
def products_page(request: Request, busca: str = "", filtro: str = "", marca: str = "", pagina: int = 1,
                  db: Session = Depends(get_db), user: User = Depends(current_user)):
    filtro = filtro if filtro in FILTERS else ""
    marca = marca.strip()[:80]
    everything = list_products(db)
    rows = list_products(db, busca.strip()[:80], filtro, marca)
    pages = max(1, -(-len(rows) // PAGE))
    pagina = min(max(1, pagina), pages)
    counts = {"sem_compat": sum(1 for r in everything if not (r.extra and r.extra.compatibility)),
              "sem_marca": sum(1 for r in everything if not r.brand),
              "sem_custo": sum(1 for r in everything if r.missing_cost),
              "nao_achado_onix": sum(1 for r in everything if r.extra and r.extra.onix_found is False)}
    return render(request, "products.html", {
        "rows": rows[(pagina - 1) * PAGE: pagina * PAGE], "total": len(rows), "page": pagina, "pages": pages,
        "busca": busca, "filtro": filtro, "filters": FILTERS, "counts": counts, "diff_pct": COST_DIFF_PCT,
        "marca": marca, "brands": brand_options(everything), "no_brand": NO_BRAND,
    }, db=db)


@router.get(".csv")
def products_csv(busca: str = "", filtro: str = "", marca: str = "", db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    rows = list_products(db, busca.strip()[:80], filtro if filtro in FILTERS else "", marca.strip()[:80])
    return _csv(export_csv(rows, with_costs=user.can(FINANCE)), f"produtos-{local_today():%Y-%m-%d}.csv")


@router.get("/modelo.csv")
def template(user: User = Depends(current_user)):
    return _csv(template_csv(), "modelo-cadastro-produtos.csv")


@router.post("/planilha", dependencies=[Depends(verify_csrf)])
async def upload(request: Request, arquivo: UploadFile = File(...), db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    raw = await arquivo.read(2_000_001)
    result, changes = import_csv(db, raw)
    if not user.can(FINANCE):
        # Sem acesso ao financeiro, a planilha não muda custos (só o resto).
        for extra, before, _after in changes:
            if before["custo_onix"] != snapshot(extra)["custo_onix"]:
                db.rollback()
                flash(request, "A planilha tem a coluna de custo, que só quem vê o financeiro pode enviar. "
                               "Tire a coluna custo_onix e envie de novo.", "erro")
                return RedirectResponse("/produtos", status_code=303)
    for extra, before, after in changes:
        audit.record(db, actor=f"user:{user.id}", event="produto.cadastro_alterado", target_type="produto",
                     target_id=extra.product_id, details={**audit.changes(before, after), "origem": "planilha"})
    audit.record(db, actor=f"user:{user.id}", event="produto.planilha_importada",
                 details={"atualizados": result.updated, "sem_mudanca": result.unchanged,
                          "sku_desconhecido": len(result.unknown_skus), "erros": len(result.errors)})
    db.commit()
    msg = f"Planilha lida: {plural(result.updated, 'produto atualizado')}, {result.unchanged} sem mudança."
    if result.unknown_skus:
        msg += f" {plural(len(result.unknown_skus), 'SKU não encontrado', 'SKUs não encontrados')} no Olist: " + ", ".join(result.unknown_skus[:8])
    if result.errors:
        msg += " Atenção: " + " ".join(result.errors[:4]) + (" (e outros)" if len(result.errors) > 4 else "")
    flash(request, msg, "erro" if result.errors else "ok")
    return RedirectResponse("/produtos", status_code=303)


def _missing_costs(db: Session) -> list[tuple[Product, ProductExtra]]:
    """Produtos ativos sem custo ou que o Onix não achou (o "pai" de variações fica de fora)."""
    rows = db.execute(select(Product, ProductExtra).outerjoin(ProductExtra, ProductExtra.product_id == Product.id)
                      .where(Product.is_active.is_(True), Product.is_demo.is_(False)).order_by(Product.name)).all()
    out = []
    for p, e in rows:
        if p.variation_kind == "P":
            continue
        no_cost = not p.cost_cents and not (e and e.onix_cost_cents)
        if no_cost or (e and e.onix_found is False):
            out.append((p, e))
    return out


@router.get("/custos")
def missing_costs_page(request: Request, todos: int = 0, db: Session = Depends(get_db),
                       user: User = Depends(current_user)):
    rows = _missing_costs(db)
    pending = [(p, e) for p, e in rows if not (e and e.onix_cost_cents) and not p.cost_cents]
    not_found = [(p, e) for p, e in rows if e and e.onix_found is False]
    return render(request, "missing_costs.html", {
        "rows": not_found if todos else pending, "pending": len(pending), "total": len(not_found), "todos": bool(todos),
        "can_edit": user.can(PRODUCTS),
    }, db=db)


@router.post("/custos", dependencies=[Depends(verify_csrf)])
async def save_missing_costs(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if not user.can(PRODUCTS):
        flash(request, "Você não tem permissão para editar o cadastro dos produtos.", "erro")
        return RedirectResponse("/produtos/custos", status_code=303)
    form = await request.form()
    saved, errors = 0, []
    for key, raw in form.items():
        if not key.startswith("custo_") or not str(raw).strip():
            continue
        try:
            product = db.get(Product, int(key.removeprefix("custo_")))
        except ValueError:
            continue
        if product is None:
            continue
        cents = parse_money(str(raw).strip())
        if cents is None or cents <= 0:
            errors.append(f"{product.sku}: \"{str(raw)[:20]}\" não é um valor")
            continue
        extra = extra_for(db, product)
        before = snapshot(extra)
        set_cost(extra, cents, manual=True)
        after = snapshot(extra)
        if after != before:
            saved += 1
            audit.record(db, actor=f"user:{user.id}", event="produto.cadastro_alterado", target_type="produto",
                         target_id=product.id, details={**audit.changes(before, after), "origem": "Custos que faltam"})
    db.commit()
    msg = f"{plural(saved, 'custo salvo')}." if saved else "Nenhum custo novo."
    if errors:
        msg += " Não entendi: " + "; ".join(errors[:5]) + ". Use um valor como 18,90."
    flash(request, msg, "erro" if errors else "ok")
    return RedirectResponse("/produtos/custos", status_code=303)


def _ml_compat(db: Session, product_id: int) -> list:
    """Compatibilidade lida dos anúncios do Mercado Livre deste produto."""
    from app.models import Listing, ListingCompat

    pairs = set(db.execute(select(Listing.channel, Listing.item_id).where(Listing.product_id == product_id)).all())
    if not pairs:
        return []
    rows = db.scalars(select(ListingCompat).where(ListingCompat.item_id.in_({i for _c, i in pairs})))
    return [r for r in rows if (r.channel, r.item_id) in pairs]


@router.get("/{product_id}")
def product_page(request: Request, product_id: int, db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    product = db.get(Product, product_id)
    if product is None:
        flash(request, "Produto não encontrado.", "erro")
        return RedirectResponse("/produtos", status_code=303)
    extra = db.scalar(select(ProductExtra).where(ProductExtra.product_id == product.id))
    record = db.scalar(select(ProductRecord).where(ProductRecord.product_id == product.id))
    return render(request, "product.html", {
        "olist_brand": product.brand, "listing_brand": listing_brands(db).get(product.id),
        "p": product, "e": extra, "stock": latest_stock(db).get(product.id),
        "compat_text": format_compatibility(extra.compatibility if extra else []),
        "cost_at": to_local(extra.onix_cost_at).strftime("%d/%m/%Y") if extra and extra.onix_cost_at else None,
        "ml_compat": _ml_compat(db, product.id),
        "photos": _photos(db, product),
        "rec": record, "rec_form": form_values(record), "rec_diff": {d["key"]: d for d in differences(record)},
        "rec_missing": missing(record) if record else [], "rec_fields": FIELDS, "origins": ORIGINS,
        "rec_show": show_record,
        "rec_read_at": to_local(record.olist_read_at).strftime("%d/%m/%Y %H:%M") if record and record.olist_read_at else None,
    }, db=db)


def _photos(db: Session, product: Product) -> list[str]:
    """Fotos do produto: todas as do Olist; sem elas, as miniaturas dos anúncios ligados a ele."""
    photos = list(product.image_urls or ([product.image_url] if product.image_url else []))
    if not photos:
        for thumb, _status in sorted(db.execute(select(Listing.thumbnail, Listing.status).where(
                Listing.product_id == product.id, Listing.thumbnail.is_not(None))).all(), key=lambda r: r[1] != "active"):
            if thumb not in photos:
                photos.append(thumb)
    return photos[:12]


@router.post("/{product_id}", dependencies=[Depends(verify_csrf)])
async def save_product(request: Request, product_id: int, db: Session = Depends(get_db),
                       user: User = Depends(current_user)):
    product = db.get(Product, product_id)
    if product is None:
        flash(request, "Produto não encontrado.", "erro")
        return RedirectResponse("/produtos", status_code=303)
    form = await request.form()
    extra = extra_for(db, product)
    before = snapshot(extra)
    errors = []
    extra.brand = str(form.get("brand", "")).strip()[:80] or None
    extra.supplier = str(form.get("supplier", "")).strip()[:120] or None
    extra.supplier_code = str(form.get("supplier_code", "")).strip()[:64] or None
    extra.notes = str(form.get("notes", "")).strip()[:2000] or None
    for field, attr, hi, label in (("min_stock", "min_stock", 1_000_000, "Estoque mínimo"),
                                   ("lead_time_days", "lead_time_days", 365, "Prazo do fornecedor")):
        raw = str(form.get(field, "")).strip()
        value = to_int(raw, 0, hi) if raw else None
        if raw and value is None:
            errors.append(f"{label}: use um número inteiro.")
        else:
            setattr(extra, attr, value)
    if user.can(FINANCE) and "onix_cost" in form:
        raw = str(form.get("onix_cost", "")).strip()
        cents = parse_money(raw) if raw else None
        if raw and cents is None:
            errors.append("Custo do Onix: use um valor como 18,90.")
        else:
            set_cost(extra, cents, manual=True)
    items, bad = parse_compatibility(str(form.get("compatibility", "")))
    if bad:
        errors.append("Não entendi estas motos: " + "; ".join(bad[:3]) + ". Use: marca modelo ano-ano.")
    else:
        extra.compatibility = items
    if errors:
        db.rollback()
        flash(request, " ".join(errors), "erro")
        return RedirectResponse(f"/produtos/{product_id}", status_code=303)
    after = snapshot(extra)
    if after != before:
        audit.record(db, actor=f"user:{user.id}", event="produto.cadastro_alterado", target_type="produto",
                     target_id=product.id, details=audit.changes(before, after))
    db.commit()
    flash(request, "Cadastro salvo (só no Gerente do Ano; o Olist não foi alterado)." if after != before
          else "Nada mudou.")
    return RedirectResponse(f"/produtos/{product_id}", status_code=303)


# --- Ficha do produto (Etapa 1 do plano de trocar o Olist, 21/12/2026) ---------------------

@router.post("/{product_id}/ficha", dependencies=[Depends(verify_csrf)])
async def save_record(request: Request, product_id: int, db: Session = Depends(get_db),
                      user: User = Depends(current_user)):
    """Salva a ficha do produto. Fica só no Gerente do Ano: o Olist não recebe nada."""
    product = db.get(Product, product_id)
    record = db.scalar(select(ProductRecord).where(ProductRecord.product_id == product_id)) if product else None
    if record is None:
        flash(request, "A ficha deste produto ainda não foi lida do Olist. Tente de novo em alguns minutos.", "erro")
        return RedirectResponse(f"/produtos/{product_id}" if product else "/produtos", status_code=303)
    form = await request.form()
    before = record_snapshot(record)
    errors = update_from_form(record, form, utcnow())
    known = set(db.scalars(select(Product.sku)))
    unknown = [p["sku"] for p in record.kit if p["sku"] not in known]
    if unknown:
        errors.append("Kit: não achei " + plural_words(len(unknown), "o SKU", "os SKUs") + " "
                      + ", ".join(unknown[:3]) + " nos produtos.")
    if any(p["sku"] == product.sku for p in record.kit):
        errors.append("Kit: o produto não pode ser peça dele mesmo.")
    if errors:
        db.rollback()
        flash(request, " ".join(errors), "erro")
        return RedirectResponse(f"/produtos/{product_id}#ficha", status_code=303)
    after = record_snapshot(record)
    if after != before:
        audit.record(db, actor=f"user:{user.id}", event="produto.ficha_alterada", target_type="produto",
                     target_id=product.id, details=audit.changes(before, after))
        db.commit()
        flash(request, "Ficha salva (só no Gerente do Ano; o Olist não foi alterado).")
    else:
        db.rollback()
        flash(request, "Nada mudou.")
    return RedirectResponse(f"/produtos/{product_id}#ficha", status_code=303)


@router.post("/{product_id}/ficha/olist", dependencies=[Depends(verify_csrf)])
def record_from_olist(request: Request, product_id: int, db: Session = Depends(get_db),
                      user: User = Depends(current_user)):
    """Põe na ficha o que o Olist tem hoje (só lê a cópia já guardada; não chama o Olist)."""
    record = db.scalar(select(ProductRecord).where(ProductRecord.product_id == product_id))
    if record is None:
        flash(request, "A ficha deste produto ainda não foi lida do Olist.", "erro")
        return RedirectResponse("/produtos", status_code=303)
    before = record_snapshot(record)
    if copy_from_olist(record, utcnow()):
        audit.record(db, actor=f"user:{user.id}", event="produto.ficha_igual_olist", target_type="produto",
                     target_id=product_id, details=audit.changes(before, record_snapshot(record)))
        db.commit()
        flash(request, "A ficha agora está igual ao Olist.")
    else:
        flash(request, "A ficha já estava igual ao Olist.")
    return RedirectResponse(f"/produtos/{product_id}#ficha", status_code=303)
