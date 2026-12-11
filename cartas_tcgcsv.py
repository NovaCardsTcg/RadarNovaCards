"""Colecciones y cartas de One Piece, Dragon Ball y Lorcana -> Supabase, para cromeltcg.com.

Fuente: TCGCSV (https://tcgcsv.com), copia diaria y publica de los datos de
TCGplayer: colecciones, cartas, rareza, imagen y precios de mercado en dolares.
No hace falta clave. Los datos llegan en ingles (no hay fuente con los nombres
en español para estos juegos).

Las de Pokemon siguen viniendo de TCGdex (cartas_tcgdex.py), en euros.

Cada ejecucion (workflow cartas.yml, a diario):
  1. Colecciones de cada juego (las "Release Event" y "_PR" cuelgan de su
     coleccion madre y se ven dentro de ella).
  2. Cartas de cada coleccion (se descartan cajas y sobres: no tienen numero)
     con su precio de mercado (TCGplayer, USD).
  3. Valor de cada coleccion e historial de precios (las mismas funciones de
     la base que usa Pokemon).

Uso:
  python cartas_tcgcsv.py               sincroniza (SUPABASE_URL y SUPABASE_SERVICE_KEY)
  python cartas_tcgcsv.py --seco        lee y resume, sin escribir
  python cartas_tcgcsv.py --juegos onepiece,lorcana
  python cartas_tcgcsv.py --demo ruta.json   volcado pequeño para la version de prueba
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import requests

API = "https://tcgcsv.com/tcgplayer"
UA = "CromelBot/1.0 (+https://cromeltcg.com; colecciones TCG)"
S = requests.Session()
S.headers["User-Agent"] = UA

# Categoria de TCGplayer -> (juego en Cromel, prefijo del id de coleccion, nombre del juego)
CATEGORIAS = {
    68: ("onepiece", "op", "One Piece"),
    80: ("dragonball", "dbfw", "Dragon Ball Super Fusion World"),
    27: ("dragonball", "dbs", "Dragon Ball Super Masters"),
    71: ("lorcana", "lor", "Lorcana"),
    # Pokemon viene de TCGdex; de aqui solo lo que TCGdex no tiene (ver huecos_pokemon).
    3: ("pokemon", "mcd", "Pokemon (huecos de TCGdex)"),
}


def log(*a):
    print("[tcgcsv]", *a, flush=True)


def get(ruta: str, intentos: int = 3):
    for i in range(intentos):
        try:
            r = S.get(API + ruta, timeout=30)
            if r.status_code == 404:
                return None
            if r.status_code == 200:
                j = r.json()
                if j.get("success", True):
                    return j.get("results") or []
        except (requests.RequestException, ValueError):
            pass
        time.sleep(2 * (i + 1))
    return None


def cents(v) -> int | None:
    try:
        n = None if v is None else int(round(float(v) * 100))
    except (TypeError, ValueError):
        return None
    return n or None


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


# ------------------------------------------------------------------ colecciones
def serie(prefijo: str, abr: str, nombre: str) -> str:
    """Grupo en el que sale la coleccion en la lista de su juego."""
    a = abr.upper()
    if prefijo == "op":
        if re.match(r"^OP\d", a): return "Boosters"
        if re.match(r"^EB\d", a): return "Extra Boosters"
        if re.match(r"^PRB", a): return "Premium Boosters"
        if re.match(r"^ST-?\d", a): return "Barajas de inicio"
        return "Promos y otras"
    if prefijo == "dbfw":
        if re.match(r"^FB\d", a): return "Fusion World · Boosters"
        if re.match(r"^FS\d", a): return "Fusion World · Barajas de inicio"
        if re.match(r"^(ST|SB)\d", a) or "story booster" in nombre.lower(): return "Fusion World · Story Boosters"
        return "Fusion World · Promos y otras"
    if prefijo == "dbs":
        if re.match(r"^BT\d", a): return "Masters · Boosters"
        return "Masters · Promos y otras"
    if prefijo == "lor":
        if re.match(r"^\d+$", a): return "Colecciones principales"
        if re.match(r"^Q\d", a): return "Illumineer's Quest"
        return "Promos y otras"
    return "Otras"


def madre_abr(abr: str) -> str | None:
    """'OP18 RE' -> 'OP18'; 'BT32_PR' -> 'BT32'; 'FB11_PR' -> 'FB11'."""
    m = re.match(r"^(.+?)[ _-](RE|PR)$", abr.strip(), re.I)
    return m.group(1) if m else None


# ------------------------------------------------------------------ Pokemon: huecos de TCGdex
MCD = re.compile(r"^McDonald's Promos (\d{4})$")


def huecos_pokemon(grupos: list[dict], ahora: str) -> list[dict]:
    """Colecciones de McDonald's que TCGdex aun no tiene (tarda meses en subirlas).

    Se guardan como Pokemon con precio de TCGplayer en dolares. Si TCGdex la
    publica despues, se deja de traer de aqui (la de TCGdex manda) y la nuestra
    se borra (ver main).
    """
    ya = set()
    if URL and CLAVE:
        try:
            filas = sb("GET", "colecciones?select=nombre&juego=eq.pokemon&moneda=eq.EUR&nombre=ilike.*McDonald*").json()
            ya = {m.group(0) for f in filas for m in [re.search(r"\d{4}", f["nombre"])] if m}
        except RuntimeError:
            pass
    out = []
    for g in grupos:
        m = MCD.match(g.get("name") or "")
        if not m or m.group(1) in ya or int(m.group(1)) < 2025:
            continue
        ano = m.group(1)
        out.append({
            "id": "mcd%s" % ano[2:], "nombre": "Colección de McDonald's %s" % ano, "juego": "pokemon", "moneda": "USD",
            "serie_id": "mcd", "serie": "McDonald's", "logo": None, "simbolo": None,
            "fecha": (g.get("publishedOn") or "")[:10] or None, "n_oficial": None, "n_total": None,
            "abreviatura": (g.get("abbreviation") or None), "coleccion_radar": None, "padre_id": None,
            "actualizado": ahora, "_grupo": g["groupId"], "_abr": "",
        })
    return out


def filas_colecciones(cat: int, grupos: list[dict], ahora: str) -> list[dict]:
    juego, prefijo, _ = CATEGORIAS[cat]
    usados: set[str] = set()
    out = []
    for g in sorted(grupos, key=lambda g: g["groupId"]):
        abr = (g.get("abbreviation") or "").strip()
        s = re.sub(r"^%s-" % prefijo, "", slug(abr))   # 'OP-PR' -> 'op-pr', no 'op-op-pr'
        cid = "%s-%s" % (prefijo, s) if s else "%s-%d" % (prefijo, g["groupId"])
        if cid in usados:
            cid = "%s-%d" % (cid, g["groupId"])
        usados.add(cid)
        out.append({
            "id": cid, "nombre": g["name"], "juego": juego, "moneda": "USD",
            "serie_id": "%s-%s" % (prefijo, slug(serie(prefijo, abr, g["name"]))),
            "serie": serie(prefijo, abr, g["name"]),
            "logo": None, "simbolo": None,
            "fecha": (g.get("publishedOn") or "")[:10] or None,
            "n_oficial": None, "n_total": None,
            "abreviatura": abr or None, "coleccion_radar": None,
            "padre_id": None, "actualizado": ahora,
            "_grupo": g["groupId"], "_abr": abr.upper(),
        })
    por_abr = {c["_abr"]: c["id"] for c in out if c["_abr"]}
    for c in out:
        m = madre_abr(c["_abr"])
        if m and m.upper() in por_abr:
            c["padre_id"] = por_abr[m.upper()]
    return out


# ------------------------------------------------------------------ cartas
def ext(p: dict, nombre: str) -> str | None:
    for e in p.get("extendedData") or []:
        if e.get("name") == nombre:
            return (e.get("value") or "").strip() or None
    return None


def numero_limpio(n: str) -> tuple[str, int | None]:
    """'1/204' -> ('1', 204); 'OP18-021' -> ('OP18-021', None). Seguro para una URL."""
    total = None
    m = re.match(r"^\s*([^/]+?)\s*/\s*(\d+)\s*$", n)
    if m:
        n, total = m.group(1), int(m.group(2))
    return re.sub(r"[^A-Za-z0-9-]+", "-", n).strip("-") or "0", total


def filas_cartas(col: dict, productos: list[dict], precios: list[dict], ahora: str) -> list[dict]:
    por_prod: dict[int, list[dict]] = {}
    for p in precios:
        por_prod.setdefault(p["productId"], []).append(p)
    cartas = [p for p in productos if ext(p, "Number")]
    # Numeros repetidos (alt art, SPR, parallel): la version normal se queda el
    # numero y las demas llevan detras el id del producto, para que cada una
    # tenga su propia direccion.
    cartas.sort(key=lambda p: ("(" in p["name"], p["productId"]))
    vistos: set[str] = set()
    totales: list[int] = []
    out = []
    for p in cartas:
        num, total = numero_limpio(ext(p, "Number") or "")
        if total:
            totales.append(total)
        local = num if num.lower() not in vistos else "%s-%d" % (num, p["productId"])
        vistos.add(local.lower())
        ps = por_prod.get(p["productId"]) or []
        normal = next((x for x in ps if x.get("subTypeName") == "Normal"), None)
        base = normal or (ps[0] if ps else {})
        otra = next((x for x in ps if x is not base), None) if normal else None
        # Solo el precio de mercado (ventas reales). Sin ventas, TCGplayer da el
        # precio de los anuncios, que a veces es absurdo (200.000 $): sin precio.
        precio = cents(base.get("marketPrice"))
        out.append({
            "id": "%s-%d" % (col["id"], p["productId"]), "coleccion_id": col["id"],
            "local_id": local, "nombre": p["name"], "juego": col["juego"], "moneda": "USD",
            "categoria": ext(p, "CardType"), "rareza": ext(p, "Rarity"), "ilustrador": ext(p, "Artist"),
            "imagen": p.get("imageUrl"),
            "precio_cents": precio, "precio_bajo_cents": cents(base.get("lowPrice")) if precio else None,
            "precio_7d_cents": None, "precio_30d_cents": None,
            "precio_holo_cents": cents(otra.get("marketPrice")) if otra else None,
            "precio_actualizado": ahora if precio else None,
            "actualizado": ahora,
        })
    if totales:
        col["n_oficial"] = max(set(totales), key=totales.count)
    col["n_total"] = len(out)
    return out


# Imagen de la coleccion: su sobre (lleva el logo del juego y de la coleccion
# bien grandes); si no hay, la caja, la baraja... y si es de promos, su carta
# mas valiosa. La app la ensena como "logo" de la coleccion.
PREFERENCIA = [
    re.compile(r"(?<!Sleeved )Booster Pack$", re.I),
    re.compile(r"Booster Box$", re.I),
    re.compile(r"(Starter|Start) Deck(?!.*(Display|Case))", re.I),
    re.compile(r"(Pack|Deck|Box|Set|Bundle)(?!.*(Display|Case))", re.I),
]


def portada(productos: list[dict], filas: list[dict]) -> str | None:
    sellados = [p for p in productos if not ext(p, "Number") and p.get("imageCount") and p.get("imageUrl")
                and not re.search(r"\bcase\b|display|DON!! Card", p["name"], re.I)]
    for r in PREFERENCIA:
        for p in sorted(sellados, key=lambda p: p["productId"]):
            if r.search(p["name"]):
                return p["imageUrl"]
    con_precio = sorted((f for f in filas if f["imagen"] and f["precio_cents"]), key=lambda f: -f["precio_cents"])
    return con_precio[0]["imagen"] if con_precio else None


def lee_grupo(cat: int, gid: int):
    return get("/%d/%d/products" % (cat, gid)), get("/%d/%d/prices" % (cat, gid))


# ------------------------------------------------------------------ Supabase
URL = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
CLAVE = os.environ.get("SUPABASE_SERVICE_KEY") or ""


def sb(metodo: str, ruta: str, **kw):
    h = {"apikey": CLAVE, "Authorization": "Bearer " + CLAVE, "Content-Type": "application/json"}
    h.update(kw.pop("headers", {}))
    r = requests.request(metodo, "%s/rest/v1/%s" % (URL, ruta), headers=h, timeout=180, **kw)
    if r.status_code >= 400:
        raise RuntimeError("Supabase %s %s: %s" % (r.status_code, ruta, r.text[:300]))
    return r


def upsert(tabla: str, filas: list[dict], lote: int = 500) -> int:
    for i in range(0, len(filas), lote):
        sb("POST", tabla + "?on_conflict=id", json=filas[i:i + lote],
           headers={"Prefer": "resolution=merge-duplicates,return=minimal"})
    return len(filas)


# ------------------------------------------------------------------ principal
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seco", action="store_true")
    ap.add_argument("--juegos", default="")
    ap.add_argument("--demo", default="")
    a = ap.parse_args()
    juegos = {x.strip() for x in a.juegos.split(",") if x.strip()} or None
    escribir = not a.seco and not a.demo
    if escribir and not (URL and CLAVE):
        log("faltan SUPABASE_URL / SUPABASE_SERVICE_KEY"); return 1
    ahora = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    t0 = time.time()

    colecciones: list[dict] = []
    cartas: list[dict] = []
    pokemon_leido = False   # solo se borran huecos si hoy se ha podido leer la lista de Pokemon
    for cat, (juego, prefijo, nombre) in CATEGORIAS.items():
        if juegos and juego not in juegos:
            continue
        grupos = get("/%d/groups" % cat)
        if not grupos:
            log("%s: TCGCSV no responde, se salta" % nombre); continue
        cols = huecos_pokemon(grupos, ahora) if juego == "pokemon" else filas_colecciones(cat, grupos, ahora)
        pokemon_leido = pokemon_leido or juego == "pokemon"
        with cf.ThreadPoolExecutor(max_workers=6) as ex:
            leidos = list(ex.map(lambda c: lee_grupo(cat, c["_grupo"]), cols))
        n0 = len(cartas)
        for c, (prods, precios) in zip(cols, leidos):
            if prods is None:
                log("  %s: sin productos (se deja como estaba)" % c["id"]); c["_fallo"] = True; continue
            filas = filas_cartas(c, prods, precios or [], ahora)
            c["logo"] = portada(prods, filas)
            cartas.extend(filas)
        colecciones.extend(c for c in cols if not c.get("_fallo"))
        log("%s: %d colecciones, %d cartas" % (nombre, len(cols), len(cartas) - n0))

    if not colecciones:
        log("nada que guardar"); return 1
    # Las colecciones madre van antes que sus hijas (padre_id es clave ajena).
    colecciones.sort(key=lambda c: c["padre_id"] is not None)
    for c in colecciones:
        c.pop("_grupo", None); c.pop("_abr", None); c.pop("_fallo", None)
    n_precio = sum(1 for c in cartas if c["precio_cents"])
    log("total: %d colecciones, %d cartas, %d con precio (%.0fs)" % (len(colecciones), len(cartas), n_precio, time.time() - t0))

    if a.seco or a.demo:
        top = sorted((c for c in cartas if c["precio_cents"]), key=lambda c: -c["precio_cents"])[:8]
        for c in top:
            log("  top: %s %s %s -> %.2f USD" % (c["coleccion_id"], c["local_id"], c["nombre"], c["precio_cents"] / 100))
        if a.demo:
            # Cartas solo de las 2 colecciones mas recientes (con cartas) de cada juego.
            por: dict[str, int] = {}
            for c in cartas:
                por[c["coleccion_id"]] = por.get(c["coleccion_id"], 0) + 1
            ids: set[str] = set()
            for j in ("onepiece", "dragonball", "lorcana"):
                madres = sorted((c for c in colecciones if c["juego"] == j and not c["padre_id"] and por.get(c["id"], 0) > 20
                                 and "Promos" not in c["serie"]), key=lambda c: c["fecha"] or "", reverse=True)
                ids |= {c["id"] for c in madres[:2]}
            for c in colecciones:
                c["n_cartas"] = por.get(c["id"], 0)
            with open(a.demo, "w", encoding="utf-8") as fh:
                json.dump({"generado": ahora, "colecciones": colecciones,
                           "cartas": [c for c in cartas if c["coleccion_id"] in ids]}, fh, ensure_ascii=False, indent=1)
            log("demo: %s" % a.demo)
        return 0

    upsert("colecciones", colecciones)
    upsert("cartas", cartas)
    # Huecos de Pokemon que TCGdex ya ha publicado: fuera la copia de TCGplayer.
    try:
        hechas = {c["id"] for c in colecciones if c["juego"] == "pokemon"}
        viejas = sb("GET", "colecciones?select=id&juego=eq.pokemon&moneda=eq.USD").json()
        sobran = [f["id"] for f in viejas if f["id"] not in hechas]
        if sobran and pokemon_leido:
            sb("DELETE", "colecciones?id=in.(%s)" % ",".join(sobran))
            log("huecos de Pokemon ya en TCGdex, borrados: %s" % ", ".join(sobran))
    except RuntimeError as e:
        log("no se han podido revisar los huecos de Pokemon (%s)" % str(e)[:80])
    n_val = sb("POST", "rpc/actualiza_valor_colecciones", json={}).json()
    try:
        n_hist = sb("POST", "rpc/snapshot_historial_cartas", json={}).json()
    except RuntimeError as e:
        n_hist = "sin historial (%s)" % str(e)[:70]
    # TCGplayer no da medias: se sacan del historial (migracion 18). Hay que
    # llamarla despues de guardar, porque al guardar las medias vuelven a vacio.
    try:
        n_med = sb("POST", "rpc/medias_desde_historial", json={}).json()
        log("medias de 7 y 30 dias desde el historial: %s cartas" % n_med)
    except RuntimeError as e:
        log("medias desde el historial: no disponibles (%s)" % str(e)[:80])
    try:
        n_alertas = sb("POST", "rpc/avisa_alertas_carta", json={}).json()
        if n_alertas:
            import app_db
            app_db.envia_pendientes()
    except Exception as e:  # noqa: BLE001
        log("alertas de precio: no disponibles (%s)" % str(e)[:80])
    log("guardado: %d colecciones, %d cartas, %d con precio; %s con valor; historial %s (%.0fs)" % (
        len(colecciones), len(cartas), n_precio, n_val, n_hist, time.time() - t0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
