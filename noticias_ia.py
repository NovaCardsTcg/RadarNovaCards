"""Una o dos noticias al dia para Cromel, redactadas con la API de Claude.

Flujo de cada ejecucion (la lanza .github/workflows/noticias.yml cada pocas horas):

  1. Mira cuantas noticias de este tipo hay ya hoy y hace cuanto salio la ultima.
     Si ya se llego al cupo, termina sin gastar nada.
  2. Reune titulares recientes de fuentes publicas (PokeBeach, la web oficial de One
     Piece Card Game y los feeds de config.json -> noticias_feeds).
  3. Descarta lo ya publicado, los articulos de estrategia y los rumores, y ordena
     dando prioridad al juego que menos noticias lleva esta semana.
  4. Lee el articulo original y pide a Claude una noticia NUEVA en español, con sus
     palabras y solo con los datos de la fuente. Claude puede negarse (rumor, no es
     TCG, poca informacion).
  5. Valida lo que devuelve (longitudes, que cada cifra exista en la fuente, que no
     copie frases, que no lleve enlaces).
  6. Genera una imagen ilustrativa propia a partir de la noticia (Gemini, sin logos,
     sin texto ni personajes con derechos), la sube a Supabase Storage y guarda la
     noticia con el nombre y el enlace de la fuente. Nunca se enlaza la foto de la
     fuente: si no hay imagen propia, la app pone la portada del juego.

Desde diciembre de 2026 es la unica via de noticias: el agregador de titulares
(noticias.py) ya no publica salvo que config.json diga "noticias_agregador": true.

Variables de entorno: ANTHROPIC_API_KEY, SUPABASE_URL, SUPABASE_SERVICE_KEY.
`--seco` hace todo menos guardar: imprime la noticia que saldria.
"""
from __future__ import annotations

import html
import io
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

import noticias

UA = "Mozilla/5.0 (compatible; CromelBot/1.0; +https://cromeltcg.com)"
POR_DIA = int(os.environ.get("CROMEL_IA_POR_DIA", "2"))
HORAS_ENTRE = float(os.environ.get("CROMEL_IA_HORAS_ENTRE", "5"))
MAX_INTENTOS = 8                 # llamadas a la API por ejecucion, como mucho
MAX_EDAD_DIAS = 4                # no se cuentan noticias mas viejas
# Las noticias antiguas acababan con esta linea; ya no se pone y se quita de las que la llevan.
MARCA_IA_TEXTO = "Texto redactado con ayuda de inteligencia artificial."
MARCA_IA = "*%s*" % MARCA_IA_TEXTO
BUCKET = "noticias"              # Supabase Storage, publico: las imagenes propias
JUEGOS = ("pokemon", "one_piece", "lorcana", "magic", "dragon_ball", "riftbound", "mercado", "funko")

# Fuentes que no tienen feed: se lee su portada y se sacan los enlaces a articulos.
# Las oficiales primero (comprobadas el 21/12/2026: dan los enlaces sin JavaScript).
# pokemon.com no vale: un muro antibots (Incapsula) responde a todo.
PORTADAS = [
    {"nombre": "Magic: The Gathering", "max": 6, "url": "https://magic.wizards.com/en/news", "juego": "magic",
     "patron": r"(?:https://magic\.wizards\.com)?/en/news/(?!archive)(?:announcements|feature|making-magic|magic-story)/[a-z0-9-]+(?=[\"?#])"},
    {"nombre": "Dragon Ball Super Card Game", "max": 6, "url": "https://www.dbs-cardgame.com/fw/en/archive/?subcategory=news&series=fw_real", "juego": "dragon_ball",
     "patron": r"(?:https://www\.dbs-cardgame\.com)?/fw/en/news/\d+_\d+\.html", "fuera": r"/(01_115|01_31)\.html$"},
    {"nombre": "Riftbound", "max": 6, "url": "https://playriftbound.com/es-es/news/", "juego": "riftbound",
     "patron": r"(?:https://playriftbound\.com)?/es-es/news/[a-z-]+/[a-z0-9-]+(?=/?\")"},
    {"nombre": "PokeBeach", "url": "https://www.pokebeach.com/", "juego": "pokemon",
     "patron": r"https://www\.pokebeach\.com/20\d\d/\d\d/[a-z0-9-]+"},
    {"nombre": "One Piece Card Game", "url": "https://en.onepiece-cardgame.com/news/", "juego": "one_piece",
     "patron": r"(?:https://en\.onepiece-cardgame\.com)?/onepiececg/bccard/en/news/20\d\d/\d\d/\d\d/[A-Za-z0-9]+/?"},
]

# Feeds oficiales (ademas de los de config.json, que se usan tambien para los titulares).
FEEDS_OFICIALES = [{"nombre": "Disney Lorcana", "url": "https://disneylorcana.com/en/feed/", "juego": "lorcana"}]

# Peso de cada fuente al elegir: las oficiales primero; los blogs de estrategia, al final.
PESO_FUENTE = {"MTG Rocks": -3, "Dexerto": -1, "PC Gamer": -1, "Eurogamer": -1}

# Titulares que no son noticia: estrategia, listas de mazos, rumores.
NO_NOTICIA = re.compile(
    r"\b(deck ?list|decklist|metagame|tier list|how to|guide to (?:play|build)|best deck|"
    r"my favorite|favorite deck|tournament report|top 8|top 16|rumou?r|leak(?:ed|s)?\b|"
    r"speculat|prediction|opinion|review:|unboxing|giveaway|how i (?:almost )?(?:won|top|made)|my (?:\w+ )?run|"
    r"(?<!starter )(?<!commander )(?<!theme )(?<!booster )decks?|(?<!mazo de )(?<!mazos de )mazos? (?:de|con|para) (?:modern|standard|pioneer|pauper|legacy|commander)|combo|brew|archetype|budget|modern|pioneer|pauper|legacy format|vintage|standard format|"
    r"arena|mtgo|magic online|metagame|meta)\b", re.I)
INTERES = re.compile(
    r"\b(release|releas|reveal|announce|set|expansion|booster|box|prerelease|promo|ban|restrict|"
    r"errata|tournament|championship|worlds|regional|event|price|sale|restock|grading|psa|cgc|"
    r"collab|partnership|store|retail|launch|preorder|pre-order|starter deck|"
    r"lanzamiento|expansi|torneo|prohib|funko|exclusive|vinyl|figure|convention|comic con)", re.I)


def log(*a):
    print("[noticias_ia]", *a, flush=True)


# ------------------------------------------------------------------ Supabase
def _sb(ruta: str, **kw):
    base = os.environ["SUPABASE_URL"].rstrip("/")
    h = {"apikey": os.environ["SUPABASE_SERVICE_KEY"], "Authorization": "Bearer " + os.environ["SUPABASE_SERVICE_KEY"]}
    h.update(kw.pop("headers", {}))
    return requests.request(kw.pop("method", "GET"), f"{base}/rest/v1/{ruta}", headers=h, timeout=30, **kw)


def ya_publicadas() -> tuple[set[str], set[str], list[dict]]:
    """(urls de fuente ya guardadas, slugs, noticias de IA de los ultimos dias)."""
    r = _sb("noticias?select=slug,fuente_url,fuente_nombre,imagen_credito,juego,publicada_en,cuerpo&order=publicada_en.desc&limit=400")
    r.raise_for_status()
    filas = r.json()
    urls = {f["fuente_url"] for f in filas}
    slugs = {f["slug"] for f in filas}
    ia = [f for f in filas if es_redactada(f)]
    return urls, slugs, ia


def es_redactada(f: dict) -> bool:
    """Noticia escrita por este script: firmada por Cromel y con la web de la que salen los datos."""
    return MARCA_IA_TEXTO in (f.get("cuerpo") or "") or (
        f.get("fuente_nombre") == "Cromel" and bool(f.get("fuente_url")) and bool(f.get("imagen_credito")))


def sin_marca(cuerpo: str) -> str:
    return cuerpo.replace(MARCA_IA, "").replace(MARCA_IA_TEXTO, "").rstrip()


def quita_marcas() -> None:
    """Quita la linea de 'redactado con IA' de las noticias que aun la llevan."""
    r = _sb("noticias?select=slug,cuerpo&cuerpo=ilike.*" + requests.utils.quote("ayuda de inteligencia artificial") + "*")
    if r.status_code != 200:
        log("no se pudieron leer las marcas:", r.status_code)
        return
    for f in r.json():
        nuevo = sin_marca(f["cuerpo"])
        if nuevo != f["cuerpo"]:
            u = _sb("noticias?slug=eq." + requests.utils.quote(f["slug"]), method="PATCH", json={"cuerpo": nuevo},
                    headers={"Prefer": "return=minimal"})
            log("marca quitada:" if u.status_code in (200, 204) else "no se pudo quitar la marca:", f["slug"])


def cupo_libre(ia: list[dict], ahora: datetime) -> str | None:
    """None si se puede publicar; si no, el motivo."""
    fechas = sorted((datetime.fromisoformat(f["publicada_en"].replace("Z", "+00:00")) for f in ia), reverse=True)
    hoy = [d for d in fechas if d.date() == ahora.date()]
    if len(hoy) >= POR_DIA:
        return f"ya hay {len(hoy)} noticias de hoy"
    if fechas and ahora - fechas[0] < timedelta(hours=HORAS_ENTRE):
        return f"la ultima salio hace menos de {HORAS_ENTRE:g} h"
    return None


# ------------------------------------------------------------------ candidatas
def _get(url: str) -> str | None:
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "en,es;q=0.8"}, timeout=25)
        if "charset" not in r.headers.get("content-type", "").lower():
            r.encoding = r.apparent_encoding       # dbs-cardgame.com no lo declara
        return r.text if r.status_code == 200 else None
    except requests.RequestException:
        return None


def _meta(sopa, *props):
    for p in props:
        el = sopa.find("meta", property=p) or sopa.find("meta", attrs={"name": p})
        if el and el.get("content"):
            return html.unescape(el["content"]).strip()
    return None


def _fecha(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


MALA_IMAGEN = re.compile(r"logo|favicon|avatar|default|placeholder|sprite|icon", re.I)


MESES_EN = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")


def fecha_de_url(url: str) -> datetime | None:
    """La fecha que llevan muchas URLs: /2026/12/04/ o ...-december-14-2026."""
    m = re.search(r"/(20\d\d)/(\d\d)/(\d\d)/", url)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
    m = re.search(r"(%s)-(\d{1,2})-(20\d\d)" % "|".join(MESES_EN), url.lower())
    if m:
        return datetime(int(m.group(3)), MESES_EN.index(m.group(1)) + 1, int(m.group(2)), tzinfo=timezone.utc)
    m = re.search(r"/(20\d\d)/(\d\d)/", url)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), 28, tzinfo=timezone.utc)   # solo mes: el final, por si acaso
    return None


def lee_articulo(url: str) -> dict | None:
    """Titulo, foto, fecha y texto limpio de un articulo."""
    txt = _get(url)
    if not txt:
        return None
    sopa = BeautifulSoup(txt, "lxml")
    titulo = _meta(sopa, "og:title", "twitter:title") or (sopa.title.get_text(strip=True) if sopa.title else "")
    titulo = re.sub(r"\s*[-|–]\s*(PokeBeach|ONE PIECE CARD GAME|One Piece Card Game|Disney Lorcana|Magic: The Gathering|Riftbound|DRAGON BALL SUPER CARD GAME).*$",
                    "", html.unescape(titulo), flags=re.I).strip()
    if (len(titulo) < 15 or titulo.startswith("[")) and sopa.find("h1"):     # og:title vago ("[DIGITAL ver.]")
        titulo = sopa.find("h1").get_text(" ", strip=True) or titulo
    for malo in sopa.select("script, style, nav, footer, aside, form, header, noscript, .comments, #comments"):
        malo.decompose()
    cont = (sopa.select_one(".entry-content") or sopa.select_one("[itemprop=articleBody]")
            or sopa.select_one("article") or sopa.select_one("main") or sopa.body)
    if cont is None:
        return None
    partes = []
    for el in cont.find_all(["p", "li", "h2", "h3", "td"]):
        t = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
        if len(t) >= 25 or (el.name in ("h2", "h3") and len(t) >= 4):
            partes.append(t)
    texto = "\n".join(dict.fromkeys(partes))[:7000]
    # Foto: la de cabecera de la propia fuente; si es un logo, la primera foto grande del articulo.
    img = _meta(sopa, "og:image", "twitter:image")
    if img:
        img = urljoin(url, img)
    if not img or MALA_IMAGEN.search(img):
        img = None
        for im in cont.find_all("img"):
            src = urljoin(url, im.get("data-src") or im.get("src") or "")
            if src.startswith("https://") and re.search(r"\.(jpe?g|png|webp)(\?|$)", src, re.I) and not MALA_IMAGEN.search(src):
                img = src
                break
    return {"titulo": html.unescape(titulo), "imagen": img if img and img.startswith("https://") else None,
            "fecha": _fecha(_meta(sopa, "article:published_time", "og:updated_time")) or fecha_de_url(url), "texto": texto}


def candidatas(config: dict, ahora: datetime) -> list[dict]:
    out: list[dict] = []
    for p in PORTADAS:
        txt = _get(p["url"])
        if not txt:
            log("portada sin respuesta:", p["nombre"])
            continue
        vistos = []
        for m in re.finditer(p["patron"], txt):
            u = urljoin(p["url"], m.group(0)).rstrip("/")
            if p.get("fuera") and re.search(p["fuera"], u):
                continue
            if u not in vistos:
                vistos.append(u)
        log("%-22s %2d enlaces" % (p["nombre"], len(vistos)))
        for u in vistos[:p.get("max", 12)]:
            out.append({"fuente": p["nombre"], "url": u, "juego": p["juego"], "titulo": u.rsplit("/", 1)[-1].replace("-", " ")})
    for f in [*FEEDS_OFICIALES, *config.get("noticias_feeds", [])]:
        try:
            for x in noticias.lee_feed(f, dias=MAX_EDAD_DIAS):
                out.append({"fuente": f["nombre"], "url": x["fuente_url"], "juego": x.get("juego") or f.get("juego"),
                            "titulo": x["titulo"], "fecha": _fecha(x.get("publicada_en"))})
        except Exception as e:  # una fuente caida no para las demas
            log("feed con error:", f.get("nombre"), str(e)[:80])
    return out


def puntua(c: dict, por_juego: dict[str, int]) -> float:
    s = 0.0
    t = c["titulo"]
    if NO_NOTICIA.search(t):
        return -1
    if INTERES.search(t):
        s += 2
    if es_oficial(c.get("url")):
        s += 4
    s += PESO_FUENTE.get(c.get("fuente", ""), 0)
    j = c.get("juego") or noticias.juego_de(t, None) or "tcg"
    s += 3 - min(por_juego.get(j, 0), 3)          # prioridad al juego con menos noticias esta semana
    if c.get("fecha"):
        s += max(0, 2 - (datetime.now(timezone.utc) - c["fecha"]).total_seconds() / 86400)
    return s


# ------------------------------------------------------------------ Claude
SISTEMA = """Eres redactor de CromelTCG, una web española de reposiciones y ofertas de cartas coleccionables (TCG) y figuras Funko Pop. Escribes noticias claras y exactas para coleccionistas y jugadores de España.

Recibirás el texto de UN artículo de otra web (en inglés u otro idioma) y, a veces, DATOS DE CROMEL: la colección del catálogo de CromelTCG de la que trata, con su fecha de salida y el precio de referencia de sus cartas más caras. Escribe una noticia NUEVA en español de España, con tus propias palabras, que aporte algo que la fuente no tiene: lo que supone para quien colecciona o juega en España.

Reglas estrictas:
- Usa SOLO datos que aparezcan en el texto de la fuente: fechas, cifras, nombres de sets y productos. No inventes ni deduzcas nada. Si el texto no da un dato, no lo pongas.
- No copies frases de la fuente: reformula. No traduzcas literalmente párrafos enteros.
- Mantén los nombres oficiales de sets, cartas y productos tal y como aparecen (no los traduzcas si no los traduce la fuente).
- Si es un rumor, una filtración, una opinión, una guía de estrategia, una lista de mazos o no trata de juegos de cartas coleccionables ni de figuras Funko Pop, o el texto no tiene información suficiente para unas 120 palabras, responde publicar=false.
- Todo el texto en español de España, incluido el título y el resumen. No dejes frases en inglés (salvo nombres oficiales de sets, cartas y productos).
- NO menciones de dónde viene la información: ni el nombre de la web de la fuente, ni "según...", ni "de acuerdo con...", ni enlaces. Escribe como si lo contara CromelTCG.
- Reescribe de verdad: cambia el orden de las ideas, el enfoque y las expresiones, de modo que no parezca una versión de la fuente. Empieza por lo que más le importe a un coleccionista español (fechas, qué sale, cuándo y dónde).
- Tono informativo y neutro. Sin primera persona, sin sensacionalismo, sin emojis, sin enlaces, sin llamadas a comprar.
- Antes de responder, relee el texto y corrige la gramática: concordancias de género y número, tildes y puntuación.
- titulo: 40-100 caracteres, concreto, sin comillas de clic fácil. resumen: 110-230 caracteres, una o dos frases. cuerpo: 220-480 palabras en párrafos cortos separados por línea en blanco; puedes usar subtítulos con "## " y listas con "- ". Formato permitido: párrafos, "## ", "- " y **negrita**.
- El cuerpo termina SIEMPRE con una sección propia de Cromel:
  - Si recibes DATOS DE CROMEL: "## Qué supone para los coleccionistas" (80-160 palabras). Usa esos datos (fecha de salida, cartas más caras y su precio de referencia, con su moneda y el mercado del que sale) para explicar qué cartas mueven el valor de la colección y qué conviene mirar antes de comprar. Escribe los precios exactamente como vienen en los datos. No inventes precios, tendencias ni predicciones.
  - Si no los recibes: "## Por qué importa" (50-120 palabras): a quién afecta en España (jugadores, coleccionistas, tiendas) y qué conviene tener en cuenta, sin añadir datos que no estén en la fuente.
- juego: uno de pokemon, one_piece, lorcana, magic, dragon_ball, riftbound, mercado, funko (mercado = precios, gradeo, ventas, tiendas de cartas; funko = figuras Funko Pop).

- imagen: en INGLÉS, 1-2 frases que describan una foto de estilo editorial que ilustre la noticia sin copiar ninguna foto concreta (por ejemplo, sobres y cartas sobre una mesa, una tienda de cartas, un torneo con jugadores de espaldas, figuras de vinilo en una estantería). Sin marcas, logos, texto, personajes de franquicias ni personas reconocibles.

- coleccion: el nombre oficial del set, expansión o producto principal del que trata la noticia, exactamente como aparece en la fuente (por ejemplo "Phantasmal Flames" u "OP14 The Azure Sea's Seven"), o "" si no trata de uno concreto.

Responde SOLO con un JSON, sin texto alrededor:
{"publicar": true|false, "motivo": "una frase", "titulo": "...", "resumen": "...", "cuerpo": "...", "juego": "...", "imagen": "...", "coleccion": "..."}"""


def hay_ia() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CROMEL_IA_FALSO"))


def _reintenta(codigo: int) -> bool:
    return codigo in (429, 500, 502, 503, 529)


def _gemini(system: str, user: str) -> str | None:
    """Texto de Google Gemini (capa gratuita de Google AI Studio)."""
    cuerpo = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"parts": [{"text": user}]}],
        # 8192: con el razonamiento y 220-480 palabras, 2200 se quedaba corto y el JSON salia cortado.
        "generationConfig": {"maxOutputTokens": 8192, "temperature": 0.7, "responseMimeType": "application/json"},
    }
    for intento in range(3):
        try:
            r = noticias.gemini_post(cuerpo, timeout=480)
        except requests.RequestException as e:
            log("red:", str(e)[:80]); time.sleep(5); continue
        if r is None:
            log("Gemini no responde"); return None
        if _reintenta(r.status_code):
            time.sleep(10 * (intento + 1)); continue
        if r.status_code != 200:
            log("Gemini", r.status_code, r.text[:200]); return None
        try:
            cands = r.json().get("candidates", [])
            if cands and cands[0].get("finishReason") not in (None, "STOP"):
                log("Gemini termino por", cands[0].get("finishReason"))
            return "".join(p.get("text", "") for p in cands[0]["content"]["parts"]) if cands else None
        except (KeyError, IndexError, ValueError):
            log("Gemini: respuesta rara"); return None
    return None


def _claude(system: str, user: str) -> str | None:
    """Texto de Claude (API de Anthropic), por si se tiene clave propia."""
    modelo = os.environ.get("CROMEL_IA_MODELO", "claude-sonnet-5-5")
    cuerpo = {"model": modelo, "max_tokens": 2200, "system": system,
              "messages": [{"role": "user", "content": user}]}
    for intento in range(3):
        try:
            r = requests.post("https://api.anthropic.com/v1/messages", timeout=120, json=cuerpo, headers={
                "x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01", "content-type": "application/json"})
        except requests.RequestException as e:
            log("red:", str(e)[:80]); time.sleep(5); continue
        if _reintenta(r.status_code):
            time.sleep(10 * (intento + 1)); continue
        if r.status_code != 200:
            log("Claude", r.status_code, r.text[:200]); return None
        return "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
    return None


def pide_a_ia(c: dict, art: dict, datos: str = "") -> dict | None:
    """Pide la noticia a la IA disponible (Gemini gratis o Claude), con los datos de Cromel si los hay."""
    if os.environ.get("CROMEL_IA_FALSO"):           # para probar el flujo sin gastar
        return json.loads(os.environ["CROMEL_IA_FALSO"])
    user = (f"Fuente: {c['fuente']}\nTítulo original: {art['titulo']}\n"
            f"Fecha: {art.get('fecha') or 'sin fecha'}\n\nTexto del artículo:\n{art['texto']}")
    if datos:
        user += "\n\nDATOS DE CROMEL:\n" + datos
    txt = _gemini(SISTEMA, user) if os.environ.get("GEMINI_API_KEY") else _claude(SISTEMA, user)
    if not txt:
        return None
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        log("respuesta sin JSON")
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        log("JSON invalido")
        return None


# ------------------------------------------------------------------ imagen propia
MODELOS_IMAGEN = ("gemini-2.5-flash-image", "gemini-3-pro-image-preview")
ESTILO = ("Photorealistic editorial photo for a trading card game news website, 16:9, natural light, shallow depth of field. "
          "Strictly no text, no letters, no numbers, no logos, no brand names, no watermarks, no recognizable people, "
          "no characters from any franchise: cards and packs must show only abstract or blurred artwork. Scene: ")


def prompt_imagen(descripcion: str, juego: str) -> str:
    d = re.sub(r"\s+", " ", descripcion or "").strip()[:400]
    if not d:
        d = ("vinyl collectible figures on a shelf" if juego == "funko"
             else "sealed booster packs and trading cards spread on a wooden table")
    return ESTILO + d


def genera_imagen(prompt: str) -> bytes | None:
    """PNG/JPEG de Gemini, o None (sin clave, cupo agotado o modelo no disponible)."""
    if not os.environ.get("GEMINI_API_KEY"):
        return None
    import base64
    cuerpo = {"contents": [{"parts": [{"text": prompt}]}],
              "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "16:9"}}}
    for m in [os.environ.get("CROMEL_IA_MODELO_IMAGEN"), *MODELOS_IMAGEN]:
        if not m:
            continue
        try:
            r = requests.post("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % m, timeout=180, json=cuerpo,
                              headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"], "content-type": "application/json"})
        except requests.RequestException as e:
            log("imagen, red:", str(e)[:80]); continue
        if r.status_code != 200:
            log("imagen", m, r.status_code, r.text[:160]); continue
        try:
            for parte in r.json()["candidates"][0]["content"]["parts"]:
                datos = (parte.get("inlineData") or parte.get("inline_data") or {}).get("data")
                if datos:
                    return base64.b64decode(datos)
        except (KeyError, IndexError, ValueError):
            pass
        log("imagen", m, "sin imagen en la respuesta")
    return None


def a_webp(datos: bytes, ancho: int = 1280) -> bytes:
    """Reduce y pasa a WebP (unos 100 KB en vez de 1-2 MB)."""
    try:
        from PIL import Image
    except ImportError:
        return datos
    im = Image.open(io.BytesIO(datos)).convert("RGB")
    if im.width > ancho:
        im = im.resize((ancho, round(im.height * ancho / im.width)))
    out = io.BytesIO()
    im.save(out, "WEBP", quality=80, method=6)
    return out.getvalue()


def sube_imagen(nombre: str, datos: bytes) -> str | None:
    """Sube la imagen al bucket publico y devuelve su URL."""
    base = os.environ["SUPABASE_URL"].rstrip("/")
    h = {"apikey": os.environ["SUPABASE_SERVICE_KEY"], "Authorization": "Bearer " + os.environ["SUPABASE_SERVICE_KEY"]}
    # El bucket se crea la primera vez (si ya existe, Supabase responde 400/409 y no pasa nada).
    requests.post(f"{base}/storage/v1/bucket", headers=h, timeout=30, json={"id": BUCKET, "name": BUCKET, "public": True})
    webp = a_webp(datos)
    tipo = "image/webp" if webp[:4] == b"RIFF" else "image/png"
    ext = "webp" if tipo == "image/webp" else "png"
    r = requests.post(f"{base}/storage/v1/object/{BUCKET}/{nombre}.{ext}", data=webp, timeout=60,
                      headers={**h, "content-type": tipo, "x-upsert": "true", "cache-control": "max-age=31536000"})
    if r.status_code not in (200, 201):
        log("subida de imagen", r.status_code, r.text[:160])
        return None
    return f"{base}/storage/v1/object/public/{BUCKET}/{nombre}.{ext}"


# ------------------------------------------------------------------ portada propia (sin IA)
# Cuando no hay imagen oficial ni cartas de la coleccion: fondo de Cromel con el
# color del juego, su logo (assets/juegos, uso nominativo) y el titular. Se hace
# aqui con Pillow, asi que no falla nunca por cupo ni por facturacion de la API.
ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
COLOR_JUEGO = {"pokemon": (255, 203, 5), "one_piece": (226, 54, 54), "lorcana": (155, 120, 230), "magic": (240, 128, 48),
               "dragon_ball": (255, 150, 20), "riftbound": (70, 170, 240), "mercado": (40, 205, 150), "funko": (90, 170, 255)}
NOMBRE_JUEGO = {"pokemon": "Pokémon TCG", "one_piece": "One Piece Card Game", "lorcana": "Disney Lorcana", "magic": "Magic: The Gathering",
                "dragon_ball": "Dragon Ball Super Card Game", "riftbound": "Riftbound", "mercado": "Mercado TCG", "funko": "Funko Pop", "tcg": "TCG"}


def _fuente(tam: int):
    from PIL import ImageFont
    f = ImageFont.truetype(os.path.join(ASSETS, "Baloo2.ttf"), tam)
    try:
        f.set_variation_by_name("ExtraBold")
    except Exception:
        pass
    return f


def _lineas(dib, texto: str, fuente, ancho: int) -> list[str]:
    out, linea = [], ""
    for p in texto.split():
        prueba = (linea + " " + p).strip()
        if dib.textlength(prueba, font=fuente) <= ancho or not linea:
            linea = prueba
        else:
            out.append(linea)
            linea = p
    return out + ([linea] if linea else [])


def portada(titulo: str, juego: str, ancho: int = 1280, alto: int = 720) -> bytes | None:
    """PNG 16:9 con el titular, el logo del juego y la marca de Cromel."""
    try:
        from PIL import Image, ImageDraw, ImageFilter
    except ImportError:
        return None
    color = COLOR_JUEGO.get(juego, (255, 196, 0))
    fondo = Image.new("RGB", (ancho, alto), (7, 24, 39))
    # Brillo del color del juego arriba a la derecha y una banda a la izquierda.
    brillo = Image.new("L", (ancho, alto), 0)
    ImageDraw.Draw(brillo).ellipse((ancho * 0.45, -alto * 0.6, ancho * 1.4, alto * 0.9), fill=120)
    brillo = brillo.filter(ImageFilter.GaussianBlur(140))
    fondo = Image.composite(Image.new("RGB", (ancho, alto), color), fondo, brillo)
    d = ImageDraw.Draw(fondo)
    d.rectangle((0, 0, 14, alto), fill=color)
    x = 80
    # Logo del juego (o el de Cromel) arriba.
    logo_f = os.path.join(ASSETS, "juegos", f"{juego}.png")
    y = 70
    if os.path.exists(logo_f):
        logo = Image.open(logo_f).convert("RGBA")
        logo.thumbnail((360, 130))
        fondo.paste(logo, (x, y), logo)
        y += logo.height + 40
    else:
        d.text((x, y), NOMBRE_JUEGO.get(juego, "TCG").upper(), font=_fuente(40), fill=color)
        y += 90
    # Titular: lo mas grande que quepa en 4 lineas.
    zona = alto - y - 140
    for tam in (78, 70, 62, 56, 50, 44):
        f = _fuente(tam)
        ls = _lineas(d, titulo, f, ancho - x - 110)
        if len(ls) * tam * 1.12 <= zona and len(ls) <= 4:
            break
    for i, l in enumerate(ls[:4]):
        d.text((x, y + i * tam * 1.12), l, font=f, fill=(255, 255, 255))
    # Pie: marca de Cromel.
    icono_f = os.path.join(ASSETS, "cromel.png")
    if os.path.exists(icono_f):
        ic = Image.open(icono_f).convert("RGBA").resize((56, 56))
        fondo.paste(ic, (x, alto - 100), ic)
    d.text((x + 72, alto - 96), "Noticias · cromeltcg.com", font=_fuente(34), fill=(220, 230, 240))
    out = io.BytesIO()
    fondo.save(out, "PNG")
    return out.getvalue()


def imagen_propia(r: dict, slug: str) -> str | None:
    datos = genera_imagen(prompt_imagen(r.get("imagen", ""), r.get("juego", "")))
    if not datos:
        log("  sin imagen propia: la app pondra la portada del juego")
        return None
    return sube_imagen(slug, datos)


# ------------------------------------------------------------------ imagen de la noticia
# Por orden:
#   1. la imagen de la web oficial de la marca, cuando la noticia sale de ahi
#      (material promocional, con su credito);
#   2. las cartas y la caja de la coleccion de la que habla, del catalogo de
#      Cromel (TCGdex / TCGplayer, las mismas que ya salen en las fichas);
#   3. una portada propia con el titular y el logo del juego (Pillow, sin IA);
#   4. una ilustracion generada; 5. nada (la app pone la portada del juego).
# Nunca la foto de un medio o de un blog. La carpeta del bucket dice de donde
# sale (oficial/, coleccion/ o la raiz para las generadas) y la app pone el pie.
OFICIALES = re.compile(r"^https://(?:[a-z0-9-]+\.)*(?:onepiece-cardgame\.com|pokemon\.com|wizards\.com|disneylorcana\.com|"
                       r"ravensburger\.[a-z.]+|dbs-cardgame\.com|bandai\.[a-z.]+|funko\.com|riftbound\.leagueoflegends\.com|playriftbound\.com|cmsassets\.rgpub\.io)(?:/|$)", re.I)
JUEGO_CATALOGO = {"pokemon": "pokemon", "one_piece": "onepiece", "lorcana": "lorcana", "magic": "magic", "dragon_ball": "dragonball"}
CODIGO = re.compile(r"\b(OP|EB|ST|PRB|FB|FS|SB|ME|SV)[ -]?(\d{1,2})\b", re.I)
NOMBRE_GENERICO = re.compile(r"^(promo|promos|starter deck|booster|black star|celebrations?|release event)\b", re.I)


def es_oficial(url: str | None) -> bool:
    return bool(url and OFICIALES.match(url))


def descarga(url: str) -> bytes | None:
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=30)
    except requests.RequestException:
        return None
    if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/") or len(r.content) > 8_000_000:
        return None
    return r.content


def lienzo(fotos: list[bytes], ancho: int = 1280, alto: int = 720) -> bytes | None:
    """Monta las imagenes (cartas, caja) en una cabecera 16:9 sobre un fondo desenfocado de la primera."""
    try:
        from PIL import Image, ImageEnhance, ImageFilter
    except ImportError:
        return fotos[0] if fotos else None
    ims = []
    for d in fotos:
        try:
            im = Image.open(io.BytesIO(d)).convert("RGBA")
        except Exception:
            continue
        # Las fotos de producto vienen sobre un cuadrado blanco: fuera el marco.
        gris = im.convert("L").point(lambda v: 255 if v < 245 else 0)
        caja = gris.getbbox()
        if caja and (caja[2] - caja[0]) * (caja[3] - caja[1]) < im.width * im.height * 0.97:
            im = im.crop(caja)
        ims.append(im)
    if not ims:
        return None
    base = ims[-1].convert("RGB")
    k = max(ancho / base.width, alto / base.height)
    base = base.resize((round(base.width * k) + 1, round(base.height * k) + 1))
    x0, y0 = (base.width - ancho) // 2, (base.height - alto) // 2
    fondo = base.crop((x0, y0, x0 + ancho, y0 + alto)).filter(ImageFilter.GaussianBlur(28))
    fondo = ImageEnhance.Brightness(fondo).enhance(0.45).convert("RGBA")
    h, hueco = round(alto * 0.8), 28
    tams = [(round(im.width * h / im.height), h) for im in ims]
    total = sum(w for w, _ in tams) + hueco * (len(ims) - 1)
    f = min(1.0, (ancho - 80) / total)
    tams = [(round(w * f), round(hh * f)) for w, hh in tams]
    x = (ancho - (sum(w for w, _ in tams) + round(hueco * f) * (len(ims) - 1))) // 2
    for im, (w, hh) in zip(ims, tams):
        y = (alto - hh) // 2
        sombra = Image.new("RGBA", (ancho, alto), (0, 0, 0, 0))
        sombra.paste((0, 0, 0, 150), (x + 6, y + 10, x + w + 6, y + hh + 10))
        fondo = Image.alpha_composite(fondo, sombra.filter(ImageFilter.GaussianBlur(12)))
        fondo.alpha_composite(im.resize((w, hh)), (x, y))
        x += w + round(hueco * f)
    out = io.BytesIO()
    fondo.convert("RGB").save(out, "PNG")
    return out.getvalue()


def _core(nombre: str) -> str:
    """'OP19: Come In, World' -> 'come in world'; quita el codigo del principio."""
    t = re.sub(r"^[A-Za-z]{1,4}-?\d{1,3}[a-z]?\s*[:\-–]\s*", "", nombre or "")
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", _norm(t))).strip()


def _codigos(texto: str) -> set[str]:
    return {(m.group(1) + m.group(2).zfill(2)).upper() for m in CODIGO.finditer(texto or "")}


def _cod(t: str) -> str:
    """'st-37' -> 'ST37', 'me5' -> 'ME05'."""
    t = re.sub(r"[^A-Z0-9]", "", t.upper())
    m = re.match(r"([A-Z]+)(\d+)$", t)
    return m.group(1) + m.group(2).zfill(2) if m else t


def _nombres_en() -> dict[str, str]:
    """Nombre en ingles -> id de las colecciones de Pokemon (TCGdex, API publica)."""
    try:
        r = requests.get("https://api.tcgdex.net/v2/en/sets", headers={"User-Agent": UA}, timeout=30)
        return {x["id"]: x["name"] for x in r.json()} if r.status_code == 200 else {}
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return {}


def busca_coleccion(r: dict, art: dict) -> dict | None:
    """La coleccion del catalogo de la que trata la noticia, buscando por codigo (OP14, ME05...) o por nombre en los titulos."""
    juego = JUEGO_CATALOGO.get(r.get("juego", ""))
    if not juego:
        return None
    resp = _sb(f"colecciones?select=id,nombre,abreviatura,logo,fecha&juego=eq.{juego}&order=fecha.desc.nullslast&limit=500")
    filas = resp.json() if resp.status_code == 200 else []
    if not filas:
        return None
    texto = " ".join((r.get("coleccion") or "", r.get("titulo") or "", art.get("titulo") or ""))
    plano = " " + re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", _norm(texto))) + " "
    cods = _codigos(texto)
    en = _nombres_en() if juego == "pokemon" else {}
    mejor, nota = None, 0
    for f in filas:
        ids = {_cod(f["id"].split("-", 1)[-1]), _cod(f.get("abreviatura") or "")}
        p = 0
        if cods & ids:
            p = 100 - len(f["id"])                   # el codigo exacto; 'op-op19' antes que 'op-op19-re'
        for nom in (f.get("nombre"), en.get(f["id"])):
            c = _core(nom or "")
            if len(c) >= 6 and not NOMBRE_GENERICO.match(c) and f" {c} " in plano:
                p = max(p, 50 + len(c))
        if p > nota:
            mejor, nota = f, p
    return mejor


def _grande(u: str) -> str:
    if "tcgplayer-cdn" in u:
        return re.sub(r"_\d+w\.jpg$", "_in_1000x1000.jpg", u)
    if "assets.tcgdex.net" in u and not re.search(r"\.(png|webp|jpg)$", u):
        return u + "/high.webp"
    return u


def fotos_coleccion(col: dict) -> list[str]:
    """La caja (si la hay) y las cartas mas caras de la coleccion: hasta 3 imagenes."""
    urls = []
    if col.get("logo") and "tcgplayer-cdn" in col["logo"]:   # en los juegos de TCGplayer el 'logo' es la foto del producto
        urls.append(_grande(col["logo"]))
    resp = _sb(f"cartas?select=imagen&coleccion_id=eq.{col['id']}&imagen=not.is.null&order=precio_cents.desc.nullslast&limit=6")
    vistas = set()
    for c in (resp.json() if resp.status_code == 200 else []):
        if len(urls) >= 3:
            break
        if c["imagen"] not in vistas:
            vistas.add(c["imagen"])
            urls.append(_grande(c["imagen"]))
    return urls


def _precio(cents: int, moneda: str) -> str:
    entero, dec = divmod(int(cents), 100)
    return "{:,}".format(entero).replace(",", ".") + ",%02d %s" % (dec, "$" if moneda == "USD" else "€")


def _fecha_es(iso: str | None) -> str:
    meses = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")
    try:
        d = datetime.fromisoformat((iso or "")[:10])
    except ValueError:
        return ""
    return f"{d.day} de {meses[d.month - 1]} de {d.year}"


def datos_cromel(col: dict | None) -> str:
    """Lo que Cromel sabe de la coleccion (fecha y cartas mas caras), en texto para la IA. "" si no hay nada util."""
    if not col:
        return ""
    resp = _sb(f"cartas?select=nombre,local_id,rareza,precio_cents,moneda&coleccion_id=eq.{col['id']}"
               "&precio_cents=not.is.null&order=precio_cents.desc&limit=5")
    cartas = resp.json() if resp.status_code == 200 else []
    if not cartas:
        return ""
    moneda = cartas[0].get("moneda") or "EUR"
    mercado = "Cardmarket, mercado europeo, en euros" if moneda == "EUR" else "TCGplayer, mercado estadounidense, en dólares"
    lineas = [f"Colección: {col['nombre']}"]
    if _fecha_es(col.get("fecha")):
        lineas.append(f"Fecha de salida: {_fecha_es(col.get('fecha'))}")
    lineas.append(f"Cartas más caras ahora mismo (precio de referencia de {mercado}):")
    for x in cartas:
        rareza = f", {x['rareza']}" if x.get("rareza") else ""
        numero = re.sub(r"-\d{5,}$", "", str(x["local_id"]))      # 'ST37-001-739356' -> 'ST37-001'
        lineas.append(f"- {x['nombre']} ({numero}{rareza}): {_precio(x['precio_cents'], x.get('moneda') or moneda)}")
    return "\n".join(lineas)


def elige_imagen(c: dict, art: dict, r: dict, slug: str, seco: bool = False) -> str | None:
    """URL de la imagen de cabecera (o, en seco, que imagen se usaria)."""
    # 1. Web oficial de la marca
    img = art.get("imagen")
    if es_oficial(c.get("url")) and img and (es_oficial(img) or urlparse(img).netloc == urlparse(c["url"]).netloc):
        if seco:
            return "oficial: " + img
        datos = descarga(img)
        if datos:
            try:
                from PIL import Image
                im = Image.open(io.BytesIO(datos))
                if im.width / max(im.height, 1) < 1.3:      # cuadrada o vertical: va sobre el fondo
                    datos = lienzo([datos]) or datos
            except Exception:
                pass
            url = sube_imagen("oficial/" + slug, datos)
            if url:
                log("  imagen: la de la web oficial")
                return url
    # 2. Catalogo de Cromel
    col = busca_coleccion(r, art)
    if col:
        urls = fotos_coleccion(col)
        if seco:
            return "coleccion %s: %s" % (col["id"], ", ".join(urls)) if urls else "coleccion %s sin imagenes" % col["id"]
        datos = lienzo([d for d in (descarga(u) for u in urls) if d])
        if datos:
            url = sube_imagen("coleccion/" + slug, datos)
            if url:
                log("  imagen: cartas de", col["nombre"])
                return url
    # 3. Portada propia con el titular (sin IA: no falla); 4. ilustracion generada
    if seco:
        return "portada propia: " + r.get("titulo", "")
    datos = portada(r.get("titulo", ""), r.get("juego", ""))
    if datos:
        url = sube_imagen("portada/" + slug, datos)
        if url:
            log("  imagen: portada propia")
            return url
    return imagen_propia(r, slug)


# ------------------------------------------------------------------ validacion
def _norm(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if unicodedata.category(c) != "Mn")


def _numeros(t: str) -> set[str]:
    return {re.sub(r"[.,]", "", n) for n in re.findall(r"\d[\d.,]*\d|\d", t)}


# Fuentes que se llaman como el juego (las webs oficiales): nombrarlas es nombrar el juego.
NOMBRE_DE_JUEGO = re.compile(r"magic|pokemon|one piece|lorcana|dragon ball|riftbound|funko", re.I)


def valida(a: dict, fuente: str, fuente_nombre: str = "", oficial: bool = False) -> str | None:
    """None si vale; si no, el motivo de rechazo."""
    for k in ("titulo", "resumen", "cuerpo", "juego"):
        if not isinstance(a.get(k), str) or not a[k].strip():
            return f"falta {k}"
    if a["juego"] not in JUEGOS:
        return "juego no valido"
    if not 25 <= len(a["titulo"]) <= 130:
        return "titulo fuera de largo"
    if not 60 <= len(a["resumen"]) <= 300:
        return "resumen fuera de largo"
    palabras = len(a["cuerpo"].split())
    if not 200 <= palabras <= 600:
        return f"cuerpo de {palabras} palabras"
    todo = " ".join((a["titulo"], a["resumen"], a["cuerpo"]))
    if re.search(r"https?://|www\.", todo, re.I):
        return "lleva enlaces"
    # No se cita al medio del que salen los datos. Las webs oficiales se llaman como el
    # juego ("Magic: The Gathering", "Riftbound"): ahi no se mira, o no pasaria ninguna
    # (asi se quedaron sin publicar todas las noticias del 21 al 29/12/2026).
    if fuente_nombre and not oficial and not NOMBRE_DE_JUEGO.search(_norm(fuente_nombre)) and _norm(fuente_nombre) in _norm(todo):
        return "nombra la fuente"
    if re.search(r"\b(segun|de acuerdo con|according to|publicado por)\b", _norm(a["cuerpo"])):
        return "cita una fuente"
    if re.search(r"[\U0001F300-\U0001FAFF☀-➿]", todo):
        return "lleva emojis"
    es = len(re.findall(r"\b(el|la|de|que|en|los|las|un|una|con|por)\b", _norm(todo)))
    if es < 12:
        return "no parece español"
    # Los nombres de producto llevan ingles ("Magic: The Gathering", "Star Trek"):
    # se mira la proporcion, no el numero suelto.
    en = len(re.findall(r"\b(the|and|of|to|with|will|from|this|their)\b", _norm(todo)))
    if en > 6 and en * 4 > es:
        return "demasiado inglés"
    # Cada cifra debe salir de la fuente (los numeros de 1 cifra, "dos", etc. se perdonan).
    fuente_n = _numeros(fuente)
    anio = datetime.now(timezone.utc).year
    fuente_n |= {str(anio), str(anio + 1)}          # "en 2027" aunque la fuente solo diga "next year"
    for n in _numeros(todo):
        if len(n) >= 2 and n not in fuente_n:
            return f"cifra que no esta en la fuente: {n}"
    # Nada de copiar: ninguna secuencia de 8 palabras de la fuente.
    pf = _norm(re.sub(r"[^\w\s]", " ", fuente)).split()
    pa = _norm(re.sub(r"[^\w\s]", " ", a["cuerpo"])).split()
    sh = {" ".join(pf[i:i + 8]) for i in range(max(0, len(pf) - 7))}
    for i in range(max(0, len(pa) - 7)):
        if " ".join(pa[i:i + 8]) in sh:
            return "copia una frase de la fuente"
    return None


def slug_de(titulo: str, existentes: set[str]) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", _norm(titulo)).strip("-")[:80].strip("-") or "noticia"
    base, n = s, 2
    while s in existentes:
        s = f"{base}-{n}"
        n += 1
    return s


# ------------------------------------------------------------------ principal
def aviso_github(lineas: list[str]) -> None:
    """Resumen de la ejecucion como anotacion de GitHub Actions: se ve en la
    pagina de la ejecucion y se puede leer por la API sin permisos de administrador."""
    if os.environ.get("GITHUB_ACTIONS") and lineas:
        texto = "%0A".join(l.replace("%", "%25").replace("\r", "").replace("\n", " ") for l in lineas)
        print("::notice title=Noticias IA::" + texto[:3000], flush=True)


def main(seco: bool = False) -> int:
    ahora = datetime.now(timezone.utc)
    config = json.load(open(os.path.join(os.path.dirname(__file__), "config.json"), encoding="utf-8"))
    if not seco:
        quita_marcas()
    urls, slugs, ia = ya_publicadas()
    motivo = None if seco else cupo_libre(ia, ahora)
    if motivo:
        log("nada que hacer:", motivo)
        return 0

    por_juego: dict[str, int] = {}
    for f in ia:
        if ahora - datetime.fromisoformat(f["publicada_en"].replace("Z", "+00:00")) < timedelta(days=7):
            por_juego[f["juego"]] = por_juego.get(f["juego"], 0) + 1

    cands = [c for c in candidatas(config, ahora) if c["url"] not in urls]
    pun = [(puntua(c, por_juego), c) for c in cands]
    pun = [x for x in pun if x[0] >= 0]
    pun.sort(key=lambda x: x[0], reverse=True)
    log(f"{len(cands)} candidatas nuevas, {len(pun)} validas")

    llamadas = 0
    diario: list[str] = [f"{len(cands)} candidatas, {len(pun)} validas"]
    for _, c in pun:
        if llamadas >= MAX_INTENTOS:
            break
        art = lee_articulo(c["url"])
        if not art or len(art["texto"]) < 300:
            continue
        if art["fecha"] and ahora - art["fecha"] > timedelta(days=MAX_EDAD_DIAS):
            continue
        if NO_NOTICIA.search(art["titulo"]):
            continue
        llamadas += 1
        log("probando:", art["titulo"][:90])
        # La coleccion de la que habla (por el titulo y el principio del texto) y lo que Cromel sabe de ella.
        juego = c.get("juego") or noticias.juego_de(art["titulo"], None) or ""
        col = busca_coleccion({"juego": juego, "titulo": art["titulo"] + " " + art["texto"][:400]}, art)
        datos = datos_cromel(col)
        if datos:
            log("  con datos de", col["nombre"])
        r = pide_a_ia(c, art, datos)
        if not r or not r.get("publicar"):
            log("  descartada:", (r or {}).get("motivo", "sin respuesta"))
            diario.append(f"{art['titulo'][:60]} -> descartada: {str((r or {}).get('motivo', 'sin respuesta'))[:80]}")
            continue
        malo = valida(r, art["texto"] + " " + art["titulo"] + " " + datos, c["fuente"], es_oficial(c["url"]))
        if not malo and not re.search(r"^## (Qué supone para los coleccionistas|Por qué importa)", r["cuerpo"], re.M):
            malo = "sin la seccion propia de Cromel"
        if malo:
            log("  rechazada:", malo)
            diario.append(f"{art['titulo'][:60]} -> rechazada: {malo}")
            continue
        slug = slug_de(r["titulo"], slugs)
        # imagen_credito guarda el nombre de la web de la que salen los datos ("Informacion de: ...").
        fila = {
            "slug": slug, "titulo": r["titulo"].strip(), "resumen": r["resumen"].strip(), "cuerpo": sin_marca(r["cuerpo"].strip()),
            "imagen_url": elige_imagen(c, art, r, slug, seco), "imagen_credito": c["fuente"], "fuente_nombre": "Cromel", "fuente_url": c["url"],
            "juego": r["juego"], "origen": "manual", "destacada": False, "publicada": True,
            "publicada_en": ahora.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if seco:
            print(json.dumps(fila, ensure_ascii=False, indent=1))
            return 0
        resp = _sb("noticias", method="POST", json=fila, headers={"Prefer": "return=minimal"})
        if resp.status_code == 400 and fila["juego"] == "funko":   # base sin la migracion 6
            fila["juego"] = "tcg"
            resp = _sb("noticias", method="POST", json=fila, headers={"Prefer": "return=minimal"})
        if resp.status_code in (200, 201, 204):
            log("PUBLICADA:", fila["slug"])
            aviso_github(diario + [f"PUBLICADA: {fila['slug']}"])
            return 0
        log("  Supabase", resp.status_code, resp.text[:160])
        diario.append(f"{art['titulo'][:60]} -> Supabase {resp.status_code}")
    log("ninguna candidata valida en esta ejecucion")
    aviso_github(diario + ["ninguna publicada"])
    return 0


if __name__ == "__main__":
    sys.exit(main(seco="--seco" in sys.argv))
