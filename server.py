from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
import requests
from datetime import datetime
import re

app = FastAPI()

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json",
}

PROMO_KEYWORDS = [
    "2x1", "3x2", "2da", "cupon", "cupón", "oferta", "promo",
    "%", "off", "descuento", "coleccion", "colección", "killer"
]

# Editable según las promos bancarias vigentes en tu sucursal
# Día: 0=Lunes ... 6=Domingo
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

@app.get("/")
def home():
    return FileResponse("index.html")

@app.get("/api/producto/{ean}")
def buscar_producto(ean: str):
    ean = re.sub(r"\D", "", ean)
    if not ean:
        raise HTTPException(status_code=400, detail="EAN inválido")

    url = f"https://www.farmacity.com/api/catalog_system/pub/products/search?fq=alternateIds_Ean:{ean}"
    try:
        r = requests.get(url, headers=HEADERS, timeout=10)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Error consultando Farmacity: {e}")

    if not data:
        # Fallback por búsqueda de texto
        url_ft = f"https://www.farmacity.com/api/catalog_system/pub/products/search?ft={ean}"
        r = requests.get(url_ft, headers=HEADERS, timeout=10)
        data = r.json() if r.ok else []

    if not data:
        return {"encontrado": False, "ean": ean}

    p = data[0]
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
        "ean": ean,
        "nombre": p.get("productName", "Sin nombre"),
        "marca": p.get("brand", ""),
        "categoria": p.get("categories", [""])[0].strip("/"),
        "imagen": imagen,
        "precio_lista": offer.get("ListPrice", 0),
        "precio_venta": offer.get("Price", 0),
        "descuentos": descuentos,
        "promos_clusters": filtrar_clusters(p.get("productClusters", {})),
        "cuotas_sin_interes": extraer_cuotas_sin_interes(offer.get("Installments", [])),
        "stock_online": offer.get("AvailableQuantity", 0),
        "disponible_online": offer.get("IsAvailable", False),
        "promos_bancarias_hoy": PROMOS_BANCARIAS.get(hoy, []),
        "url": p.get("link", ""),
    }
