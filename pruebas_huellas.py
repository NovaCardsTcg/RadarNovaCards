"""Pruebas de huellas_cartas.py: py -3 pruebas_huellas.py

La huella de una imagen fija tiene que dar siempre lo mismo, y el formato tiene
que ser el que lee la app (decodificaHuella en app/src/lib/escaner.ts; la app
comprueba la misma cadena en functions/_lib/pruebas.test.ts).
"""
from PIL import Image

import huellas_cartas as h

mal = 0


def comprueba(nombre, ok):
    global mal
    print(("  ok   " if ok else "  MAL  ") + nombre)
    mal += not ok


# Imagen de prueba: degradado horizontal de negro a blanco (cada fila igual)
# con un cuadrado rojo arriba a la izquierda.
img = Image.new("RGB", (200, 280))
for x in range(200):
    for y in range(280):
        v = int(255 * x / 199)
        img.putpixel((x, y), (255, 0, 0) if x < 60 and y < 80 else (v, v, v))
hu = h.huella_imagen(img)
comprueba("112 caracteres hex", len(hu) == 112 and all(c in "0123456789abcdef" for c in hu))
comprueba("la misma imagen da la misma huella", hu == h.huella_imagen(img.copy()))
bits = bin(int(hu[:16], 16))[2:].zfill(64)
# En el degradado cada celda es mas clara que la de su izquierda: forma = 1 casi siempre.
comprueba("forma: el degradado sube de izquierda a derecha", bits[-8:] == "11111111")
comprueba("color: arriba a la izquierda es rojo", hu[16:22][:2] > "c0" and hu[18:20] < "40")
comprueba("color: abajo a la derecha es casi blanco", int(hu[-6:-4], 16) > 200)
comprueba("codifica: primer bit el mas alto", h.codifica([1] + [0] * 63, [0.0] * 48)[:16] == "8000000000000000")
comprueba("codifica: color redondeado y acotado", h.codifica([0] * 64, [254.6, -3, 300] + [0.0] * 45)[16:22] == "ff00ff")
comprueba("url: TCGdex con /low.webp", h.url_imagen("https://assets.tcgdex.net/es/sv/sv03.5/006") == "https://assets.tcgdex.net/es/sv/sv03.5/006/low.webp")
comprueba("url: TCGplayer tal cual", h.url_imagen("https://tcgplayer-cdn.tcgplayer.com/product/717607_200w.jpg").endswith("_200w.jpg"))
print("CADENA PARA LA APP:", h.codifica([1, 0] * 32, [10.0, 20.0, 30.0] * 16))
print("TODO OK" if not mal else "%d MAL" % mal)
raise SystemExit(1 if mal else 0)
