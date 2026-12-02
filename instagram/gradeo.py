# -*- coding: utf-8 -*-
"""Posts de la colaboracion con CardZone (gradeo con CGC, cupon GRADEOCROMEL, 5 %).

Datos de https://cardzone.es/pages/grade-de-cartas (02/12/2026), sin precios porque
cambian. Es publicidad: se dice en la portada, en el pie y al empezar el texto.
Si se acaba la colaboracion, basta con ACTIVO = False.
"""

from __future__ import annotations

ACTIVO = True
CUPON = "GRADEOCROMEL"

PIEZAS = [
    {"id": "pasos", "portada": "Gradea tus cartas <em>con un 5 % menos</em>", "sub": "Cupón GRADEOCROMEL en CardZone. Así funciona.",
     "puntos": [("Haz el pedido", "En cardzone.es, con el número exacto de cartas y el cupón GRADEOCROMEL."),
                ("Rellena el formulario", "Apunta tus cartas y mándaselo por correo con tu número de pedido."),
                ("Envía las cartas", "Bien protegidas, a su tienda de Bilbao."),
                ("Recíbelas gradeadas", "Ellos las mandan a CGC y te las devuelven a casa.")],
     "gancho": "Gradear desde España en 4 pasos, y con un 5 % de descuento."},
    {"id": "dudas", "portada": "¿Gradear desde España <em>es un lío</em>?", "sub": "Con CardZone, bastante menos. Y con un 5 % de descuento.",
     "puntos": [("¿Hay que pagar membresía?", "No. Te ahorras la cuota anual de las empresas de gradeo."),
                ("¿Y los trámites con EE. UU.?", "Los hace CardZone, y el envío a CGC va incluido."),
                ("¿Estándar o Premium?", "Estándar para cartas de menos de 500 €; Premium para las de más."),
                ("¿Y si mando varias?", "El precio por carta baja cuantas más envíes.")],
     "gancho": "¿Te echa para atrás el papeleo de gradear? Esto es lo que se encarga de hacer CardZone por ti."},
    {"id": "antes", "portada": "Antes de gradear, <em>3 comprobaciones</em>", "sub": "Y un cupón del 5 % para cuando lo tengas claro.",
     "puntos": [("¿Cuánto vale?", "Mira su precio. Si vale poco, el gradeo puede costar más de lo que añade."),
                ("¿Cómo está?", "Centrado, esquinas, bordes y superficie, con buena luz."),
                ("¿Qué nota sacaría?", "Hazle un pregradeo gratis con IA en cromeltcg.com. Es orientativo.")],
     "gancho": "3 comprobaciones antes de pagar un gradeo. Si la carta las pasa, tienes un 5 % de descuento."},
]


def post(p: dict, hashtags: str) -> dict:
    diapos = [{"tipo": "saber_portada", "etiqueta": "Publicidad · CardZone", "titulo": p["portada"], "sub": p["sub"]}]
    diapos += [{"tipo": "idea", "n": i + 1, "titulo": a, "texto": b, "pie": "Publicidad · CardZone"} for i, (a, b) in enumerate(p["puntos"])]
    diapos.append({"tipo": "cupon", "codigo": CUPON, "titulo": "5 % de descuento <em>en tu gradeo</em>",
                   "texto": "Ponlo al pagar el gradeo en cardzone.es", "pide": "Guárdalo para tu próximo envío"})
    caption = ("Publicidad con CardZone. " + p["gancho"] + "\n\n" + "\n".join("%d. %s" % (i + 1, a) for i, (a, _) in enumerate(p["puntos"]))
               + "\n\n🎟️ Cupón: " + CUPON + " (5 % en el servicio de gradeo de cardzone.es)"
               + "\n\nTodo explicado en cromeltcg.com/gradear (enlace en la bio). Guárdalo para tu próximo envío.\n\n" + hashtags)
    return {"tipo": "gradeo", "diapositivas": diapos, "caption": caption, "usados": ["gradeo:" + p["id"]]}
