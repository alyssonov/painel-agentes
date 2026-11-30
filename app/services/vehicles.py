"""Moto digitada (marca, modelo, anos) → veículos do catálogo de cada marketplace. Só leitura.

- Shopee: v2.product.get_vehicle_list_by_compatibility_detail (Brand → Model → Year), nomes em
  pt-br; a marca e o modelo são achados pelo nome (sem acento, sem diferença de maiúscula).
- Mercado Livre: o domínio de veículos vem do dump de compatibilidades
  (/catalog/dumps/domains/MLB/compatibilities) para o domínio da peça; os atributos de marca,
  modelo e ano vêm da documentação (CARS_AND_VANS: BRAND, MODEL, VEHICLE_YEAR) ou, em outro
  domínio, de /catalog_domains/{domain} (pelo nome do atributo). O ML recebe os nomes (value_name).
"""

from app.integrations.errors import IntegrationError
from app.services.search import normalize

MAX_ML_YEARS = 10  # o ML aceita até 10 famílias por chamada
CARS = {"brand": "BRAND", "model": "MODEL", "year": "VEHICLE_YEAR"}
NAMES = {"brand": ("marca",), "model": ("modelo",), "year": ("ano", "ano do veiculo", "ano do veículo")}


def years(de: int | None, ate: int | None) -> list[int]:
    if not de:
        return []
    return list(range(de, (ate or de) + 1))


def _pick(options: list[dict], name_key: str, wanted: str) -> dict | None:
    target = normalize(wanted)
    exact = [o for o in options if normalize(str(o.get(name_key) or "")) == target]
    if exact:
        return exact[0]
    starts = [o for o in options if normalize(str(o.get(name_key) or "")).startswith(target)]
    return starts[0] if len(starts) == 1 else None


def shopee_vehicles(client, brand: str, model: str, de: int | None, ate: int | None) -> list[dict]:
    """Ids dos veículos da Shopee para a moto digitada (todos os anos se não houver ano)."""
    b = _pick(client.get_vehicles("Brand"), "brand_name", brand)
    if not b:
        raise IntegrationError(f'A Shopee não tem a marca "{brand}" no catálogo de veículos.')
    m = _pick(client.get_vehicles("Model", brand_id=b["brand_id"]), "model_name", model)
    if not m:
        raise IntegrationError(f'A Shopee não tem o modelo "{model}" da {b["brand_name"]}.')
    wanted = set(str(y) for y in years(de, ate))
    if not wanted:
        return [{"brand_id": int(b["brand_id"]), "model_id": int(m["model_id"])}]
    found = [y for y in client.get_vehicles("Year", brand_id=b["brand_id"], model_id=m["model_id"])
             if str(y.get("year_name") or "").strip()[:4] in wanted]
    if not found:
        raise IntegrationError(f"A Shopee não tem {b['brand_name']} {m['model_name']} nesses anos.")
    return [{"brand_id": int(b["brand_id"]), "model_id": int(m["model_id"]), "year_id": int(y["year_id"])}
            for y in found]


def ml_families(client, item_id: str, brand: str, model: str, de: int | None, ate: int | None) -> list[dict]:
    """Famílias de veículos (products_families) do ML para a moto digitada."""
    item = client.get_item(item_id) or {}
    item_domain = item.get("domain_id")
    if not item_domain:
        raise IntegrationError("O Mercado Livre não informou o domínio do anúncio.")
    domain = None
    for entry in client.get_compat_domains(item.get("site_id") or "MLB"):
        if entry.get("domain_id") == item_domain:
            ext = [c for c in entry.get("compatibilities") or [] if c.get("type") == "EXTENSION"]
            domain = (ext or entry.get("compatibilities") or [{}])[0].get("compatible_domain_id")
            break
    if not domain:
        raise IntegrationError("A categoria deste anúncio não aceita compatibilidade no Mercado Livre.")
    attrs = dict(CARS) if domain.endswith("CARS_AND_VANS") else _attr_ids(client.get_catalog_domain(domain))
    base = [{"id": attrs["brand"], "value_name": brand.strip()}, {"id": attrs["model"], "value_name": model.strip()}]
    ys = years(de, ate)
    if len(ys) > MAX_ML_YEARS:
        raise IntegrationError(f"No Mercado Livre, no máximo {MAX_ML_YEARS} anos por vez.")
    if not ys:
        return [{"domain_id": domain, "attributes": base}]
    return [{"domain_id": domain, "attributes": base + [{"id": attrs["year"], "value_name": str(y)}]} for y in ys]


def _attr_ids(domain: dict) -> dict:
    found = {}
    for attr in domain.get("attributes") or []:
        name = normalize(str(attr.get("name") or ""))
        for key, options in NAMES.items():
            if key not in found and name in {normalize(o) for o in options}:
                found[key] = attr.get("id")
    if len(found) < 3:
        raise IntegrationError("Não achei marca, modelo e ano no catálogo de veículos do Mercado Livre.")
    return found
