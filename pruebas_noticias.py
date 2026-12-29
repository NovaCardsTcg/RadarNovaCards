# -*- coding: utf-8 -*-
"""Pruebas del redactor de noticias (noticias_ia.py) sin red: py -3 pruebas_noticias.py"""
import json
import os
import sys

os.environ.setdefault("SUPABASE_URL", "https://x.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "k")
import noticias_ia as n

malos = 0


def ok(c, m):
    global malos
    print(("  ok   " if c else "  MAL  ") + m)
    if not c:
        malos += 1


# --- piezas sueltas
ok(n.sin_marca("Texto.\n\n*Texto redactado con ayuda de inteligencia artificial.*") == "Texto.", "quita la linea de IA")
ok(n.es_redactada({"fuente_nombre": "Cromel", "fuente_url": "https://a", "imagen_credito": "PokeBeach", "cuerpo": "x"}), "reconoce las redactadas sin marca")
ok(n.es_redactada({"cuerpo": "a " + n.MARCA_IA}), "reconoce las antiguas con marca")
ok(not n.es_redactada({"fuente_nombre": "MTG Rocks", "fuente_url": "https://a", "imagen_credito": None, "cuerpo": "x"}), "los titulares de feeds no cuentan")
p = n.prompt_imagen("A judge table at a card tournament", "magic")
ok(p.startswith(n.ESTILO) and "no logos" in p and p.endswith("tournament"), "prompt de imagen con las prohibiciones")
ok("vinyl" in n.prompt_imagen("", "funko") and "booster" in n.prompt_imagen("", "pokemon"), "prompt por defecto segun el juego")
ok(n.NO_NOTICIA.search("how i almost won las vegas regionals with mega venusaur") is not None, "descarta informes de torneo personales")

# --- recorrido completo con la red simulada
fuente = ("The Flowing Fists expansion launches on March 13 with 120 cards. Preorders for booster boxes and "
          "Elite Trainer Boxes are now open at the Pokemon Center for collectors in Europe and North America. ") * 3
llamadas = {"post": None, "patch": [], "subida": None}


class R:
    def __init__(self, code=200, data=None):
        self.status_code, self._d, self.text = code, data, json.dumps(data)

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


def sb(ruta, **kw):
    m = kw.get("method", "GET")
    if m == "GET" and "ilike" in ruta:
        return R(200, [{"slug": "vieja", "cuerpo": "Hola.\n\n" + n.MARCA_IA}])
    if m == "GET":
        return R(200, [])
    if m == "PATCH":
        llamadas["patch"].append((ruta, kw["json"]))
        return R(204)
    llamadas["post"] = kw["json"]
    return R(201)


cuerpo = ("La expansión Flowing Fists llegará a las tiendas el 13 de marzo con un total de 120 cartas nuevas para el juego. "
          "Desde hoy ya se pueden reservar las cajas de sobres y las Elite Trainer Box en la tienda oficial de la marca. ") * 4 + (
          "\n\n## Por qué importa\n\nQuien colecciona desde España suele encontrar las primeras cajas en preventa a precios altos, "
          "así que conviene comparar varias tiendas antes de reservar y esperar a las primeras semanas si no hay prisa. "
          "Para quien juega, las cartas nuevas pueden cambiar los mazos de los torneos locales.")
n._sb = sb
n.candidatas = lambda cfg, ahora: [{"fuente": "PokeBeach", "url": "https://www.pokebeach.com/2026/12/flowing-fists", "juego": "pokemon", "titulo": "flowing fists preorders"}]
n.lee_articulo = lambda u: {"titulo": "Flowing Fists preorders", "imagen": "https://www.pokebeach.com/foto.jpg", "fecha": None, "texto": fuente}
n.genera_imagen = lambda prompt: b"PNG"
n.sube_imagen = lambda nombre, datos: (llamadas.__setitem__("subida", nombre), f"https://x.supabase.co/storage/v1/object/public/noticias/{nombre}.webp")[1]
os.environ["CROMEL_IA_FALSO"] = json.dumps({"publicar": True, "motivo": "ok", "titulo": "Flowing Fists sale el 13 de marzo y ya se puede reservar",
                                            "resumen": "La nueva expansión de Pokémon llega en marzo con 120 cartas y las reservas de cajas ya están abiertas.",
                                            "cuerpo": cuerpo + "\n\n" + n.MARCA_IA, "juego": "pokemon", "imagen": "Booster boxes on a shop counter"})
n.main()
fila = llamadas["post"] or {}
ok(bool(fila), "publica la noticia")
ok("inteligencia artificial" not in fila.get("cuerpo", ""), "sin la linea de IA aunque la devuelva el modelo")
ok(fila.get("imagen_url", "").endswith("/noticias/portada/%s.webp" % fila.get("slug")) and "pokebeach" not in fila.get("imagen_url", ""), "portada propia, nunca la foto de la fuente")
ok(fila.get("imagen_credito") == "PokeBeach" and fila.get("fuente_url", "").startswith("https://www.pokebeach.com/"), "guarda la fuente para 'Informacion de'")
ok(any("vieja" in r and j["cuerpo"] == "Hola." for r, j in llamadas["patch"]), "limpia la marca de las noticias antiguas")

# Si ni la portada propia sale (sin Pillow) ni hay imagen generada: sin foto (la app pone la del juego)
llamadas["post"] = None
n.genera_imagen = lambda prompt: None
_portada = n.portada
n.portada = lambda titulo, juego: None
n.main()
n.portada = _portada
ok((llamadas["post"] or {}).get("imagen_url", "x") is None, "sin portada ni imagen generada: sin foto, no la de la fuente")

# --- imagen: web oficial, coleccion del catalogo o ilustracion
import io
from PIL import Image


def png(w, h, color=(200, 30, 30)):
    b = io.BytesIO()
    Image.new("RGB", (w, h), color).save(b, "PNG")
    return b.getvalue()


ok(n.es_oficial("https://en.onepiece-cardgame.com/news/x") and n.es_oficial("https://tcg.pokemon.com/es-es/a")
   and not n.es_oficial("https://www.pokebeach.com/2026/x") and not n.es_oficial("https://pokemon.com.evil.net/x"), "reconoce las webs oficiales")
ok(n._cod("st-37") == "ST37" and n._cod("me5") == "ME05" and n._codigos("Nueva OP-14 y la EB 5") == {"OP14", "EB05"}, "normaliza los codigos de coleccion")
ok(n._core("OP19: Come In, World") == "come in world", "nombre de coleccion sin el codigo")
lz = Image.open(io.BytesIO(n.lienzo([png(400, 560), png(1000, 1000, (255, 255, 255))])))
ok(lz.size == (1280, 720), "la cabecera montada es 16:9")

COLS = [{"id": "op-op19-re", "nombre": "OP19: Come In, World Release Event Cards", "abreviatura": "OP19 RE", "logo": None},
        {"id": "op-op19", "nombre": "OP19: Come In, World", "abreviatura": "OP19", "logo": "https://tcgplayer-cdn.tcgplayer.com/product/1_200w.jpg"},
        {"id": "op-op18", "nombre": "OP18: The Dominance of God", "abreviatura": "OP18", "logo": None}]


def sb2(ruta, **kw):
    if ruta.startswith("colecciones"):
        return R(200, COLS)
    if ruta.startswith("cartas"):
        return R(200, [{"imagen": "https://tcgplayer-cdn.tcgplayer.com/product/2_200w.jpg"}, {"imagen": "https://tcgplayer-cdn.tcgplayer.com/product/3_200w.jpg"}])
    return sb(ruta, **kw)


n._sb = sb2
ok(n.busca_coleccion({"juego": "one_piece", "titulo": "La OP-19 llega en marzo", "coleccion": ""}, {"titulo": ""})["id"] == "op-op19", "encuentra la coleccion por codigo (y no la del evento)")
ok(n.busca_coleccion({"juego": "one_piece", "titulo": "Todo sobre The Dominance of God", "coleccion": ""}, {"titulo": ""})["id"] == "op-op18", "encuentra la coleccion por nombre")
ok(n.busca_coleccion({"juego": "one_piece", "titulo": "Nuevo torneo regional en Madrid", "coleccion": ""}, {"titulo": ""}) is None, "sin coleccion si no la nombra")
ok(n.fotos_coleccion(COLS[1])[0].endswith("1_in_1000x1000.jpg") and len(n.fotos_coleccion(COLS[1])) == 3, "caja y cartas en grande")

subidas = []
n.sube_imagen = lambda nombre, datos: (subidas.append(nombre), f"https://x.supabase.co/storage/v1/object/public/noticias/{nombre}.webp")[1]
n.descarga = lambda u: png(1200, 630) if "oficial" in u else png(400, 560)
n.genera_imagen = lambda prompt: b"PNG"
ofi = {"url": "https://en.onepiece-cardgame.com/news/2026/12/01/abc"}
u = n.elige_imagen(ofi, {"imagen": "https://en.onepiece-cardgame.com/img/oficial.webp", "titulo": ""}, {"juego": "one_piece", "titulo": "OP19"}, "s1")
ok(u.endswith("/noticias/oficial/s1.webp"), "noticia de la web oficial: su imagen")
blog = {"url": "https://onepiece.gg/op19"}
u = n.elige_imagen(blog, {"imagen": "https://onepiece.gg/foto.jpg", "titulo": ""}, {"juego": "one_piece", "titulo": "La OP19 en marzo"}, "s2")
ok(u.endswith("/noticias/coleccion/s2.webp"), "noticia de un blog sobre una coleccion: las cartas del catalogo, no la foto del blog")
u = n.elige_imagen(blog, {"imagen": "https://onepiece.gg/foto.jpg", "titulo": ""}, {"juego": "one_piece", "titulo": "Torneo en Madrid"}, "s3")
ok(u.endswith("/noticias/portada/s3.webp"), "sin coleccion: la portada propia")
png = n.portada("Un titular bastante largo para comprobar que el texto se reparte en varias lineas", "riftbound")
from PIL import Image
ok(Image.open(io.BytesIO(png)).size == (1280, 720), "la portada propia es 16:9")
ok(bool(n.NO_NOTICIA.search("Devoted Druid combo in Modern")) and not n.NO_NOTICIA.search("Starter Deck ST-38 revealed"), "fuera la estrategia; los mazos de inicio si son noticia")
ok(n.elige_imagen(blog, {"imagen": None, "titulo": ""}, {"juego": "one_piece", "titulo": "La OP19"}, "s4", seco=True).startswith("coleccion op-op19"), "en seco dice que imagen usaria")

# Datos propios de Cromel para la seccion final de la noticia
ok(n._precio(48725, "EUR") == "487,25 €" and n._precio(123400, "USD") == "1.234,00 $", "precios en formato español")
n._sb = lambda ruta, **kw: R(200, [{"nombre": "Luffy", "local_id": "OP19-001", "rareza": "SEC", "precio_cents": 123400, "moneda": "USD"}])
d = n.datos_cromel({"id": "op-op19", "nombre": "OP19", "fecha": "2026-03-13"})
ok("13 de marzo de 2026" in d and "Luffy (OP19-001, SEC): 1.234,00 $" in d and "TCGplayer" in d, "datos de la coleccion para la IA")
ok(n.datos_cromel(None) == "", "sin coleccion no hay datos")

ok(n.fecha_de_url("https://magic.wizards.com/en/news/announcements/commander-brackets-beta-update-december-14-2026").day == 14
   and n.fecha_de_url("https://x.com/news/2026/12/04/abc").month == 12 and n.fecha_de_url("https://x.com/a") is None, "fecha sacada de la URL")

# --- 29/12/2026: las fuentes oficiales se llaman como el juego; nombrar el juego no es nombrar la fuente
magia = {"titulo": "Magic: The Gathering presenta su colección de Star Trek para Commander",
         "resumen": "Wizards of the Coast detalla los mazos de Commander de la colaboración entre Magic: The Gathering y Star Trek.",
         "juego": "magic",
         "cuerpo": ("La colección de Magic: The Gathering dedicada a Star Trek llega con cuatro mazos de Commander preparados para jugar en mesa. "
                    "Cada mazo trae cartas nuevas de la serie y reimpresiones que encajan con el estilo de los capitanes más conocidos. ") * 8
                   + "\n\n## Por qué importa\n\nPara quien juega a Magic: The Gathering en España, los mazos de Commander son la forma más sencilla de empezar "
                   "con una colección cerrada y sin tener que buscar cartas sueltas por las tiendas."}
fuente_magia = "Magic: The Gathering Star Trek Commander decks four preconstructed decks new cards reprints captains"
ok(n.valida(magia, fuente_magia, "Magic: The Gathering", True) is None, "una noticia de la web oficial de Magic puede nombrar Magic: The Gathering")
ok(n.valida(magia, fuente_magia, "Magic: The Gathering", False) is None, "un nombre de fuente que es el del juego no cuenta como citar la fuente")
ok(n.valida({**magia, "cuerpo": magia["cuerpo"] + " Lo cuenta MTG Rocks."}, fuente_magia, "MTG Rocks") == "nombra la fuente", "sigue sin poder nombrar a un medio")
ingles = {**magia, "cuerpo": "The new set will arrive with the best cards of the year and their decks from this summer. " * 20 + "\n\n## Por qué importa\n\nNada."}
ok(n.valida(ingles, fuente_magia, "Magic: The Gathering", True) in ("demasiado inglés", "no parece español"), "un texto en inglés sigue sin pasar")

print("TODO OK" if not malos else "%d MAL" % malos)
sys.exit(1 if malos else 0)
