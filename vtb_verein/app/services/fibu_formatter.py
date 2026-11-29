"""FBASC-Formatter (hmd.rewe): rendert FibuExportPosition-Listen zur Datei `fbasc.hia`.

Aufbau laut „Schnittstellenbeschreibung FBASC Format" (hmd, Stand 21.11.2025): Felder
00..70 (genutzt bis 48 + 59 Mailadresse + 70 abw. Kontoinhaber), Trennzeichen `;`,
Zeilenende CR+LF, leere Felder bleiben leer (`;;`), Betrag `n,nn` (Komma), Datum
`TT.MM.JJJJ`. Encoding UTF-8 (mit dem Nutzer abgestimmt). Beträge sind immer positiv –
das Vorzeichen steckt im S/H-Kennzeichen (Feld 03).

Eine Datei je Wirtschaftsjahr: Die Fibu führt jedes Wirtschaftsjahr als eigenen
Buchungskreis und liest eine Datei nur in eines davon ein. Alle Exporte rendern
deshalb über `render_je_wirtschaftsjahr` und legen je Jahr eine `fbasc_<Jahr>.hia`
ab (`fbasc_2025.hia`, `fbasc_2026.hia`). Maßgeblich ist das Jahr des Belegdatums
(Feld 10); Wirtschaftsjahr = Kalenderjahr.
"""
from datetime import date
from typing import Optional

from app.models.fibu import FibuExportPosition

# Name ohne Jahr: nur noch für Positionen ohne lesbares Belegdatum (dürfte es nicht
# geben – Feld 10 ist bei allen Exporten Pflicht) und als Name eines leeren Laufs.
FBASC_DATEINAME = "fbasc.hia"
_FELD_ANZAHL = 71          # Felder 00..70 (59 Mailadresse, 70 abw. Kontoinhaber)
_SEP = ";"
_EOL = "\r\n"

# Feld 12 (Buchungstext) fasst laut Schnittstellenbeschreibung 250 Zeichen. Seit
# der Buchungstext den Namen der Person mitführt, kann er theoretisch anwachsen –
# gekappt wird am Ende, also trifft es den Namen und nicht die Bezeichnung.
_MAX_BUCHUNGSTEXT = 250

# Feld 22 (Name) fasst laut Schnittstellenbeschreibung 50 Zeichen. Bei Mitgliedern
# fällt das nie ins Gewicht; seit die Rechnungen externe Aussteller mitbringen,
# steht dort aber ein frei erfasster Firmenname („Sportartikel Großhandel Sachsen
# GmbH & Co. KG"), der die Grenze reißen kann.
_MAX_NAME = 50


def _datum(iso) -> str:
    """Datum → TT.MM.JJJJ; leer/ungültig → ''.

    Akzeptiert ISO-Strings ebenso wie date/datetime-Objekte (Postgres liefert für
    DATE/TIMESTAMP-Spalten Objekte statt Strings)."""
    if not iso:
        return ""
    if isinstance(iso, date):  # datetime ist Subklasse von date
        return iso.strftime("%d.%m.%Y")
    try:
        return date.fromisoformat(str(iso)[:10]).strftime("%d.%m.%Y")
    except (ValueError, TypeError):
        return ""


def _betrag(value: float) -> str:
    """Immer positiv, 2 Nachkommastellen, Komma als Dezimaltrenner."""
    return f"{abs(value):.2f}".replace(".", ",")


def _clean(value) -> str:
    """Feldwert säubern: kein Trennzeichen/Zeilenumbruch in einer Zelle."""
    if value is None:
        return ""
    return str(value).replace(_SEP, ",").replace("\r", " ").replace("\n", " ").strip()


def _land(value: Optional[str]) -> str:
    """FBASC-Länderkennung (max. 3 Zeichen); Fallback DE."""
    land = (value or "").strip()
    return land if 0 < len(land) <= 3 else "DE"


def felder(p: FibuExportPosition) -> list[str]:
    """Baut die 49 FBASC-Felder (Index = Feldnummer) für eine Position."""
    f = [""] * _FELD_ANZAHL
    f[0] = _clean(p.konto)              # Kontonummer (Debitor/Personenkonto)
    f[1] = _clean(p.gegenkonto)         # Gegenkonto (Erlös-Sachkonto)
    f[2] = _betrag(p.betrag)            # Betrag
    f[3] = p.soll_haben                 # S/H
    f[4] = _clean(p.belegnummer)        # Belegnummer (OPOS)
    f[5] = _clean(p.belegnummer2)       # Belegnummer 2 (intern: Kennung des Postens)
    f[6] = _clean(p.steuerschluessel)   # Steuerschlüssel (i.d.R. leer)
    if p.kostenstelle is not None:      # Kostenträger (08) nur mit Kostenstelle (07)
        f[7] = _clean(p.kostenstelle)
        if p.kostentraeger is not None:
            f[8] = _clean(p.kostentraeger)
    f[10] = _datum(p.belegdatum)        # Belegdatum
    f[11] = _datum(p.faelligkeitsdatum)  # Fälligkeitsdatum
    f[12] = _clean(p.buchungstext)[:_MAX_BUCHUNGSTEXT]   # Buchungstext (max. 250)
    f[17] = "E"                         # Währung EURO
    f[19] = p.kontenart or "D"          # Kontenart 'D' Debitor | 'K' Kreditor (ÜL-Honorar)
    f[20] = _clean(p.suchname)          # Suchname (Adresscode)
    f[22] = _clean(p.nachname)[:_MAX_NAME]   # Name (max. 50)
    f[24] = _clean(p.strasse)           # Straße
    f[25] = _clean(p.plz)               # PLZ
    f[26] = _clean(p.ort)               # Ort
    f[27] = _land(p.land)               # Land
    if p.lastschrifteinzug is not None:
        f[36] = _clean(p.lastschrifteinzug)  # Lastschrifteinzug (0 = aus, 1 = Lastschrift)
    f[39] = _clean(p.dokument)          # Dokument zur Erfassung (Belegdateiname, z.B. B12.pdf)
    f[40] = _clean(p.iban)              # IBAN
    f[41] = _clean(p.bic)              # BIC
    f[43] = _clean(p.vorname)           # Vorname (Erweiterung zu Feld 22)
    f[47] = _clean(p.mandatsref)        # Mandatsreferenznummer
    f[48] = _datum(p.mandatsdatum)      # Datum der Mandatsreferenz
    f[59] = _clean(p.mailadresse)       # Mailadresse Personenkonto
    f[70] = _clean(p.kontoinhaber)      # Abweichender Kontoinhaber (zur IBAN)
    return f


def render_zeile(p: FibuExportPosition) -> str:
    return _SEP.join(felder(p))


def render(positionen: list[FibuExportPosition]) -> bytes:
    """Rendert die komplette `fbasc.hia` (UTF-8, CR+LF je Satz)."""
    text = "".join(render_zeile(p) + _EOL for p in positionen)
    return text.encode("utf-8")


def wirtschaftsjahr(p: FibuExportPosition) -> Optional[int]:
    """Wirtschaftsjahr einer Position = Jahr des Belegdatums; unlesbar → None."""
    datum = _datum(p.belegdatum)
    return int(datum[-4:]) if datum else None


def dateiname(jahr: Optional[int]) -> str:
    """`fbasc_<Jahr>.hia`; ohne Jahr der alte Name `fbasc.hia`."""
    return f"fbasc_{jahr}.hia" if jahr is not None else FBASC_DATEINAME


def render_je_wirtschaftsjahr(positionen: list[FibuExportPosition]) -> dict[str, bytes]:
    """Rendert je Wirtschaftsjahr eine eigene Datei: {'fbasc_2026.hia': bytes, …}.

    Aufsteigend nach Jahr; innerhalb eines Jahres bleibt die Reihenfolge der
    Positionen erhalten – 0,00-Zeilen für Zusatzbelege tragen das Belegdatum ihrer
    Hauptzeile und landen so in derselben Datei wie sie. Ohne Positionen gibt es
    eine leere `fbasc.hia`, damit ein (Re-)Download nicht ins Leere läuft."""
    if not positionen:
        return {FBASC_DATEINAME: render([])}
    gruppen: dict[Optional[int], list[FibuExportPosition]] = {}
    for p in positionen:
        gruppen.setdefault(wirtschaftsjahr(p), []).append(p)
    reihenfolge = sorted(gruppen, key=lambda j: (j is None, j or 0))
    return {dateiname(j): render(gruppen[j]) for j in reihenfolge}
