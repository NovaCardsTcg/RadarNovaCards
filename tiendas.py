# -*- coding: utf-8 -*-
"""Adaptadores de tienda del radar Pokemon.

Cada adaptador devuelve una lista de Producto. La regla es que ninguno puede
tumbar la ejecucion: si una tienda cambia el HTML o bloquea la peticion, se
lanza TiendaCaida, el orquestador sigue con las demas y lo reporta por Telegram.

Hay dos familias de fuente, y la diferencia importa:

  - BUSCADOR (amazon, eci, mediamarkt): devuelve precio y stock, asi que puede
    disparar los tres avisos (nuevo, vuelve el stock, baja el precio).
  - SITEMAP (game, carrefour, pokemoncenter): el buscador de esas webs esta
    detras de Cloudflare/Akamai o se pinta por JavaScript, pero el sitemap es
    publico y se sirve sin pelea. Solo da la URL, asi que solo puede disparar
    "producto nuevo". El titulo y el precio se sacan despues de la ficha, y
    solo para los productos nuevos, que son pocos.
"""

from __future__ import annotations

import json
import os
import random
import re
import time
import unicodedata
from dataclasses import dataclass
from html import unescape
from urllib.parse import quote_plus, unquote, urlparse

import requests
from bs4 import BeautifulSoup

# curl_cffi imita la huella TLS/HTTP2 de un Chrome real. requests, por muy bien
# que le pongas las cabeceras, tiene un apreton de manos SSL reconocible, y los
# cortafuegos de tipo Akamai o Cloudflare lo puntuan como bot. Es una senal
# distinta de la IP y suma con ella: desde casa daba igual porque la IP
# residencial ya aprobaba, pero desde un centro de datos cada punto cuenta.
#
# Va con reserva a proposito: si la libreria no esta instalada, el radar
# funciona igual con requests en vez de romperse.
try:
    from curl_cffi import requests as navegador
    from curl_cffi.requests.exceptions import RequestException as _ErrorCffi
    IMPERSONA = "chrome131"
    ERRORES_RED = (requests.RequestException, _ErrorCffi)
except ImportError:
    navegador = requests
    IMPERSONA = None
    ERRORES_RED = (requests.RequestException,)

TIMEOUT = 25
REINTENTOS = 3

# Se rota entre versiones creibles de Chrome. No es evasion sofisticada: es
# evitar que la cabecera por defecto de requests marque la peticion como bot.
AGENTES = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
]

# El Corte Ingles devuelve 403 sin el juego completo de Sec-Fetch-* y sec-ch-ua.
# Comprobado: con cabeceras minimas responde 403; con estas, 200.
CABECERAS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "sec-ch-ua": '"Chromium";v="131", "Not_A Brand";v="24"',
    "sec-ch-ua-platform": '"Windows"',
    "sec-ch-ua-mobile": "?0",
}


class TiendaCaida(Exception):
    """La tienda no responde o ha cambiado de forma irreconocible."""


@dataclass
class Producto:
    tienda: str
    pid: str
    titulo: str
    url: str
    precio: float | None = None
    disponible: bool | None = None
    imagen: str | None = None
    # Se marca cuando no se ha podido contrastar el precio con la ficha.
    sin_confirmar: bool = False
    # Lo que la tienda dice del producto aparte del titulo (tipo, marca,
    # etiquetas: "Carta Gradeada", "Sealed", "pokemon"). Solo lo da Shopify;
    # la app lo usa para clasificar mejor. El canal no lo mira.
    etiquetas: str = ""
    # Precio de antes que la propia tienda ensena tachado (Shopify: compare_at_price;
    # Amazon: el precio de referencia). Solo cuenta si es mayor que el actual:
    # la app lo usa para el % de descuento. Lo que el radar calcula por su
    # cuenta (bajadas) va aparte.
    precio_anterior: float | None = None
    # Para productos que NO son cartas (Funko): la tienda ya sabe la categoria y
    # la franquicia, asi que se saltan la clasificacion de TCG. categoria_forzada
    # = 'funko' y franquicia = "Marvel", "One Piece"... (lo rellena passarella()).
    categoria_forzada: str | None = None
    franquicia: str | None = None

    @property
    def clave(self) -> str:
        return f"{self.tienda}:{self.pid}"


# Pistas de que la respuesta es un muro antibot y no la pagina pedida. Sirven
# para que el aviso de tienda caida diga QUE pasa y no solo que fallo.
MARCADORES = {
    "cloudflare": ("cf-browser-verification", "cf-chl", "attention required",
                   "checking your browser"),
    "akamai": ("akamaighost", "reference #", "access denied"),
    "amazon-bot": ("api-services-support@amazon.com", "introduce los caracteres",
                   "continuar comprando", "continue shopping"),
    "generico": ("unusual traffic", "bot detected", "are you a robot"),
    # bm-verify solo se ve si el interstitial no se ha podido atravesar.
    "amazon-verify": ("bm-verify",),
}


def _marcador(texto: str) -> str:
    t = texto[:20000].lower()
    for nombre, claves in MARCADORES.items():
        if any(k in t for k in claves):
            return nombre
    return ""


def _sesion(portada: str | None = None) -> requests.Session:
    """Sesion con cabeceras de navegador y, si se pide, cookies de la portada.

    Lo de la portada no es adorno. Amazon, El Corte Ingles, MediaMarkt y
    Carrefour rechazan con 403 la peticion que entra directa a una URL de
    busqueda sin haber pasado por la web: no hay cookie de sesion y el
    Sec-Fetch-Site dice que vienes de ningun sitio. Pidiendo antes la portada
    se recogen esas cookies y la busqueda ya va como navegacion interna.

    Ayuda, pero no hace milagros: si el bloqueo es por reputacion de IP (que es
    lo que le pasa a los runners de GitHub, que salen por rangos de centro de
    datos), esto no lo arregla.
    """
    if IMPERSONA:
        # Imitando a Chrome, las cabeceras de identidad (User-Agent, sec-ch-ua)
        # las pone la libreria, coherentes con la huella TLS que manda. Ponerlas
        # a mano seria contraproducente: un User-Agent de Windows con una huella
        # TLS de Mac es justo la incoherencia que buscan los cortafuegos.
        s = navegador.Session(impersonate=IMPERSONA)
        s.headers.update({k: v for k, v in CABECERAS.items()
                          if not k.lower().startswith(("sec-ch-ua", "user-agent"))})
    else:
        s = requests.Session()
        s.headers.update(CABECERAS)
        s.headers["User-Agent"] = random.choice(AGENTES)

    if portada:
        try:
            s.get(portada, timeout=TIMEOUT)
            s.headers["Referer"] = portada
            s.headers["Sec-Fetch-Site"] = "same-origin"
            time.sleep(random.uniform(0.8, 1.8))
        except ERRORES_RED:
            pass  # sin cookies se intenta igual
    return s


def _sigue_interstitial(s, r, **kw):
    """Atraviesa la pagina de verificacion de Amazon.

    Cuando Amazon duda de ti no responde 403: devuelve un 200 de 2 KB con un
    <meta http-equiv="refresh"> que apunta a la misma URL con un token
    bm-verify pegado, y a los 5 segundos el navegador se recarga solo. Un
    script que no lo siga se cree que la busqueda no ha dado resultados.

    Basta con hacer lo que haria el navegador: esperar y pedir el destino.
    """
    if len(r.text) > 20000:
        return r
    m = re.search(r'http-equiv="refresh"[^>]*content="\s*(\d+)\s*;\s*URL=\'([^\']+)\'',
                  r.text, re.I)
    if not m:
        return r
    espera = min(int(m.group(1)), 10)
    destino = unescape(m.group(2))
    if destino.startswith("/"):
        destino = "https://" + urlparse(r.url).netloc + destino
    time.sleep(espera)
    try:
        return s.get(destino, timeout=TIMEOUT, **kw)
    except ERRORES_RED:
        return r


def _get(s: requests.Session, url: str, **kw) -> requests.Response:
    ultimo = None
    for intento in range(REINTENTOS):
        try:
            r = s.get(url, timeout=TIMEOUT, **kw)
            if r.status_code == 200:
                return _sigue_interstitial(s, r, **kw)
            marca = _marcador(r.text)
            ultimo = "HTTP %s%s" % (r.status_code, " [%s]" % marca if marca else "")
            # 403/429/503 suele ser antibot: cambiar de agente y esperar mas.
            if r.status_code in (403, 429, 503):
                if not IMPERSONA:
                    s.headers["User-Agent"] = random.choice(AGENTES)
                time.sleep(2 + intento * 3)
                continue
        except ERRORES_RED as e:
            ultimo = type(e).__name__
        time.sleep(1 + intento * 2)
    raise TiendaCaida("%s -> %s" % (url[:70], ultimo))


# IVA general espanol. Quitarlo de un precio son 17,4% menos, que es justo el
# "descuento" fantasma que aparecia en los avisos.
IVA = 1.21


def _precio_de_tarjeta(tarjeta) -> float | None:
    """El precio que paga el cliente, de una tarjeta del buscador de Amazon.

    Amazon sirve a veces la variante para empresas, donde la misma tarjeta trae
    el precio SIN IVA ademas del normal. Cogiendo el primero que aparece se
    colaba el de sin IVA, y como es un 17,4% mas bajo, el radar lo cantaba como
    bajada. Comprobado sobre los avisos falsos: 43,79 x 1,21 = 52,99 exacto,
    20,65 -> 24,99, 9,08 -> 10,99, 74,23 -> 89,82.

    La regla no mira etiquetas ni clases, que Amazon cambia cuando quiere, sino
    la aritmetica: si de dos precios de la tarjeta uno es el otro dividido por
    1,21, son el mismo precio con y sin IVA, y el bueno es el alto.
    """
    valores = []
    for envoltorio in tarjeta.select("span.a-price"):
        clases = envoltorio.get("class") or []
        # a-text-price es el precio tachado de referencia y el precio por
        # unidad; ninguno de los dos es lo que se paga.
        if "a-text-price" in clases or envoltorio.get("data-a-strike"):
            continue
        off = envoltorio.select_one("span.a-offscreen")
        if not off:
            continue
        v = _precio(off.get_text(strip=True))
        if v:
            valores.append(v)

    if not valores:
        return None
    for alto in sorted(valores, reverse=True):
        for bajo in valores:
            if bajo < alto and abs(alto / IVA - bajo) < 0.02:
                return alto          # pareja con IVA / sin IVA: vale el alto
    return valores[0]


def _precio_tachado(tarjeta, actual: float | None) -> float | None:
    """El precio de referencia tachado de una tarjeta de Amazon, si es creible.

    Solo se acepta entre un 3 % y un 70 % por encima del actual: por debajo es
    ruido de redondeo y por encima suele ser el precio por unidad o un PVP
    inventado, y un descuento falso del 80 % es peor que no poner ninguno.
    """
    if not actual:
        return None
    for envoltorio in tarjeta.select("span.a-price.a-text-price span.a-offscreen"):
        v = _precio(envoltorio.get_text(strip=True))
        if v and actual * 1.03 <= v <= actual * 3.4:
            return v
    return None


def _precio(texto: str) -> float | None:
    """'1.234,56 EUR' -> 1234.56. None si no hay nada parseable.

    Admite apostrofo ademas de coma porque GAME parte el precio en dos spans y
    el texto sale como "69 '99 €". Sin esto se leia 69 en vez de 69,99, que en
    un radar de bajadas de precio no es un detalle menor.
    """
    if not texto:
        return None
    m = re.search(r"(\d{1,3}(?:\.\d{3})*|\d+)\s*[,'](\d{2})\b", texto)
    if m:
        return float(m.group(1).replace(".", "") + "." + m.group(2))
    m = re.search(r"(\d+(?:\.\d+)?)", texto.replace(".", ""))
    return float(m.group(1)) if m else None


def normaliza(t: str) -> str:
    """Minusculas y sin acentos, para comparar sin sorpresas con los acentos."""
    # "30º" y "30.º Aniversario" quedan en "30": si no, ni se destacaba el
    # 30 aniversario de Toy Planet ni lo reconocia formato.py.
    t = re.sub(r"(\d)\.?\s*[º°ª]", r"\1", t)
    t = unicodedata.normalize("NFD", t.lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


# --------------------------------------------------------------------------
# Buscadores: dan precio y stock
#
# Los tres siguen la misma regla para decidir si la tienda esta caida: que una
# palabra clave concreta no devuelva nada NO es un fallo (MediaMarkt, por
# ejemplo, no tiene ni un resultado para "pokemon jcc"). Solo se considera
# caida si no sale nada con ninguna de las palabras: eso ya si huele a bloqueo
# o a cambio de maquetacion.
# --------------------------------------------------------------------------

# Identificadores de vendedor de Amazon, sacados de las facetas del panel
# lateral del propio buscador (los enlaces "p_6:..." de la columna Vendedor).
VENDEDORES_AMAZON = {
    "amazon.es": "A1AT7YVPFBWXBL",
    "amazon.uk": "A2EL6K6KDM9FO1",
    "amazon.us": "A8ZZTUQ8GZK8C",
}


# Que devolvio cada pagina de Amazon en la ultima consulta. Lo lee el
# orquestador y lo publica con el estado.
DIAG_AMAZON: list[dict] = []


def enlace_afiliado(url: str, etiqueta: str) -> str:
    """Pega la etiqueta de Amazon Afiliados al enlace del producto.

    Amazon atribuye la comision por el parametro `tag` de la URL, asi que basta
    con anadirlo al enlace que va en el aviso. Si ya lleva uno se respeta: no
    se pisa una etiqueta puesta a mano.
    """
    if not etiqueta or "tag=" in url:
        return url
    return url + ("&" if "?" in url else "?") + "tag=" + etiqueta


# ASIN que Amazon ofrece "por invitacion" en la ultima pasada (para el diagnostico).
INVITACION_AMAZON: set[str] = set()

# Una pagina con menos tarjetas que esto es la ultima de los resultados: Amazon
# llena las paginas con 48. Pedir la siguiente era tirar la peticion (en
# produccion, 4 de cada 7 segundas paginas volvian vacias).
PAGINA_LLENA_AMAZON = 40

# ASIN vistos en la ultima pasada en busquedas que Amazon ha devuelto ENTERAS
# (se llego a una pagina que no estaba llena, sin muros por medio). Con el
# filtro de vendedor, Amazon no ensena lo que no tiene en stock: si un producto
# que salia en una busqueda entera deja de salir, se ha agotado. Lo usa el
# orquestador para darlo por agotado y poder avisar cuando vuelva.
COMPLETAS_AMAZON: set[str] = set()


def _producto_de_tarjeta(c, afiliado: str = "") -> Producto | None:
    """Un producto a partir de una tarjeta del buscador de Amazon (o None).

    Lo usan la busqueda por palabras y la consulta por ASIN de la lista del
    dueno (amazon_asin), para que las dos lean el stock exactamente igual.
    """
    asin = c.get("data-asin")
    if not asin or len(asin) != 10:
        return None
    h2 = c.select_one("h2")
    titulo = h2.get_text(" ", strip=True) if h2 else ""
    if not titulo:
        return None
    precio = _precio_de_tarjeta(c)
    texto = c.get_text(" ", strip=True).lower()
    agotado = "no disponible" in texto
    # Productos que Amazon solo vende "por invitacion" (ETB, cajas
    # muy buscadas): se pide la invitacion y Amazon decide a quien
    # se la da. No se pueden comprar directamente: se marcan.
    invitacion = "invitaci" in texto or "invitation" in texto
    if invitacion:
        INVITACION_AMAZON.add(asin)
    img = c.select_one("img.s-image")
    return Producto(
        tienda="amazon", pid=asin, titulo=titulo,
        url=enlace_afiliado("https://www.amazon.es/dp/" + asin, afiliado),
        precio=_con_iva_amazon(precio, titulo),
        disponible=(precio is not None and not agotado),
        imagen=img.get("src") if img else None,
        precio_anterior=_con_iva_amazon(_precio_tachado(c, precio), titulo),
        etiquetas="por invitacion" if invitacion else "",
    )


def amazon(palabras: list[str], paginas: int = 2,
           vendedores: list[str] | None = None,
           afiliado: str = "", dirigidas: list[str] = ()) -> list[Producto]:
    """Busqueda en Amazon.es, opcionalmente restringida a ciertos vendedores.

    Filtrar por vendedor se hace con la faceta del propio buscador de Amazon
    (rh=p_6:<id>), no adivinando el vendedor desde la ficha: el bloque de la
    caja de compra cambia de maquetacion segun el producto y no es de fiar.
    Buscando "pokemon cartas", el filtro de Amazon.es deja 18 resultados de 48.

    `dirigidas` son busquedas concretas ("pokemon caja entrenador elite") que se
    leen a una sola pagina. Las genericas devuelven sobre todo peluches y
    camisetas: de 357 tarjetas leidas en produccion solo 19 eran TCG.
    """
    s = _sesion("https://www.amazon.es/")
    out: dict[str, Producto] = {}
    pista = ""
    filtro = ""
    if vendedores:
        ids = [VENDEDORES_AMAZON.get(v, v) for v in vendedores]
        filtro = "&rh=" + quote_plus("p_6:" + "|".join(ids))
    DIAG_AMAZON.clear()
    COMPLETAS_AMAZON.clear()
    consultas = [(p, paginas) for p in palabras] + [(q, 1) for q in dirigidas]
    for palabra, n_pags in consultas:
        de_esta: set[str] = set()
        entera = False
        for pag in range(1, n_pags + 1):
            # s=date-desc-rank es el orden "novedades": lo recien listado sale arriba.
            url = ("https://www.amazon.es/s?k=%s&s=date-desc-rank&page=%d%s"
                   % (quote_plus(palabra), pag, filtro))
            try:
                r = _get(s, url)
            except TiendaCaida as e:
                # Una pagina bloqueada no puede tirar la tienda entera: se anota
                # y se sigue con la siguiente. Antes el error saltaba aqui sin
                # dejar rastro y Amazon quedaba como "caida" por un solo 503,
                # aunque las otras nueve paginas hubieran respondido.
                DIAG_AMAZON.append({"q": palabra, "pag": pag, "kb": 0, "tarjetas": 0,
                                    "muro": str(e).rsplit("->", 1)[-1].strip()[:40]})
                time.sleep(random.uniform(3.0, 6.0))
                break
            # Amazon casi nunca responde 403: cuando no le gustas devuelve un 200
            # con una pagina de interstitial. Por eso hay que mirar el contenido.
            marca = _marcador(r.text)
            if marca:
                DIAG_AMAZON.append({"q": palabra, "pag": pag, "kb": len(r.text) // 1024,
                                    "tarjetas": 0, "muro": marca})
                time.sleep(random.uniform(3.0, 6.0))
                break
            pista = "200 pero sin tarjetas, %d KB" % (len(r.text) // 1024)
            sopa = BeautifulSoup(r.text, "lxml")
            tarjetas = sopa.select('div[data-component-type="s-search-result"]')
            # Queda anotado pagina a pagina. Una pagina con 200, sin muro
            # conocido y con cero tarjetas se saltaba en silencio, y eso es
            # indistinguible desde fuera de "Amazon no tenia mas resultados".
            # Desde casa el embudo da 52 productos y desde GitHub 20, y sin
            # esto no hay forma de saber en que pagina se pierden.
            DIAG_AMAZON.append({"q": palabra, "pag": pag, "kb": len(r.text) // 1024,
                                "tarjetas": len(tarjetas),
                                "titulo": (sopa.title.get_text(strip=True)[:40]
                                           if sopa.title else "")})
            for c in tarjetas:
                p = _producto_de_tarjeta(c, afiliado)
                if p:
                    out[p.pid] = p
                    de_esta.add(p.pid)
            time.sleep(random.uniform(1.0, 2.5))
            if len(tarjetas) < PAGINA_LLENA_AMAZON:
                entera = True
                break
        if entera:
            COMPLETAS_AMAZON.update(de_esta)
    if not out:
        raise TiendaCaida("Amazon sin tarjetas para ninguna palabra (%s)" % pista)
    return list(out.values())


# Que devolvio cada consulta por ASIN de la ultima pasada (lo publica el orquestador).
DIAG_AMAZON_ASIN: list[dict] = []

# Una pagina de resultados de verdad pesa mas de un mega aunque no traiga
# ninguna tarjeta (cabecera, menus, filtros). Por debajo de esto, una pagina
# vacia no es "Amazon no lo vende": puede ser un muro que no se ha reconocido,
# y tomarla por "sin stock" haria saltar un falso aviso de reposicion despues.
MIN_KB_PAGINA_REAL = 100


def amazon_asin(asins: list[str], vendedores: list[str] | None = None) -> dict[str, dict]:
    """Mira si hay stock de unos ASIN concretos, uno por busqueda.

    No abre la ficha del producto: Amazon le pone un muro antiautomatizacion a
    las fichas pedidas sin navegador, y saltarlo no se hace. Se busca el ASIN en
    el mismo buscador que ya lee el radar, con la faceta de vendedor
    (rh=p_6:...). Con ese filtro Amazon solo ensena lo que ese vendedor tiene a
    la venta: si sale la tarjeta con precio, hay stock; si la pagina llega
    entera y la tarjeta no esta, Amazon.es no lo vende ahora mismo.

    Devuelve {asin: {"res": "stock"|"sin"|"dudoso"|"muro"|"error", "producto": Producto|None}}.
    Ante el primer muro o error se para: insistir es lo que convierte un aviso
    de Amazon en un bloqueo para todo el radar.
    """
    filtro = ""
    if vendedores:
        ids = [VENDEDORES_AMAZON.get(v, v) for v in vendedores]
        filtro = "&rh=" + quote_plus("p_6:" + "|".join(ids))
    DIAG_AMAZON_ASIN.clear()
    out: dict[str, dict] = {}
    if not asins:
        return out
    s = _sesion("https://www.amazon.es/")
    for i, asin in enumerate(asins):
        if i:
            time.sleep(random.uniform(2.0, 4.0))
        url = "https://www.amazon.es/s?k=%s%s" % (quote_plus(asin), filtro)
        try:
            r = _get(s, url)
        except TiendaCaida as e:
            detalle = str(e).rsplit("->", 1)[-1].strip()[:40]
            out[asin] = {"res": "error", "producto": None}
            DIAG_AMAZON_ASIN.append({"asin": asin, "res": "error", "detalle": detalle})
            break
        kb = len(r.text) // 1024
        marca = _marcador(r.text)
        if marca:
            out[asin] = {"res": "muro", "producto": None}
            DIAG_AMAZON_ASIN.append({"asin": asin, "res": "muro", "kb": kb, "detalle": marca})
            break
        sopa = BeautifulSoup(r.text, "lxml")
        tarjetas = sopa.select('div[data-component-type="s-search-result"]')
        suya = next((c for c in tarjetas if c.get("data-asin") == asin), None)
        p = _producto_de_tarjeta(suya) if suya is not None else None
        if p:
            res = "stock" if p.disponible else "sin"
        elif suya is None and not tarjetas and kb < MIN_KB_PAGINA_REAL:
            res = "dudoso"
        elif suya is not None:
            res = "dudoso"      # tarjeta sin titulo: maquetacion rara, no se decide
        else:
            res = "sin"
        out[asin] = {"res": res, "producto": p}
        DIAG_AMAZON_ASIN.append({
            "asin": asin, "res": res, "kb": kb, "tarjetas": len(tarjetas),
            # Si sale otra tarjeta y nunca la suya, suele ser un ASIN de variante
            # (talla, idioma) que Amazon agrupa bajo otro: se ve aqui.
            "otras": [c.get("data-asin") for c in tarjetas[:3] if c.get("data-asin") != asin],
        })
    return out


# Terminaciones de un precio de venta al publico en Espana (centimos). Un precio
# sin IVA (= PVP / 1,21) practicamente nunca cae en una de estas, asi que sirven
# para distinguir el precio final del de empresa.
_CENTIMOS_PVP = {99, 95, 90, 50, 49, 45, 0, 29, 25, 19, 75, 98, 89}
# Libros y mangas llevan IVA reducido (4%), no el 21%: no se les aplica la correccion.
_LIBRO = re.compile(r"\b(novela|manga|libro|c[oó]mic|comic|gu[ií]a oficial|artbook)\b", re.I)


def _es_pvp(euros: float) -> bool:
    return round(euros * 100) % 100 in _CENTIMOS_PVP


def _con_iva_amazon(precio: float | None, titulo: str = "") -> float | None:
    """Recupera el PVP con IVA cuando Amazon da el precio de empresa (sin IVA).

    Desde los centros de datos (donde corre el radar) Amazon.es muestra a menudo
    el precio SIN IVA, un 17,4% por debajo del que ve un comprador normal. Aqui no
    se multiplica por 1,21 a ciegas: se busca el PVP psicologico (acaba en ,99 /
    ,49 / ,95...) que, al quitarle el 21% de IVA, vuelve a dar exactamente este
    numero. Si no existe tal PVP, el precio ya venia con IVA (o es atipico) y se
    deja igual. Asi nunca se infla un precio que ya era correcto.

    Comprobado sobre avisos reales: 24,79 -> 29,99 y 26,02 -> 31,49.
    """
    if precio is None or precio <= 0 or _LIBRO.search(titulo or ""):
        return precio
    if _es_pvp(precio):
        return precio                      # ya parece un PVP final
    objetivo = round(precio * 121)         # centimos del PVP aproximado
    # Cuando dos PVP distintos reconstruyen el mismo precio sin IVA (p. ej. 29,99
    # y 30,00 para 24,79), gana el que mejor "huele" a precio de tienda: ,99
    # antes que ,49, y el euro redondo el ultimo.
    orden = {99: 0, 95: 1, 49: 2, 45: 3, 90: 4, 50: 5, 98: 6, 89: 7, 29: 8, 25: 9, 19: 10, 75: 11, 0: 12}
    mejor, mejor_clave = None, None
    for cent in range(objetivo - 6, objetivo + 7):
        x = cent / 100
        if cent % 100 in _CENTIMOS_PVP and round(x / 1.21, 2) == round(precio, 2):
            clave = (orden.get(cent % 100, 99), abs(cent - objetivo))
            if mejor_clave is None or clave < mejor_clave:
                mejor, mejor_clave = x, clave
    return mejor if mejor is not None else precio


def eci(palabras: list[str], paginas: int = 2) -> list[Producto]:
    """El Corte Ingles.

    El precio fiable no esta en el HTML visible sino en el datalayer que la web
    embebe en window.__MOONSHINE_STATE__. La URL de la ficha si esta en el HTML
    (atributo data-url). Se cruzan los dos por la referencia (A200971037).
    """
    s = _sesion("https://www.elcorteingles.es/")
    out: dict[str, Producto] = {}
    for palabra in palabras:
        for pag in range(1, paginas + 1):
            url = "https://www.elcorteingles.es/search/?s=" + quote_plus(palabra)
            if pag > 1:
                url += "&page=%d" % pag
            r = _get(s, url, allow_redirects=True)
            sopa = BeautifulSoup(r.text, "lxml")

            datos = {}
            for prod in _datalayer_eci(r.text):
                if prod.get("code_a"):
                    datos[prod["code_a"]] = prod

            arts = sopa.select('article[id^="product-A"]')
            for a in arts:
                ref = a.get("id", "").replace("product-", "")
                if not ref:
                    continue
                enlace = a.select_one("[data-url]")
                ruta = enlace.get("data-url") if enlace else ""
                d = datos.get(ref, {})
                titulo = d.get("name") or a.get("aria-label") or ref
                precio = None
                if isinstance(d.get("price"), dict):
                    precio = d["price"].get("f_price")
                badges = d.get("badges") or {}
                img = a.select_one("img[src]")
                out[ref] = Producto(
                    tienda="eci", pid=ref, titulo=titulo,
                    url=("https://www.elcorteingles.es" + ruta) if ruta
                        else ("https://www.elcorteingles.es/search/?s=" + ref),
                    precio=precio,
                    # coming_soon = anunciado pero todavia no comprable.
                    disponible=(precio is not None and not badges.get("coming_soon")),
                    imagen=img.get("src") if img else None,
                )
            time.sleep(random.uniform(1.0, 2.5))
    if not out:
        raise TiendaCaida("ECI no devuelve articulos para ninguna palabra clave")
    return list(out.values())


def _datalayer_eci(html: str) -> list[dict]:
    """Recorta el blob JSON de ECI por balance de llaves y saca los productos."""
    i = html.find("window.__MOONSHINE_STATE__")
    if i < 0:
        return []
    ini = html.find("{", i)
    if ini < 0:
        return []
    prof, fin = 0, None
    for p in range(ini, len(html)):
        if html[p] == "{":
            prof += 1
        elif html[p] == "}":
            prof -= 1
            if prof == 0:
                fin = p + 1
                break
    if not fin:
        return []
    try:
        estado = json.loads(html[ini:fin])
    except json.JSONDecodeError:
        return []

    encontrados: list[dict] = []

    def recorre(o):
        if isinstance(o, dict):
            if o.get("code_a") and o.get("name"):
                encontrados.append(o)
            for v in o.values():
                recorre(v)
        elif isinstance(o, list):
            for v in o:
                recorre(v)

    recorre(estado)
    return encontrados


def mediamarkt(palabras: list[str], paginas: int = 2) -> list[Producto]:
    s = _sesion("https://www.mediamarkt.es/")
    out: dict[str, Producto] = {}
    for palabra in palabras:
        for pag in range(1, paginas + 1):
            url = ("https://www.mediamarkt.es/es/search.html?query=%s&page=%d"
                   % (quote_plus(palabra), pag))
            r = _get(s, url)
            sopa = BeautifulSoup(r.text, "lxml")
            tarjetas = sopa.select('[data-test="mms-product-card"]')
            for c in tarjetas:
                a = c.select_one('a[href*="/product/"]')
                if not a:
                    continue
                href = a.get("href", "")
                m = re.search(r"-(\d+)\.html", href)
                if not m:
                    continue
                pid = m.group(1)
                t = c.select_one('[data-test="product-title"]')
                titulo = t.get_text(" ", strip=True) if t else ""
                if not titulo:
                    continue
                # El bloque trae precio tachado y precio final; el ultimo es el vigente.
                pe = c.select_one('[data-test="mms-price"]')
                precio = None
                if pe:
                    importes = re.findall(r"\d[\d.]*,\d{2}", pe.get_text(" ", strip=True))
                    if importes:
                        precio = _precio(importes[-1])
                # data-test="mms-cofr-delivery_AVAILABLE" marca el estado de envio.
                disp = bool(c.select_one('[data-test*="delivery_AVAILABLE"]'))
                img = c.select_one('[data-test="product-image"] img') or c.select_one("img")
                out[pid] = Producto(
                    tienda="mediamarkt", pid=pid, titulo=titulo,
                    url=("https://www.mediamarkt.es" + href) if href.startswith("/") else href,
                    precio=precio, disponible=disp,
                    imagen=img.get("src") if img else None,
                )
            time.sleep(random.uniform(1.0, 2.5))
    if not out:
        raise TiendaCaida("MediaMarkt no devuelve tarjetas para ninguna palabra clave")
    return list(out.values())


# --------------------------------------------------------------------------
# Sitemaps: solo detectan altas nuevas
# --------------------------------------------------------------------------

def _urls_sitemap(s: requests.Session, url: str) -> list[str]:
    r = _get(s, url, headers={"Accept": "application/xml,text/xml,*/*"})
    return re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text)


def _titulo_desde_slug(url: str) -> str:
    trozo = [t for t in url.rstrip("/").split("/") if t][-1]
    trozo = re.sub(r"-\d+$", "", trozo)
    return trozo.replace("-", " ").strip().capitalize()


def _encaja(url: str, palabras: list[str]) -> bool:
    """En un sitemap solo tenemos la URL, asi que se filtra por el slug.

    Se exigen TODAS las palabras del termino, no solo la primera. Mirando solo
    la primera, "cartas pokemon" dejaba entrar cualquier cosa con "cartas" en la
    URL: sobres de Magic, de Hello Kitty y de Yu-Gi-Oh se colaban en el radar de
    Pokemon. En GAME eran 742 productos en vez de 409.
    """
    u = normaliza(url)
    return any(all(t in u for t in normaliza(p).split()) for p in palabras)


# Tiendas cuya ultima consulta devolvio solo una muestra del catalogo y no
# el catalogo entero. El orquestador no debe purgar nada de ellas.
CATALOGO_PARCIAL: set[str] = set()


# Busquedas de GAME para descubrir producto. Van dirigidas a TCG porque su
# buscador devuelve como mucho una pagina corta por consulta.
BUSQUEDAS_GAME = ["sobres pokemon", "cartas pokemon", "pokemon tcg", "caja entrenador elite",
                  "lata pokemon", "one piece card game", "sobres one piece", "funko"]


def _game_buscador(s) -> list[Producto]:
    """Descubrimiento de GAME por su buscador.

    El 20/10/2026 GAME retiro todo su arbol de sitemaps (404 incluso el que
    anuncia su robots.txt). Su buscador, que en septiembre se pintaba por JS,
    ahora sale renderizado en el servidor con tarjetas <article>, y la URL de
    cada producto acaba en el mismo identificador numerico que daba el sitemap
    (/252158), asi que lo ya conocido no se vuelve a anunciar como nuevo.
    """
    out: dict[str, Producto] = {}
    for q in BUSQUEDAS_GAME:
        try:
            r = _get(s, "https://www.game.es/buscar?q=" + quote_plus(q))
        except TiendaCaida:
            continue
        for art in BeautifulSoup(r.text, "lxml").select("article"):
            a = art.select_one("a[href]")
            if not a:
                continue
            href = a["href"]
            url = href if href.startswith("http") else "https://www.game.es" + href
            pid = url.rstrip("/").split("/")[-1]
            texto = re.sub(r"\s+", " ", art.get_text(" ", strip=True))
            # La tarjeta trae "Titulo Merchandising 6,99€ 42 puntos Añadir": el
            # titulo es lo que hay antes del primer precio.
            titulo = re.split(r"\d+\s*,\s*\d{2}\s*€|Precio recomendado|Exclusivo GAME", texto)[0]
            # Lo que dice la tarjeta de la disponibilidad: sin precio, el titulo
            # arrastraba "Merchandising Agotado" o "Proximamente".
            titulo = re.sub(r"(\s*(Merchandising|Agotado|Pr[oó]ximamente|Reservar|A[nñ]adir))+\s*$", "", titulo, flags=re.I).strip() or pid
            disponible = None  # la tarjeta no lo dice: sale de la ficha
            m = re.search(r"(\d+)\s*,\s*(\d{2})\s*€", texto)
            precio = float("%s.%s" % m.groups()) if m else None
            # La foto va en la tarjeta como /_next/image?url=<media.game.es/...>:
            # se deshace el envoltorio para guardar la direccion directa.
            imagen = None
            im = art.select_one("img[src]")
            if im:
                src = unquote(im["src"])
                mi = re.search(r"url=(https://media\.game\.es/[^&\s]+)", src)
                imagen = mi.group(1) if mi else None
            out[pid] = Producto(tienda="game", pid=pid, titulo=titulo, url=url,
                                precio=precio, imagen=imagen, disponible=disponible)
        time.sleep(random.uniform(0.8, 1.6))
    if not out:
        raise TiendaCaida("GAME: ni sitemap ni buscador devuelven productos")
    return list(out.values())


def game(palabras: list[str]) -> list[Producto]:
    """GAME: sitemap si existe; si no, su buscador."""
    s = _sesion("https://www.game.es/")
    try:
        urls = _urls_sitemap(s, "https://www.game.es/sitemap/sitemap_products.xml")
    except TiendaCaida:
        urls = []
    if len(urls) < 1000:
        CATALOGO_PARCIAL.add("game")
        return [p for p in _game_buscador(s) if _encaja(normaliza(p.titulo), palabras)]
    CATALOGO_PARCIAL.discard("game")
    out = []
    for u in urls:
        if not _encaja(u, palabras):
            continue
        m = re.search(r"-(\d+)$", u.rstrip("/"))
        if not m:
            continue
        out.append(Producto(tienda="game", pid=m.group(1),
                            titulo=_titulo_desde_slug(u), url=u))
    return out


def juguetilandia(palabras: list[str]) -> list[Producto]:
    """Juguetilandia: sitemap con ~34.000 productos, unos 400 de Pokemon.

    Descubierta analizando PokeTracker (canal StockTCG ES), donde era la tienda
    que mas avisos daba. Precio y stock salen de los microdatos de la ficha.
    """
    s = _sesion("https://www.juguetilandia.com/")
    urls = _urls_sitemap(s, "https://www.juguetilandia.com/sitemap.xmls")
    if len(urls) < 1000:
        raise TiendaCaida("sitemap de Juguetilandia sospechosamente corto (%d)" % len(urls))
    out, vistos = [], set()
    for u in urls:
        if "/producto/" not in u or not _encaja(u, palabras):
            continue
        m = re.search(r"-(\d+)\.htm", u)
        if not m or m.group(1) in vistos:
            continue
        vistos.add(m.group(1))
        slug = u.rstrip("/").split("/")[-1].rsplit("-", 1)[0]
        out.append(Producto(tienda="juguetilandia", pid=m.group(1),
                            titulo=slug.replace("-", " ").capitalize(), url=u))
    return out


def pokemoncenter(palabras: list[str]) -> list[Producto]:
    """La tienda oficial: /search da 403 (Akamai), el sitemap de productos no.

    Aqui no se filtra por palabra clave: en Pokemon Center todo es Pokemon.
    """
    s = _sesion()
    urls = _urls_sitemap(s, "https://www.pokemoncenter.com/sitemaps/products.xml")
    if len(urls) < 100:
        raise TiendaCaida("sitemap de Pokemon Center corto (%d)" % len(urls))
    out, vistos = [], set()
    for u in urls:
        m = re.search(r"/product/([\w-]+)/", u)
        if not m or m.group(1) in vistos:
            continue
        vistos.add(m.group(1))
        out.append(Producto(tienda="pokemoncenter", pid=m.group(1),
                            titulo=_titulo_desde_slug(u), url=u))
    return out


# --------------------------------------------------------------------------
# Passarella (passarellaweb.es): tienda friki de Valencia. Plataforma a medida,
# pero cada categoria lista los productos con precio, descuento, stock e imagen
# en el HTML (li.item), asi que no hace falta abrir ficha a ficha. Trae cartas
# TCG (Pokemon, Magic, Lorcana) y MUCHO Funko Pop por franquicia.
# --------------------------------------------------------------------------

# (codMateria, ruta, categoria_forzada, franquicia). Las subcategorias de
# franquicia van antes que la general para que, al quitar duplicados por pid,
# gane la franquicia mas concreta (un Funko de One Piece queda como "One Piece",
# no como "Anime").
PASSARELLA_CATEGORIAS = [
    ("16", "tcg-trading-cards-games-16", None, None),
    ("27", "pokemon-27", None, None),
    ("040401", "funko-pop-one-piece-040401", "funko", "One Piece"),
    ("040402", "funko-pop-dragon-ball-040402", "funko", "Dragon Ball"),
    ("040404", "funko-pop-jujutsu-kaisen-040404", "funko", "Jujutsu Kaisen"),
    ("040405", "funko-pop-pokemon-040405", "funko", "Pokémon"),
    ("040407", "funko-pop-naruto-boruto-040407", "funko", "Naruto"),
    ("040408", "funko-pop-solo-leveling-040408", "funko", "Solo Leveling"),
    ("0401", "funko-pop-harry-potter-0401", "funko", "Harry Potter"),
    ("0402", "funko-pop-marvel-0402", "funko", "Marvel"),
    ("0403", "funko-pop-disney-0403", "funko", "Disney"),
    ("0414", "funko-pop-star-wars-0414", "funko", "Star Wars"),
    ("0404", "funko-pop-manga-anime-0404", "funko", "Anime"),
]
PASSARELLA_MAX_PAGS = 25            # tope por categoria (30 productos/pagina)


def _passarella_tarjeta(li, categoria_forzada, franquicia) -> Producto | None:
    a = li.select_one("a.productClick") or li.select_one("a[href*='/producto/']")
    if not a:
        return None
    pid = a.get("data-id") or ""
    href = a.get("href") or ""
    if not pid or not href:
        return None
    dd = li.select_one("dd.title")
    titulo = (a.get("data-name") or (dd.get_text(strip=True) if dd else "")).strip()
    if not titulo:
        return None
    img = li.select_one("img.foto")
    disp = li.select_one("dd.disponibilidad")
    texto_disp = disp.get_text(" ", strip=True).lower() if disp else ""
    # "Disponible", "Disponible última unidad" = hay; "Agotado"/"No disponible" = no.
    disponible = texto_disp.startswith("disponible") or (disp is not None and "green" in (disp.get("class") or []))
    precio = _precio(li.select_one("p.precio strong").get_text(strip=True)) if li.select_one("p.precio strong") else None
    antes = _precio(li.select_one("p.precio strike").get_text(strip=True)) if li.select_one("p.precio strike") else None
    src = img.get("src") or img.get("data-src") if img else None
    return Producto(
        tienda="passarella", pid=pid, titulo=titulo,
        url="https://www.passarellaweb.es" + href if href.startswith("/") else href,
        precio=precio, disponible=(disponible and precio is not None),
        imagen=src if src and src.startswith("https://") else None,
        precio_anterior=antes if antes and precio and antes > precio else None,
        categoria_forzada=categoria_forzada, franquicia=franquicia,
    )


def passarella(palabras: list[str]) -> list[Producto]:
    """Catalogo de Passarella: cartas TCG y Funko Pop, por categorias.

    `palabras` no se usa para las de Funko (toda la categoria vale); para las de
    TCG tampoco hace falta, porque son categorias ya de cartas y el filtro de la
    app decide despues. Lee el listado (li.item), que trae precio, stock y foto,
    asi que no abre ficha por ficha.
    """
    s = _sesion("https://www.passarellaweb.es/")
    CATALOGO_PARCIAL.discard("passarella")
    out: dict[str, Producto] = {}
    for cod, ruta, cat, franq in PASSARELLA_CATEGORIAS:
        vacias = 0
        for pag in range(1, PASSARELLA_MAX_PAGS + 1):
            url = ("https://www.passarellaweb.es/productos-de/%s/"
                   "?pagSel=%d&cuantos=30&codMateria=%s&tipoArticulo=P" % (ruta, pag, cod))
            try:
                r = _get(s, url)
            except TiendaCaida:
                break
            items = BeautifulSoup(r.text, "lxml").select("li.item")
            if not items:
                break
            nuevos = 0
            for li in items:
                p = _passarella_tarjeta(li, cat, franq)
                if p and p.pid not in out:
                    out[p.pid] = p
                    nuevos += 1
            if len(items) < 30:          # ultima pagina de la categoria
                break
            if nuevos == 0:
                vacias += 1
                if vacias >= 2:          # dos paginas seguidas sin nada nuevo: basta
                    break
            else:
                vacias = 0
            time.sleep(random.uniform(0.6, 1.3))
    if not out:
        raise TiendaCaida("Passarella sin productos en ninguna categoria")
    return list(out.values())


def carrefour(palabras: list[str], trozos: int = 40) -> list[Producto]:
    """Carrefour bloquea buscador y API con Cloudflare, pero sirve los sitemaps.

    Son 40 ficheros de ~1,5 MB. Por eso esta tienda corre con cadencia lenta
    (ver cada_min en config.json): barrerlos cada 10 minutos seria absurdo.
    """
    s = _sesion("https://www.carrefour.es/")
    out, vistos = [], set()
    for n in range(trozos):
        url = ("https://www.carrefour.es/sitemap/non-food/products/"
               "productSitemap-%05d-of-%05d.xml" % (n, trozos))
        try:
            urls = _urls_sitemap(s, url)
        except TiendaCaida:
            if n == 0:
                raise
            break  # se acabaron los trozos: Carrefour ha cambiado el reparto
        for u in urls:
            if not _encaja(u, palabras):
                continue
            # Formato: /<slug-del-producto>/<ean>/p  ->  el nombre esta en el
            # penultimo tramo, no en el ultimo, que es el codigo de barras.
            tramos = [t for t in u.split("/") if t]
            m = re.search(r"/(\d{8,14})/p", u)
            pid = m.group(1) if m else tramos[-2]
            if pid in vistos:
                continue
            vistos.add(pid)
            slug = tramos[-3] if len(tramos) >= 3 else tramos[-1]
            out.append(Producto(tienda="carrefour", pid=pid,
                                titulo=slug.replace("-", " ").strip().capitalize(),
                                url=u))
        time.sleep(0.4)
    return out


# --------------------------------------------------------------------------
# Ficha: solo se pide para los productos nuevos de las fuentes tipo sitemap
# --------------------------------------------------------------------------

# Selectores del precio vigente en la ficha de producto. El de la tarjeta del
# buscador y el de la ficha pueden no coincidir (ofertas de otros vendedores,
# variantes del producto, promociones que caducan), y el que vale es el de la
# ficha: es el que ve la persona cuando pincha el aviso.
PRECIO_EN_FICHA = {
    "amazon": ("#corePrice_feature_div span.a-offscreen",
               ".priceToPay span.a-offscreen",
               "#corePriceDisplay_desktop_feature_div span.a-offscreen",
               "span.a-price span.a-offscreen"),
    "eci": ('[data-synth="PRICE"]', ".price-sale", ".product_detail-price"),
    "mediamarkt": ('[data-test="mms-product-price"]', '[data-test="branded-price-value"]'),
    # GAME parte el precio en spans (int / decimal) y usa apostrofo de separador.
    # El primer .buy--price de la pagina es el del producto; los siguientes son
    # los de los productos relacionados.
    "game": (".buy--price",),
}


# Como se sabe si un producto esta comprable, mirando su ficha. Cada tienda lo
# dice a su manera y ninguna con la misma etiqueta.
STOCK_EN_FICHA = {
    # GAME no declara availability en su ld+json: el boton de comprar esta o no
    # esta, y esa es toda la senal. Comprobado sobre 8 fichas al azar: 4 con
    # boton y stock, 4 sin boton y agotadas.
    "game": ("button.buy--btn",),
    "eci": ('[data-synth="ADD_TO_CART"]', ".product_detail-buy button"),
    "mediamarkt": ('[data-test="cofr-add-to-basket-button"]',),
}


_SESIONES: dict[str, object] = {}


def _sesion_de(tienda: str):
    """Una sola sesion por tienda, reutilizada mientras dure la pasada.

    Abrir sesion nueva para cada ficha significaba dos peticiones por producto
    (portada + ficha) y tirar las cookies recien conseguidas. Al repasar el
    stock de 25 productos eso son 50 peticiones en vez de 26, y Amazon empezaba
    a responder 503 a la tercera o cuarta. Reutilizando la sesion se pide la
    portada una vez y las cookies duran toda la pasada, que es exactamente lo
    que hace un navegador.
    """
    s = _SESIONES.get(tienda)
    if s is None:
        s = _sesion(_PORTADAS.get(tienda))
        _SESIONES[tienda] = s
    return s


def _lee_ficha(p: Producto) -> dict:
    """Abre la ficha UNA vez y saca de ella todo lo que se pueda.

    Existe para que no haya dos sitios distintos sabiendo leer el precio de una
    tienda. Los habia, y GAME lo pagaba: el aviso de producto nuevo iba por un
    camino que solo miraba las metaetiquetas Open Graph, que GAME no rellena, y
    salia siempre sin precio, mientras el repaso de stock leia 6,99 sin
    problema por el otro. Ahora los dos caminos entran por aqui.

    Devuelve {} si la ficha no se ha podido leer, que no es lo mismo que "sin
    precio" o "agotado": quien llama decide que hacer con la duda.
    """
    try:
        s = _sesion_de(p.tienda)
        r = _get(s, p.url)
        sopa = BeautifulSoup(r.text, "lxml")

        precio = disponible = None

        for sel in PRECIO_EN_FICHA.get(p.tienda, ()):
            el = sopa.select_one(sel)
            if el:
                precio = _precio(el.get_text(" ", strip=True))
                if precio:
                    break

        for sel in STOCK_EN_FICHA.get(p.tienda, ()):
            if sopa.select_one(sel):
                disponible = True
                break
        else:
            if p.tienda in STOCK_EN_FICHA:
                disponible = False

        # GAME cambia los nombres de sus botones; el texto es lo estable:
        # "Anadir a la cesta" (o "Reservar") se puede comprar online, y
        # "Agotado" / "Avisame cuando este disponible" no.
        if p.tienda == "game":
            txt = sopa.get_text(" ", strip=True)
            if re.search(r"A[nñ]adir a la cesta|Reservar", txt):
                disponible = True
            elif re.search(r"Agotado|av[ií]same cuando (est[eé]|vuelva)|no disponible online", txt, re.I):
                disponible = False

        # Schema.org: lo rellena Carrefour y sirve de reserva para el resto.
        if precio is None or disponible is None:
            for ld in sopa.find_all("script", type="application/ld+json"):
                try:
                    d = json.loads(ld.string or "{}")
                except (json.JSONDecodeError, AttributeError):
                    continue
                d = d[0] if isinstance(d, list) and d else d
                if not isinstance(d, dict):
                    continue
                ofertas = d.get("offers") or {}
                ofertas = ofertas[0] if isinstance(ofertas, list) and ofertas else ofertas
                if not isinstance(ofertas, dict):
                    continue
                if precio is None and ofertas.get("price"):
                    try:
                        precio = float(str(ofertas["price"]).replace(",", "."))
                    except ValueError:
                        pass
                if disponible is None and ofertas.get("availability"):
                    disponible = "instock" in str(ofertas["availability"]).lower()

        # Schema.org en microdatos (itemprop en el HTML en vez de ld+json): es
        # como lo publica Juguetilandia y muchas tiendas PrestaShop.
        if precio is None:
            el = sopa.find(attrs={"itemprop": "price"})
            valor = (el.get("content") or el.get_text(strip=True)) if el else None
            if valor:
                try:
                    precio = float(str(valor).replace(",", "."))
                except ValueError:
                    pass
        if disponible is None:
            el = sopa.find(attrs={"itemprop": "availability"})
            valor = (el.get("content") or el.get("href") or "") if el else ""
            if valor:
                disponible = "instock" in valor.lower()

        def meta(*props):
            for prop in props:
                el = (sopa.find("meta", property=prop)
                      or sopa.find("meta", attrs={"name": prop}))
                if el and el.get("content"):
                    return el["content"].strip()
            return None

        titulo = meta("og:title", "twitter:title")
        if titulo:
            titulo = re.sub(r"\s*[|-]\s*(GAME|Carrefour|Pok.mon Center).*$", "",
                            titulo).strip()
        return {"precio": precio, "disponible": disponible,
                "titulo": titulo, "imagen": meta("og:image")}
    except (TiendaCaida,) + ERRORES_RED:
        # La sesion se tira: si la tienda ha empezado a bloquear, seguir con
        # las mismas cookies y el mismo agente condena a ciegas al resto de
        # fichas de la pasada. La siguiente estrena sesion y portada.
        _SESIONES.pop(p.tienda, None)
        return {}


def ficha(p: Producto) -> tuple[float | None, bool | None]:
    """Precio y disponibilidad de la ficha. (None, None) si no se ha podido leer."""
    d = _lee_ficha(p)
    return d.get("precio"), d.get("disponible")


def precio_ficha(p: Producto) -> float | None:
    """Solo el precio. Se usa para confirmar las bajadas antes de avisar."""
    return ficha(p)[0]


# Como sacar la referencia del producto de una URL pegada a mano en Telegram.
DE_URL = {
    "amazon.es": r"/(?:dp|gp/product)/([A-Z0-9]{10})",
    "elcorteingles.es": r"/(A\d{6,})",
    "mediamarkt.es": r"-(\d+)\.html",
    "game.es": r"-(\d+)/?$",
    "carrefour.es": r"/(\d{8,14})/p",
    "pokemoncenter.com": r"/product/([\w-]+)/",
}


def desde_url(url: str) -> Producto | None:
    """Convierte una URL de tienda en un Producto identificable.

    Se usa para el comando /vigilar: la persona pega el enlace del producto que
    quiere y hay que saber de que tienda es y con que referencia guardarlo, para
    que case con lo que ya hay en memoria.
    """
    url = url.strip()
    if not url.startswith("http"):
        return None
    dominio = urlparse(url).netloc.lower()
    for host, patron in DE_URL.items():
        if not dominio.endswith(host):
            continue
        m = re.search(patron, url)
        if not m:
            return None
        return Producto(tienda=_TIENDA_POR_HOST[host], pid=m.group(1),
                        titulo=_titulo_desde_slug(url), url=url)
    return None


_TIENDA_POR_HOST = {
    "amazon.es": "amazon",
    "elcorteingles.es": "eci",
    "mediamarkt.es": "mediamarkt",
    "game.es": "game",
    "carrefour.es": "carrefour",
    "pokemoncenter.com": "pokemoncenter",
}


_PORTADAS = {
    "amazon": "https://www.amazon.es/",
    "eci": "https://www.elcorteingles.es/",
    "mediamarkt": "https://www.mediamarkt.es/",
    "carrefour": "https://www.carrefour.es/",
}



def detalle(p: Producto) -> Producto:
    """Completa titulo, precio, stock e imagen abriendo la ficha del producto.

    Se llama solo para las altas nuevas de las fuentes de sitemap, que traen la
    URL pero nada mas. Si la ficha no se puede leer, el producto se queda como
    estaba: un aviso con el titulo sacado del slug es infinitamente mejor que
    ningun aviso.
    """
    d = _lee_ficha(p)
    if d.get("titulo"):
        p.titulo = d["titulo"]
    if d.get("precio") is not None:
        p.precio = d["precio"]
    if d.get("disponible") is not None:
        p.disponible = d["disponible"]
    if d.get("imagen"):
        p.imagen = d["imagen"]
    return p


# --------------------------------------------------------------------------
# Shopify: la fuente mas limpia que hay
# --------------------------------------------------------------------------

# Toda tienda Shopify publica su catalogo en /products.json sin autenticacion:
# titulo, precio, si hay existencias y la fecha de alta, en JSON y sin HTML que
# se rompa cuando rediseñen la web. Es la unica fuente del radar que da los tres
# avisos (nuevo, stock y precio) con una peticion por pagina.
#
# Anadir una tienda aqui es una linea, pero tiene que ser Shopify de verdad: de
# las tiendas de hobby espanolas probadas solo CardZone lo es, el resto van con
# PrestaShop y no tienen un endpoint equivalente.
#
# El tercer valor, opcional, es una coleccion: las jugueterias grandes tienen
# miles de productos (Toy Planet, 9.750) y solo una coleccion de TCG; leerla
# es una peticion en vez de cuarenta y sin tazas ni disfraces de Pikachu.
TIENDAS_SHOPIFY = {
    "cardzone": ("CardZone", "cardzone.es"),
    "laescotilla": ("La Escotilla", "laescotillajuegos.com"),
    # Toy Planet (tienda insignia de Funko): la coleccion de cartas y las de
    # Funko. Las que no existan con ese nombre se saltan solas.
    "toyplanet": ("Toy Planet", "www.toyplanet.com", "cartas-y-sobres-coleccionables", "funko", "funko-pop", "funkos"),
    # Catalogo pequeno (~130 productos, una pagina): se lee entero.
    "frikimonkey": ("Frikimonkey", "frikimonkey.com"),
    "pokemillon": ("Pokémillon", "pokemillon.com", "pokemon", "one-piece", "funko-pop"),
}


def _shopify(dominio: str, clave: str, palabras: list[str],
             paginas: int = 15, colecciones: list[str] | None = None) -> list[Producto]:
    s = _sesion("https://%s/" % dominio)
    # Sin colecciones: el catalogo entero. Con varias (Toy Planet: cartas +
    # funko): se leen todas y las que no existan (404) se saltan sin tumbar la tienda.
    bases = (["https://%s/collections/%s/products.json" % (dominio, c) for c in colecciones]
             if colecciones else ["https://%s/products.json" % dominio])
    out: list[Producto] = []
    vistos: set[str] = set()
    for base in bases:
        for pag in range(1, paginas + 1):
            try:
                r = _get(s, "%s?limit=250&page=%d" % (base, pag))
            except TiendaCaida:
                break   # coleccion inexistente o caida: se salta
            try:
                lote = r.json().get("products") or []
            except ValueError:
                break   # no es JSON (p. ej. pagina 404 de una coleccion)
            if not lote:
                break
            for p in lote:
                if str(p.get("id")) in vistos:
                    continue
                vistos.add(str(p.get("id")))
                variantes = p.get("variants") or [{}]
                v = variantes[0]
                try:
                    precio = float(v.get("price")) if v.get("price") else None
                except (TypeError, ValueError):
                    precio = None
                imagen = (p.get("images") or [{}])[0].get("src")
                try:
                    antes = float(v.get("compare_at_price")) if v.get("compare_at_price") else None
                except (TypeError, ValueError):
                    antes = None
                if not precio or not antes or antes < precio * 1.03:
                    antes = None
                etiquetas = " | ".join(x for x in [p.get("product_type"), p.get("vendor"),
                                                   *(p.get("tags") or [])] if x)
                out.append(Producto(
                    tienda=clave, pid=str(p.get("id")),
                    titulo=p.get("title") or "",
                    url="https://%s/products/%s" % (dominio, p.get("handle") or ""),
                    precio=precio,
                    # Agotado en Shopify es available=False en todas las variantes.
                    disponible=any(x.get("available") for x in variantes),
                    imagen=imagen,
                    etiquetas=etiquetas[:300],
                    precio_anterior=antes,
                ))
            time.sleep(random.uniform(0.3, 0.8))
    if not out:
        raise TiendaCaida("%s no ha devuelto ningun producto" % dominio)
    return out


# Las WooCommerce tienen algo parecido: la Store API (/wp-json/wc/store/v1),
# publica, en JSON, con precio y stock. Se busca por termino porque el catalogo
# entero de una tienda de hobby mezcla de todo.
TIENDAS_WOO = {
    "flashstore": ("Flash Store", "flashstore.es"),
    "micelion": ("Micelion Games", "miceliongames.com"),
}
BUSQUEDAS_WOO = ["pokemon", "one piece", "funko"]


def _woocommerce(dominio: str, clave: str) -> list[Producto]:
    s = _sesion("https://%s/" % dominio)
    out: dict[str, Producto] = {}
    for q in BUSQUEDAS_WOO:
        for pag in range(1, 11):
            r = _get(s, "https://%s/wp-json/wc/store/v1/products?search=%s&per_page=100&page=%d"
                     % (dominio, quote_plus(q), pag))
            try:
                lote = r.json()
            except ValueError:
                raise TiendaCaida("%s no devuelve JSON en la Store API" % dominio)
            if not isinstance(lote, list) or not lote:
                break
            for p in lote:
                pr = p.get("prices") or {}
                unidad = 10 ** int(pr.get("currency_minor_unit", 2))
                def _p(clave_precio):
                    try:
                        return int(pr[clave_precio]) / unidad
                    except (KeyError, TypeError, ValueError):
                        return None
                precio = _p("price")
                # El precio de antes (regular) solo cuenta si hay rebaja real.
                antes = _p("regular_price")
                if not precio or not antes or antes < precio * 1.03:
                    antes = None
                out[str(p.get("id"))] = Producto(
                    tienda=clave, pid=str(p.get("id")),
                    titulo=BeautifulSoup(p.get("name") or "", "lxml").get_text(),
                    url=p.get("permalink") or "", precio=precio,
                    disponible=bool(p.get("is_in_stock")),
                    imagen=((p.get("images") or [{}])[0]).get("src"),
                    precio_anterior=antes)
            if len(lote) < 100:
                break
            time.sleep(random.uniform(0.3, 0.8))
    if not out:
        raise TiendaCaida("%s no ha devuelto ningun producto" % dominio)
    return list(out.values())


# Tiendas que nos dan su feed de Google Merchant Center (XML con g:price,
# g:sale_price, g:availability...): es lo mas limpio, una peticion y el catalogo
# entero con precio y stock. Se anade una tienda tocando solo TIENDAS_FEED.
TIENDAS_FEED = {
    # The Rare Box nos paso su feed el 06/12/2026 para el comparador.
    "therarebox": ("The Rare Box", "https://www.therarebox.es/api/gmc-feed"),
}
_GNS = "{http://base.google.com/ns/1.0}"


def _euros_feed(t: str | None) -> float | None:
    m = re.match(r"\s*([\d.,]+)", t or "")
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def _feed_gmc(url: str, clave: str) -> list[Producto]:
    import xml.etree.ElementTree as ET

    s = _sesion(url)
    r = _get(s, url)
    try:
        raiz = ET.fromstring(r.content)
    except ET.ParseError as e:
        raise TiendaCaida("%s: el feed no es XML valido (%s)" % (clave, e))
    out: list[Producto] = []
    for it in raiz.iter("item"):
        g = lambda k: (it.findtext(_GNS + k) or "").strip()
        normal, rebaja = _euros_feed(g("price")), _euros_feed(g("sale_price"))
        precio = rebaja or normal
        antes = normal if rebaja and normal and normal >= rebaja * 1.03 else None
        tipo = g("product_type")
        out.append(Producto(
            tienda=clave, pid=g("id"),
            titulo=(it.findtext("title") or g("title")).strip(),
            url=(it.findtext("link") or g("link")).strip(),
            precio=precio,
            disponible=g("availability").lower() in ("in stock", "in_stock", "preorder", "backorder"),
            imagen=g("image_link") or None,
            etiquetas=" | ".join(x for x in (tipo, g("brand"), g("gtin")) if x)[:300],
            precio_anterior=antes,
            categoria_forzada="funko" if "funko" in tipo.lower() else None,
        ))
    if not out:
        raise TiendaCaida("%s: el feed no trae ningun producto" % clave)
    return out


# ToysRUs responde "HTTP 451" fuera de Europa (GitHub Actions corre en EE. UU.).
# Con PROXY_EU_TOKEN se le pide a traves del Worker de cromeltcg.com, que hace
# la peticion desde un Durable Object en Europa occidental (app/worker/proxyEu.ts).
PROXY_EU_URL = os.environ.get("PROXY_EU_URL") or "https://cromeltcg.com/api/eu"
PROXY_EU_TOKEN = os.environ.get("PROXY_EU_TOKEN") or ""


def _get_eu(s: requests.Session, url: str) -> requests.Response:
    if not PROXY_EU_TOKEN:
        return _get(s, url)
    return _get(s, "%s?url=%s" % (PROXY_EU_URL, quote_plus(url)), headers={"x-proxy-token": PROXY_EU_TOKEN})


def toysrus(palabras: list[str]) -> list[Producto]:
    """ToysRUs: la categoria Pokemon entera (~260 productos, 7 paginas).

    El listado trae precio y estado en la clase de cada tarjeta:
    birch-product-inStock, -outOfStock u -onlineNonStock (solo en tienda
    fisica, que para el canal es como agotado). Asi da los tres avisos sin
    abrir fichas. Tiene mucho TCG agotado esperando reposicion.
    """
    s = _sesion("https://www.toysrus.es/")
    out: dict[str, Producto] = {}
    paginas = ["https://www.toysrus.es/Pokemon/c/Pokemon?q=%%3Arelevance&page=%d" % n
               for n in range(12)]
    paginas += ["https://www.toysrus.es/search?q=one+piece+card+game%%3Arelevance&page=%d" % n
                for n in range(2)]
    for url in paginas:
        h = _get_eu(s, url).text
        nuevos = 0
        for t in h.split('class="product-item')[1:]:
            estado = t[:t.find('"')]
            m = re.search(r'class="name js-analytics-productClick" href="([^"]+)"[^>]*'
                          r'data-product-code="(K\w+)"[^>]*title="([^"]*)"', t)
            if not m or m.group(2) in out:
                continue
            pr = re.search(r'class="price[^"]*">\s*([\d.,]+)\s*€', t)
            img = re.search(r'<img[^>]+src="(/medias/[^"]+)"', t)
            out[m.group(2)] = Producto(
                tienda="toysrus", pid=m.group(2), titulo=unescape(m.group(3)),
                url="https://www.toysrus.es" + m.group(1),
                precio=_precio(pr.group(1)) if pr else None,
                disponible="inStock" in estado,
                imagen="https://www.toysrus.es" + unescape(img.group(1)) if img else None)
            nuevos += 1
        if not nuevos:
            break
        time.sleep(random.uniform(0.8, 1.6))
    if len(out) < 20:
        raise TiendaCaida("ToysRUs: listado sospechosamente corto (%d)" % len(out))
    return list(out.values())


def _adaptador_shopify(clave: str, dominio: str, *colecciones: str):
    def adaptador(palabras: list[str], **kw) -> list[Producto]:
        return _shopify(dominio, clave, palabras, colecciones=list(colecciones) or None)
    adaptador.__name__ = "shopify_" + clave
    return adaptador


# clave -> (funcion, da_precio_y_stock)
ADAPTADORES = {
    "amazon": (amazon, True),
    "eci": (eci, True),
    "mediamarkt": (mediamarkt, True),
    "game": (game, False),
    "pokemoncenter": (pokemoncenter, False),
    "carrefour": (carrefour, False),
    "juguetilandia": (juguetilandia, False),
    "toysrus": (toysrus, True),
    "passarella": (passarella, True),
}

# Las de Shopify se registran solas: anadir una tienda es tocar solo
# TIENDAS_SHOPIFY. Dan precio y stock, asi que entran como fuente completa.
for _clave, (_nombre, _dominio, *_col) in TIENDAS_SHOPIFY.items():
    ADAPTADORES[_clave] = (_adaptador_shopify(_clave, _dominio, *_col), True)
for _clave, (_nombre, _dominio) in TIENDAS_WOO.items():
    ADAPTADORES[_clave] = ((lambda d, c: lambda palabras, **kw: _woocommerce(d, c))(_dominio, _clave), True)
for _clave, (_nombre, _url) in TIENDAS_FEED.items():
    ADAPTADORES[_clave] = ((lambda u, c: lambda palabras, **kw: _feed_gmc(u, c))(_url, _clave), True)

NOMBRES = {
    "amazon": "Amazon.es",
    "eci": "El Corte Ingles",
    "mediamarkt": "MediaMarkt",
    "game": "GAME",
    "pokemoncenter": "Pokemon Center",
    "carrefour": "Carrefour",
    "juguetilandia": "Juguetilandia",
    "toysrus": "ToysRUs",
    "passarella": "Passarella",
}
NOMBRES.update({k: v[0] for k, v in TIENDAS_SHOPIFY.items()})
NOMBRES.update({k: v[0] for k, v in TIENDAS_WOO.items()})
NOMBRES.update({k: v[0] for k, v in TIENDAS_FEED.items()})

