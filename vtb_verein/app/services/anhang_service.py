"""
AnhangService – Generischer Datei-Speicher-Service

Handles actual file I/O for attachments. Domain-agnostic — used by
TicketService today, prepared for KassenbuchService (Belege) later.

Env-Vars (read by caller, passed into __init__):
  VTB_UPLOAD_PATH   – Speicherpfad (default: uploads/)
  VTB_MAX_UPLOAD_MB – Max. Dateigröße in MB (s. max_upload_mb())
"""
import io
import logging
import math
import os
from pathlib import Path

logger = logging.getLogger(__name__)

STANDARD_MAX_MB = 20


def max_upload_mb() -> int:
    """Anhang-Grenze in MB aus der Env — die eine Quelle dafür.

    Sie wird an drei Stellen gebraucht: hier beim Anlegen des Dienstes, im
    Endpunkt, der prüft, und im Frontend, das dem Nutzer vorab sagt, was passt.
    Das Frontend bekommt sie über /api/app-info, statt sie ein zweites Mal
    hinzuschreiben — genau daran ist es schon einmal auseinandergelaufen: Der
    Server nahm 20 MB, das AnhangPanel lehnte weiter bei 10 ab, weil dort eine
    eigene Zahl als Prop-Default stand.

    Unsinnige Werte fallen auf den Standard zurück, statt die App mit einer
    kaputten Env gar nicht erst starten zu lassen.
    """
    try:
        wert = int(os.getenv('VTB_MAX_UPLOAD_MB', str(STANDARD_MAX_MB)))
    except ValueError:
        return STANDARD_MAX_MB
    return wert if wert > 0 else STANDARD_MAX_MB

ERLAUBTE_MIME_TYPEN: set[str] = {
    'image/jpeg',
    'image/png',
    'image/gif',
    'image/webp',
    'application/pdf',
}


class DateitypNichtErlaubtError(Exception):
    pass


class DateiZuGrossError(Exception):
    pass


# Obergrenze für die Pixelzahl eines hochgeladenen Bildes. Die Byte-Grenze
# (VTB_MAX_UPLOAD_MB) schützt hier nicht: Ein JPEG mit 10000 × 8000 einfarbigen
# Pixeln wiegt gut 1 MB, dekodiert aber 240 MB – samt Kopien für Drehung,
# Farbraum und PDF-Hash lief ein einziger Upload in das Speicherlimit des
# Containers (512 MB), und der OOM-Killer beendete die App für alle. Pillows
# eigener Bombenschutz greift erst ab 179 Mio. Pixeln.
#
# 50 MPx lassen echte Handyfotos durch, auch den 48-MP-Modus aktueller
# Telefone; das ist die Größenordnung, die ein Beleg-Foto nie überschreitet.
MAX_BILD_PIXEL = 50_000_000


class BildZuGrossError(DateiZuGrossError):
    """Das Bild hat zu viele Pixel – unabhängig davon, wie klein die Datei ist.

    Unterklasse von :class:`DateiZuGrossError`, damit jeder Upload-Endpunkt, der
    zu große Dateien schon mit 422 beantwortet, auch diesen Fall abdeckt.
    """


def oeffne_bild(inhalt: bytes, max_pixel: int = MAX_BILD_PIXEL):
    """Bild öffnen und die Pixelzahl prüfen, *bevor* irgendetwas dekodiert wird.

    ``Image.open`` liest nur den Dateikopf; erst ``load()``, ``convert()``,
    ``resize()`` & Co. dekodieren. Die Prüfung hier kostet also nichts, und alles
    danach arbeitet mit einem Bild, dessen Speicherbedarf feststeht.
    """
    from PIL import Image

    bild = Image.open(io.BytesIO(inhalt))
    breite, hoehe = bild.size
    if breite * hoehe > max_pixel:
        bild.close()
        raise BildZuGrossError(
            f"Das Bild ist mit {breite} × {hoehe} Pixeln zu groß "
            f"(höchstens {max_pixel / 1_000_000:.0f} Megapixel).")
    return bild


class AnhangService:

    def __init__(self, upload_path: str, max_mb: int | None = None,
                 max_bild_pixel: int = MAX_BILD_PIXEL):
        self._max_bild_pixel = max_bild_pixel
        max_mb = max_upload_mb() if max_mb is None else max_mb
        self._upload_path = Path(upload_path)
        self._max_bytes = max_mb * 1024 * 1024
        self._upload_path.mkdir(parents=True, exist_ok=True)

    @property
    def upload_path(self) -> Path:
        return self._upload_path

    @property
    def max_mb(self) -> int:
        return self._max_bytes // (1024 * 1024)

    @property
    def max_bytes(self) -> int:
        """Obergrenze in Bytes – für das gestückelte Einlesen beim Upload, das
        abbrechen muss, *bevor* die ganze Datei im Speicher liegt."""
        return self._max_bytes

    def validiere(self, mime_type: str, dateigroesse: int) -> None:
        """Wirft DateitypNichtErlaubtError oder DateiZuGrossError."""
        if mime_type not in ERLAUBTE_MIME_TYPEN:
            erlaubt = ', '.join(sorted(ERLAUBTE_MIME_TYPEN))
            raise DateitypNichtErlaubtError(
                f"Dateityp '{mime_type}' ist nicht erlaubt. Erlaubt: {erlaubt}"
            )
        if dateigroesse > self._max_bytes:
            raise DateiZuGrossError(
                f"Datei ist zu groß ({dateigroesse / 1024 / 1024:.1f} MB). "
                f"Maximum: {self.max_mb} MB."
            )

    def schreibe(self, stored_name: str, inhalt: bytes | io.BytesIO) -> None:
        """
        Schreibt Dateiinhalt atomisch auf Disk (temp → rename).
        Wirft IOError bei Schreibfehler.
        """
        if isinstance(inhalt, io.BytesIO):
            data = inhalt.read()
        else:
            data = inhalt

        ziel = self._upload_path / stored_name
        tmp = self._upload_path / (stored_name + '.tmp')
        try:
            tmp.write_bytes(data)
            tmp.rename(ziel)
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            raise IOError(f"Schreibfehler für '{stored_name}': {exc}") from exc

    def loesche(self, stored_name: str) -> bool:
        """Löscht Datei von Disk. Gibt True zurück wenn sie existierte. Kein Exception-Raise."""
        pfad = self._upload_path / stored_name
        try:
            pfad.unlink()
            return True
        except FileNotFoundError:
            return False
        except Exception as exc:
            logger.error("Konnte Anhang '%s' nicht löschen: %s", stored_name, exc)
            return False

    def existiert(self, stored_name: str) -> bool:
        return (self._upload_path / stored_name).is_file()

    def get_pfad(self, stored_name: str) -> Path:
        return self._upload_path / stored_name

    def lese(self, stored_name: str) -> bytes | None:
        pfad = self._upload_path / stored_name
        if not pfad.is_file():
            return None
        return pfad.read_bytes()

    def _verkleinert_dekodieren(self, inhalt: bytes, max_dimension: int):
        """Bild als RGB, EXIF-gedreht, lange Kante höchstens ``max_dimension``.

        Drei Vorkehrungen gegen Bilder, die klein wiegen und riesig dekodieren:

        * die Pixelgrenze (:func:`oeffne_bild`) vor jedem Dekodieren,
        * **erst verkleinern, dann drehen und umfärben**: ``thumbnail`` arbeitet an
          Ort und Stelle, Drehung und RGB-Wandlung legen danach nur noch Kopien
          des kleinen Bildes an. In der umgekehrten Reihenfolge entstanden drei
          volle Kopien – ein 49-MPx-PNG brauchte so über 600 MB,
        * bei JPEG ``draft()`` auf die Zielgröße: Der Decoder liefert gleich 1/2,
          1/4 oder 1/8 der Größe, statt alles auszupacken und danach wegzuwerfen –
          ein 48-MP-Foto braucht so 90 statt über 400 MB. ``draft`` wählt nie
          kleiner als angefragt, LANCZOS bekommt also immer genug Pixel. Das
          ``draft`` in ``thumbnail`` selbst hilft hier wenig: Es lässt Faktor 2
          Reserve und dekodierte dasselbe Foto mit über 300 MB.

        Die EXIF-Ausrichtung bleibt beim Verkleinern am Bild hängen; gedreht wird
        danach. Die lange Kante bleibt dabei die lange Kante, ``max_dimension``
        gilt also auch für das gedrehte Bild.
        """
        from PIL import Image, ImageOps

        img = oeffne_bild(inhalt, self._max_bild_pixel)
        ratio = max_dimension / max(img.width, img.height)
        if ratio < 1.0 and img.format == 'JPEG':
            img.draft('RGB', (math.ceil(img.width * ratio), math.ceil(img.height * ratio)))
        if img.mode in ('P', '1'):
            # Palette/1-Bit skaliert Pillow nur mit NEAREST – vorher wandeln,
            # sonst würde die Verkleinerung pixelig.
            img = img.convert('RGB')
        img.thumbnail((max_dimension, max_dimension), Image.LANCZOS)
        return ImageOps.exif_transpose(img).convert('RGB')

    def bild_zu_pdf(self, inhalt: bytes, max_dimension: int = 1800) -> bytes:
        """Konvertiert ein Bild zu einem komprimierten A4-PDF.

        Das Bild wird auf max_dimension Pixel (längste Seite) skaliert,
        als JPEG mit Qualität 80 komprimiert und mittig auf einer A4-Seite eingebettet.

        Hinweis: Aktuell ungenutzt – Kassenbuch-Belege werden seit der Umstellung
        per ``bild_zu_jpeg`` direkt als JPEG gespeichert (kleiner, mobil-vorschaubar).
        Bewusst als Fallback beibehalten, falls wieder auf PDF-Belege umgestellt wird.
        """
        from reportlab.pdfgen import canvas
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.utils import ImageReader

        img = self._verkleinert_dekodieren(inhalt, max_dimension)

        jpeg_buf = io.BytesIO()
        img.save(jpeg_buf, format='JPEG', quality=80, optimize=True)
        jpeg_buf.seek(0)

        page_w, page_h = A4
        margin = 20  # Punkte
        max_w = page_w - 2 * margin
        max_h = page_h - 2 * margin

        img_ratio = img.width / img.height
        if img_ratio > max_w / max_h:
            draw_w = max_w
            draw_h = draw_w / img_ratio
        else:
            draw_h = max_h
            draw_w = draw_h * img_ratio

        x = (page_w - draw_w) / 2
        y = (page_h - draw_h) / 2

        pdf_buf = io.BytesIO()
        c = canvas.Canvas(pdf_buf, pagesize=A4)
        c.drawImage(ImageReader(jpeg_buf), x, y, draw_w, draw_h)
        c.save()

        return pdf_buf.getvalue()

    def bild_zu_jpeg(
        self, inhalt: bytes, max_dimension: int = 1800, qualitaet: int = 80
    ) -> bytes:
        """Skaliert ein Bild herunter und gibt es als komprimiertes JPEG zurück.

        Das Bild wird EXIF-rotationskorrekt auf max_dimension Pixel an der
        längsten Seite verkleinert und als JPEG (optimize=True) gespeichert.
        """
        img = self._verkleinert_dekodieren(inhalt, max_dimension)

        buf = io.BytesIO()
        img.save(buf, format='JPEG', quality=qualitaet, optimize=True)
        return buf.getvalue()
