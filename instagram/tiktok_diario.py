# -*- coding: utf-8 -*-
"""TikTok de @cromeltcgweb, a mano: dos veces al dia el bot manda a Telegram el video
(con voz y subtitulos, ver tiktok_video.py),
las mismas escenas como fotos sueltas (para un carrusel de TikTok) y el texto.

Miquel lo sube desde el movil y le pone un sonido en tendencia (eso solo se
puede elegir en la app). No hay API de TikTok de por medio: la de publicacion
exige una app revisada y, sin revision, deja los videos en privado.

Usa los mismos generadores que Instagram (contenido.py) y los dibuja en vertical.
Lo que sale aqui cuenta como usado tambien para Instagram, para no repetirlo
el mismo dia en las dos redes.

Lo llama cada pasada del publicador de Instagram (instagram.yml, cada 20 min):
los del dia salen a partir de HORAS, y "/ig tt [tipo]" en Telegram pide uno mas.

    python -m instagram.tiktok_diario            # el de hoy, si ya es la hora y no ha salido
    python -m instagram.tiktok_diario --ya valiosas   # uno mas ahora, de ese tipo
"""

from __future__ import annotations

import datetime as dt
import os
import sys
import tempfile
from pathlib import Path

import requests

from . import contenido, supa, tiktok_video

# lunes=0 ... domingo=6: (mediodia, tarde). Lo que detecta la web, novedades y cartas caras.
DIA = {0: ("chollos", "suben"), 1: ("chollos", "valiosas"), 2: ("reposiciones", "lanzamientos"),
       3: ("chollos", "valiosas"), 4: ("chollos", "funko"), 5: ("otros_juegos", "valiosas"),
       6: ("reposiciones", "suben")}
HORAS = (12, 17)  # Madrid: llegan con tiempo para subirlos a las horas buenas de TikTok (13-15 y 19-21 h)
LEJOS = "2999-01-01T00:00:00+00:00"  # los pedidos no los toca la cola de Instagram
RESERVA = ["chollos", "valiosas", "suben", "reposiciones", "otros_juegos", "funko", "reel"]
CIERRE = "\n\n🔎 Todos los chollos y el radar en cromeltcg.com"
TAGS = {
    "pokemon": ["#pokemontcg", "#cartaspokemon", "#pokemonespaña", "#pokemoncards"],
    "varios": ["#tcg", "#pokemontcg", "#onepiececardgame", "#cartascoleccionables"],
    "funko": ["#funkopop", "#funkoespaña", "#coleccionismo"],
}


def _hoy() -> dt.date:
    return dt.datetime.now(contenido.MADRID).date()


def texto(post: dict) -> str:
    """El texto de Instagram, adaptado: fuera 'enlace en la bio' y menos hashtags (TikTok premia 3-5)."""
    t = post["caption"].replace(contenido.PIE, "")
    lineas = [l for l in t.rstrip().split("\n") if not l.strip().startswith("#")]
    t = "\n".join(lineas).rstrip()
    tema = "funko" if post["tipo"] == "funko" else "pokemon" if post["tipo"] in ("suben", "valiosas") else "varios"
    tags = ["#cromeltcg"] + TAGS[tema][:3]
    return (t + CIERRE + "\n\n" + " ".join(tags))[:2200]


def _tg(metodo: str, **kw) -> dict:
    token = os.environ["TELEGRAM_TOKEN"]
    r = requests.post("https://api.telegram.org/bot%s/%s" % (token, metodo), timeout=180, **kw)
    if not r.ok:
        raise RuntimeError("Telegram %s %s: %s" % (metodo, r.status_code, r.text[:300]))
    return r.json()


def manda(video: Path, fotos: list[Path], tipo: str, cuerpo: str) -> None:
    chat = os.environ["TELEGRAM_CHAT_ID"]
    with video.open("rb") as f:
        _tg("sendVideo", data={"chat_id": chat, "supports_streaming": "true", "width": "1080", "height": "1920",
                               "caption": "🎬 TikTok de hoy para @cromeltcgweb (%s). Súbelo y ponle un sonido en tendencia." % tipo},
            files={"video": ("tiktok.mp4", f, "video/mp4")})
    if len(fotos) >= 2:
        abiertos = [p.open("rb") for p in fotos[:10]]
        try:
            import json
            grupo = [{"type": "photo", "media": "attach://f%d" % i} for i in range(len(abiertos))]
            grupo[0]["caption"] = "📸 Las mismas escenas en fotos, por si prefieres carrusel."
            _tg("sendMediaGroup", data={"chat_id": chat, "media": json.dumps(grupo)},
                files={"f%d" % i: ("%02d.jpg" % (i + 1), a, "image/jpeg") for i, a in enumerate(abiertos)})
        finally:
            for a in abiertos:
                a.close()
    # Sin formato, para copiarlo y pegarlo tal cual en TikTok.
    _tg("sendMessage", json={"chat_id": chat, "text": cuerpo, "disable_web_page_preview": True})


def genera(tipo: str | None) -> dict | None:
    for t in ([tipo] if tipo else []) + RESERVA:
        try:
            post = contenido.genera(t)
        except Exception as e:
            print("[tiktok] %s fallo: %s" % (t, str(e)[:200]))
            post = None
        if post:
            return post
    return None


def una(tipo: str | None, origen: str) -> bool:
    post = genera(tipo)
    if not post:
        print("::warning title=tiktok::hoy no hay material para el TikTok")
        return False
    with tempfile.TemporaryDirectory() as tmp:
        carpeta = Path(tmp)
        video = tiktok_video.video(post["diapositivas"], carpeta)
        fotos = sorted(carpeta.glob("[0-9][0-9].jpg"))
        cuerpo = texto(post)
        manda(video, fotos, post["tipo"], cuerpo)
    try:
        supa.inserta("ig_publicaciones", [{"tipo": "tiktok_web", "origen_id": origen, "estado": "descartado",
                                           "caption": cuerpo, "datos": {"usados": post.get("usados") or [], "generar": post["tipo"]}}],
                     "origen_id")
    except requests.HTTPError as e:
        print("[tiktok] no apuntado en Supabase: %s" % e)
    print("::notice title=tiktok::mandado a Telegram: %s (%d escenas)" % (post["tipo"], len(fotos)))
    return True


def diario() -> None:
    ahora = dt.datetime.now(contenido.MADRID)
    # Solo el ultimo hueco que ya ha llegado: si el PC de GitHub se salta el de mediodia, no salen dos de golpe.
    toca = [i for i, h in enumerate(HORAS) if ahora.hour >= h]
    if not toca:
        return
    i = toca[-1]
    origen = "tiktok:%s:%d" % (ahora.date().isoformat(), i + 1)
    if supa.lee("ig_publicaciones", select="id", origen_id="eq." + origen):
        return
    una(DIA[ahora.weekday()][i], origen)


def pide(tipo: str | None) -> None:
    """Desde Telegram (/ig tt): lo recoge la siguiente pasada."""
    supa.inserta("ig_publicaciones", [{"tipo": "tiktok_pedido", "estado": "pendiente", "publicar_desde": LEJOS,
                                       "origen_id": "ttpedido:" + dt.datetime.now(dt.timezone.utc).isoformat(),
                                       "datos": {"generar": tipo}}])


def pedidos() -> None:
    for f in supa.lee("ig_publicaciones", select="id,datos", tipo="eq.tiktok_pedido", estado="eq.pendiente", limit="3"):
        supa.cambia("ig_publicaciones", {"id": "eq.%d" % f["id"]}, {"estado": "publicado"})
        una((f.get("datos") or {}).get("generar"), "tiktok:ya:%d" % f["id"])


def pasada() -> None:
    """Lo que hace cada pasada del publicador. Un fallo aqui no para Instagram."""
    for paso in (pedidos, diario):
        try:
            paso()
        except Exception as e:
            print("::warning title=tiktok::%s: %s" % (paso.__name__, " ".join(str(e).split())[:400]))


def main(argv: list[str]) -> int:
    if argv[:1] == ["--ya"]:
        tipo = argv[1] if len(argv) > 1 and argv[1] else None
        una(tipo, "tiktok:ya:" + dt.datetime.now(dt.timezone.utc).isoformat())
    elif argv[:1] == ["--prueba"]:
        post = genera(argv[1] if len(argv) > 1 else None)
        salida = Path(__file__).resolve().parent / "prueba" / "tiktok"
        print(tiktok_video.video(post["diapositivas"], salida))
        (salida / "texto.txt").write_text(texto(post), encoding="utf-8")
    else:
        diario()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
