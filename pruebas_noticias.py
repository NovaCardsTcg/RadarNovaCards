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
          "Desde hoy ya se pueden reservar las cajas de sobres y las Elite Trainer Box en la tienda oficial de la marca. ") * 3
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
ok(fila.get("imagen_url", "").endswith("/noticias/%s.webp" % fila.get("slug")) and "pokebeach" not in fila.get("imagen_url", ""), "imagen propia, nunca la de la fuente")
ok(fila.get("imagen_credito") == "PokeBeach" and fila.get("fuente_url", "").startswith("https://www.pokebeach.com/"), "guarda la fuente para 'Informacion de'")
ok(any("vieja" in r and j["cuerpo"] == "Hola." for r, j in llamadas["patch"]), "limpia la marca de las noticias antiguas")

# Sin imagen generada: se guarda sin foto (la app pone la portada del juego)
llamadas["post"] = None
n.genera_imagen = lambda prompt: None
n.main()
ok((llamadas["post"] or {}).get("imagen_url", "x") is None, "sin imagen propia: sin foto, no la de la fuente")

print("TODO OK" if not malos else "%d MAL" % malos)
sys.exit(1 if malos else 0)
