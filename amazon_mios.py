# -*- coding: utf-8 -*-
"""Mi lista de Amazon: aviso urgente al dueno en cuanto vuelve el stock.

Para comprar rapido lo que se agota en minutos (cajas de entrenador, latas,
colecciones premium). Dos cosas:

1. Una lista corta de ASIN que el dueno elige desde Telegram (/amazon <enlace>).
   Se miran por su cuenta, mas a menudo que el barrido general de Amazon.
2. Los avisos de stock de Amazon TCG que ya saca el radar solo (los que pasan el
   filtro): al dueno le llegan como urgentes, con boton de cesta (/amazon tcg).

Lo que NO hace, a proposito: abrir la ficha del producto cada minuto. Amazon le
pone a las fichas pedidas sin navegador un muro antiautomatizacion que pide
escribir a api-services-support@amazon.com, y saltarlo no se hace. Se pregunta
al buscador, que es lo que el radar ya lee, con poca frecuencia y parando en
cuanto Amazon pone pegas. Para avisos al segundo, Keepa (gratis, con Telegram)
o la API oficial de Amazon cuando la cuenta de Afiliados la tenga.

Los enlaces van SIN la etiqueta de afiliado: las compras propias con la
etiqueta propia van contra las normas de Amazon Afiliados.
"""
from __future__ import annotations

import math
import re
import time

import avisos
import tiendas

MAX_LISTA = 10
# Un producto con stock solo hace falta mirarlo de vez en cuando, para saber
# cuando se agota y volver a quedar armado. Lo que importa es lo agotado.
REPASO_CON_STOCK_MIN = 30
# Pausa cuando Amazon responde con un muro o un error: insistir convierte un
# aviso en un bloqueo para todo el radar (tambien para el barrido general).
PAUSA_MURO_MIN = 25
# Dos avisos urgentes del mismo producto, como poco con esto de separacion: si
# Amazon repone y se agota tres veces en diez minutos, basta con un mensaje.
SILENCIO_MIN = 30

_ASIN = re.compile(r"(?:/dp/|/gp/product/|/gp/aw/d/|/product/|ASIN\.1=|asin=)([A-Z0-9]{10})(?![A-Z0-9])", re.I)
_ASIN_SOLO = re.compile(r"^[A-Z0-9]{10}$")
_URL = re.compile(r"https?://\S+", re.I)
_CORTOS = ("amzn.eu", "amzn.to", "a.co", "amzn.com")


# --------------------------------------------------------------------------
# Enlaces
# --------------------------------------------------------------------------

def url_ficha(asin: str) -> str:
    return "https://www.amazon.es/dp/" + asin


def url_cesta(asin: str) -> str:
    """Formulario oficial de "anadir a la cesta" de Amazon: abre la cesta con el
    producto ya puesto, a un toque de tramitar el pedido."""
    return "https://www.amazon.es/gp/aws/cart/add.html?ASIN.1=%s&Quantity.1=1" % asin


def sin_etiqueta(url: str) -> str:
    """El enlace sin el parametro tag= de Afiliados (para los avisos del dueno)."""
    url = re.sub(r"([?&])tag=[^&]*&?", r"\1", url or "")
    return url.rstrip("?&")


def _resuelve_corto(url: str) -> str:
    """amzn.eu/d/xxxx (lo que da el boton Compartir de la app) -> la URL larga.

    Solo se lee la cabecera Location de la redireccion: no se descarga ninguna
    pagina de Amazon.
    """
    import requests
    for _ in range(3):
        host = re.sub(r"^https?://(www\.)?", "", url).split("/")[0].lower()
        if host not in _CORTOS:
            return url
        try:
            r = requests.head(url, allow_redirects=False, timeout=10,
                              headers={"User-Agent": "Mozilla/5.0"})
        except requests.RequestException:
            return url
        destino = r.headers.get("Location")
        if not destino:
            return url
        url = destino
    return url


def asin_de(texto: str, resolver: bool = True) -> tuple[str, str]:
    """(ASIN, nombre) de lo que manda el dueno: un enlace, un ASIN suelto o el
    texto entero que pega el boton Compartir ("Caja ... https://amzn.eu/d/..").

    Si no encuentra ASIN devuelve ("", "").
    """
    texto = (texto or "").strip()
    if not texto:
        return "", ""
    urls = _URL.findall(texto)
    resto = _URL.sub(" ", texto)
    asin = ""
    for u in urls:
        u = u.rstrip(").,;")
        m = _ASIN.search(u)
        if not m and resolver:
            m = _ASIN.search(_resuelve_corto(u))
        if m:
            asin = m.group(1).upper()
            break
    if not asin:
        trozos = resto.split()
        if trozos and _ASIN_SOLO.match(trozos[0].upper()) and any(c.isdigit() for c in trozos[0]):
            asin = trozos[0].upper()
            resto = " ".join(trozos[1:])
    if not asin:
        return "", ""
    nombre = re.sub(r"\s+", " ", resto).strip(" -–—:|")
    return asin, nombre[:80]


# --------------------------------------------------------------------------
# Estado
# --------------------------------------------------------------------------

def lista(config: dict) -> list[dict]:
    return config.setdefault("amazon_mios", [])


def _st(estado: dict, asin: str) -> dict:
    return estado.setdefault("amazon_mios", {}).setdefault(asin, {"disp": None})


def nombre_de(item: dict, st: dict) -> str:
    return item.get("nombre") or st.get("titulo") or item["asin"]


def _cada_min_efectivo(config: dict) -> int:
    """El bucle de Actions va cada 2 minutos: una cadencia de 5 son 6 en la practica."""
    cada = max(2, int(config.get("amazon_mios_cada_min", 6)))
    return int(math.ceil(cada / 2.0) * 2)


def espera_estimada(config: dict, estado: dict) -> int:
    """Minutos que tarda, como mucho, en volver a mirarse cada producto agotado."""
    esperando = [i for i in lista(config)
                 if _st(estado, i["asin"]).get("disp") is not True]
    if not esperando:
        return 0
    por_pasada = max(1, int(config.get("amazon_mios_pasada", 3)))
    return int(math.ceil(len(esperando) / float(por_pasada))) * _cada_min_efectivo(config)


def elige(config: dict, estado: dict, ahora: float) -> list[str]:
    """Que ASIN toca mirar en esta pasada.

    Primero los que nunca se han mirado, luego los agotados (el que lleva mas
    tiempo sin mirarse, antes) y, si sobra sitio, los que tenian stock y hace
    mas de media hora que no se miran.
    """
    nuevos, agotados, con_stock = [], [], []
    for item in lista(config):
        st = _st(estado, item["asin"])
        visto = st.get("visto", 0)
        if st.get("disp") is None and not visto:
            nuevos.append((0, item["asin"]))
        elif st.get("disp") is True:
            if ahora - visto >= REPASO_CON_STOCK_MIN * 60:
                con_stock.append((visto, item["asin"]))
        else:
            agotados.append((visto, item["asin"]))
    n = max(1, int(config.get("amazon_mios_pasada", 3)))
    orden = [a for _, a in nuevos] + [a for _, a in sorted(agotados)] + \
            [a for _, a in sorted(con_stock)]
    return orden[:n]


def toca(config: dict, estado: dict, ahora: float) -> bool:
    if not lista(config):
        return False
    if ahora < estado.get("amazon_mios_pausa", 0):
        return False
    cada = max(2, int(config.get("amazon_mios_cada_min", 6)))
    # 20 s de margen: el bucle no cae exacto en los 2 minutos.
    return ahora - estado.get("amazon_mios_ultimo", 0) >= cada * 60 - 20


def pausa_por_muro(estado: dict, ahora: float, motivo: str):
    estado["amazon_mios_pausa"] = ahora + PAUSA_MURO_MIN * 60
    estado["amazon_mios_pausa_motivo"] = motivo[:60]


# --------------------------------------------------------------------------
# Avisos
# --------------------------------------------------------------------------

def _eur(x: float) -> str:
    return ("%.2f €" % x).replace(".", ",")


def _vendedor(config: dict) -> str:
    v = config.get("amazon_vendedores") or []
    if v == ["amazon.es"]:
        return "vendido por Amazon.es"
    if not v:
        return "cualquier vendedor"
    return "vendido por " + ", ".join(v)


def avisa(asin: str, titulo: str, precio, imagen, config: dict, estado: dict,
          ahora: float, primera: bool = False, invitacion: bool = False,
          origen: str = "lista") -> bool:
    """Manda el aviso urgente (con sonido) al chat del dueno. False si se calla
    porque ya se aviso de ese producto hace poco."""
    enviados = estado.setdefault("amazon_urgentes", {})
    # Limpieza: lo de hace mas de un dia ya no silencia nada.
    for k in [k for k, t in enviados.items() if ahora - t > 86400]:
        enviados.pop(k, None)
    if ahora - enviados.get(asin, 0) < SILENCIO_MIN * 60:
        return False

    if primera:
        cab = "✅ <b>Ya hay stock en Amazon</b>"
    else:
        cab = "🚨 <b>¡HAY STOCK EN AMAZON!</b>"
    lineas = [cab, "<b>%s</b>" % avisos.esc(titulo[:200])]
    precio_txt = _eur(precio) if precio else "precio en la ficha"
    lineas.append("%s · %s" % (precio_txt, _vendedor(config)))
    if invitacion:
        lineas.append("<i>Va por invitación: pídela en la ficha cuanto antes.</i>")
    if origen == "tcg":
        lineas.append("<i>Visto por el radar de Amazon TCG.</i>")
    teclado = [[{"text": "🛒 Añadir a la cesta", "url": url_cesta(asin)}],
               [{"text": "Ver en Amazon", "url": url_ficha(asin)}]]
    if invitacion:
        teclado = [[{"text": "Pedir la invitación", "url": url_ficha(asin)}]]
    avisos.enviar("\n".join(lineas), imagen=imagen, teclado=teclado, silencioso=False)
    push_al_movil(asin, titulo, precio, imagen, primera=primera, invitacion=invitacion)
    enviados[asin] = ahora
    return True


def push_al_movil(asin: str, titulo: str, precio, imagen, primera: bool = False,
                  invitacion: bool = False) -> int:
    """El mismo aviso como notificacion de la app CromelTCG en los moviles del
    dueno (el Telegram se le pasa). Tocarla abre la ficha de Amazon; los botones,
    la cesta o la ficha. Sin Supabase conectado no hace nada."""
    try:
        import app_db
    except Exception:  # noqa: BLE001
        return 0
    if not app_db.activo():
        return 0
    if invitacion:
        acciones = [{"action": "ver", "title": "Pedir la invitación", "url": url_ficha(asin)}]
    else:
        acciones = [{"action": "cesta", "title": "🛒 Añadir a la cesta", "url": url_cesta(asin)},
                    {"action": "ver", "title": "Ver en Amazon", "url": url_ficha(asin)}]
    cab = "✅ Ya hay stock en Amazon" if primera else "🚨 ¡Hay stock en Amazon!"
    cuerpo = "%s · %s" % (titulo[:140], _eur(precio) if precio else "precio en la ficha")
    try:
        return app_db.push_dueno(cab, cuerpo, url=url_ficha(asin), imagen=imagen,
                                 acciones=acciones, tag="amazon-" + asin, urgente=True)
    except Exception as e:  # noqa: BLE001 - la notificacion no puede tumbar la pasada
        print("[amazon] notificacion al movil fallida: %s" % e)
        return 0


def es_urgente(tipo: str, p, config: dict) -> bool:
    """Un aviso del barrido general que al dueno le llega como urgente: stock
    (o alta con stock) de Amazon, ya filtrado como TCG por el radar. Lo que esta
    en su lista, siempre; lo demas, si /amazon tcg esta encendido."""
    if p.tienda != "amazon" or tipo not in ("stock", "nuevo") or not p.disponible:
        return False
    if p.pid in {i["asin"] for i in lista(config)}:
        return True
    return (bool(config.get("amazon_urgente", True))
            and "invitacion" not in (p.etiquetas or ""))


def avisa_del_barrido(p, config: dict, estado: dict, ahora: float) -> bool:
    """Aviso urgente de un producto que ha visto el barrido general de Amazon."""
    if p.pid in {i["asin"] for i in lista(config)}:
        origen = "lista"
    else:
        origen = "tcg"
    return avisa(p.pid, p.titulo, p.precio, p.imagen, config, estado, ahora,
                 origen=origen)


# --------------------------------------------------------------------------
# Lecturas
# --------------------------------------------------------------------------

def anota(asin: str, res: str, producto, config: dict, estado: dict, ahora: float,
          avisar: bool = True) -> str:
    """Aplica una lectura ("stock", "sin", "dudoso"...) a un ASIN de la lista.

    Devuelve que ha pasado: "repuesto", "primera_stock", "primera_sin",
    "agotado", "igual" o "nada".
    """
    st = _st(estado, asin)
    if res in ("muro", "error", "dudoso"):
        return "nada"
    previo = st.get("disp")
    st["visto"] = ahora
    item = next((i for i in lista(config) if i["asin"] == asin), {"asin": asin})

    if res == "stock" and producto is not None:
        st["fallos"] = 0
        st["titulo"] = producto.titulo[:120]
        st["precio"] = producto.precio
        if producto.imagen:
            st["imagen"] = producto.imagen
        st["inv"] = "invitacion" in (producto.etiquetas or "")
        if previo is True:
            return "igual"
        st["disp"] = True
        st["cambio"] = ahora
        if avisar:
            avisa(asin, nombre_de(item, st), producto.precio, st.get("imagen"),
                  config, estado, ahora, primera=(previo is None), invitacion=st["inv"])
        return "primera_stock" if previo is None else "repuesto"

    # Sin stock (o no lo vende el vendedor del filtro). Si venia de tener stock
    # se pide una segunda lectura igual antes de darlo por agotado: un hueco
    # puntual del buscador no puede rearmar el aviso y provocar uno falso.
    st["fallos"] = st.get("fallos", 0) + 1
    if previo is True and st["fallos"] < 2:
        return "igual"
    if previo is False:
        return "igual"
    st["disp"] = False
    st["cambio"] = ahora
    if previo is None:
        if avisar:
            avisos.enviar("📦 <b>%s</b>\nAhora mismo no hay stock (%s). Te aviso en cuanto vuelva."
                          % (avisos.esc(nombre_de(item, st)[:120]), _vendedor(config)),
                          silencioso=True)
        return "primera_sin"
    return "agotado"


def repasa(config: dict, estado: dict, ahora: float | None = None,
           consulta=None) -> list[str]:
    """La pasada de la lista: mira los ASIN que tocan y avisa de lo que vuelve.

    `consulta` se cambia en las pruebas; por defecto es tiendas.amazon_asin.
    Devuelve lo que ha pasado con cada ASIN (para el log).
    """
    ahora = ahora or time.time()
    if not toca(config, estado, ahora):
        return []
    asins = elige(config, estado, ahora)
    if not asins:
        return []
    estado["amazon_mios_ultimo"] = ahora
    consulta = consulta or tiendas.amazon_asin
    try:
        lecturas = consulta(asins, config.get("amazon_vendedores") or None)
    except Exception as e:  # noqa: BLE001 - la lista no puede tumbar la pasada
        pausa_por_muro(estado, ahora, "%s: %s" % (type(e).__name__, e))
        return ["error: %s" % e]

    hechos = []
    for asin in asins:
        lec = lecturas.get(asin)
        if not lec:
            continue
        if lec["res"] in ("muro", "error"):
            pausa_por_muro(estado, ahora, lec["res"])
        hechos.append("%s:%s" % (asin, anota(asin, lec["res"], lec.get("producto"),
                                             config, estado, ahora)))
    estado["diag_amazon_mios"] = {
        "cuando": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ahora)),
        "consultas": list(tiendas.DIAG_AMAZON_ASIN),
        "pausa_hasta": (time.strftime("%H:%M UTC", time.gmtime(estado["amazon_mios_pausa"]))
                        if estado.get("amazon_mios_pausa", 0) > ahora else ""),
    }
    return hechos


def desde_barrido(productos, config: dict, estado: dict, ahora: float,
                  avisar: bool = True) -> int:
    """Aprovecha el barrido general: si un ASIN de la lista sale con stock en
    una busqueda normal, cuenta como lectura sin gastar ninguna peticion mas.
    Solo vale como prueba de que HAY stock; que no salga no dice nada."""
    mios = {i["asin"] for i in lista(config)}
    n = 0
    for p in productos:
        if p.pid in mios and p.disponible:
            anota(p.pid, "stock", p, config, estado, ahora, avisar=avisar)
            n += 1
    return n


# --------------------------------------------------------------------------
# Comando /amazon
# --------------------------------------------------------------------------

AYUDA = ("/amazon &lt;enlace&gt; - añadir (vale el enlace de Compartir de la app)\n"
         "/amazon quita 2 - quitar el 2 de la lista\n"
         "/amazon tcg no - no avisar como urgente del stock de Amazon TCG que "
         "ve el radar solo (tcg si para volver)")


def _hace(segundos: float) -> str:
    m = int(segundos // 60)
    if m < 1:
        return "ahora"
    if m < 60:
        return "hace %d min" % m
    h = m // 60
    if h < 48:
        return "hace %d h" % h
    return "hace %d días" % (h // 24)


def texto_lista(config: dict, estado: dict, ahora: float) -> str:
    items = lista(config)
    lineas = ["<b>Tu lista de Amazon</b> (%s)" % _vendedor(config)]
    if not items:
        lineas.append("Vacía. Mándame /amazon y el enlace del producto.")
    for n, item in enumerate(items, 1):
        st = _st(estado, item["asin"])
        nombre = avisos.esc(nombre_de(item, st)[:60])
        disp = st.get("disp")
        if disp is True:
            precio = (" — " + _eur(st["precio"])) if st.get("precio") else ""
            marca, detalle = "✅", "con stock%s" % precio
        elif disp is False:
            marca = "❌"
            detalle = "sin stock" + ((" desde " + _hace(ahora - st["cambio"]))
                                     if st.get("cambio") else "")
        else:
            marca, detalle = "⏳", "pendiente de mirar"
        if st.get("visto"):
            detalle += " · mirado " + _hace(ahora - st["visto"])
        lineas.append("%d. %s %s\n    %s" % (n, marca, nombre, detalle))

    espera = espera_estimada(config, estado)
    if espera:
        lineas.append("\nCada producto sin stock se mira cada ~%d min." % espera)
    if estado.get("amazon_mios_pausa", 0) > ahora:
        lineas.append("<i>En pausa hasta las %s: Amazon ha puesto pegas y no se insiste.</i>"
                      % time.strftime("%H:%M UTC", time.gmtime(estado["amazon_mios_pausa"])))
    lineas.append("Avisos urgentes de Amazon TCG (sin lista): <b>%s</b>"
                  % ("sí" if config.get("amazon_urgente", True) else "no"))
    lineas.append("\n" + AYUDA)
    return "\n".join(lineas)


def comando(arg: str, config: dict, estado: dict, ahora: float | None = None,
            resolver: bool = True) -> str:
    ahora = ahora or time.time()
    arg = (arg or "").strip()
    items = lista(config)
    if not arg or arg.lower() in ("lista", "ver"):
        return texto_lista(config, estado, ahora)

    trozos = arg.split(maxsplit=1)
    orden = trozos[0].lower()
    resto = trozos[1].strip() if len(trozos) > 1 else ""

    if orden == "tcg":
        if resto.lower() in ("si", "sí", "on", "1"):
            config["amazon_urgente"] = True
        elif resto.lower() in ("no", "off", "0"):
            config["amazon_urgente"] = False
        else:
            return "Uso: /amazon tcg si   o   /amazon tcg no"
        return ("Avisos urgentes de stock de Amazon TCG: <b>%s</b>"
                % ("encendidos" if config["amazon_urgente"] else "apagados (te llegan como un aviso normal)"))

    if orden in ("quita", "quitar", "borra", "borrar", "dejar"):
        objetivo = resto.strip()
        quitado = None
        if objetivo.isdigit() and 1 <= int(objetivo) <= len(items):
            quitado = items.pop(int(objetivo) - 1)
        else:
            asin, _ = asin_de(objetivo, resolver=resolver)
            for i, item in enumerate(items):
                if asin and item["asin"] == asin:
                    quitado = items.pop(i)
                    break
        if not quitado:
            return "No lo encuentro en la lista. Mira los números con /amazon"
        st = estado.get("amazon_mios", {}).pop(quitado["asin"], {}) or {}
        return "Quitado: %s" % avisos.esc(nombre_de(quitado, st)[:80])

    asin, nombre = asin_de(arg, resolver=resolver)
    if not asin:
        return ("No veo el producto. Pásame el enlace de Amazon tal cual (vale el de "
                "Compartir de la app) o el código ASIN.\n\n" + AYUDA)
    for item in items:
        if item["asin"] == asin:
            if nombre:
                item["nombre"] = nombre
            return "Ya lo tenía en la lista: %s" % avisos.esc(nombre_de(item, _st(estado, asin))[:80])
    if len(items) >= MAX_LISTA:
        return ("La lista ya tiene %d productos, que es el máximo: cuantos más, más "
                "tarda en mirarse cada uno. Quita alguno con /amazon quita N." % MAX_LISTA)
    items.append({"asin": asin, "nombre": nombre})
    estado.setdefault("amazon_mios", {})[asin] = {"disp": None}
    espera = espera_estimada(config, estado)
    return ("Apuntado: <b>%s</b>\nEn unos minutos te digo si hay stock y, si no, te aviso "
            "con sonido en cuanto vuelva (~cada %d min). Lista: %d de %d."
            % (avisos.esc(nombre or asin), max(espera, _cada_min_efectivo(config)),
               len(items), MAX_LISTA))
