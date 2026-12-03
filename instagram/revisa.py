# -*- coding: utf-8 -*-
"""Revision del perfil: que hay publicado de verdad, que esta repetido y como va la cuenta.

  python -m instagram.revisa            solo mira y lo cuenta en anotaciones de GitHub
  python -m instagram.revisa --borrar   borra los posts de instagram/borrar.json (lista de
                                        permalinks revisada a mano). Necesita en IG_TOKEN el
                                        permiso instagram_manage_contents.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from . import app_promo, gradeo, ig, saber, supa

LISTA = Path(__file__).resolve().parent / "borrar.json"


def _nota(texto: str, nivel: str = "notice") -> None:
    print("::%s title=instagram-revision::%s" % (nivel, texto.replace("%", "%25").replace("\n", "%0A")))


def todos() -> list[dict]:
    token, yo = ig.sesion()
    out, despues = [], None
    while len(out) < 600:
        extra = {"after": despues} if despues else {}
        j = ig._pide("GET", "%s/media" % yo, token, limit=50,
                     fields="id,timestamp,permalink,caption,media_type,like_count,comments_count", **extra)
        out += j.get("data") or []
        despues = ((j.get("paging") or {}).get("cursors") or {}).get("after")
        if not despues or not (j.get("paging") or {}).get("next"):
            break
    return out


def _huella(m: dict) -> set[str]:
    """Las lineas que identifican el contenido: los productos o cartas si los hay; si no, el gancho."""
    lineas = [l.strip() for l in (m.get("caption") or "").splitlines() if l.strip() and not l.startswith("#")]
    items = [re.sub(r"\W+", " ", l.split(":")[0]).strip().lower() for l in lineas if re.match(r"(•|\d+\.)\s", l)]
    return set(items) if items else {re.sub(r"\W+", " ", lineas[0]).strip().lower()} if lineas else set()


GENERICOS = (("chollos", ("🔥 Los chollos TCG", "🃏 Esto es lo mejor", "👀 Si estabas esperando")), ("resumen", ("📊",)),
             ("suben", ("📈",)), ("reposiciones", ("🔄", "⚡")), ("funko", ("🧸",)), ("lanzamientos", ("📅",)),
             ("otros", ("🏴", "🃏 Chollos de otros")))


def _tipo(m: dict) -> str:
    c = m.get("caption") or ""
    return next((t for t, ini in GENERICOS if c.startswith(ini)), "")


def _reintento(a: dict, b: dict) -> bool:
    """El mismo post del dia, vuelto a generar a los 45 min con algun producto distinto."""
    hora = lambda m: dt.datetime.strptime(m["timestamp"][:19], "%Y-%m-%dT%H:%M:%S")
    return bool(_tipo(a)) and _tipo(a) == _tipo(b) and abs(hora(a) - hora(b)) < dt.timedelta(hours=3, minutes=30)


def grupos(medios: list[dict]) -> list[list[dict]]:
    """Posts con el mismo contenido y formato. El primero de cada grupo es el que se queda:
    el que mas me gusta y comentarios tiene y, a igualdad, el mas antiguo."""
    out: list[tuple[set, str, list[dict]]] = []
    for m in sorted(medios, key=lambda x: x["timestamp"]):
        h = _huella(m)
        for hh, tipo, g in out:
            if h and tipo == m["media_type"] and (len(h & hh) / len(h | hh) >= 0.6 or _reintento(g[0], m)):
                g.append(m)
                break
        else:
            out.append((h, m["media_type"], [m]))
    return [sorted(g, key=lambda x: (-(x.get("like_count") or 0) - (x.get("comments_count") or 0), x["timestamp"]))
            for _, _, g in out]


def usados_de(medios: list[dict]) -> list[str]:
    """Que ganchos, guias y frases han salido ya, aunque la cola los diera por fallidos."""
    out = set()
    cols = {c["nombre"]: c["id"] for c in supa.lee("colecciones", select="id,nombre")}
    for m in medios:
        c = m.get("caption") or ""
        for s in app_promo.SERIES:
            for g, gancho in enumerate(s["ganchos"]):
                if c.startswith(re.sub(r"</?em>", "", gancho)):
                    out.add(("reel:app:%s:%d" if m["media_type"] == "VIDEO" else "app:%s:%d") % (s["id"], g))
        v = re.search(r"Las cartas más caras de (.+) ahora mismo:", c)
        if v and v.group(1) in cols:
            out.add("col:" + cols[v.group(1)])
        out.update("gradeo:" + p["id"] for p in gradeo.PIEZAS if p["gancho"] in c)
        out.update("saber:" + t["id"] for t in saber.TEMAS if c.startswith(t["gancho"]))
        out.update("frase:" + f[0] for f in saber.FRASES if c.startswith(re.sub(r"</?em>", "", f[0])))
    return sorted(out)


def permisos() -> list[str]:
    token = os.environ.get("IG_TOKEN", "").strip()
    return [p["permission"] for p in ig._pide("GET", "/me/permissions", token).get("data") or [] if p.get("status") == "granted"]


def mira() -> None:
    token, yo = ig.sesion()
    c = ig._pide("GET", yo, token, fields="username,followers_count,follows_count,media_count")
    medios = todos()
    gs = grupos(medios)
    rep = [g for g in gs if len(g) > 1]
    try:
        per = ", ".join(permisos())
    except ig.ErrorIG as e:
        per = str(e)[:150]
    _nota("cuenta @%s: %s seguidores, sigue a %s, %s posts | leidos %d | distintos %d | sobran %d | me gusta %d, comentarios %d | permisos: %s" % (
        c.get("username"), c.get("followers_count"), c.get("follows_count"), c.get("media_count"), len(medios), len(gs),
        sum(len(g) - 1 for g in rep), sum(m.get("like_count") or 0 for m in medios),
        sum(m.get("comments_count") or 0 for m in medios), per))
    lineas = []
    for i, g in enumerate(gs):
        for j, m in enumerate(g):
            lineas.append("%d%s %s %s %s L%s C%s %s" % (
                i + 1, "" if len(g) == 1 else " QUEDA" if j == 0 else " sobra", m["timestamp"][5:16], m["media_type"][:5],
                m["permalink"].rstrip("/").split("/")[-1], m.get("like_count"), m.get("comments_count"),
                (m.get("caption") or "").splitlines()[0][:45] if m.get("caption") else ""))
    for k in range(0, min(len(lineas), 240), 30):
        _nota("\n".join(lineas[k:k + 30]))
    # La cola daba por fallidos posts que si salieron: que conste lo que ya se ha usado.
    supa.inserta("ig_publicaciones", [{"tipo": "nota", "origen_id": "nota:revisa:" + dt.datetime.now().isoformat(),
                                       "estado": "descartado", "datos": {"usados": usados_de(medios)}}])


def borra(limite: int = 30) -> None:
    """Borra como mucho `limite` por pasada: cien seguidos pareceria otro robot."""
    if not LISTA.exists():
        return
    quiero = {u.rstrip("/").split("/")[-1] for u in json.loads(LISTA.read_text(encoding="utf-8"))}
    fin = "borrado:" + hashlib.sha256(",".join(sorted(quiero)).encode()).hexdigest()[:16]
    if not quiero or supa.lee("ig_publicaciones", select="id", origen_id="eq." + fin):
        return
    token = os.environ.get("IG_TOKEN", "").strip()  # para borrar vale el de usuario, no el de pagina
    if "instagram_manage_contents" not in permisos():
        _nota("no borro nada: al token le falta el permiso instagram_manage_contents. Lleva: " + ", ".join(permisos()), "warning")
        return
    medios = todos()
    # Seguro: solo se borra lo que sigue teniendo otro igual que se queda.
    sobran = {m["permalink"].rstrip("/").split("/")[-1]: m for g in grupos(medios) for m in g}
    for g in grupos(medios):
        if all(m["permalink"].rstrip("/").split("/")[-1] in quiero for m in g):
            quiero.discard(g[0]["permalink"].rstrip("/").split("/")[-1])
    bien, mal = 0, []
    quedan = sorted(quiero & set(sobran))
    if not quedan:
        supa.inserta("ig_publicaciones", [{"tipo": "nota", "origen_id": fin, "estado": "descartado"}], "origen_id")
        _nota("no queda ningun repetido por borrar")
        return
    for cod in quedan[:limite]:
        r = ig.requests.delete("%s/%s/%s" % (ig.API_FACEBOOK, ig.VERSION, sobran[cod]["id"]), params={"access_token": token}, timeout=60)
        if r.ok and (r.json() or {}).get("success"):
            bien += 1
            continue
        e = (r.json().get("error") or {}) if r.headers.get("content-type", "").startswith("application/json") else {}
        mal.append("%s: %s (%s)" % (cod, e.get("message", r.status_code), e.get("error_subcode")))
        if ig.es_freno("(code=%s," % e.get("code")):
            break
    _nota("borrados %d de %d%s" % (bien, len(quedan), " | fallos: " + "; ".join(mal)[:1500] if mal else ""), "warning" if mal else "notice")


if __name__ == "__main__":
    borra() if "--borrar" in sys.argv else mira()
