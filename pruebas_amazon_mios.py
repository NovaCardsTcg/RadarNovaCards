# -*- coding: utf-8 -*-
"""Pruebas de "mi lista de Amazon" (amazon_mios.py), sin red y sin Telegram.

    python pruebas_amazon_mios.py
"""
import sys

import amazon_mios as M
import avisos
import radar
import tiendas as T

fallos = 0


def ok(cond, que):
    global fallos
    if not cond:
        fallos += 1
    print(("  ok   " if cond else "  MAL  ") + que)


# Telegram de mentira: se guarda lo que se manda.
ENVIADOS = []


def enviar_falso(texto, imagen=None, boton=None, silencioso=False, destino=None, teclado=None):
    ENVIADOS.append({"texto": texto, "imagen": imagen, "boton": boton,
                     "silencioso": silencioso, "destino": destino, "teclado": teclado})
    return {"message_id": len(ENVIADOS)}


avisos.enviar = enviar_falso

print("enlaces")
ok(M.asin_de("https://www.amazon.es/dp/B0FTG4FS2G?tag=x", False) == ("B0FTG4FS2G", ""), "dp con tag")
ok(M.asin_de("https://www.amazon.es/Pok%C3%A9mon-Caja/dp/B0FB3YHTBL/ref=sr_1_1", False)[0] == "B0FB3YHTBL",
   "dp con slug y ref")
ok(M.asin_de("B0FTG4FS2G Caja ETB", False) == ("B0FTG4FS2G", "Caja ETB"), "ASIN suelto con nombre")
ok(M.asin_de("Pokémon JCC Caja Entrenador https://www.amazon.es/gp/product/B0FTG4FS2G", False)
   == ("B0FTG4FS2G", "Pokémon JCC Caja Entrenador"), "texto de Compartir con gp/product")
ok(M.asin_de("hola", False) == ("", ""), "texto sin producto")
ok(M.asin_de("ENTRENADOR caja", False) == ("", ""), "una palabra de 10 letras no es un ASIN")
ok(M.asin_de("https://amzn.eu/d/abc1234", False) == ("", ""), "enlace corto sin resolver: nada")
_real = M._resuelve_corto
M._resuelve_corto = lambda u: "https://www.amazon.es/dp/B0FB3YHTBL?ref=cm_sw"
ok(M.asin_de("Caja premium https://amzn.eu/d/abc1234")[0] == "B0FB3YHTBL", "enlace corto resuelto")
M._resuelve_corto = _real
ok(M.sin_etiqueta("https://www.amazon.es/dp/X1?tag=cromeltcg-21") == "https://www.amazon.es/dp/X1",
   "quita tag unico")
ok(M.sin_etiqueta("https://www.amazon.es/dp/X1?a=1&tag=cromeltcg-21&b=2")
   == "https://www.amazon.es/dp/X1?a=1&b=2", "quita tag en medio")
ok(M.sin_etiqueta("https://www.amazon.es/dp/X1?tag=x&b=2") == "https://www.amazon.es/dp/X1?b=2",
   "quita tag al principio")
ok("tag=" not in M.url_cesta("B0FTG4FS2G") and "ASIN.1=B0FTG4FS2G" in M.url_cesta("B0FTG4FS2G"),
   "boton de cesta sin etiqueta")

print("comando /amazon")
config = radar.carga("no-existe.json", radar.CONFIG_DEFECTO)
config["amazon_mios"] = []
estado = {}
r = M.comando("", config, estado, ahora=1000, resolver=False)
ok("Vacía" in r, "lista vacia")
r = M.comando("https://www.amazon.es/dp/B0FTG4FS2G Caja ETB", config, estado, ahora=1000, resolver=False)
ok("Apuntado" in r and config["amazon_mios"] == [{"asin": "B0FTG4FS2G", "nombre": "Caja ETB"}], "anade")
r = M.comando("B0FTG4FS2G", config, estado, ahora=1000, resolver=False)
ok("Ya lo tenía" in r and len(config["amazon_mios"]) == 1, "no duplica")
M.comando("B0FB3YHTBL", config, estado, ahora=1000, resolver=False)
r = M.comando("", config, estado, ahora=1000, resolver=False)
ok("1. ⏳ Caja ETB" in r and "2. ⏳ B0FB3YHTBL" in r, "lista con pendientes")
r = M.comando("tcg no", config, estado, ahora=1000)
ok(config["amazon_urgente"] is False and "apagados" in r, "tcg no")
M.comando("tcg si", config, estado, ahora=1000)
ok(config["amazon_urgente"] is True, "tcg si")
r = M.comando("nada que ver", config, estado, ahora=1000, resolver=False)
ok("No veo el producto" in r, "sin producto, explica el uso")
copia = dict(config, amazon_mios=[{"asin": "B0000000%02d" % i, "nombre": ""} for i in range(10)])
r = M.comando("B0FB3YHTBX", copia, {}, ahora=1000, resolver=False)
ok("máximo" in r and len(copia["amazon_mios"]) == 10, "tope de la lista")

print("pasadas")


def P(asin, precio=54.99, disponible=True, etiquetas="", titulo="Pokémon JCC Caja Entrenador Élite"):
    return T.Producto(tienda="amazon", pid=asin, titulo=titulo,
                      url="https://www.amazon.es/dp/%s?tag=cromeltcg-21" % asin,
                      precio=precio, disponible=disponible, imagen="https://m.media-amazon.com/x.jpg",
                      etiquetas=etiquetas)


def consulta_con(lecturas):
    pedidos = []

    def consulta(asins, vendedores):
        pedidos.append(list(asins))
        return {a: lecturas[a] for a in asins if a in lecturas}
    consulta.pedidos = pedidos
    return consulta


A, B = "B0FTG4FS2G", "B0FB3YHTBL"
t = 10_000.0
ENVIADOS.clear()
c = consulta_con({A: {"res": "stock", "producto": P(A)}, B: {"res": "sin", "producto": None}})
hechos = M.repasa(config, estado, ahora=t, consulta=c)
ok(c.pedidos == [[A, B]], "primera pasada mira los dos nuevos")
ok(hechos == [A + ":primera_stock", B + ":primera_sin"], "primera lectura de cada uno")
ok(len(ENVIADOS) == 2 and "Ya hay stock" in ENVIADOS[0]["texto"] and not ENVIADOS[0]["silencioso"],
   "con stock: aviso con sonido")
ok("Caja ETB" in ENVIADOS[0]["texto"] and "54,99" in ENVIADOS[0]["texto"], "usa el nombre y el precio")
ok(ENVIADOS[1]["silencioso"] and "no hay stock" in ENVIADOS[1]["texto"], "sin stock: aviso silencioso")
ok(M.repasa(config, estado, ahora=t + 60, consulta=c) == [], "respeta la cadencia")

ENVIADOS.clear()
c = consulta_con({B: {"res": "stock", "producto": P(B, 59.99)}})
hechos = M.repasa(config, estado, ahora=t + 400, consulta=c)
ok(c.pedidos == [[B]], "solo mira el agotado (el que tiene stock no toca hasta pasada media hora)")
ok(hechos == [B + ":repuesto"] and len(ENVIADOS) == 1, "reposicion detectada")
m = ENVIADOS[0]
ok("HAY STOCK" in m["texto"] and not m["silencioso"], "aviso urgente con sonido")
urls = [b["url"] for fila in m["teclado"] for b in fila]
ok(urls[0] == M.url_cesta(B) and urls[1] == M.url_ficha(B), "botones: cesta y ficha")
ok(all("tag=" not in u for u in urls), "sin etiqueta de afiliado en los botones")

ENVIADOS.clear()
t2 = t + 800
ok(M.anota(B, "sin", None, config, estado, t2) == "igual", "un hueco del buscador no lo da por agotado")
ok(M.anota(B, "sin", None, config, estado, t2 + 10) == "agotado", "dos lecturas sin stock, agotado")
ok(M.anota(B, "stock", P(B), config, estado, t2 + 20) == "repuesto" and not ENVIADOS,
   "repuesto otra vez en menos de 30 min: no repite el aviso")
M.anota(B, "sin", None, config, estado, t2 + 30)
M.anota(B, "sin", None, config, estado, t2 + 40)
M.anota(B, "stock", P(B), config, estado, t2 + 40 + 31 * 60)
ok(len(ENVIADOS) == 1 and "HAY STOCK" in ENVIADOS[0]["texto"], "pasada media hora, vuelve a avisar")
ok(M.anota(A, "dudoso", None, config, estado, t2) == "nada", "pagina dudosa: no cambia nada")

ENVIADOS.clear()
estado["amazon_mios"][B]["disp"] = False
c = consulta_con({B: {"res": "muro", "producto": None}})
M.repasa(config, estado, ahora=t + 5000, consulta=c)
ok(estado.get("amazon_mios_pausa", 0) > t + 5000 and not ENVIADOS, "muro: pausa y no avisa")
ok(not M.toca(config, estado, t + 5000 + 600), "en pausa no se mira")
ok(M.toca(config, estado, t + 5000 + M.PAUSA_MURO_MIN * 60 + 1), "pasada la pausa, vuelve")

print("barrido general")
ok(M.es_urgente("stock", P("B0ZZZZZZZ1"), config), "stock de Amazon TCG: urgente")
ok(not M.es_urgente("precio", P("B0ZZZZZZZ1"), config), "bajada de precio: normal")
ok(not M.es_urgente("stock", P("B0ZZZZZZZ1", etiquetas="por invitacion"), config), "por invitacion: normal")
config["amazon_urgente"] = False
ok(not M.es_urgente("stock", P("B0ZZZZZZZ1"), config), "tcg no: normal")
ok(M.es_urgente("stock", P(A), config), "lo de la lista, urgente siempre")
config["amazon_urgente"] = True
ENVIADOS.clear()
ok(M.avisa_del_barrido(P("B0ZZZZZZZ1"), config, estado, t) and "radar de Amazon TCG" in ENVIADOS[0]["texto"],
   "aviso urgente del barrido")
ok(not M.avisa_del_barrido(P("B0ZZZZZZZ1"), config, estado, t + 60), "no se repite al minuto")
estado["amazon_mios"][A]["disp"] = False
ENVIADOS.clear()
ok(M.desde_barrido([P(A), P("B0ZZZZZZZ2")], config, estado, t + 9000) == 1 and len(ENVIADOS) == 1,
   "el barrido cuenta como lectura para la lista")

print("enlaces del dueno")
texto, boton = radar.formatea("stock", P("B0ZZZZZZZ3"), None, config)
ok("tag=" not in boton[1], "aviso privado de Amazon sin etiqueta")
ok("tag=cromeltcg-21" in radar.url_para(P("B0ZZZZZZZ3"), publico=True), "el canal conserva la etiqueta")

print("lector de la busqueda por ASIN")


class Resp:
    def __init__(self, texto, url="https://www.amazon.es/s"):
        self.text = texto
        self.url = url
        self.status_code = 200


RELLENO = "<!-- %s -->" % ("x" * 150_000)
TARJETA = ('<div data-component-type="s-search-result" data-asin="%s"><h2><span>Pokémon JCC '
           'Caja Entrenador Élite</span></h2><span class="a-price"><span class="a-offscreen">'
           '54,99 €</span></span><img class="s-image" src="https://m.media-amazon.com/x.jpg"></div>')
PAGINAS = {
    "B0AAAAAAA1": "<html><title>Amazon</title>%s%s</html>" % (TARJETA % "B0AAAAAAA1", RELLENO),
    "B0AAAAAAA2": "<html><title>Amazon</title>%s</html>" % RELLENO,
    "B0AAAAAAA3": "<html><title>Amazon</title></html>",
    "B0AAAAAAA4": "<html>To discuss automated access to Amazon data please contact "
                  "api-services-support@amazon.com</html>",
}
_sesion, _get = T._sesion, T._get
T._sesion = lambda portada=None: object()
T._get = lambda s, url, **kw: Resp(PAGINAS[[a for a in PAGINAS if a in url][0]])
_dormir = T.time.sleep
T.time.sleep = lambda x: None
res = T.amazon_asin(list(PAGINAS) + ["B0AAAAAAA5"], ["amazon.es"])
T._sesion, T._get, T.time.sleep = _sesion, _get, _dormir
ok(res["B0AAAAAAA1"]["res"] == "stock" and res["B0AAAAAAA1"]["producto"].precio == 54.99,
   "tarjeta con precio: stock")
ok("tag=" not in res["B0AAAAAAA1"]["producto"].url, "producto leido sin etiqueta")
ok(res["B0AAAAAAA2"]["res"] == "sin", "pagina entera sin su tarjeta: sin stock")
ok(res["B0AAAAAAA3"]["res"] == "dudoso", "pagina pequena sin tarjetas: dudoso")
ok(res["B0AAAAAAA4"]["res"] == "muro", "muro reconocido")
ok("B0AAAAAAA5" not in res, "tras el muro no se pregunta mas")
ok(len(T.DIAG_AMAZON_ASIN) == 4, "diagnostico de cada consulta")

print("comandos por Telegram")
cfg2 = radar.carga("no-existe.json", radar.CONFIG_DEFECTO)
cfg2["amazon_mios"] = []
est2 = {}
r = avisos._ejecuta("/vigilar https://www.amazon.es/dp/B0FTG4FS2G", cfg2, est2)
ok("Apuntado" in r and cfg2["amazon_mios"][0]["asin"] == "B0FTG4FS2G", "/vigilar de Amazon va a la lista")
r = avisos._ejecuta("/dejar https://www.amazon.es/dp/B0FTG4FS2G", cfg2, est2)
ok("Quitado" in r and not cfg2["amazon_mios"], "/dejar de Amazon la quita")
r = avisos._ejecuta("/amazon", cfg2, est2)
ok("Tu lista de Amazon" in r, "/amazon ensena la lista")
ok("/amazon" in avisos.AYUDA, "la ayuda lo explica")

print("barrido: paginas y busquedas enteras")


def pagina(asins):
    return "<html><title>Amazon.es : x</title>%s%s</html>" % ("".join(TARJETA % a for a in asins), RELLENO)


LLENA = ["B0LLENA%03d" % i for i in range(48)]
RESPUESTAS = {
    ("llena", 1): pagina(LLENA),
    ("llena", 2): pagina(["B0LLENA900"] * 1 + LLENA[:0]),     # ultima pagina, 1 tarjeta
    ("corta", 1): pagina(["B0CORTA001", "B0CORTA002"]),
    ("muro", 1): PAGINAS["B0AAAAAAA4"],
}
pedidas = []


def get_falso(s, url, **kw):
    q = url.split("k=")[1].split("&")[0]
    pag = int(url.split("page=")[1].split("&")[0])
    pedidas.append((q, pag))
    return Resp(RESPUESTAS[(q, pag)])


T._sesion = lambda portada=None: object()
T._get = get_falso
T.time.sleep = lambda x: None
prods = T.amazon(["llena", "corta", "muro"], paginas=2, vendedores=["amazon.es"])
T._sesion, T._get, T.time.sleep = _sesion, _get, _dormir
ok(pedidas == [("llena", 1), ("llena", 2), ("corta", 1), ("muro", 1)],
   "segunda pagina solo si la primera viene llena; tras un muro, a la siguiente busqueda")
ok({"B0CORTA001", "B0CORTA002", "B0LLENA900"} <= T.COMPLETAS_AMAZON, "busquedas enteras anotadas")
ok(len(prods) == 51, "todas las tarjetas leidas")

print("agotado por desaparecer")
cfg3 = radar.carga("no-existe.json", radar.CONFIG_DEFECTO)
est3 = {"productos": {"amazon:B0VIEJO001": [39.99, True],     # de antes de estrenar esto
                      "amazon:B0ENTERA01": [19.99, True],
                      "amazon:B0TRUNCA01": [9.99, True]},
        "sembrado": {"amazon": True}, "candidatos": {}}
radar.marca_agotados_amazon({"B0ENTERA01", "B0TRUNCA01"}, {"B0ENTERA01"}, cfg3, est3)
# A partir de ahora: B0TRUNCA01 solo sale en busquedas cortadas y entra despues.
est3["productos"]["amazon:B0TRUNCA02"] = [5.0, True]
lim = cfg3["amazon_ausencias_agotado"]
for i in range(lim - 1):
    radar.marca_agotados_amazon(set(), set(), cfg3, est3)
ok(est3["productos"]["amazon:B0ENTERA01"][1] is True, "aun no: le falta una pasada")
radar.marca_agotados_amazon(set(), set(), cfg3, est3)
ok(est3["productos"]["amazon:B0ENTERA01"][1] is False, "%d pasadas sin salir: agotado" % lim)
ok(est3["productos"]["amazon:B0VIEJO001"][1] is False, "lo que ya habia en memoria entra una vez")
ok(est3["productos"]["amazon:B0TRUNCA02"][1] is True,
   "lo visto solo en busquedas cortadas no se da por agotado")
sucesos = radar.compara("amazon", [P("B0ENTERA01", 19.99)], cfg3, est3, False)
ok([x[0] for x in sucesos] == ["stock"], "cuando vuelve a salir: aviso de reposicion")
est3["productos"]["amazon:B0ENTERA01"] = [19.99, True]
for i in range(lim - 1):
    radar.marca_agotados_amazon(set(), set(), cfg3, est3)
radar.marca_agotados_amazon({"B0ENTERA01"}, set(), cfg3, est3)
ok(est3["productos"]["amazon:B0ENTERA01"][1] is True and "B0ENTERA01" not in est3["amazon_ausencias"],
   "si vuelve a salir antes, se pone a cero")

print("notificaciones en la app")
import app_db  # noqa: E402

PUSHES = []
_activo, _push_dueno, _rest_real, _push_real = app_db.activo, app_db.push_dueno, app_db._rest, app_db._push
app_db.activo = lambda: True
app_db.push_dueno = lambda *a, **k: PUSHES.append((a, k)) or 1
ENVIADOS.clear()
est4 = {}
ok(M.avisa("B0PUSH0001", "Caja ETB Fuegos Fantasmales", 54.99, "https://m.media-amazon.com/x.jpg",
           config, est4, 50_000.0), "aviso urgente con Supabase conectado")
(a, k) = PUSHES[0]
ok(len(ENVIADOS) == 1 and len(PUSHES) == 1, "va por Telegram y como notificacion de la app")
ok(a[0] == "🚨 ¡Hay stock en Amazon!" and "54,99" in a[1] and k["urgente"] is True, "titulo, precio y urgente")
ok(k["url"] == M.url_ficha("B0PUSH0001") and [x["url"] for x in k["acciones"]]
   == [M.url_cesta("B0PUSH0001"), M.url_ficha("B0PUSH0001")], "tocar abre la ficha; botones cesta y ficha")
ok(all("tag=" not in x["url"] for x in k["acciones"]), "sin etiqueta de afiliado")
PUSHES.clear()
M.avisa("B0PUSH0002", "Colección premium", 39.99, None, config, est4, 50_000.0, invitacion=True)
ok([x["title"] for x in PUSHES[0][1]["acciones"]] == ["Pedir la invitación"], "por invitacion: un solo boton")
app_db.push_dueno = _push_dueno

LLAMADAS = []


def rest_falso(metodo, ruta, cuerpo=None, prefer="return=minimal", timeout=30):
    LLAMADAS.append((metodo, ruta, cuerpo))
    if metodo == "GET" and ruta.startswith("push_suscripciones"):
        return [{"endpoint": "https://fcm/1", "p256dh": "k", "auth": "a"},
                {"endpoint": "https://fcm/2", "p256dh": "k", "auth": "a"}]
    if metodo == "PATCH" and ruta.startswith("productos"):
        return [{"id": "u1", "precio_cents": 5499}]
    return None


app_db._rest = rest_falso
app_db.VAPID_PRIVADA = "clave-de-prueba"
ENTREGAS = []


def push_falso(sub, datos, urgente=False, resultado=None):
    ENTREGAS.append((sub["endpoint"], datos, urgente))
    if resultado is not None:
        if sub["endpoint"].endswith("1"):
            resultado["ok"] = True
        else:
            resultado["error"] = "HTTP 410"
    return sub["endpoint"].endswith("2")      # el 2 ya no existe: se borra


app_db._push = push_falso
_rpc_real = app_db._rpc
BORRADOS = []
app_db._rpc = lambda f, d, timeout=60: BORRADOS.append((f, d))
n = app_db.push_dueno("T", "C", url="https://www.amazon.es/dp/X", acciones=[{"action": "ver", "title": "Ver", "url": "u"}],
                      tag="amazon-X", urgente=True)
ok(n == 1 and app_db.ULTIMO_PUSH_DUENO["moviles"] == 2, "a todos los moviles del dueno; cuenta las entregadas")
ok("es_admin=is.true" in LLAMADAS[0][1], "solo moviles de administradores")
ok(ENTREGAS[0][2] is True and ENTREGAS[0][1]["urgente"] and ENTREGAS[0][1]["tag"] == "amazon-X",
   "prioridad alta y etiqueta")
ok(BORRADOS == [("borra_push", {"p_endpoint": "https://fcm/2"})], "el movil que ya no existe se borra")

LLAMADAS.clear()
ok(app_db.marca_agotados("amazon", ["B0AAAAAAA1", "B0AAAAAAA2", "mal;dato"]) == 1, "marca agotados en la web")
ok(LLAMADAS[0][0] == "PATCH" and "pid=in.(B0AAAAAAA1,B0AAAAAAA2)" in LLAMADAS[0][1]
   and "en_stock=is.true" in LLAMADAS[0][1] and LLAMADAS[0][2] == {"en_stock": False}, "producto a en_stock false")
ok(LLAMADAS[1][0] == "POST" and LLAMADAS[1][2][0]["en_stock"] is False, "queda en el historial")
ok(LLAMADAS[2][0] == "PATCH" and "chollos?producto_id=in.(u1)&estado=eq.activo" in LLAMADAS[2][1]
   and LLAMADAS[2][2]["estado"] == "agotado", "el chollo pasa a agotado")

ENVIADOS.clear()
r = avisos._ejecuta("/prueba", cfg2, est2)
ok("enviada a <b>1</b> móvil" in r, "/prueba manda tambien al movil y lo dice")
app_db._rest = lambda *a, **k: []
r = avisos._ejecuta("/prueba", cfg2, est2)
ok("Perfil › Activar notificaciones" in r, "/prueba sin moviles explica como activarlas")
app_db.activo, app_db._rest, app_db._push, app_db._rpc = _activo, _rest_real, _push_real, _rpc_real

print()
if fallos:
    print("%d MAL" % fallos)
    sys.exit(1)
print("TODO OK")
