"""Bilder, die klein wiegen und riesig dekodieren (Sicherheitscheck 2026-12).

Die Upload-Grenzen zählten nur Bytes. Ein 1-MB-JPEG mit 10000 × 8000 Pixeln trieb
den Scanner-Endpunkt auf rund 800 MB und den Beleg-Upload (``bild_zu_jpeg``) auf
rund 670 MB – beides über dem Speicherlimit des Containers (512 MB). Der
OOM-Killer beendete dann die App für alle; für den Scanner genügte eine Anmeldung.

Abgesichert wird:
  * die Pixelgrenze greift am Bildkopf, bei einer Datei von wenigen hundert Byte –
    das ist der eigentliche Angriff, nicht ein großes Foto,
  * sie meldet sich mit einer Fehlerklasse, die die Upload-Router schon als 422
    behandeln,
  * ``bild_zu_jpeg`` liefert nach dem Umbau (verkleinern vor drehen/umfärben,
    ``draft`` für JPEG) weiter dasselbe: Größe, EXIF-Drehung, Palette-Bilder.

Den Speicherbedarf selbst prüft kein Test (zu wacklig über Plattformen hinweg);
gemessen am 2026-12-18 in eigenen Prozessen: 80-MPx-Bombe 820/668 MB → 56 MB
(abgelehnt), 48-MP-Foto 427 → 86 MB, 49-MPx-PNG 426 → 300 MB.
"""
import io
import struct
import sys
import zlib
from pathlib import Path

import pytest
from PIL import Image

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.services.anhang_service import (  # noqa: E402
    MAX_BILD_PIXEL, AnhangService, BildZuGrossError, DateiZuGrossError,
)
from app.services.scan_pdf_service import (  # noqa: E402
    MAX_SEITE_PIXEL, ScanFehlerError, ScanPdfService,
)


def _png_bombe(breite: int, hoehe: int) -> bytes:
    """Gültiger PNG-Kopf mit beliebigen Maßen – die Datei bleibt winzig.

    Der Bildstrom ist absichtlich viel zu kurz: Die Grenze muss greifen, bevor
    irgendjemand versucht, ihn zu dekodieren.
    """
    def chunk(typ: bytes, daten: bytes) -> bytes:
        return (struct.pack(">I", len(daten)) + typ + daten
                + struct.pack(">I", zlib.crc32(typ + daten) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", breite, hoehe, 8, 2, 0, 0, 0)  # 8 bit RGB
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(b"\x00" * 64)) + chunk(b"IEND", b""))


def _jpeg(breite, hoehe, *, orientation=None) -> bytes:
    bild = Image.new("RGB", (breite, hoehe), (200, 100, 50))
    buf = io.BytesIO()
    if orientation is None:
        bild.save(buf, format="JPEG")
    else:
        exif = Image.Exif()
        exif[0x0112] = orientation
        bild.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


@pytest.fixture
def anhaenge(tmp_path):
    return AnhangService(str(tmp_path))


# --------------------------------------------------------------- die Bombe
def test_bombe_ist_wirklich_klein_und_wirklich_gross():
    """Sonst bewiese der Rest nichts: winzige Datei, Maße über beiden Grenzen."""
    bombe = _png_bombe(10_000, 8_000)
    assert len(bombe) < 1_000
    with Image.open(io.BytesIO(bombe)) as kopf:
        assert kopf.size == (10_000, 8_000)
    assert 10_000 * 8_000 > MAX_BILD_PIXEL > MAX_SEITE_PIXEL


def test_beleg_upload_lehnt_bombe_ab(anhaenge):
    with pytest.raises(BildZuGrossError) as e:
        anhaenge.bild_zu_jpeg(_png_bombe(10_000, 8_000))
    assert "10000 × 8000" in str(e.value)


def test_bombe_zaehlt_fuer_die_router_als_zu_grosse_datei(anhaenge):
    """Die Upload-Endpunkte fangen DateiZuGrossError schon als 422 ab."""
    with pytest.raises(DateiZuGrossError):
        anhaenge.bild_zu_jpeg(_png_bombe(10_000, 8_000))


def test_bild_zu_pdf_hat_dieselbe_grenze(anhaenge):
    with pytest.raises(BildZuGrossError):
        anhaenge.bild_zu_pdf(_png_bombe(10_000, 8_000))


def test_scanner_lehnt_bombe_ab():
    with pytest.raises(ScanFehlerError) as e:
        ScanPdfService().baue([_jpeg(100, 100), _png_bombe(5_000, 4_000)])
    assert "Seite 2" in str(e.value) and "5000 × 4000" in str(e.value)


def test_grenzen_sind_einstellbar_und_gelten_genau(tmp_path):
    """Genau auf der Grenze geht es noch, ein Pixel mehr nicht."""
    AnhangService(str(tmp_path), max_bild_pixel=200 * 100).bild_zu_jpeg(_jpeg(200, 100))
    with pytest.raises(BildZuGrossError):
        AnhangService(str(tmp_path), max_bild_pixel=200 * 100 - 1).bild_zu_jpeg(_jpeg(200, 100))
    ScanPdfService(max_seite_pixel=200 * 100).baue([_jpeg(200, 100)])
    with pytest.raises(ScanFehlerError):
        ScanPdfService(max_seite_pixel=200 * 100 - 1).baue([_jpeg(200, 100)])


def test_scanner_seiten_passen_mit_reserve():
    """Der Scanner liefert höchstens 2400 px lange Kante – das Quadrat ist der Größtfall."""
    assert 2400 * 2400 * 2 <= MAX_SEITE_PIXEL


# ------------------------------------------- bild_zu_jpeg bleibt, was es war
def _masse(jpeg_bytes):
    with Image.open(io.BytesIO(jpeg_bytes)) as b:
        return b.format, b.size, b.mode


def test_grosses_foto_wird_auf_1800_verkleinert(anhaenge):
    assert _masse(anhaenge.bild_zu_jpeg(_jpeg(4000, 3000))) == ("JPEG", (1800, 1350), "RGB")


def test_kleines_bild_wird_nicht_vergroessert(anhaenge):
    assert _masse(anhaenge.bild_zu_jpeg(_jpeg(640, 480)))[1] == (640, 480)


def test_exif_drehung_wird_angewendet(anhaenge):
    """Hochkant fotografiert: Sensor quer, EXIF sagt „90° drehen“ (Orientation 6)."""
    assert _masse(anhaenge.bild_zu_jpeg(_jpeg(4000, 3000, orientation=6)))[1] == (1350, 1800)


def test_palette_png_wird_glatt_verkleinert(anhaenge):
    """Palette-Bilder skaliert Pillow nur mit NEAREST – sie werden vorher gewandelt."""
    bild = Image.new("RGB", (3600, 1800), (255, 255, 255))
    bild.paste((0, 0, 0), (0, 0, 1800, 1800))
    buf = io.BytesIO()
    bild.convert("P").save(buf, format="PNG")
    fmt, groesse, modus = _masse(anhaenge.bild_zu_jpeg(buf.getvalue()))
    assert (fmt, groesse, modus) == ("JPEG", (1800, 900), "RGB")
