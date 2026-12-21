"""Colecciones y cartas de Pokemon TCG (en español) -> Supabase, para cromeltcg.com.

Fuente: TCGdex (https://tcgdex.dev), API publica y gratuita con los nombres
oficiales en español, las imagenes de cada carta y los precios de referencia
de Cardmarket en euros (media, minimo, tendencia, 7 y 30 dias).

Por que se sincroniza en vez de leer la API en vivo: el precio solo viene carta
a carta (una peticion por carta), y una coleccion tiene 100-250. Con los datos
en nuestra base, la pagina de una coleccion es una sola consulta, no depende
de que TCGdex este levantado y sirve para Google.

Cada ejecucion (workflow cartas.yml, a diario):
  1. Lista de colecciones y ficha de cada una (fecha, serie, cartas).
  2. Todas las cartas (id, numero, nombre, imagen): se actualizan siempre.
  3. Precios: a diario para las colecciones de los ultimos 3 años; las
     antiguas por turnos (10 por dia), asi todo se refresca cada ~2 semanas.
  4. Valor estimado de cada coleccion (suma de sus cartas con precio).

Uso:
  python cartas_tcgdex.py                 sincroniza (necesita SUPABASE_URL y SUPABASE_SERVICE_KEY)
  python cartas_tcgdex.py --seco          lee TCGdex y resume, sin escribir nada
  python cartas_tcgdex.py --todo          precios de TODAS las colecciones (primera carga)
  python cartas_tcgdex.py --sets me05,me04   solo esas colecciones (con precios)
  python cartas_tcgdex.py --demo ruta.json --sets me05,me04,30th
                                          volcado para la version de prueba de la app
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import re
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone

import requests

import formato  # clasifica(): el nombre de coleccion que usa el radar en sus ofertas

API = "https://api.tcgdex.net/v2/es"
API_EN = "https://api.tcgdex.net/v2/en"
# Pokemon TCG Pocket es el juego del movil: sus "colecciones" no son cartas fisicas.
SERIES_FUERA = {"tcgp"}
UA = "CromelBot/1.0 (+https://cromeltcg.com; colecciones Pokemon TCG)"
ANOS_RECIENTES = 3          # colecciones con precio diario
ANTIGUAS_POR_DIA = 10       # colecciones antiguas que se refrescan cada dia (por turnos)
HILOS = 8

S = requests.Session()
S.headers["User-Agent"] = UA

# 118 de las 156 colecciones no tienen logo en español, y algunas tampoco
# imagenes de cartas. El CDN de TCGdex las tiene en otros idiomas con la misma
# ruta: se buscan ahi antes que dejar un hueco.
IDIOMAS_RESPALDO = ["en", "fr", "de", "ja", "it"]


def _existe(url: str) -> bool:
    try:
        return S.head(url, timeout=10, allow_redirects=True).status_code == 200
    except requests.RequestException:
        return False


def logo_respaldo(s: dict) -> str | None:
    """Base de la URL del logo en el primer idioma que lo tenga (sin extension)."""
    serie = (s.get("serie") or {}).get("id")
    if not serie:
        return None
    for lang in IDIOMAS_RESPALDO:
        base = "https://assets.tcgdex.net/%s/%s/%s/logo" % (lang, serie, s["id"])
        if _existe(base + ".png"):
            return base
    return None


def imagenes_respaldo(set_id: str) -> dict[str, str]:
    """localId -> imagen, mirando la misma coleccion en otros idiomas."""
    out: dict[str, str] = {}
    for lang in IDIOMAS_RESPALDO:
        try:
            r = S.get("https://api.tcgdex.net/v2/%s/sets/%s" % (lang, set_id), timeout=25)
            if r.status_code != 200:
                continue
            for c in r.json().get("cards") or []:
                if c.get("image") and str(c.get("localId")) not in out:
                    out[str(c.get("localId"))] = c["image"]
        except (requests.RequestException, ValueError):
            continue
        if out:
            break
    return out


# Segundo respaldo: el CDN de imagenes de pokemontcg.io tiene las cartas y logos
# que TCGdex no tiene en ningun idioma (promos, Galerias, kits, McDonald's...).
# Sus ids de coleccion se escriben distinto: se prueban variantes hasta que
# responde el logo, y el formato del numero se prueba con la primera carta.
PTCG = "https://images.pokemontcg.io"
PTCG_A_MANO = {"cel25cc": "cel25c", "2011bw": "mcd11", "2012bw": "mcd12", "2014xy": "mcd14", "2015xy": "mcd15",
               "2016xy": "mcd16", "2017sm": "mcd17", "2018sm": "mcd18", "2019sm": "mcd19", "2021swsh": "mcd21",
               "2022swsh": "mcd22", "2023sv": "mcd23", "2024sv": "mcd24", "sm7.5": "sm75", "sm11.5": "sm115",
               "sm3.5": "sm35", "swsh3.5": "swsh35", "swsh4.5": "swsh45", "swsh4.5sv": "swsh45sv", "xya": "xya"}


def ptcg_id(set_id: str) -> str | None:
    cand = [PTCG_A_MANO.get(set_id), set_id.replace(".5", "pt5"), set_id.replace(".", ""), set_id]
    for c in dict.fromkeys(x for x in cand if x):
        if _existe("%s/%s/logo.png" % (PTCG, c)):
            return c
    return None


def respaldo_ptcg(s: dict) -> int:
    """Logo y las imagenes que faltan de un set, desde pokemontcg.io. Devuelve cuantas."""
    pid = ptcg_id(s["id"])
    if not pid:
        return 0
    if not s.get("logo"):
        s["logo"] = "%s/%s/logo.png" % (PTCG, pid)
    faltan = [c for c in (s.get("cards") or []) if not c.get("image")]
    if not faltan:
        return 0
    loc = str(faltan[0].get("localId") or "")
    sin_ceros = loc.lstrip("0") or "0"
    formato = next((f for f in (sin_ceros, loc) if _existe("%s/%s/%s.png" % (PTCG, pid, f))), None)
    if formato is None:
        return 0
    quita = formato != loc
    for c in faltan:
        n = str(c.get("localId") or "")
        c["image"] = "%s/%s/%s.png" % (PTCG, pid, (n.lstrip("0") or "0") if quita else n)
    return len(faltan)


# Tercer respaldo: TCGplayer (copia publica de tcgcsv.com, la misma que usa
# cartas_tcgcsv.py para One Piece, Lorcana y Dragon Ball). Tiene las colecciones
# nuevas antes que TCGdex: Dominio Delta (sin logo) o los Mew R/G/B de 30
# Aniversario (sin foto en ningun idioma). El grupo se busca por la abreviatura
# oficial (DLR, 30C) y la fecha; el logo pasa a ser la foto del sobre.
TCGCSV = "https://tcgcsv.com/tcgplayer/3"


def _tcgcsv(ruta: str) -> list[dict]:
    try:
        r = S.get(TCGCSV + ruta, timeout=30)
        return r.json().get("results") or [] if r.status_code == 200 else []
    except (requests.RequestException, ValueError):
        return []


def grupo_tcgplayer(s: dict, grupos: list[dict]) -> dict | None:
    abr = ((s.get("abbreviation") or {}).get("official") or "").upper()
    if not abr:
        return None
    cands = [g for g in grupos if (g.get("abbreviation") or "").upper() == abr]
    fecha = (s.get("releaseDate") or "")[:10]
    cands = [g for g in cands if (g.get("publishedOn") or "")[:10] == fecha] or cands
    clasica = s["id"].endswith("-c") or "clásica" in (s.get("name") or "").lower()
    cands = [g for g in cands if ("classic" in g["name"].lower()) == clasica]
    cands = [g for g in cands if not re.search(r"promo|energ|trainer kit", g["name"], re.I)] or cands
    return cands[0] if len(cands) == 1 else None


def _num(n: str) -> str:
    """'065/128' -> '65', 'R/RGB' -> 'R', '001' -> '1'."""
    n = str(n or "").split("/")[0].strip().upper()
    return n.lstrip("0") or n


def respaldo_tcgplayer(s: dict, grupos: list[dict], rotas: set[str]) -> int:
    """Logo (foto del sobre) e imagenes que faltan o no cargan, de TCGplayer. Devuelve cuantas cosas arregla."""
    falta_logo = not s.get("logo")
    faltan = [c for c in (s.get("cards") or []) if not c.get("image") or c["id"] in rotas]
    if not falta_logo and not faltan:
        return 0
    g = grupo_tcgplayer(s, grupos)
    if not g:
        return 0
    prods = _tcgcsv("/%d/products" % g["groupId"])
    n = 0
    if falta_logo:
        import cartas_tcgcsv
        s["logo"] = cartas_tcgcsv.portada(prods, [])
        n += bool(s["logo"])
    por_num: dict[str, str] = {}
    for p in prods:
        num = next((e.get("value") for e in p.get("extendedData") or [] if e.get("name") == "Number"), None)
        if num and p.get("imageCount") and p.get("imageUrl"):
            por_num.setdefault(_num(num), p["imageUrl"])
    for c in faltan:
        img = por_num.get(_num(c.get("localId")))
        if img:
            c["image"] = img
            n += 1
    return n


def imagen_carga(url: str | None) -> bool:
    if not url:
        return False
    return _existe(url if re.search(r"\.(png|webp|jpe?g)$", url) else url + "/low.webp")


def log(*a):
    print("[cartas]", *a, flush=True)


def get(ruta: str, intentos: int = 3):
    for i in range(intentos):
        try:
            r = S.get(API + ruta, timeout=25)
            if r.status_code == 404:
                return None
            if r.status_code == 200:
                return r.json()
        except (requests.RequestException, ValueError):
            pass
        time.sleep(1.5 * (i + 1))
    return None


def cents(v) -> int | None:
    """Euros -> centimos. 0 se trata como "sin dato" (Cardmarket lo usa asi)."""
    try:
        n = None if v is None else int(round(float(v) * 100))
    except (TypeError, ValueError):
        return None
    return n or None


# ------------------------------------------------------------------ TCGdex -> filas
def fila_coleccion(s: dict, ahora: str) -> dict:
    nombre = s.get("name") or s["id"]
    cc = s.get("cardCount") or {}
    serie = s.get("serie") or {}
    return {
        "id": s["id"], "nombre": nombre,
        "serie_id": serie.get("id"), "serie": serie.get("name"),
        "logo": s.get("logo"), "simbolo": s.get("symbol"),
        "fecha": s.get("releaseDate") or None,
        "n_oficial": cc.get("official"), "n_total": cc.get("total"),
        "abreviatura": (s.get("abbreviation") or {}).get("official"),
        # Mismo nombre que pone el radar en sus ofertas ("Oscuridad Absoluta"):
        # asi la pagina de la coleccion puede ensenar los sobres a la venta.
        "coleccion_radar": formato.clasifica(nombre)["coleccion"],
        "actualizado": ahora,
    }


def fila_basica(set_id: str, c: dict, ahora: str) -> dict:
    return {"id": c["id"], "coleccion_id": set_id, "local_id": str(c.get("localId") or ""),
            "nombre": c.get("name") or c["id"], "imagen": c.get("image"), "actualizado": ahora}


def fila_con_precio(set_id: str, c: dict, ahora: str, imagen: str | None = None) -> dict:
    p = (c.get("pricing") or {}).get("cardmarket") or {}
    trend, avg = p.get("trend"), p.get("avg")
    base = trend if trend is not None else avg
    f = fila_basica(set_id, c, ahora)
    if imagen:
        f["imagen"] = imagen        # la de la lista del set, ya con los respaldos (otro idioma, TCGplayer...)
    f.update({
        "categoria": c.get("category"), "rareza": c.get("rarity"), "ilustrador": c.get("illustrator"),
        "precio_cents": cents(base), "precio_bajo_cents": cents(p.get("low")),
        "precio_7d_cents": cents(p.get("avg7")), "precio_30d_cents": cents(p.get("avg30")),
        "precio_holo_cents": cents(p.get("trend-holo") if p.get("trend-holo") is not None else p.get("avg-holo")),
        "precio_actualizado": p.get("updated"),
    })
    return f


def lee_colecciones() -> list[dict]:
    """Ficha completa de cada coleccion (la lista no trae fecha ni serie)."""
    lista = get("/sets") or []
    log("%d colecciones en la lista" % len(lista))
    out: list[dict] = []
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        for s in ex.map(lambda x: get("/sets/%s" % x["id"]), lista):
            if s and s.get("id"):
                out.append(s)
    out = [s for s in out if (s.get("serie") or {}).get("id") not in SERIES_FUERA]
    out.sort(key=lambda s: (s.get("releaseDate") or "0000"), reverse=True)
    # 44 colecciones antiguas (Edicion Basica, Jungla, Neo...) no traen cartas en
    # español: se usa la lista inglesa (mismos id; nombres en ingles).
    vacias = [s for s in out if not s.get("cards")]
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        for s, en in zip(vacias, ex.map(lambda s: get_en("/sets/%s" % s["id"]), vacias)):
            if en and en.get("cards"):
                s["cards"] = en["cards"]
    log("cartas en ingles para %d de %d colecciones vacias en español" % (
        sum(1 for s in vacias if s.get("cards")), len(vacias)))
    # Un logo en español que TCGdex anuncia pero no existe (Evoluciones Prismaticas,
    # Tempestad Plateada...) cuenta como que falta.
    con_logo = [s for s in out if s.get("logo") and "assets.tcgdex.net" in s["logo"]]
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for s, vale in zip(con_logo, ex.map(lambda s: _existe(s["logo"] + ".png"), con_logo)):
            if not vale:
                s["logo"] = None
    # Logos e imagenes que faltan en español: se cogen de otro idioma.
    sin_logo = [s for s in out if not s.get("logo")]
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for s, logo in zip(sin_logo, ex.map(logo_respaldo, sin_logo)):
            if logo:
                s["logo"] = logo
    n_img = 0
    sin_img = [s for s in out if any(not c.get("image") for c in (s.get("cards") or []))]
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        for s, resp in zip(sin_img, ex.map(lambda s: imagenes_respaldo(s["id"]), sin_img)):
            for c in s.get("cards") or []:
                img = resp.get(str(c.get("localId")))
                if not c.get("image") and img:
                    c["image"] = img
                    n_img += 1
    log("respaldo: %d logos de otros idiomas, %d imagenes de cartas" % (
        sum(1 for s in sin_logo if s.get("logo")), n_img))
    # Lo que sigue faltando, de pokemontcg.io.
    pendientes = [s for s in out if not s.get("logo") or any(not c.get("image") for c in (s.get("cards") or []))]
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        n_ptcg = sum(ex.map(respaldo_ptcg, pendientes))
    log("respaldo pokemontcg.io: %d imagenes; colecciones aun sin logo: %d" % (n_ptcg, sum(1 for s in out if not s.get("logo"))))
    # TCGplayer: lo que aun falta, y las imagenes que TCGdex anuncia pero no
    # cargan en las colecciones del ultimo año (las viejas ya estan completas).
    grupos = _tcgcsv("/groups")
    rotas: set[str] = set()
    recientes: list[dict] = []
    n_tcp = 0
    if grupos:
        desde = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 400 * 86400))
        recientes = [c for s in out if (s.get("releaseDate") or "") >= desde for c in (s.get("cards") or []) if c.get("image")]
        with cf.ThreadPoolExecutor(max_workers=12) as ex:
            rotas = {c["id"] for c, vale in zip(recientes, ex.map(lambda c: imagen_carga(c["image"]), recientes)) if not vale}
        n_tcp = sum(respaldo_tcgplayer(s, grupos, rotas) for s in out)
    # Subcolecciones sin logo propio (30th-c, ...-tg, ...-gg): el de su coleccion madre.
    por_id = {s["id"]: s for s in out}
    for s in out:
        if not s.get("logo"):
            for suf in ("-c", "tg", "gg", "sv", "cc"):
                madre = por_id.get(s["id"][:-len(suf)]) if s["id"].endswith(suf) else None
                if madre and madre.get("logo"):
                    s["logo"] = madre["logo"]
                    break
    # Ultimo respaldo: la primera carta con foto de la coleccion (promos, kits,
    # McDonald's...). Con extension .png para que la app la pida tal cual.
    for s in out:
        if not s.get("logo"):
            img = next((c["image"] for c in (s.get("cards") or []) if c.get("image") and c["id"] not in rotas), None)
            if img:
                s["logo"] = img if re.search(r"\.(png|jpe?g|webp)$", img) else img + "/high.png"
    if grupos:
        log("respaldo TCGplayer: %d imagenes rotas en %d cartas recientes; %d arreglos; colecciones aun sin logo: %d" % (
            len(rotas), len(recientes), n_tcp, sum(1 for s in out if not s.get("logo"))))
    return out


def get_en(ruta: str):
    try:
        r = S.get(API_EN + ruta, timeout=25)
        return r.json() if r.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None


def lee_carta(cid: str):
    """La carta en español; si no existe en español (sets antiguos), la inglesa."""
    return get("/cards/%s" % cid) or get_en("/cards/%s" % cid)


def lee_cartas_con_precio(ids: list[str]) -> list[dict]:
    with cf.ThreadPoolExecutor(max_workers=HILOS) as ex:
        return [c for c in ex.map(lee_carta, ids) if c]


def que_colecciones_con_precio(sets: list[dict], todo: bool, solo: set[str] | None) -> list[str]:
    if solo:
        return [s["id"] for s in sets if s["id"] in solo]
    if todo:
        return [s["id"] for s in sets]
    limite = (date.today() - timedelta(days=365 * ANOS_RECIENTES)).isoformat()
    recientes = [s["id"] for s in sets if (s.get("releaseDate") or "9999") >= limite]
    antiguas = [s["id"] for s in sets if (s.get("releaseDate") or "9999") < limite]
    # Turno del dia entre las antiguas: todas se refrescan cada ~2 semanas.
    turno = []
    if antiguas:
        bloques = max(1, -(-len(antiguas) // ANTIGUAS_POR_DIA))
        i = date.today().toordinal() % bloques
        turno = antiguas[i * ANTIGUAS_POR_DIA:(i + 1) * ANTIGUAS_POR_DIA]
    return recientes + turno


# ------------------------------------------------------------------ Supabase
URL = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
CLAVE = os.environ.get("SUPABASE_SERVICE_KEY") or ""


def sb(metodo: str, ruta: str, **kw):
    h = {"apikey": CLAVE, "Authorization": "Bearer " + CLAVE, "Content-Type": "application/json"}
    h.update(kw.pop("headers", {}))
    r = requests.request(metodo, "%s/rest/v1/%s" % (URL, ruta), headers=h, timeout=180, **kw)
    if r.status_code >= 400:
        raise RuntimeError("Supabase %s %s: %s" % (r.status_code, ruta, r.text[:200]))
    return r


def upsert(tabla: str, filas: list[dict], lote: int = 500) -> int:
    """Inserta o actualiza por id. Solo toca las columnas que van en las filas."""
    n = 0
    for i in range(0, len(filas), lote):
        sb("POST", tabla + "?on_conflict=id", json=filas[i:i + lote],
           headers={"Prefer": "resolution=merge-duplicates,return=minimal"})
        n += len(filas[i:i + lote])
    return n


# ------------------------------------------------------------------ principal
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seco", action="store_true")
    ap.add_argument("--todo", action="store_true")
    ap.add_argument("--sets", default="")
    ap.add_argument("--demo", default="")
    a = ap.parse_args()
    solo = {x.strip() for x in a.sets.split(",") if x.strip()} or None
    escribir = not a.seco and not a.demo
    if escribir and not (URL and CLAVE):
        log("faltan SUPABASE_URL / SUPABASE_SERVICE_KEY"); return 1
    ahora = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    t0 = time.time()

    sets = lee_colecciones()
    if not sets:
        log("TCGdex no responde: no se toca nada"); return 1
    colecciones = [fila_coleccion(s, ahora) for s in sets]
    basicas = [fila_basica(s["id"], c, ahora) for s in sets for c in (s.get("cards") or []) if c.get("id")]
    log("%d colecciones, %d cartas; con radar: %d" % (
        len(colecciones), len(basicas), sum(1 for c in colecciones if c["coleccion_radar"])))

    con_precio_ids = que_colecciones_con_precio(sets, a.todo, solo)
    por_set = {s["id"]: [c["id"] for c in (s.get("cards") or []) if c.get("id")] for s in sets}
    ids_cartas = [cid for sid in con_precio_ids for cid in por_set.get(sid, [])]
    log("precios: %d colecciones, %d cartas a leer" % (len(con_precio_ids), len(ids_cartas)))
    completas = lee_cartas_con_precio(ids_cartas)
    img_por_id = {c["id"]: c.get("image") for s in sets for c in (s.get("cards") or []) if c.get("id")}
    con_precio = [fila_con_precio(c.get("set", {}).get("id") or c["id"].rsplit("-", 1)[0], c, ahora, img_por_id.get(c["id"]))
                  for c in completas]
    n_precio = sum(1 for f in con_precio if f["precio_cents"] is not None)
    log("leidas %d cartas, %d con precio (%.0fs)" % (len(con_precio), n_precio, time.time() - t0))

    if a.demo:
        quiero = solo or set(con_precio_ids)
        # Igual que hace la base con la migracion 10: cartas de cada una y su madre.
        ids = {s["id"] for s in sets}
        n_por_set = {s["id"]: len(s.get("cards") or []) for s in sets}
        def madre(i):
            if i == "sma": return "sm115"
            if i == "exu": return "ex10"
            for suf in ("tg", "gg", "sv", "cc", "-c"):
                if i.endswith(suf) and i[:-len(suf)] in ids:
                    return i[:-len(suf)]
            return None
        for c in colecciones:
            c["n_cartas"] = n_por_set.get(c["id"], 0)
            c["padre_id"] = madre(c["id"])
        datos = {"generado": ahora,
                 "colecciones": colecciones,
                 "cartas": [f for f in con_precio if f["coleccion_id"] in quiero]}
        with open(a.demo, "w", encoding="utf-8") as fh:
            json.dump(datos, fh, ensure_ascii=False, indent=1)
        log("demo: %s (%d colecciones, %d cartas)" % (a.demo, len(datos["colecciones"]), len(datos["cartas"])))
        return 0
    if a.seco:
        top = sorted((f for f in con_precio if f["precio_cents"]), key=lambda f: -f["precio_cents"])[:5]
        for f in top:
            log("  top: %s %s %s -> %.2f EUR" % (f["coleccion_id"], f["local_id"], f["nombre"], f["precio_cents"] / 100))
        return 0

    upsert("colecciones", colecciones)
    sb("DELETE", "colecciones?serie_id=in.(%s)" % ",".join(sorted(SERIES_FUERA)))  # las de Pocket que ya hubiera
    upsert("cartas", basicas)
    upsert("cartas", con_precio)
    n_val = sb("POST", "rpc/actualiza_valor_colecciones", json={}).json()
    # Historial: una foto del dia de las cartas que valen algo (migracion 8).
    try:
        n_hist = sb("POST", "rpc/snapshot_historial_cartas", json={}).json()
        sb("POST", "rpc/poda_historial_cartas", json={"p_dias": 180})
    except RuntimeError as e:
        n_hist = "sin historial (%s)" % str(e)[:70]
    # Alertas de precio por carta (migracion 9): se disparan y se envian ya.
    try:
        n_alertas = sb("POST", "rpc/avisa_alertas_carta", json={}).json()
        if n_alertas:
            import app_db
            app_db.envia_pendientes()
        log("alertas de precio disparadas: %s" % n_alertas)
    except Exception as e:  # noqa: BLE001 - sin la migracion 9 o sin Telegram se sigue igual
        log("alertas de precio: no disponibles (%s)" % str(e)[:80])
    log("guardado: %d colecciones, %d cartas, %d con precio; %s colecciones con valor; historial: %s (%.0fs)" % (
        len(colecciones), len(basicas), n_precio, n_val, n_hist, time.time() - t0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
