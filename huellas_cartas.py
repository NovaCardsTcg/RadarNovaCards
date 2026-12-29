"""Huellas de imagen de las cartas, para el escaner de cromeltcg.com.

El escaner compara la foto del movil con las cartas candidatas mirando una
"huella" de cada imagen: la forma del dibujo (64 bits) y sus colores (4x4).
Antes el movil bajaba la imagen de hasta 12 candidatas en cada escaneo para
calcularla; ahora se calcula aqui cada noche y se guarda en `cartas.huella`
(migracion 23, `20261229000000_huellas_cartas.sql`).

La cuenta es la misma que la de la app (`huellaDe` en app/src/lib/escaner.ts y
`huellaDeFuente` en app/src/lib/ocrCarta.ts): se quita un 4 % de borde, se
reduce a 36x50 y se promedia por celdas. Comprobado el 29/12/2026 con 36
cartas: el escaner acierta igual (36 de 36) con esta huella que con la del
navegador.

  python huellas_cartas.py                 calcula las que falten (SUPABASE_URL y SUPABASE_SERVICE_KEY)
  python huellas_cartas.py --minutos 20    para a los 20 minutos (sigue la noche siguiente)
  python huellas_cartas.py --seco          calcula 20 y las ensena, sin guardar
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import io
import os
import re
import sys
import time

import requests
from PIL import Image

URL = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
CLAVE = os.environ.get("SUPABASE_SERVICE_KEY") or ""
UA = "Mozilla/5.0 (compatible; CromelRadar/1.0; +https://cromeltcg.com)"
TCGPLAYER = re.compile(r"^https://tcgplayer-cdn\.tcgplayer\.com/product/\d+_200w\.jpg$")
HILOS = 16
LOTE = 2000

S = requests.Session()
S.headers["User-Agent"] = UA


def log(*a):
    print("[huellas]", *a, flush=True)


def url_imagen(imagen: str) -> str:
    """La misma imagen que mira el movil (imgCarta(c, 'low') en app/src/lib/cartas.ts)."""
    if TCGPLAYER.match(imagen) or imagen.endswith(".png"):
        return imagen
    return imagen.rstrip("/") + "/low.webp"


def huella_de(px: list[tuple[int, int, int]], w: int, h: int) -> tuple[list[int], list[float]]:
    """Copia de huellaDe (app/src/lib/escaner.ts): forma (dhash 8x8) y color 4x4."""
    def media(x0, y0, x1, y1):
        r = g = b = n = 0
        for y in range(int(y0), max(int(y0) + 1, int(y1))):
            for x in range(int(x0), max(int(x0) + 1, int(x1))):
                p = px[y * w + x]
                r += p[0]; g += p[1]; b += p[2]; n += 1
        return r / n, g / n, b / n

    gris = []
    for y in range(8):
        for x in range(9):
            r, g, b = media(x * w / 9, y * h / 8, (x + 1) * w / 9, (y + 1) * h / 8)
            gris.append(0.299 * r + 0.587 * g + 0.114 * b)
    dhash = [1 if gris[y * 9 + x] < gris[y * 9 + x + 1] else 0 for y in range(8) for x in range(8)]
    color: list[float] = []
    for y in range(4):
        for x in range(4):
            color += media(x * w / 4, y * h / 4, (x + 1) * w / 4, (y + 1) * h / 4)
    return dhash, color


def codifica(dhash: list[int], color: list[float]) -> str:
    """16 hex de forma (el primer bit es el mas alto) + 48 colores en 2 hex cada uno.
    La app lo lee con decodificaHuella (app/src/lib/escaner.ts)."""
    v = 0
    for bit in dhash:
        v = (v << 1) | bit
    return "%016x" % v + "".join("%02x" % max(0, min(255, int(c + 0.5))) for c in color)


def huella_imagen(img: Image.Image) -> str:
    img = img.convert("RGB")
    w, h = img.size
    p = img.resize((36, 50), Image.Resampling.BILINEAR, box=(w * 0.04, h * 0.04, w * 0.96, h * 0.96))
    datos = p.get_flattened_data() if hasattr(p, "get_flattened_data") else p.getdata()
    return codifica(*huella_de(list(datos), 36, 50))


def calcula(fila: dict) -> dict:
    """{'id', 'huella', 'huella_de'}. Imagen que no existe o no se puede abrir:
    huella None (no se reintenta hasta que cambie la imagen). Fallo de red o del
    servidor: huella_de None (no se guarda; se reintenta otro dia)."""
    for intento in range(2):
        try:
            r = S.get(url_imagen(fila["imagen"]), timeout=20)
        except requests.RequestException:
            time.sleep(1 + intento)
            continue
        if r.status_code in (403, 404, 410):
            return {"id": fila["id"], "huella": None, "huella_de": fila["imagen"]}
        if r.status_code != 200:
            time.sleep(1 + intento)
            continue
        try:
            huella = huella_imagen(Image.open(io.BytesIO(r.content)))
        except Exception:
            huella = None  # no es una imagen valida
        return {"id": fila["id"], "huella": huella, "huella_de": fila["imagen"]}
    return {"id": fila["id"], "huella": None, "huella_de": None}


def rpc(nombre: str, cuerpo: dict):
    r = requests.post("%s/rest/v1/rpc/%s" % (URL, nombre), json=cuerpo, timeout=180,
                      headers={"apikey": CLAVE, "Authorization": "Bearer " + CLAVE, "Content-Type": "application/json"})
    if r.status_code >= 400:
        raise RuntimeError("Supabase %s %s: %s" % (r.status_code, nombre, r.text[:300]))
    return r.json()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutos", type=float, default=25)
    ap.add_argument("--seco", action="store_true")
    a = ap.parse_args()
    if not (URL and CLAVE):
        log("faltan SUPABASE_URL / SUPABASE_SERVICE_KEY")
        return 1
    fin = time.time() + a.minutos * 60
    hechas = fallos = 0
    vistas: set[str] = set()  # las que fallaron por red vuelven a salir: no se repiten hoy
    while time.time() < fin:
        try:
            filas = rpc("cartas_sin_huella", {"p_n": 20 if a.seco else LOTE})
        except RuntimeError as e:
            if "cartas_sin_huella" in str(e) and ("PGRST202" in str(e) or "404" in str(e)):
                log("falta la migracion 23 (huellas_cartas.sql): no se hace nada")
                return 0
            raise
        filas = [f for f in filas if f["id"] not in vistas]
        if not filas:
            break
        vistas.update(f["id"] for f in filas)
        with cf.ThreadPoolExecutor(HILOS) as ex:
            res = list(ex.map(calcula, filas))
        fallos += sum(1 for x in res if not x["huella"])
        res = [x for x in res if x["huella_de"]]
        if a.seco:
            for x in res:
                log(x["id"], x["huella"])
            return 0
        for i in range(0, len(res), 500):
            rpc("guarda_huellas", {"p": res[i:i + 500]})
        hechas += len(res)
        log("%d guardadas (%d sin imagen) · %.0f s" % (hechas, fallos, a.minutos * 60 - (fin - time.time())))
    log("fin: %d cartas, %d sin imagen%s" % (hechas, fallos, "" if time.time() < fin else " (sigue manana)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
