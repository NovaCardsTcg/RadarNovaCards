# -*- coding: utf-8 -*-
"""Video de TikTok con voz y subtitulos, a partir de las diapositivas de un post.

- Voz: Piper (sintesis local, sin claves ni cuentas) con la voz espanola
  es_ES-davefx-medium, de licencia CC0. Se baja la primera vez (~60 MB) a
  PIPER_DIR o ~/.cache/piper; en GitHub Actions se guarda en la cache.
- Guion: una frase por escena, escrita aqui con los datos de la diapositiva
  (precio, tienda, descuento...). Cada escena dura lo que tarda en decirse.
- Subtitulos: el mismo guion, en trozos de 2 a 4 palabras, grabados en el video
  (ASS + libass del ffmpeg de imageio) arriba, donde TikTok no pone botones.
- Sin musica: el sonido en tendencia se lo pone Miquel al subirlo en la app.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import wave
from pathlib import Path

import requests

from . import render

VOZ = "es_ES-davefx-medium"
URL_VOZ = "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_ES/davefx/medium/"
URL_FUENTE = "https://cdn.jsdelivr.net/fontsource/fonts/baloo-2@latest/latin-800-normal.ttf"  # OFL, ExtraBold
FPS = 30
PAUSA = 0.35       # silencio tras cada frase
MINIMO = 1.8       # una escena nunca dura menos que esto
_VOZ = None


def _cache() -> Path:
    d = Path(os.environ.get("PIPER_DIR") or Path.home() / ".cache" / "piper")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _baja(url: str, destino: Path) -> Path:
    if not destino.exists() or destino.stat().st_size == 0:
        r = requests.get(url, timeout=300)
        r.raise_for_status()
        destino.write_bytes(r.content)
    return destino


def _voz():
    global _VOZ
    if _VOZ is None:
        from piper import PiperVoice
        modelo = _baja(URL_VOZ + VOZ + ".onnx", _cache() / (VOZ + ".onnx"))
        _baja(URL_VOZ + VOZ + ".onnx.json", _cache() / (VOZ + ".onnx.json"))
        _VOZ = PiperVoice.load(str(modelo))
    return _VOZ


# ---------------------------------------------------------------- guion

def _sin_html(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def _euros(s: str) -> str:
    """'16,36 €' -> '16 euros con 36'; '119,00 €' -> '119 euros' (asi lo lee bien la voz)."""
    def una(m):
        e, c = m.group(1).replace(".", ""), m.group(2)
        return "%s euros" % e if not c or c == "00" else "%s euros con %s" % (e, c.lstrip("0") or "0")
    return re.sub(r"(\d[\d.]*)(?:,(\d{1,2}))?\s*€", una, s or "")


def _corto(titulo: str, palabras: int = 8) -> str:
    """Los titulos de tienda son kilometricos: hasta el primer separador y 8 palabras."""
    trozos = [x for x in re.split(r"\s+[-|–]\s+|:\s|\s\(|\s\[|,\s", titulo or "") if x.strip()]
    t = trozos[0] if trozos else ""
    # "Ravensburger - Disney Lorcana..." -> la marca sola no dice nada: se suma el trozo siguiente.
    if len(t.split()) < 3 and len(trozos) > 1:
        t += " " + trozos[1]
    return " ".join(t.split()[:palabras])


def frase(d: dict) -> str:
    t = d.get("tipo")
    if t == "portada":
        sub = re.sub(r"\s*Desliza.*$", "", _sin_html(d.get("sub")))
        return "%s. %s" % (_sin_html(d.get("titulo")), sub) if sub else _sin_html(d.get("titulo")) + "."
    if t == "producto":
        tienda = re.sub(r"\.(es|com)$", "", d.get("tienda") or "")
        f = "%s, a %s en %s" % (_corto(d.get("titulo")), _euros(d.get("precio")), tienda)
        if d.get("descuento"):
            f += ", un %d por ciento menos" % d["descuento"]
        elif d.get("aviso") == "reposicion":
            f += ", y vuelve a haber stock"
        return f + "."
    if t == "carta":
        f = "%s, de %s: %s." % (d.get("nombre"), d.get("coleccion"), _euros(d.get("precio")))
        m = re.search(r"\+(\d+)%", d.get("extra") or "")
        return f[:-1] + ", sube un %s por ciento." % m.group(1) if m else f
    if t == "lanzamiento":
        return "%s, de %s. Sale el %s, %s." % (d.get("nombre"), d.get("juego"), d.get("fecha"), d.get("cuenta"))
    if t == "cta":
        return "Todos los chollos, al momento, en cromeltcg punto com."
    partes = [_sin_html(str(d.get(k) or "")) for k in ("titulo", "sub", "texto")]
    return ". ".join(p for p in partes if p) or "Cromel TCG."


def _limpia_voz(s: str) -> str:
    s = re.sub(r"[\U0001F000-\U0001FAFF☀-➿→←✓★▲▼·•#]", " ", s)
    s = s.replace("cromeltcg.com", "cromeltcg punto com").replace("%", " por ciento").replace("&", " y ")
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------- audio

def _habla(texto: str, ruta: Path) -> float:
    with wave.open(str(ruta), "wb") as w:
        _voz().synthesize_wav(texto, w)
    with wave.open(str(ruta), "rb") as w:
        return w.getnframes() / w.getframerate()


def _une_audio(rutas: list[Path], duraciones: list[float], salida: Path) -> None:
    """Una sola pista: cada frase y silencio hasta que acaba su escena."""
    with wave.open(str(rutas[0]), "rb") as w:
        params = w.getparams()
    paso = params.sampwidth * params.nchannels
    with wave.open(str(salida), "wb") as out:
        out.setparams(params)
        for r, dur in zip(rutas, duraciones):
            with wave.open(str(r), "rb") as w:
                datos = w.readframes(w.getnframes())
            total = int(dur * params.framerate) * paso
            out.writeframes(datos[:total] + b"\x00" * max(0, total - len(datos)))


# ---------------------------------------------------------------- subtitulos

def _t(seg: float) -> str:
    cs = int(round(seg * 100))
    return "%d:%02d:%02d.%02d" % (cs // 360000, cs // 6000 % 60, cs // 100 % 60, cs % 100)


def _trozos(texto: str) -> list[str]:
    palabras, out, actual = texto.split(), [], []
    for p in palabras:
        actual.append(p)
        if len(actual) >= 4 or (len(actual) >= 2 and re.search(r"[.,:;!?]$", p)) or len(" ".join(actual)) > 22:
            out.append(" ".join(actual))
            actual = []
    if actual:
        out.append(" ".join(actual))
    return out


def _subtitulos(frases: list[str], hablas: list[float], duraciones: list[float], salida: Path) -> None:
    cab = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n\n"
           "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
           "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
           "Alignment, MarginL, MarginR, MarginV, Encoding\n"
           "Style: S,Baloo 2 ExtraBold,104,&H00FFFFFF,&H00FFFFFF,&H00271807,&H64000000,0,0,0,0,100,100,0,0,1,9,4,8,60,60,225,1\n\n"
           "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    lineas, inicio = [], 0.0
    for texto, habla, dur in zip(frases, hablas, duraciones):
        trozos = _trozos(texto)
        letras = sum(len(x) for x in trozos) or 1
        t = inicio
        for x in trozos:
            d = habla * len(x) / letras
            # El trozo con cifras, en el turquesa de la marca.
            color = r"{\c&HE5EB2E&}" if re.search(r"\d", x) else ""
            lineas.append("Dialogue: 0,%s,%s,S,,0,0,0,,%s%s" % (_t(t), _t(t + d), color, x.replace("{", "(").replace("}", ")")))
            t += d
        inicio += dur
    salida.write_text(cab + "\n".join(lineas) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- video

def video(escenas: list[dict], carpeta: Path) -> Path:
    """MP4 vertical 1080x1920 con voz y subtitulos. Deja tambien 01.jpg... en carpeta."""
    import imageio_ffmpeg

    escenas = [dict(d, pide="Gratis y sin registrarte") if d.get("tipo") == "cta" else d for d in escenas]
    fotos = render.dibuja(escenas, carpeta, alto=1920)
    # dibuja quita las escenas sin foto: el guion sale de las que quedan, en el mismo orden.
    quedan = render._prepara(escenas)[:10]  # las imagenes ya estan en cache
    frases = [_limpia_voz(frase(d)) for d in quedan][:len(fotos)]
    wavs, hablas = [], []
    for i, f in enumerate(frases):
        r = carpeta / ("voz%02d.wav" % i)
        hablas.append(_habla(f, r))
        wavs.append(r)
    duraciones = [max(h + PAUSA, MINIMO) for h in hablas]
    _une_audio(wavs, duraciones, carpeta / "voz.wav")
    _subtitulos(frases, hablas, duraciones, carpeta / "subs.ass")
    fuentes = carpeta / "fuentes"
    fuentes.mkdir(exist_ok=True)
    try:
        _baja(URL_FUENTE, _cache() / "Baloo2-800.ttf")
        (fuentes / "Baloo2-800.ttf").write_bytes((_cache() / "Baloo2-800.ttf").read_bytes())
    except requests.RequestException as e:
        print("[tiktok] sin la fuente Baloo 2, subtitulos con la de serie: %s" % e)

    entradas, filtros = [], []
    for i, (f, dur) in enumerate(zip(fotos, duraciones)):
        marcos = int(round(dur * FPS))
        entradas += ["-i", f.name]
        filtros.append("[%d:v]scale=1188:2112,zoompan=z='min(zoom+0.0007,1.1)':x='iw/2-(iw/zoom/2)':"
                       "y='ih/2-(ih/zoom/2)':d=%d:s=1080x1920:fps=%d,format=yuv420p[v%d]" % (i, marcos, FPS, i))
    n = len(fotos)
    filtros.append("".join("[v%d]" % i for i in range(n)) + "concat=n=%d:v=1:a=0[c]" % n)
    filtros.append("[c]subtitles=subs.ass:fontsdir=fuentes[v]")
    # El ffmpeg del sistema (en GitHub, el de apt) trae libass seguro; si no, el de imageio.
    exe = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()

    def monta(filtros_v: list[str]) -> None:
        orden = [exe, "-y", "-loglevel", "error", *entradas, "-i", "voz.wav",
                 "-filter_complex", ";".join(filtros_v), "-map", "[v]", "-map", "%d:a" % n,
                 "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
                 "-shortest", "-movflags", "+faststart", "tiktok.mp4"]
        subprocess.run(orden, check=True, timeout=600, cwd=str(carpeta))

    try:
        monta(filtros)
    except subprocess.CalledProcessError:
        # Mejor un video sin subtitulos que ninguno.
        print("::warning title=tiktok::este ffmpeg no sabe grabar subtitulos; sale sin ellos")
        monta(filtros[:-2] + [filtros[-2].replace("[c]", "[v]")])
    return carpeta / "tiktok.mp4"
