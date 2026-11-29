"""
FibuExportService – Delta-/Inkrement-Export der Sollstellungen (Format hmd FBASC).

Ablauf:
1. vorschau()       → Forderungen (Soll) + Gegenbuchungen (Haben) + Validierungsfehler
2. exportieren(...) → Lauf anlegen, fbasc.hia rendern, Quellzeilen als „exportiert" stempeln
3. re_download(id)  → einen früheren Lauf erneut rendern

Wirtschaftsjahre: Je Jahr des Belegdatums entsteht eine eigene `fbasc_<Jahr>.hia`
(s. fibu_formatter.render_je_wirtschaftsjahr). Reicht ein Lauf über einen Jahreswechsel,
kommt er als Zip mit einer Datei je Jahr. Gegenbuchungen tragen das Belegdatum ihrer
Forderung und landen damit im Jahr, in dem die Forderung gebucht wurde.

Belege: Enthält ein Lauf ÜL-Honorare, wird statt der nackten `fbasc_<Jahr>.hia` ein Zip
geliefert – die Datei(en) plus je Abrechnung den Stundennachweis als PDF, dessen Dateiname
in Feld 39 („Dokument zur Erfassung") der ÜL-Zeile steht (Muster: Kassenbuch-Export).
Die Belege werden bei jedem Rendern neu erzeugt; das ist reproduzierbar, weil eine
exportierte Abrechnung gegen Statuswechsel und Löschen gesperrt ist. Beitrags-/Gebühren-
Läufe haben nichts anzuhängen und bleiben eine flache Datei.

Lauf-Storno (zwei Wege, weil die App nicht weiß, ob die Datei schon in die Fibu
eingelesen wurde):
- zuruecknehmen(id) → Un-Export des JÜNGSTEN, noch nicht eingelesenen Laufs: Stempel der
  Quellzeilen lösen, Header soft-deleten → Positionen erscheinen wieder in der Vorschau.
- stornieren(id)    → Gegenbuchungs-Lauf für einen bereits eingelesenen Lauf: neuer Lauf,
  der das Original komplett gegenbucht (S↔H). Original + Storno bleiben rekonstruierbar.

Buchungslogik:
- Forderung = noch nicht exportierte, lebende Sollstellung → Debitor im Soll (S).
- Gegenbuchung = bereits exportierte, danach stornierte/gelöschte Sollstellung → Haben (H),
  damit bereits an die Fibu übergebene Beträge nicht still verschwinden.
- ÜL-Honorar (quelle_typ='ul_abrechnung'): GEGENLÄUFIGE Kreditor-Buchung statt Debitor.
  Eine bestätigte Abrechnung bucht Aufwand (Soll-Sachkonto = Gegenkonto) gegen Kreditor
  (Haben, Kontenart 'K') = einstellungen.ul_kreditor_konto_basis + Mitgliedsnummer; Betrag =
  Summe der Termin-Stunden × eingefrorenem Satz, Kostenstelle aus der Abteilung, kein
  Lastschrifteinzug. Der Storno-Pfad dreht Soll↔Haben wie bei den Debitor-Posten.
  verguetungsart='ohne_verguetung' bucht bewusst 0,00 € statt außen vor zu bleiben – die
  PDF-Aufstellung liegt trotzdem bei, damit die Fibu jeden Stundennachweis sieht.
- Abteilungs-getragene Posten (zahler_typ='abteilung', z.B. Schiedsrichter-Beiträge):
  erzeugen ZWEI Zeilen mit demselben Erlöskonto, getauschter Kostenstelle und gleicher
  Belegnummer (sich ausgleichendes OPOS-Paar auf dem Debitor → kein SEPA-Einzug):
    1. Einbuchung  – Debitor S gegen Erlöskonto, Kostenstelle = Verein  → Verein bekommt Beitrag.
    2. Gegenbuchung – Debitor H gegen Erlöskonto, Kostenstelle = Abteilung → Abteilung zahlt Beitrag.
  Netto fließt kein Geld; der Beitrag wird per Kostenstelle vom Verein auf die Abteilung
  umgebucht. Im Storno-Pfad dreht der S↔H-Tausch beide Zeilen des Paars um.
  Die tragende Abteilung stammt von der Regel/Gebühr selbst; bei Vereinsbeiträgen ohne
  eigene Abteilung (z.B. „Schiedsrichter-Beitrag", der per Bedingung Funktion+Abteilung
  greift) wird sie aus der Bedingung der Regel abgeleitet (bedingung_abteilung_ids, vom
  Repository nach abteilung_id/abteilung_kostenstelle aufgelöst). Nennt die Bedingung
  mehrere verschiedene Abteilungen, ist die Zuordnung nicht eindeutig → Validierungsfehler.

Konten-Auflösung:
- Debitor-Konto (Feld 00) = einstellungen.debitor_konto_basis + mitgliedsnummer
- Gegenkonto (Feld 01)    = Regel/Gebühr.gegenkonto, sonst default_gegenkonto
- Kostenstelle (Feld 07)  = Gebühr-Override → Abteilung → Verein-Default (12)
- Kostenträger (Feld 08)  = Gebühr-Override → default_kostentraeger (1)
- Lastschrift-Kennzeichen (Feld 36) = 1 + Mandatsdaten nur bei zahlungsart='lastschrift';
  andere gesetzte Zahlungsart → 0, damit hmd die Lastschrift abschaltet (s. _lastschrifteinzug).
  Mandatsreferenz (Feld 47) = mitglied.sepa_mandatsref (Altsystem-Import), sonst
  automatisch = Mitgliedsnummer; Mandatsdatum (Feld 48) sonst = Eintrittsdatum.
- Belegnummer (Feld 04) = OPOS-Schlüssel und über die hmd Teil des Lastschrifttexts, daher
  sprechend: Beitrag „Beitrag-<Zeitraum>" (26Q3, 26H2, 2609, 26), Gebühr „Gebuehr-<JJMMTT>"
  (Belegdatum). Alle Beiträge eines Mitglieds im selben Zeitraum teilen sich damit EINEN
  offenen Posten auf seinem Debitor – gewollt; die hmd verträgt beliebig viele Buchungen
  auf dieselbe Belegnummer (auch Nachberechnungen auf ein schon ausgeglichenes Quartal,
  mit dem Verein geklärt 2026-09-29). Die Kennung des Postens (B<id>/G<id>) wandert
  in Feld 05 (intern) und ans Ende des Buchungstexts. Posten, deren Forderung mit einem Lauf
  vor v124 hinausging (belegnummer_schema='id'), behalten B<id>/G<id>, sonst gliche ihre
  Gegenbuchung nichts mehr aus. ÜL-Honorare bleiben U<id> (kein Lastschrifteinzug).
- Belegdatum (Feld 10) = Abrechnungsdatum (Beitrag: created_at der Sollstellung,
  Gebühr: forderung.datum); Fälligkeit (Feld 11) = Belegdatum + NETTOTAGE (10).
"""
import dataclasses
import io
import logging
import re
import zipfile
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from app.models.fibu import FibuExport, FibuExportPosition, FibuEinstellungen
from app.models.ul_stunden import VERGUETUNG_OHNE
from app.services import fibu_formatter
from app.services.ul_stunden_service import ULStundenService

logger = logging.getLogger(__name__)

# Zahlungsziel: Fälligkeit = Belegdatum + NETTOTAGE.
NETTOTAGE = 10

ZIP_MEDIA_TYPE = "application/zip"
HIA_MEDIA_TYPE = "text/plain; charset=utf-8"


@dataclass(frozen=True)
class ExportDatei:
    """Was beim Export herausfällt: entweder die nackte `fbasc_<Jahr>.hia` oder ein Zip
    aus Jahresdateien + Belegen. Trägt den Dateinamen mit, weil er davon abhängt."""
    name: str
    inhalt: bytes

    @property
    def ist_zip(self) -> bool:
        return self.name.endswith('.zip')

    @property
    def media_type(self) -> str:
        return ZIP_MEDIA_TYPE if self.ist_zip else HIA_MEDIA_TYPE


def _date_only(value):
    """Datumsanteil (YYYY-MM-DD) eines Werts; leer → None.

    Akzeptiert ISO-Strings ebenso wie date/datetime-Objekte: Postgres liefert für
    DATE/TIMESTAMP(TZ)-Spalten (z. B. created_at seit v51) date/datetime statt String.
    """
    if not value:
        return None
    if isinstance(value, date):  # datetime ist Subklasse von date
        return value.isoformat()[:10]
    return str(value)[:10]


def _plus_tage(iso, tage):
    """ISO-Datum + n Tage als ISO; leer/ungültig → None."""
    if not iso:
        return None
    try:
        return (date.fromisoformat(iso[:10]) + timedelta(days=tage)).isoformat()
    except (ValueError, TypeError):
        return None


def _lastschrifteinzug(zahlungsart: str, iban: Optional[str],
                       mandatsref: Optional[str]) -> Optional[int]:
    """Feld 36 einer Debitor-Zeile. hmd übernimmt es beim Speichern des Imports in die
    Stammdaten des Debitors (getestet am 29.11.2026, #213):

    - 1 → Bankverbindung + SEPA-Mandat anlegen bzw. überschreiben, Basis-Lastschrift an
    - 0 → Lastschrift aus („Keine Lastschrift verwenden"), Mandat bleibt stehen
    - leer → nichts ändert sich

    Ein leeres Feld reicht für Überweiser also nicht: Wer von Lastschrift auf
    Überweisung wechselt, würde in hmd weiter eingezogen. Leer bleibt das Feld nur,
    wo die App nichts Belastbares weiß – Lastschrift ohne IBAN/Mandat (fehlende Daten
    sollen keinen Einzug in hmd abschalten) und eine nicht gesetzte Zahlungsart (der
    Mitglied-Dialog zeigt sie als Lastschrift an)."""
    if zahlungsart == 'lastschrift':
        return 1 if (iban and mandatsref) else None
    return 0 if zahlungsart else None


def _gegenbuchungs_grund(row: dict) -> Optional[str]:
    """„Storno" oder „Gelöscht" – warum die Gegenbuchung entsteht.

    Beides führt zur selben Haben-Zeile, bedeutet in der App aber Verschiedenes:
    Storno heißt „aufheben und diesmal nicht abrechnen", Löschen heißt „für
    diesen Zeitraum wurde nichts abgerechnet" – Letzteres kommt beim nächsten
    Abrechnungslauf also wieder. Wer den Kontoauszug liest, sieht damit sofort,
    ob er eine erneute Forderung zu erwarten hat.

    Gelöscht schlägt Storno: Beides kann gesetzt sein (erst storniert, dann
    gelöscht), und dann ist das Löschen der jüngere und stärkere Vorgang.
    """
    if row.get('quelle_deleted_at'):
        return 'Gelöscht'
    if row.get('quelle_status') in ('storniert', 'zurueckgezogen'):
        return 'Storno'
    # ÜL-Abrechnungen kennen kein 'storniert': Dort ist jeder Status außer
    # 'bestaetigt' der Grund (s. _COND_UL_STORNO im Repository).
    if row.get('quelle_typ') == 'ul_abrechnung' and row.get('quelle_status'):
        return 'Storno'
    return None


# Alles, was kein Buchstabe/Ziffer/_-. ist, wird zum Bindestrich. Umlaute bleiben:
# Die fbasc.hia ist UTF-8, und Zip-Einträge tragen ihr eigenes UTF-8-Flag – ein
# „Süß" muss hier also nicht entstellt werden. Weg müssen nur das Feldtrennzeichen
# ';' und Pfadzeichen, die im Zip sonst Ordner aufmachen.
_UNZULAESSIG = re.compile(r'[^\w.-]+')


def _namensteil(roh: str) -> str:
    """Zip-/Fibu-tauglicher Namensteil (Umlaute bleiben erhalten)."""
    return _UNZULAESSIG.sub('-', roh or '').strip('-')


def beleg_dateiname(quelle_id: int, nachname: Optional[str]) -> str:
    """Dateiname des ÜL-Stundennachweises im Export-Zip.

    Beginnt mit der Belegnummer (U<id>), damit Datei und Buchungszeile ohne Umweg
    zusammenfinden; der Nachname steht dahinter, damit der Stapel für Menschen
    sortierbar bleibt."""
    name = _namensteil(nachname)
    return f"U{quelle_id}-Stundennachweis{'-' + name if name else ''}.pdf"


def _buchungstext(bezeichnung: str, person: str, grund: Optional[str] = None) -> str:
    """Buchungstext: vorn der Grund einer Gegenbuchung, dann die Bezeichnung,
    hinten der Name der Person.

    Auf dem Kontoauszug der Fibu stand vorher nur „Erwachsenenbeitrag 2026-Q3" —
    wer gemeint ist, verriet erst das Personenkonto, und ob es eine Forderung
    oder deren Rücknahme ist, nur das Vorzeichen. Der Name gehört ans Ende, damit
    die Bezeichnung vorn steht und die Zeilen untereinander lesbar bleiben;
    geschrieben wie im Debitorenstamm („Nachname, Vorname"). Der Grund gehört
    dagegen an den Anfang: Er ist beim Überfliegen einer Kontoauszugsspalte das
    Erste, was man wissen will.

    Die Längengrenze des Felds (250 Zeichen) steht im Formatter, wo das Format
    beschrieben ist — hier wird nicht gekürzt.
    """
    teile = [grund, bezeichnung, person]
    return " ".join(t for t in teile if t).strip()


# Zeitraum-Label der Sollstellung ('2026-Q3', '2026-H2', '2026-09', '2026'), vgl.
# beitrags_service.zeitraum_label.
_ZEITRAUM = re.compile(r'^\d{2}(\d{2})(?:-(Q[1-4]|H[12]|\d{2}))?$')


def _zeitraum_kurz(zeitraum: Optional[str]) -> Optional[str]:
    """'2026-Q3' → '26Q3', '2026-H2' → '26H2', '2026-09' → '2609', '2026' → '26';
    Unbekanntes → None."""
    m = _ZEITRAUM.match((zeitraum or '').strip())
    return f"{m.group(1)}{m.group(2) or ''}" if m else None


def belegnummer(row: dict) -> tuple[str, str]:
    """(Belegnummer für Feld 04, Kennung des Postens) einer Beitrags-/Gebühren-Rohzeile.

    Die Kennung B<id>/G<id> ist die alte Belegnummer. Sie bleibt Feld 04, wenn die
    Forderung mit einem Lauf vor v124 exportiert wurde – Gegenbuchung und Re-Download
    müssen dann dieselbe Nummer tragen wie die eingelesene Forderung – und als
    Rückfall, wenn sich kein Zeitraum/Datum ablesen lässt."""
    kennung = f"{'B' if row['quelle_typ'] == 'beitrag' else 'G'}{row['quelle_id']}"
    if row.get('belegnummer_schema', 'sprechend') != 'sprechend':
        return kennung, kennung
    if row['quelle_typ'] == 'beitrag':
        kurz = _zeitraum_kurz(row.get('periode'))
        return (f"Beitrag-{kurz}" if kurz else kennung), kennung
    datum = _date_only(row.get('belegdatum'))
    return (f"Gebuehr-{datum[2:4]}{datum[5:7]}{datum[8:10]}" if datum else kennung), kennung


def personenkonto(basis: Optional[int], mitgliedsnummer: Optional[int]) -> Optional[int]:
    """Debitor-/Kreditor-Konto = Konto-Basis + Mitgliedsnummer. Fehlt eines von
    beidem, gibt es kein Konto → None (der Export meldet das als Fehler). Auch
    außerhalb des Exports genutzt, z. B. für die Debitor-Spalte der Vorschau."""
    if basis is None or mitgliedsnummer is None:
        return None
    return basis + mitgliedsnummer


def _summe_cent(positionen) -> int:
    """Vorzeichenbehaftete Summe in Cent: Soll positiv, Haben negativ."""
    return sum((1 if p.soll_haben == 'S' else -1) * round(p.betrag * 100) for p in positionen)


def _dedup_fehler(fehler: list[dict]) -> list[dict]:
    """Entfernt Duplikate (gleiche Quelle erzeugt über die zwei Abteilungs-Positionen
    sonst denselben Konto-/Gegenkonto-Fehler doppelt). Reihenfolge bleibt erhalten."""
    gesehen, eindeutig = set(), []
    for f in fehler:
        key = (f['quelle_typ'], f['quelle_id'], f['art'], f['problem'])
        if key not in gesehen:
            gesehen.add(key)
            eindeutig.append(f)
    return eindeutig


class FibuExportFehler(Exception):
    """Export abgebrochen, weil Positionen unvollständig konfiguriert sind."""

    def __init__(self, fehler: list[dict]):
        self.fehler = fehler
        super().__init__(f"{len(fehler)} Position(en) nicht exportierbar")


class FibuExportService:

    def __init__(self, db, verein: Optional[dict] = None):
        """:param verein: Kopfdaten für den ÜL-Beleg ({'name','strasse','plz_ort',
        'registrier_nr'}). Stammen aus der Instanz-Konfiguration und werden von der
        API hereingereicht – die Domänenschicht liest keine Env."""
        self.db = db
        self.verein = verein or {}

    # ------------------------------------------------------------------
    # Öffentliche API
    # ------------------------------------------------------------------

    def vorschau(self) -> dict:
        """Liefert die zu exportierenden Positionen + Validierungsfehler (ohne DB-Schreibzugriff)."""
        einst = self.db.fibu_einstellungen.get()
        neu_rows = self.db.fibu_exporte.list_neue_positionen()
        gegen_rows = self.db.fibu_exporte.list_gegenbuchungen()
        forderungen = [p for r in neu_rows
                       for p in self._positionen_fuer_row(r, 'forderung', einst)]
        gegenbuchungen = [p for r in gegen_rows
                          for p in self._positionen_fuer_row(r, 'gegenbuchung', einst)]
        fehler = self._validieren(forderungen + gegenbuchungen, einst)
        fehler += self._abteilung_fehler(neu_rows + gegen_rows)
        return {'forderungen': forderungen, 'gegenbuchungen': gegenbuchungen,
                'fehler': _dedup_fehler(fehler)}

    def anzahl_offen(self) -> int:
        """Nur die Zahl für den Nav-Hinweis: wie viele Positionen der nächste
        Export enthielte – ohne sie zu rendern oder zu validieren.

        Dieselbe Expansion wie in vorschau(): abteilungs-getragene Posten
        (zahler_typ='abteilung') ergeben ein Soll/Haben-Paar (s. _positionen_fuer_row).
        """
        anzahl = 0
        for row in (self.db.fibu_exporte.list_neue_positionen()
                    + self.db.fibu_exporte.list_gegenbuchungen()):
            if row['quelle_typ'] != 'ul_abrechnung' and row.get('zahler_typ') == 'abteilung':
                anzahl += 2
            else:
                anzahl += 1
        return anzahl

    def exportieren(self, erstellt_von: str) -> tuple[FibuExport, ExportDatei]:
        """Führt den Export-Lauf aus: validiert, rendert die Datei (ggf. mit Belegen),
        stempelt die Quellzeilen."""
        v = self.vorschau()
        if v['fehler']:
            raise FibuExportFehler(v['fehler'])
        forderungen, gegenbuchungen = v['forderungen'], v['gegenbuchungen']
        if not forderungen and not gegenbuchungen:
            raise ValueError("Keine zu exportierenden Positionen vorhanden.")

        positionen = forderungen + gegenbuchungen
        # Erst rendern, dann den Lauf anlegen: Der Dateiname steht erst fest, wenn klar
        # ist, ob Belege oder mehrere Wirtschaftsjahre dabei sind (fbasc_<Jahr>.hia vs.
        # .zip) – und er gehört so in den Header.
        datei = self._datei(positionen, f"fbasc_{date.today().isoformat()}")

        # Abteilungs-Posten liefern zwei Positionen mit gleicher quelle_id → deduplizieren,
        # die Quellzeile wird genau einmal als exportiert gestempelt.
        def _ids(positionen, quelle):
            return sorted({p.quelle_id for p in positionen if p.quelle_typ == quelle})

        neu_ids = {'beitrag': _ids(forderungen, 'beitrag'),
                   'gebuehr': _ids(forderungen, 'gebuehr'),
                   'ul_abrechnung': _ids(forderungen, 'ul_abrechnung')}
        storno_ids = {'beitrag': _ids(gegenbuchungen, 'beitrag'),
                      'gebuehr': _ids(gegenbuchungen, 'gebuehr'),
                      'ul_abrechnung': _ids(gegenbuchungen, 'ul_abrechnung')}

        export = self.db.fibu_exporte.create_export(
            exportiert_von=erstellt_von, dateiname=datei.name, format='fbasc',
            anzahl_positionen=len(positionen), summe_cent=_summe_cent(positionen),
            neu_ids=neu_ids, storno_ids=storno_ids,
        )
        return export, datei

    def zuruecknehmen(self, export_id: int, benutzer: str) -> dict:
        """Un-Export: den jüngsten, noch NICHT in die Fibu eingelesenen Lauf zurücknehmen.

        Die Quellzeilen werden wieder „offen" (erscheinen in der nächsten Vorschau),
        der Lauf-Header wird soft-deleted. Nur für den jüngsten Lauf erlaubt – ältere
        haben Folge-Abhängigkeiten."""
        self.db.fibu_exporte.get_export(export_id)  # KeyError → 404
        if not self.db.fibu_exporte.is_latest(export_id):
            raise ValueError("Nur der jüngste Lauf kann zurückgenommen werden "
                             "(ältere bitte über einen Storno-/Gegenbuchungs-Lauf korrigieren).")
        anzahl = self.db.fibu_exporte.un_export(export_id, benutzer=benutzer)
        return {'zurueckgenommen': export_id, 'positionen_wieder_offen': anzahl}

    def stornieren(self, export_id: int, benutzer: str) -> tuple[FibuExport, ExportDatei]:
        """Gegenbuchungs-Lauf: bucht einen bereits in die Fibu eingelesenen Lauf komplett
        gegen (jede Soll-Buchung als Haben und umgekehrt). Original und Storno-Lauf bleiben
        in der Historie und rekonstruierbar; die Quellzeilen bleiben unverändert."""
        original = self.db.fibu_exporte.get_export(export_id)  # KeyError → 404
        if original.storno_von_export_id is not None:
            raise ValueError("Ein Gegenbuchungs-Lauf kann nicht selbst storniert werden.")
        if self.db.fibu_exporte.find_storno_lauf(export_id) is not None:
            raise ValueError("Dieser Lauf wurde bereits storniert.")

        positionen = self._storno_positionen(export_id)
        if not positionen:
            raise ValueError("Der Lauf enthält keine Positionen zum Gegenbuchen.")
        datei = self._datei(positionen, f"fbasc_storno_{date.today().isoformat()}")
        export = self.db.fibu_exporte.create_storno_lauf(
            original_id=export_id, exportiert_von=benutzer, dateiname=datei.name,
            anzahl_positionen=len(positionen), summe_cent=_summe_cent(positionen),
        )
        return export, datei

    def re_download(self, export_id: int) -> ExportDatei:
        """Rendert einen früheren Lauf erneut. Ein Gegenbuchungs-Lauf wird aus dem Original
        (S↔H getauscht) rekonstruiert, ein normaler Lauf aus seinen gestempelten Quellzeilen."""
        export = self.db.fibu_exporte.get_export(export_id)
        if export.storno_von_export_id is not None:
            positionen = self._storno_positionen(export.storno_von_export_id)
        else:
            einst = self.db.fibu_einstellungen.get()
            neu_rows, storno_rows = self.db.fibu_exporte.get_positionen_fuer_export(export_id)
            positionen = ([p for r in neu_rows
                           for p in self._positionen_fuer_row(r, 'forderung', einst)]
                          + [p for r in storno_rows
                             for p in self._positionen_fuer_row(r, 'gegenbuchung', einst)])
        # Der Name des Laufs steht im Header; flach oder Zip entscheidet sich neu, weil
        # Läufe von vor der Beleg-Beilage bzw. der Jahrestrennung als „.hia" gespeichert
        # sind. Ein flacher Lauf heißt dabei nach seinem Wirtschaftsjahr.
        stamm = (export.dateiname or f"fbasc_{export_id}").rsplit('.', 1)[0]
        return self._datei(positionen, stamm)

    # ------------------------------------------------------------------
    # Datei-/Belegbau
    # ------------------------------------------------------------------

    def _datei(self, positionen: list[FibuExportPosition], stamm: str) -> ExportDatei:
        """Rendert die Positionen zur Auslieferungsdatei – flach oder als Zip.

        Je Wirtschaftsjahr entsteht eine eigene `fbasc_<Jahr>.hia`. Betrifft der Lauf
        nur ein Jahr und liegen keine Belege bei, wird genau diese Datei geliefert
        (unter ihrem Jahresnamen); sonst ein Zip `<stamm>.zip` mit allen Jahresdateien
        und den Belegen."""
        positionen, belege = self._belege(positionen)
        hia_dateien = fibu_formatter.render_je_wirtschaftsjahr(positionen)
        if not belege and len(hia_dateien) == 1:
            ((name, inhalt),) = hia_dateien.items()
            return ExportDatei(name, inhalt)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, inhalt in hia_dateien.items():
                zf.writestr(name, inhalt)
            for name, pdf in belege.items():
                zf.writestr(name, pdf)
        return ExportDatei(f"{stamm}.zip", buf.getvalue())

    def _belege(self, positionen: list[FibuExportPosition]) -> tuple[list, dict[str, bytes]]:
        """Erzeugt die Stundennachweise zu den ÜL-Positionen.

        Liefert die (ggf. korrigierten) Positionen und die Dateien. Lässt sich ein Beleg
        nicht bauen – etwa weil die Abrechnung inzwischen fort ist –, wird Feld 39 der
        Zeile geleert: Es darf nur auf eine Datei zeigen, die auch im Zip liegt."""
        gebraucht = {p.dokument: p.quelle_id for p in positionen
                     if p.quelle_typ == 'ul_abrechnung' and p.dokument}
        belege: dict[str, bytes] = {}
        for name, quelle_id in gebraucht.items():
            pdf = self._ul_beleg(quelle_id)
            if pdf is not None:
                belege[name] = pdf
        if len(belege) < len(gebraucht):
            positionen = [p if (not p.dokument or p.dokument in belege)
                          else dataclasses.replace(p, dokument=None) for p in positionen]
        return positionen, belege

    def _ul_beleg(self, abrechnung_id: int) -> Optional[bytes]:
        """Stundennachweis-PDF einer Abrechnung; None, wenn er nicht zu bauen ist.

        Ein fehlender Beleg darf den Export nicht verhindern – die Buchungen sind das
        Pflichtprogramm, das PDF die Beigabe. Der Fehler steht dafür im Log."""
        try:
            a = self.db.ul_abrechnungen.get(abrechnung_id)
            if a is None:
                logger.warning("Stundennachweis fehlt im Fibu-Export: Abrechnung %s "
                               "nicht mehr vorhanden", abrechnung_id)
                return None
            return ULStundenService(self.db).beleg_pdf(a, verein=self.verein)
        except Exception:
            logger.warning("Stundennachweis zur Abrechnung %s nicht erzeugbar – "
                           "Beleg fehlt im Fibu-Export", abrechnung_id, exc_info=True)
            return None

    def _storno_positionen(self, original_id: int) -> list[FibuExportPosition]:
        """Positionen, die ein Original gegenbuchen: dessen Forderungen (S) werden zu
        Gegenbuchungen (H) und dessen Gegenbuchungen (H) zu Forderungen (S).

        Jede Zeile trägt „Storno" im Buchungstext – auch die zurückgedrehten
        Gegenbuchungen. Storniert wird hier der ganze Lauf, nicht der einzelne
        Posten: Dessen Sollstellung ist unverändert offen, aus ihr allein ließe
        sich der Vermerk also nicht ableiten."""
        einst = self.db.fibu_einstellungen.get()
        neu_rows, storno_rows = self.db.fibu_exporte.get_positionen_fuer_export(original_id)
        return ([p for r in neu_rows
                 for p in self._positionen_fuer_row(r, 'gegenbuchung', einst, grund='Storno')]
                + [p for r in storno_rows
                   for p in self._positionen_fuer_row(r, 'forderung', einst, grund='Storno')])

    # ------------------------------------------------------------------
    # Interne Hilfsmethoden
    # ------------------------------------------------------------------

    def _positionen_fuer_row(self, row: dict, art: str, einst: FibuEinstellungen,
                             grund: Optional[str] = None) -> list[FibuExportPosition]:
        """Expandiert eine Buchungs-Rohzeile zu FBASC-Positionen.

        Normalfall (zahler_typ='mitglied'): genau eine Position.
        Abteilungs-getragen (zahler_typ='abteilung'): zwei Positionen mit demselben
        Erlöskonto und gleicher Belegnummer (sich ausgleichendes Debitor-OPOS-Paar):
        Einbuchung (Kostenstelle Verein) und Gegenbuchung (S↔H, Kostenstelle Abteilung).
        Im Storno-Pfad (art='gegenbuchung') sind beide Zeilen bereits invertiert.
        ÜL-Honorar (quelle_typ='ul_abrechnung'): genau eine Kreditor-Position.

        `grund` überschreibt den Vermerk im Buchungstext. Nötig für den
        Lauf-Storno: Dort ist die Quellzeile selbst weder storniert noch
        gelöscht — storniert wird der ganze Export."""
        if grund is None and art != 'forderung':
            grund = _gegenbuchungs_grund(row)
        if row['quelle_typ'] == 'ul_abrechnung':
            return [self._position_ul(row, art, einst, grund)]
        basis = self._position(row, art, einst, grund)
        if row.get('zahler_typ') != 'abteilung':
            return [basis]
        # Beträge fließen nicht real (reine Kostenstellen-Umbuchung) → kein Lastschrifteinzug.
        einbuchung = dataclasses.replace(
            basis, kostenstelle=einst.verein_kostenstelle, lastschrifteinzug=None)
        gegenbuchung = dataclasses.replace(
            basis, soll_haben=('H' if basis.soll_haben == 'S' else 'S'),
            kostenstelle=row.get('abteilung_kostenstelle'), lastschrifteinzug=None)
        return [einbuchung, gegenbuchung]

    def _position(self, row: dict, art: str, einst: FibuEinstellungen,
                  grund: Optional[str] = None) -> FibuExportPosition:
        """Baut aus einer Buchungs-Rohzeile eine FBASC-Position (Forderung=S / Gegenbuchung=H)."""
        nummer = row.get('mitgliedsnummer')
        konto = personenkonto(einst.debitor_konto_basis, nummer)
        gegenkonto = row.get('gegenkonto') or einst.default_gegenkonto
        steuerschluessel = row.get('steuerschluessel') or einst.default_steuerschluessel
        kostenstelle = self._kostenstelle(row, einst)
        kostentraeger = (row.get('quelle_kostentraeger')
                         if row.get('quelle_kostentraeger') is not None
                         else einst.default_kostentraeger)

        beleg, kennung = belegnummer(row)
        periode = row.get('periode')
        bezeichnung = row.get('quelle_name') or ''
        if periode:
            bezeichnung = f"{bezeichnung} {periode}".strip()
        vorname = row.get('vorname')
        nachname = row.get('nachname') or ''
        person = f"{nachname}, {vorname}" if vorname else nachname
        iban = row.get('iban')
        # SEPA-/Lastschrift-Daten nur für Mitglieder mit zahlungsart='lastschrift' –
        # ein Überweiser bekommt weder Lastschrift-Kennzeichen 1 (Feld 36) noch eine
        # (ggf. aus der Mitgliedsnummer abgeleitete) Mandatsreferenz.
        zahlungsart = (row.get('zahlungsart') or '').strip()
        ist_lastschrift = zahlungsart == 'lastschrift'
        # Mandatsreferenz: gespeicherter Wert (z.B. aus dem Altsystem-Import) hat Vorrang;
        # sonst – insb. für neu angelegte Lastschrift-Mitglieder – automatisch aus der
        # Mitgliedsnummer ableiten. Mandatsdatum fällt auf das Eintrittsdatum zurück.
        if ist_lastschrift:
            mandatsref = row.get('sepa_mandatsref') or (str(nummer) if nummer is not None else None)
            mandatsdatum = _date_only(row.get('sepa_mandatsdatum') or row.get('eintrittsdatum'))
        else:
            mandatsref = row.get('sepa_mandatsref')
            mandatsdatum = _date_only(row.get('sepa_mandatsdatum'))

        # Belegdatum = Abrechnungsdatum (Beitrag: created_at, Gebühr: forderung.datum),
        # Fälligkeit = Belegdatum + NETTOTAGE.
        belegdatum = _date_only(row.get('belegdatum'))
        faelligkeitsdatum = _plus_tage(belegdatum, NETTOTAGE)

        # Abweichender Kontoinhaber (Feld 70) nur, wenn er tatsächlich vom Mitgliedsnamen
        # abweicht – sonst meldet die Fibu einen Abweichler, den es nicht gibt.
        voller_name = f"{vorname or ''} {nachname}".strip()
        kontoinhaber = (row.get('kontoinhaber') or '').strip()
        abw_kontoinhaber = (kontoinhaber if kontoinhaber
                            and kontoinhaber.casefold() != voller_name.casefold() else None)

        return FibuExportPosition(
            quelle_typ=row['quelle_typ'],
            quelle_id=row['quelle_id'],
            art=art,
            mitglied_id=row.get('mitglied_id') or 0,
            mitglied_name=person,
            bezeichnung=bezeichnung,
            konto=konto,
            gegenkonto=gegenkonto,
            betrag=row.get('betrag_soll') or 0.0,
            soll_haben='S' if art == 'forderung' else 'H',
            belegnummer=beleg,
            belegnummer2=kennung if beleg != kennung else None,
            steuerschluessel=steuerschluessel,
            kostenstelle=kostenstelle,
            kostentraeger=kostentraeger,
            belegdatum=belegdatum,
            faelligkeitsdatum=faelligkeitsdatum,
            # Die Belegnummer nennt nur noch den Zeitraum; die Kennung hinten führt
            # von der Kontoauszugszeile zurück zum einzelnen Posten in der App.
            buchungstext=(_buchungstext(bezeichnung, person, grund)
                          + (f" ({kennung})" if beleg != kennung else "")),
            lastschrifteinzug=_lastschrifteinzug(zahlungsart, iban, mandatsref),
            suchname=str(nummer) if nummer is not None else '',
            nachname=nachname,
            vorname=vorname,
            strasse=row.get('strasse'),
            plz=row.get('plz'),
            ort=row.get('ort'),
            land=row.get('land'),
            iban=iban,
            bic=row.get('bic'),
            mandatsref=mandatsref,
            mandatsdatum=mandatsdatum,
            mailadresse=row.get('email'),
            kontoinhaber=abw_kontoinhaber,
        )

    def _position_ul(self, row: dict, art: str, einst: FibuEinstellungen,
                     grund: Optional[str] = None) -> FibuExportPosition:
        """ÜL-Honorar als Kreditor-Buchung – gegenläufig zum Debitor-Pfad:
        Aufwand (Soll-Sachkonto) gegen Kreditor (Haben). Eine neue, bestätigte Abrechnung
        (art='forderung') bucht den Kreditor im HABEN; der Storno-Pfad dreht auf Soll.
        Kein Lastschrifteinzug/Mandat (der Verein zahlt den ÜL per Überweisung); die
        Kostenstelle kommt aus der Abteilung.

        Feld 39 nennt den Stundennachweis, der dem Export als PDF beiliegt – die
        Abrechnung ist der Beleg zur Honorarbuchung. Ob die Datei wirklich entsteht,
        entscheidet sich erst beim Rendern (_belege)."""
        nummer = row.get('mitgliedsnummer')
        konto = personenkonto(einst.ul_kreditor_konto_basis, nummer)

        abteilung = (row.get('quelle_name') or '').strip()
        periode = row.get('periode')
        bezeichnung = f"ÜL-Honorar {abteilung}".strip()
        if periode:
            bezeichnung = f"{bezeichnung} {periode}".strip()

        vorname = row.get('vorname')
        nachname = row.get('nachname') or ''
        person = f"{nachname}, {vorname}" if vorname else nachname
        belegdatum = _date_only(row.get('belegdatum'))
        faelligkeitsdatum = _plus_tage(belegdatum, NETTOTAGE)

        # Abweichender Kontoinhaber (Feld 70) nur, wenn er vom ÜL-Namen abweicht.
        voller_name = f"{vorname or ''} {nachname}".strip()
        kontoinhaber = (row.get('kontoinhaber') or '').strip()
        abw_kontoinhaber = (kontoinhaber if kontoinhaber
                            and kontoinhaber.casefold() != voller_name.casefold() else None)

        return FibuExportPosition(
            quelle_typ=row['quelle_typ'],
            quelle_id=row['quelle_id'],
            art=art,
            mitglied_id=row.get('mitglied_id') or 0,
            mitglied_name=person,
            bezeichnung=bezeichnung,
            konto=konto,
            gegenkonto=einst.ul_aufwand_konto,
            betrag=row.get('betrag_soll') or 0.0,
            # Forderung = neue Verbindlichkeit → Kreditor Haben; Gegenbuchung dreht auf Soll.
            soll_haben='H' if art == 'forderung' else 'S',
            belegnummer=f"U{row['quelle_id']}",
            dokument=beleg_dateiname(row['quelle_id'], nachname),
            kontenart='K',
            kostenstelle=row.get('abteilung_kostenstelle'),
            kostentraeger=einst.default_kostentraeger,
            belegdatum=belegdatum,
            faelligkeitsdatum=faelligkeitsdatum,
            buchungstext=_buchungstext(bezeichnung, person, grund),
            lastschrifteinzug=None,
            suchname=str(nummer) if nummer is not None else '',
            nachname=nachname,
            vorname=vorname,
            strasse=row.get('strasse'),
            plz=row.get('plz'),
            ort=row.get('ort'),
            land=row.get('land'),
            iban=row.get('iban'),
            bic=row.get('bic'),
            mailadresse=row.get('email'),
            kontoinhaber=abw_kontoinhaber,
            verguetungsart=row.get('verguetungsart'),
        )

    @staticmethod
    def _kostenstelle(row: dict, einst: FibuEinstellungen):
        """Kostenstelle: Gebühr-Override → Abteilung → Verein-Default (nur ohne Abteilung)."""
        if row.get('quelle_kostenstelle') is not None:
            return row['quelle_kostenstelle']
        if row.get('abteilung_kostenstelle') is not None:
            return row['abteilung_kostenstelle']
        if row.get('abteilung_id') is None:
            return einst.verein_kostenstelle
        return None

    @staticmethod
    def _validieren(positionen: list[FibuExportPosition], einst: FibuEinstellungen) -> list[dict]:
        """Sammelt Positionen, die nicht exportierbar sind (fehlendes Konto/Gegenkonto)."""
        fehler: list[dict] = []
        for p in positionen:
            probleme = []
            if p.quelle_typ == 'ul_abrechnung':
                # Kreditor-Buchung: eigene Konten-Quellen und eigene Meldungen.
                if p.konto is None:
                    probleme.append("Kreditor-Konto-Basis nicht gesetzt (Fibu-Einstellungen)"
                                    if einst.ul_kreditor_konto_basis is None
                                    else "ÜL ohne Mitgliedsnummer")
                if not p.gegenkonto:
                    probleme.append("ÜL-Aufwandskonto nicht gesetzt (Fibu-Einstellungen)")
                # 0,00 € ist bei 'ohne_verguetung' gewollt (reiner Stundennachweis ohne
                # Auszahlung) – nur bei den anderen Arten ist es ein fehlender Satz/
                # fehlende Stunden und soll als Fehler auffallen statt zu verschwinden.
                if p.betrag <= 0 and p.verguetungsart != VERGUETUNG_OHNE:
                    probleme.append("kein Honorar (keine Stunden oder Vergütungssatz 0)")
            else:
                if p.konto is None:
                    if einst.debitor_konto_basis is None:
                        probleme.append("Debitor-Konto-Basis nicht gesetzt (Fibu-Einstellungen)")
                    else:
                        probleme.append("Mitglied ohne Mitgliedsnummer")
                if not p.gegenkonto:
                    probleme.append("kein Gegenkonto (Regel/Gebühr oder Default)")
            if probleme:
                fehler.append({
                    'quelle_typ': p.quelle_typ,
                    'quelle_id': p.quelle_id,
                    'mitglied_name': p.mitglied_name,
                    'bezeichnung': p.bezeichnung,
                    'art': p.art,
                    'problem': "; ".join(probleme),
                })
        return fehler

    @staticmethod
    def _abteilung_fehler(rows: list[dict]) -> list[dict]:
        """Prüft Abteilungs-getragene Posten (zahler_typ='abteilung'): sie brauchen GENAU EINE
        tragende Abteilung mit Kostenstelle, sonst lässt sich die Gegenbuchung nicht zuordnen.
        Die Abteilung stammt von der Regel/Gebühr selbst oder – bei Vereinsbeiträgen ohne eigene
        Abteilung – aus der Bedingung der Regel (vom Repository nach abteilung_id aufgelöst)."""
        fehler: list[dict] = []
        for r in rows:
            if r.get('zahler_typ') != 'abteilung':
                continue
            if r.get('abteilung_mehrdeutig'):
                problem = ("Zahler 'Abteilung', aber die Bedingung der Regel nennt mehrere "
                           "Abteilungen – nicht eindeutig zuordenbar (je Abteilung eine eigene Regel)")
            elif r.get('abteilung_id') is None:
                problem = ("Zahler 'Abteilung', aber weder die Regel noch ihre Bedingung nennt "
                           "eine Abteilung" if r['quelle_typ'] == 'beitrag'
                           else "Zahler 'Abteilung', aber die Gebühr hat keine Abteilung")
            elif r.get('abteilung_kostenstelle') is None:
                problem = "Abteilung ohne Kostenstelle (für die Gegenbuchung erforderlich)"
            else:
                continue
            nachname = r.get('nachname') or ''
            vorname = r.get('vorname')
            fehler.append({
                'quelle_typ': r['quelle_typ'],
                'quelle_id': r['quelle_id'],
                'mitglied_name': f"{nachname}, {vorname}" if vorname else nachname,
                'bezeichnung': r.get('quelle_name') or '',
                'art': 'forderung',
                'problem': problem,
            })
        return fehler
