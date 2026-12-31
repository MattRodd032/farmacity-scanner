from pathlib import Path
import json
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
import requests
from datetime import datetime, timedelta, timezone
import re
from urllib.parse import quote
import time

app = FastAPI()

# Códigos de barras físicos distintos que corresponden a otro EAN en farmacity.com
EAN_ALIASES = {
    "4006000016719": "4005808555765",  # Nivea Sun Protect & Hydrate FPS 50 x 200 ml
    "7799054070154": "7799054063453",  # Suplemento Dietario Pure Wellness B12 Plus x 30 Comp
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json",
}

PROMO_KEYWORDS = [
    "2x1", "3x2", "2da", "cupon", "cupón", "oferta", "promo",
    "%", "off", "descuento", "coleccion", "colección", "killer"
]

PROMOS_BANCARIAS = {
    0: ["Lunes: Ej. Banco Macro / Naranja X (verificar vigencia y rubro)"],
    1: ["Martes: Ej. Banco Galicia / BBVA (verificar vigencia y rubro)"],
    2: ["Miércoles: Ej. Banco Nación / MODO (verificar vigencia y rubro)"],
    3: ["Jueves: Ej. Tarjeta Naranja / Santander (verificar vigencia y rubro)"],
    4: ["Viernes: Ej. Promos Perfumería / Bancos adheridos"],
    5: ["Sábado: Ej. MODO / Billeteras virtuales"],
    6: ["Domingo: Ej. Promos online / Bancos adheridos"],
}

def limpiar_descuento(texto: str) -> str:
    return re.split(r"#", texto)[0].strip()

def filtrar_clusters(clusters: dict) -> list[str]:
    if not clusters:
        return []
    resultado = []
    for nombre in clusters.values():
        low = nombre.lower()
        if any(k in low for k in PROMO_KEYWORDS):
            resultado.append(nombre)
    return sorted(set(resultado))

def extraer_cuotas_sin_interes(installments: list) -> list[str]:
    mejores = {}
    for item in installments:
        if item.get("InterestRate", 0) == 0:
            nombre = item.get("PaymentSystemName", "")
            cuotas = item.get("NumberOfInstallments", 1)
            valor = item.get("Value", 0)
            if cuotas > 1:
                if nombre not in mejores or cuotas > mejores[nombre][0]:
                    mejores[nombre] = (cuotas, valor)
    salida = []
    for banco, (cuotas, valor) in sorted(mejores.items()):
        salida.append(f"{banco}: hasta {cuotas} cuotas sin interés de ${valor:,.0f}".replace(",", "."))
    return salida

def formatear_producto(p: dict, ean_buscado: str, origen: str = "ean_exacto") -> dict:
    item = p.get("items", [{}])[0]
    seller = item.get("sellers", [{}])[0]
    offer = seller.get("commertialOffer", {})

    descuentos_raw = offer.get("DiscountHighLight", [])
    descuentos = [
        limpiar_descuento(d.get("<Name>k__BackingField", ""))
        for d in descuentos_raw
        if d.get("<Name>k__BackingField")
    ]

    hoy = datetime.now().weekday()
    imagen = ""
    imgs = item.get("images", [])
    if imgs:
        imagen = imgs[0].get("imageUrl", "")

    return {
        "encontrado": True,
        "ean": item.get("ean") or ean_buscado,
        "ean_buscado": ean_buscado,
        "origen_busqueda": origen,
        "nombre": p.get("productName", "Sin nombre"),
        "marca": p.get("brand", ""),
        "categoria": p.get("categories", [""])[0].strip("/"),
        "imagen": imagen,
        "precio_lista": offer.get("ListPrice", 0),
        "precio_venta": offer.get("Price", 0),
        "descuentos": descuentos,
        "promos_clusters": filtrar_clusters(p.get("productClusters", {})),
        "cuotas_sin_interes": extraer_cuotas_sin_interes(offer.get("Installments", [])),
        "promos_bancarias_hoy": PROMOS_BANCARIAS.get(hoy, []),
        "url": p.get("link", ""),
    }

CACHE_PRODUCTOS: dict[str, tuple[float, dict]] = {}
CACHE_TTL_SEG = 900  # 15 minutos

SITIOS_FALLBACK_VTEX = [
    ("simplicity.com.ar", "https://www.simplicity.com.ar"),
    ("getthelook.com.ar", "https://www.getthelook.com.ar"),
    ("thefoodmarket.com.ar", "https://www.thefoodmarket.com.ar"),
]

def consultar_vtex(query_str: str, base_url: str = "https://www.farmacity.com") -> list:
    url = f"{base_url}/api/catalog_system/pub/products/search?{query_str}"
    r = requests.get(url, headers=HEADERS, timeout=10)
    if r.ok:
        return r.json()
    return []

def cache_get(ean: str) -> dict | None:
    item = CACHE_PRODUCTOS.get(ean)
    if not item:
        return None
    ts, data = item
    if time.time() - ts > CACHE_TTL_SEG:
        CACHE_PRODUCTOS.pop(ean, None)
        return None
    return data

def cache_set(ean: str, data: dict) -> dict:
    CACHE_PRODUCTOS[ean] = (time.time(), data)
    return data

def buscar_nombre_externo(ean: str) -> str:
    # 1. Cadenas argentinas VTEX (devuelven el nombre exacto en español)
    sitios_vtex = [
        "https://www.simplicity.com.ar",
        "https://www.getthelook.com.ar",
        "https://www.thefoodmarket.com.ar",
        "https://www.farmaonline.com",
    ]
    for sitio in sitios_vtex:
        try:
            url = f"{sitio}/api/catalog_system/pub/products/search?fq=alternateIds_Ean:{ean}"
            r = requests.get(url, headers=HEADERS, timeout=6)
            if r.ok:
                data = r.json()
                if data:
                    nombre = data[0].get("productName", "").strip()
                    marca = data[0].get("brand", "").strip()
                    if nombre:
                        if marca and marca.lower() not in nombre.lower():
                            return f"{marca} {nombre}"
                        return nombre
        except Exception:
            continue

    # 2. Bases públicas internacionales (respaldo)
    urls = [
        f"https://world.openbeautyfacts.org/api/v0/product/{ean}.json",
        f"https://world.openfoodfacts.org/api/v0/product/{ean}.json",
    ]
    for url in urls:
        try:
            r = requests.get(url, headers=HEADERS, timeout=6)
            if r.ok:
                j = r.json()
                if j.get("status") == 1:
                    prod = j.get("product", {})
                    nombre = prod.get("product_name_es") or prod.get("product_name") or ""
                    marca = prod.get("brands", "").split(",")[0].strip()
                    consulta = f"{marca} {nombre}".strip()
                    if consulta:
                        return consulta
        except Exception:
            continue
    return ""

@app.get("/")
def home():
    return FileResponse("index.html")

@app.get("/api/producto/{ean}")
def buscar_producto(ean: str):
    ean = re.sub(r"\D", "", ean)
    if not ean:
        raise HTTPException(status_code=400, detail="EAN inválido")
    ean_original = ean
    ean = EAN_ALIASES.get(ean, ean)

    en_cache = cache_get(ean_original)
    if en_cache is not None:
        return en_cache

    try:
        # 1. EAN exacto
        data = consultar_vtex(f"fq=alternateIds_Ean:{ean}")
        if data:
            res = formatear_producto(data[0], ean_original, "alias_ean" if ean_original != ean else "ean_exacto")
            return cache_set(ean_original, res)

        # 2. productReference
        data = consultar_vtex(f"fq=productReference:{ean}")
        if data:
            return cache_set(ean_original, formatear_producto(data[0], ean, "product_reference"))

        # 3. Texto libre por EAN
        data = consultar_vtex(f"ft={ean}")
        if data:
            return cache_set(ean_original, formatear_producto(data[0], ean, "texto_ean"))

        # 4. Fallback directo en otros dominios VTEX de Farmacity S.A.
        for dominio, base_url in SITIOS_FALLBACK_VTEX:
            try:
                data = consultar_vtex(f"fq=alternateIds_Ean:{ean}", base_url=base_url)
                if data:
                    res = formatear_producto(data[0], ean_original, f"fallback_{dominio}")
                    res["origen"] = dominio
                    return cache_set(ean_original, res)
            except Exception:
                continue

        # 5. Puente externo -> búsqueda por nombre en Farmacity
        nombre_ext = buscar_nombre_externo(ean)
        if nombre_ext:
            data = consultar_vtex(f"ft={quote(nombre_ext)}")
            if data:
                res = formatear_producto(data[0], ean, "coincidencia_externa")
                res["nombre_externo"] = nombre_ext
                return cache_set(ean_original, res)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Error consultando Farmacity: {e}")

    return {"encontrado": False, "ean": ean}

@app.get("/api/buscar/{texto}")
def buscar_por_texto(texto: str, offset: int = 0, limit: int = 50):
    texto = texto.strip()
    if len(texto) < 3:
        raise HTTPException(status_code=400, detail="Escribí al menos 3 caracteres")
    offset = max(0, offset)
    limit = max(1, min(limit, 50))
    to_idx = offset + limit - 1
    try:
        data = consultar_vtex(f"ft={quote(texto)}&_from={offset}&_to={to_idx}")
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Error consultando Farmacity: {e}")

    resultados = []
    for p in data:
        item = p.get("items", [{}])[0]
        seller = item.get("sellers", [{}])[0]
        offer = seller.get("commertialOffer", {})
        imgs = item.get("images", [])
        descuentos_raw = offer.get("DiscountHighLight", [])
        descuentos = [
            limpiar_descuento(d.get("<Name>k__BackingField", ""))
            for d in descuentos_raw
            if d.get("<Name>k__BackingField")
        ]
        resultados.append({
            "ean": item.get("ean") or p.get("productReference", ""),
            "nombre": p.get("productName", "Sin nombre"),
            "precio_lista": offer.get("ListPrice", 0),
            "precio_venta": offer.get("Price", 0),
            "descuentos": descuentos,
            "promos_clusters": filtrar_clusters(p.get("productClusters", {})),
            "imagen": imgs[0].get("imageUrl", "") if imgs else "",
        })
    return {
        "offset": offset,
        "limit": limit,
        "hay_mas": len(data) == limit,
        "resultados": resultados,
    }


PROMOS_FILE = Path(__file__).parent / "promos.json"
TZ_AR = timezone(timedelta(hours=-3))

def cargar_promos(dia: int | None = None, solo_sucursal: bool = True) -> list[dict]:
    if not PROMOS_FILE.exists():
        return []
    hoy_dt = datetime.now(TZ_AR)
    hoy_str = hoy_dt.strftime("%Y-%m-%d")
    dia_objetivo = hoy_dt.weekday() if dia is None else dia
    es_hoy = (dia_objetivo == hoy_dt.weekday())

    with open(PROMOS_FILE, "r", encoding="utf-8") as f:
        todas = json.load(f)

    resultado = []
    for p in todas:
        if dia_objetivo not in p.get("dias", []):
            continue
        if solo_sucursal and "sucursal" not in p.get("canal", "").lower():
            continue
        if es_hoy:
            if p.get("solo_fecha") and p["solo_fecha"] != hoy_str:
                continue
            if p.get("desde") and hoy_str < p["desde"]:
                continue
            if p.get("hasta") and hoy_str > p["hasta"]:
                continue
        else:
            if p.get("solo_fecha") or p.get("desde") or p.get("hasta"):
                if p.get("hasta") and hoy_str > p["hasta"]:
                    continue
        resultado.append(p)
    return resultado

@app.get("/api/promos")
def obtener_promos(dia: int | None = None, canal: str = "sucursal"):
    hoy_dt = datetime.now(TZ_AR)
    dia_objetivo = hoy_dt.weekday() if dia is None else dia
    solo_sucursal = (canal.lower() == "sucursal")
    return {
        "dia_actual": hoy_dt.weekday(),
        "dia_consultado": dia_objetivo,
        "fecha": hoy_dt.strftime("%Y-%m-%d"),
        "canal": "sucursal" if solo_sucursal else "todos",
        "promos": cargar_promos(dia_objetivo, solo_sucursal),
    }

@app.get("/ping")
@app.head("/ping")
def ping():
    return {"ok": True}
