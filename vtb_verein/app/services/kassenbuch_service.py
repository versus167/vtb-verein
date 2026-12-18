'''
Kassenbuch Service – Business-Logik für das Kassenbuch.

@author: AI Assistant
'''

import csv
import io
import logging
import os
import re
import zipfile
from dataclasses import asdict, replace
from datetime import date
from app.models.kasse import (
    Kasse, Kassenbuchung, KassenbuchExport, KassenbuchungAnhang,
    KassenZaehlung, EURO_STUECKELUNG_CENT,
)
from app.models.fibu import FibuExportPosition
from app.services import fibu_formatter
from app.db.kasse_repository import KasseRepository
from app.db.kassenbuchung_repository import KassenbuchungRepository
from app.db.kassenbuch_export_repository import KassenbuchExportRepository
from app.db.kasse_berechtigung_repository import KasseBerechtigungRepository
from app.db.kassenbuchung_anhang_repository import KassenbuchungAnhangRepository
from app.db.kassen_kategorie_repository import KassenKategorieRepository
from app.db.kassen_zaehlung_repository import KassenZaehlungRepository
from app.services.anhang_service import AnhangService, DateitypNichtErlaubtError, DateiZuGrossError
from app.services.kassenbuch_pdf_service import erstelle_zaehlprotokoll_pdf, erstelle_kassenbuch_pdf

logger = logging.getLogger(__name__)

# System-Kategorie für die Differenzbuchung einer Kassenzählung ohne auslösende Kategorie.
KASSENDIFFERENZ_KATEGORIE = "Kassendifferenz"


def zaehlprotokoll_dateiname(zaehlung_id: int) -> str:
    """Dateiname des Zählprotokoll-Anhangs — trägt die Zählungs-ID und ist damit
    das Erkennungsmerkmal, an dem das Protokoll später wiedergefunden wird."""
    return f"zaehlprotokoll-{zaehlung_id}.pdf"


class BuchungGesperrtError(Exception):
    """Wird geworfen wenn eine exportierte Buchung geändert oder storniert werden soll."""
    pass


class NegativerBestandError(Exception):
    """Wird geworfen wenn eine Buchung zu einem negativen Kassenbestand führen würde."""
    pass


class AnfangsbestandGesperrtError(Exception):
    """Der Anfangsbestand ist nicht mehr frei änderbar (#189).

    Sobald die Kasse exportierte Buchungen hat oder ein Saldovortrag gelaufen ist,
    ist der Anfangsbestand kein Erfassungswert mehr, sondern der Anker des laufenden
    Bestands. Ihn zu überschreiben würde den Vortrag verwerfen bzw. den bereits
    abgerechneten Bestand verschieben.
    """
    pass


class KeinLesezugriffError(Exception):
    """Wird geworfen wenn der User keinen Lesezugriff auf die Kasse hat."""
    pass


class KeinSchreibzugriffError(Exception):
    """Wird geworfen wenn der User keinen Schreibzugriff auf die Kasse hat."""
    pass


class KeinExportrechtError(Exception):
    """Wird geworfen wenn der User kein Exportrecht für die Kasse hat."""
    pass


class FibuKassenExportFehler(Exception):
    """FBASC-Kassenexport abgebrochen: Konten unvollständig konfiguriert.

    fehler: Liste menschenlesbarer Probleme (fehlendes Sachkonto/Gegenkonto).
    """

    def __init__(self, fehler: list[str]) -> None:
        self.fehler = fehler
        super().__init__("; ".join(fehler))


class KategorieUngueltigError(Exception):
    """Wird geworfen wenn eine Buchungs-Kategorie nicht zu den für die Kasse
    zugelassenen Stammdaten-Kategorien gehört."""
    pass


class ZaehlungUngueltigError(Exception):
    """Wird geworfen wenn die übergebene Stückelung ungültig ist
    (unbekannter Münz-/Scheinwert oder negative Anzahl)."""
    pass


class DatumAusserhalbBereichError(Exception):
    """Wird geworfen wenn das Buchungsdatum außerhalb des erlaubten Bereichs liegt.

    Attributes:
        min_datum: Frühestes erlaubtes Datum (ISO-String, kann None sein wenn kein Export).
        max_datum: Spätestes erlaubtes Datum (ISO-String, immer date.today()).
    """

    def __init__(self, min_datum: str | None, max_datum: str) -> None:
        self.min_datum = min_datum
        self.max_datum = max_datum
        if min_datum:
            super().__init__(
                f"Datum muss zwischen {min_datum} und {max_datum} liegen."
            )
        else:
            super().__init__(
                f"Datum darf nicht nach heute ({max_datum}) liegen."
            )


class KassenbuchService:
    """Service für alle Kassenbuch-Operationen.

    Enthält:
    - Buchungssperre (Export-Schutz)
    - Bestandsprüfung (kein negativer Bestand)
    - Belegnummer-Generierung (einfache laufende Nummer pro Kasse)
    - Export-Logik (CSV)
    - Kassenbericht-Daten für PDF
    - Berechtigungsprüfung (kassenspezifisch, Admin-Bypass)
    - Datumsvalidierung (>= letztes Export-bis_datum, <= heute)
    """

    def __init__(
        self,
        kasse_repo: KasseRepository,
        buchung_repo: KassenbuchungRepository,
        export_repo: KassenbuchExportRepository,
        berechtigung_repo: KasseBerechtigungRepository,
        anhang_repo: KassenbuchungAnhangRepository | None = None,
        anhang_service: AnhangService | None = None,
        kategorie_repo: KassenKategorieRepository | None = None,
        zaehlung_repo: KassenZaehlungRepository | None = None,
        abteilung_repo=None,
        fibu_einstellungen_repo=None,
    ):
        self._kasse = kasse_repo
        self._buchung = buchung_repo
        self._export = export_repo
        self._berechtigung = berechtigung_repo
        self._anhang_repo = anhang_repo
        self._anhang_service = anhang_service
        self._kategorie = kategorie_repo
        self._zaehlung = zaehlung_repo
        self._abteilung = abteilung_repo
        self._fibu_einstellungen = fibu_einstellungen_repo

    # -----------------------------------
    # Berechtigungsprüfung
    # -----------------------------------

    def get_kassen_fuer_user(self, user_id: int, is_admin: bool) -> list[Kasse]:
        """Gibt alle Kassen zurück, auf die der User Lesezugriff hat.

        Admins erhalten alle Kassen.
        """
        alle_kassen = self._kasse.list_kassen()
        if is_admin:
            return alle_kassen
        berechtigte_ids = set(self._berechtigung.get_kassen_ids_fuer_user(user_id))
        return [k for k in alle_kassen if k.id in berechtigte_ids]

    def _pruefe_lesezugriff(self, kasse_id: int, user_id: int, is_admin: bool) -> None:
        """Wirft KeinLesezugriffError wenn kein Lesezugriff."""
        if is_admin:
            return
        if not self._berechtigung.hat_lesezugriff(kasse_id, user_id):
            raise KeinLesezugriffError(
                f"Kein Lesezugriff auf Kasse {kasse_id}."
            )

    def _pruefe_schreibzugriff(self, kasse_id: int, user_id: int, is_admin: bool) -> None:
        """Wirft KeinSchreibzugriffError wenn kein Schreibzugriff."""
        if is_admin:
            return
        if not self._berechtigung.hat_schreibzugriff(kasse_id, user_id):
            raise KeinSchreibzugriffError(
                f"Kein Schreibzugriff auf Kasse {kasse_id}."
            )

    def _pruefe_exportrecht(self, kasse_id: int, user_id: int, is_admin: bool) -> None:
        """Wirft KeinExportrechtError wenn kein Exportrecht."""
        if is_admin:
            return
        if not self._berechtigung.hat_exportrecht(kasse_id, user_id):
            raise KeinExportrechtError(
                f"Kein Exportrecht für Kasse {kasse_id}."
            )

    # -----------------------------------
    # Datumsvalidierung
    # -----------------------------------

    def get_datum_bereich(self, kasse_id: int) -> tuple[str | None, str]:
        """Gibt den erlaubten Datumsbereich für neue/bearbeitete Buchungen zurück.

        Returns:
            (min_datum, max_datum) als ISO-Strings.
            min_datum ist None wenn noch kein Export existiert.
            max_datum ist immer date.today().
        """
        max_datum = date.today().isoformat()
        min_datum = self._export.get_letztes_bis_datum(kasse_id)
        return min_datum, max_datum

    def _validate_datum(self, buchungsdatum: str, kasse_id: int) -> None:
        """Validiert das Buchungsdatum gegen den erlaubten Bereich.

        Raises:
            DatumAusserhalbBereichError: Wenn das Datum außerhalb des erlaubten Bereichs.
        """
        min_datum, max_datum = self.get_datum_bereich(kasse_id)
        if buchungsdatum > max_datum:
            raise DatumAusserhalbBereichError(min_datum, max_datum)
        if min_datum is not None and buchungsdatum < min_datum:
            raise DatumAusserhalbBereichError(min_datum, max_datum)

    def _validate_kategorie(
        self, kasse_id: int, kategorie: str, vorheriger_wert: str | None = None
    ) -> None:
        """Stellt sicher, dass eine nicht-leere Kategorie zu den für die Kasse
        zugelassenen Stammdaten gehört (allgemein ∪ kassenspezifisch).

        Leer bleibt erlaubt (Backend lenient – die Pflicht erzwingt das Frontend).
        Beim Bearbeiten bleibt der unveränderte Altwert zulässig, damit
        Legacy-Freitexte beim Editieren nicht erzwungen geändert werden müssen.
        Ohne konfiguriertes kategorie_repo wird nicht validiert.
        """
        if self._kategorie is None:
            return
        name = (kategorie or '').strip()
        if not name:
            return
        if vorheriger_wert is not None and name == (vorheriger_wert or '').strip():
            return
        erlaubt = {k.name for k in self._kategorie.list_for_kasse(kasse_id)}
        if name not in erlaubt:
            raise KategorieUngueltigError(
                f"Kategorie '{name}' ist für diese Kasse nicht zugelassen."
            )

    # -----------------------------------
    # Kassen-Verwaltung (Admin-only)
    # -----------------------------------

    def create_kasse(self, kasse: Kasse, created_by: str) -> Kasse:
        return self._kasse.create_kasse(kasse, created_by)

    def update_kasse(self, kasse: Kasse, updated_by: str) -> bool:
        """Ändert die Kassen-Stammdaten.

        Raises:
            AnfangsbestandGesperrtError: Wenn der Anfangsbestand geändert werden soll,
                die Kasse aber schon exportierte Buchungen hat oder ein Saldovortrag
                gelaufen ist. Alle übrigen Felder bleiben auch dann änderbar.
        """
        aktuell = self._kasse.get_kasse(kasse.id)
        if (kasse.anfangsbestand_cent != aktuell.anfangsbestand_cent
                and self._kasse.ist_anfangsbestand_gesperrt(kasse.id)):
            raise AnfangsbestandGesperrtError(
                "Der Anfangsbestand dieser Kasse ist festgeschrieben – es gibt bereits "
                "exportierte oder archivierte Buchungen. Korrekturen laufen über eine "
                "Buchung, nicht über den Anfangsbestand."
            )
        return self._kasse.update_kasse(kasse, updated_by)

    def delete_kasse(self, kasse_id: int, deleted_by: str) -> bool:
        """Soft-Delete einer Kasse.

        Raises:
            ValueError: Wenn noch aktive Buchungen existieren.
        """
        buchungen = self._buchung.list_kassenbuchungen(kasse_id, include_storniert=False)
        if buchungen:
            raise ValueError(
                f"Kasse {kasse_id} hat noch {len(buchungen)} aktive Buchungen und kann nicht gelöscht werden."
            )
        return self._kasse.mark_kasse_deleted(kasse_id, deleted_by)

    # -----------------------------------
    # Buchungs-Verwaltung
    # -----------------------------------

    def create_buchung(
        self, buchung: Kassenbuchung, created_by: str,
        user_id: int = None, is_admin: bool = False,
        skip_kategorie_validierung: bool = False,
    ) -> Kassenbuchung:
        """Erstellt eine neue Buchung inkl. Datumsvalidierung, Bestandsprüfung und Belegnummer.

        skip_kategorie_validierung: für system-erzeugte Buchungen (z.B. die
        Differenzbuchung einer Kassenzählung mit Systemkategorie „Kassendifferenz").

        Raises:
            KeinSchreibzugriffError: Wenn kein Schreibzugriff auf die Kasse.
            DatumAusserhalbBereichError: Wenn das Datum außerhalb des erlaubten Bereichs liegt.
            NegativerBestandError: Wenn die Buchung zu einem negativen Bestand führen würde.
        """
        if user_id is not None:
            self._pruefe_schreibzugriff(buchung.kasse_id, user_id, is_admin)

        self._validate_datum(buchung.buchungsdatum, buchung.kasse_id)
        if not skip_kategorie_validierung:
            self._validate_kategorie(buchung.kasse_id, buchung.kategorie)

        # Belegnummer: einfache laufende Nummer pro Kasse
        buchung.belegnummer = self._buchung.get_naechste_belegnummer(buchung.kasse_id)

        # Bestandsprüfung: Bestand AM BUCHUNGSDATUM - neue Ausgabe >= 0
        # (nicht der aktuelle Gesamtbestand, damit Vergangenheitsbuchungen korrekt geprüft werden)
        if buchung.ausgabe_cent > 0:
            aktuell = self._kasse.get_bestand_zum_datum_cent(buchung.kasse_id, buchung.buchungsdatum)
            if aktuell - buchung.ausgabe_cent < 0:
                raise NegativerBestandError(
                    f"Ausgabe von {buchung.ausgabe_cent / 100:.2f} € würde zu negativem Bestand "
                    f"am {buchung.buchungsdatum} führen. "
                    f"Bestand an diesem Tag: {aktuell / 100:.2f} €"
                )

        return self._buchung.create_kassenbuchung(buchung, created_by)

    def update_buchung(
        self, buchung: Kassenbuchung, updated_by: str,
        user_id: int = None, is_admin: bool = False,
    ) -> bool:
        """Aktualisiert eine Buchung.

        Raises:
            KeinSchreibzugriffError: Wenn kein Schreibzugriff auf die Kasse.
            BuchungGesperrtError: Wenn die Buchung bereits exportiert wurde.
            DatumAusserhalbBereichError: Wenn das Datum außerhalb des erlaubten Bereichs liegt.
            NegativerBestandError: Wenn die Änderung zu einem negativen Bestand führen würde.
        """
        if user_id is not None:
            self._pruefe_schreibzugriff(buchung.kasse_id, user_id, is_admin)

        self._pruefe_nicht_gesperrt(buchung.id)

        self._validate_datum(buchung.buchungsdatum, buchung.kasse_id)

        alte_buchung = self._buchung.get_kassenbuchung(buchung.id)
        self._validate_kategorie(
            buchung.kasse_id, buchung.kategorie, vorheriger_wert=alte_buchung.kategorie
        )

        # Bestandsprüfung: simulierter Bestand nach Update, geprüft am Buchungsdatum
        if buchung.ausgabe_cent > 0:
            # Bestand am Buchungsdatum ohne den Effekt der alten Buchung
            bestand_am_datum = self._kasse.get_bestand_zum_datum_cent(buchung.kasse_id, buchung.buchungsdatum)
            bestand_ohne_alte = bestand_am_datum + alte_buchung.ausgabe_cent - alte_buchung.einnahme_cent
            neuer_bestand = bestand_ohne_alte + buchung.einnahme_cent - buchung.ausgabe_cent
            if neuer_bestand < 0:
                raise NegativerBestandError(
                    f"Geänderter Betrag würde zu negativem Bestand am {buchung.buchungsdatum} führen."
                )

        return self._buchung.update_kassenbuchung(buchung, updated_by)

    def storniere_buchung(
        self, buchung_id: int, deleted_by: str,
        user_id: int = None, is_admin: bool = False,
    ) -> bool:
        """Storniert (Soft-Delete) eine Buchung.

        Raises:
            KeinSchreibzugriffError: Wenn kein Schreibzugriff auf die Kasse.
            BuchungGesperrtError: Wenn die Buchung bereits exportiert wurde.
        """
        if user_id is not None:
            buchung = self._buchung.get_kassenbuchung(buchung_id)
            self._pruefe_schreibzugriff(buchung.kasse_id, user_id, is_admin)

        self._pruefe_nicht_gesperrt(buchung_id)
        return self._buchung.mark_kassenbuchung_deleted(buchung_id, deleted_by)

    def _pruefe_nicht_gesperrt(self, buchung_id: int) -> None:
        """Wirft BuchungGesperrtError wenn Buchung exportiert ist."""
        if self._export.ist_buchung_gesperrt(buchung_id):
            raise BuchungGesperrtError(
                f"Buchung {buchung_id} wurde bereits exportiert und kann nicht mehr geändert werden."
            )

    # -----------------------------------
    # Export (CSV, sperrend)
    # -----------------------------------

    @staticmethod
    def _baue_dateiname(kasse_name: str, export_id: int, von_datum: str, bis_datum: str) -> str:
        """Erstellt den standardisierten Dateinamen für einen CSV-Export.

        Format: {kassename}-export-{id}-{von}-bis-{bis}.csv
        Leerzeichen im Kassennamen werden durch Bindestriche ersetzt.
        """
        name_slug = kasse_name.lower().replace(' ', '-')
        return f"{name_slug}-export-{export_id}-{von_datum}-bis-{bis_datum}.csv"

    def _baue_csv_bytes(self, buchungen: list[dict]) -> bytes:
        """Erstellt CSV-Bytes aus einer Liste von Buchungs-Dicts."""
        output = io.StringIO()
        writer = csv.DictWriter(
            output,
            fieldnames=["Belegnummer", "Datum", "Text", "Kategorie",
                        "Einnahme (EUR)", "Ausgabe (EUR)"],
        )
        writer.writeheader()
        for b in buchungen:
            writer.writerow({
                "Belegnummer": b["belegnummer"],
                "Datum": b["buchungsdatum"],
                "Text": b["buchungstext"],
                "Kategorie": b["kategorie"],
                "Einnahme (EUR)": f"{b['einnahme_cent'] / 100:.2f}" if b["einnahme_cent"] else "",
                "Ausgabe (EUR)": f"{b['ausgabe_cent'] / 100:.2f}" if b["ausgabe_cent"] else "",
            })
        return output.getvalue().encode("utf-8-sig")  # BOM für Excel

    def exportiere_csv(
        self,
        kasse_id: int,
        bis_datum: str,
        exported_by: str,
        user_id: int = None,
        is_admin: bool = False,
    ) -> tuple[str, bytes]:
        """Exportiert alle nicht-exportierten Buchungen bis bis_datum als CSV.

        Die exportierten Buchungen werden danach gesperrt.
        Der Dateiname enthält Kassenname, Export-ID und Datumsbereich.

        Raises:
            KeinExportrechtError: Wenn kein Exportrecht für die Kasse.
            ValueError: Wenn keine exportierbaren Buchungen vorhanden.

        Returns:
            Tuple (dateiname, csv_bytes)
        """
        if user_id is not None:
            self._pruefe_exportrecht(kasse_id, user_id, is_admin)

        buchungen = self._export.get_nicht_exportierte_buchungen(kasse_id, bis_datum)
        if not buchungen:
            raise ValueError("Keine exportierbaren Buchungen im angegebenen Zeitraum.")

        kasse = self._kasse.get_kasse(kasse_id)
        von_datum = buchungen[0]["buchungsdatum"]

        # Vorläufiger Dateiname (Export-ID noch unbekannt)
        export = KassenbuchExport(
            kasse_id=kasse_id,
            zeitraum_von=von_datum,
            zeitraum_bis=bis_datum,
            dateiname="pending",
            anzahl_buchungen=len(buchungen),
        )
        gespeicherter_export = self._export.create_export(export, exported_by)

        # Dateiname mit echter Export-ID setzen
        dateiname = self._baue_dateiname(
            kasse.name, gespeicherter_export.id, von_datum, bis_datum
        )
        self._export.update_dateiname(gespeicherter_export.id, dateiname)
        gespeicherter_export.dateiname = dateiname

        # CSV erstellen
        csv_bytes = self._baue_csv_bytes(buchungen)

        # Buchungen sperren
        buchung_ids = [b["id"] for b in buchungen]
        self._buchung.mark_buchungen_exportiert(buchung_ids, gespeicherter_export.id)

        return dateiname, csv_bytes

    def reexportiere_csv(
        self,
        export_id: int,
        user_id: int = None,
        is_admin: bool = False,
    ) -> tuple[str, bytes]:
        """Erstellt den CSV-Download eines bereits abgeschlossenen Exports erneut.

        Es werden keine neuen Buchungen gesperrt und kein neuer Export-Datensatz
        angelegt. Der Dateiname des ursprünglichen Exports wird verwendet.

        Raises:
            KeinExportrechtError: Wenn kein Exportrecht für die Kasse.
            KeyError: Wenn der Export nicht gefunden wurde.

        Returns:
            Tuple (dateiname, csv_bytes)
        """
        gespeicherter_export = self._export.get_export(export_id)

        if user_id is not None:
            self._pruefe_exportrecht(gespeicherter_export.kasse_id, user_id, is_admin)

        buchungen = self._export.get_buchungen_fuer_export(export_id)
        csv_bytes = self._baue_csv_bytes(buchungen)

        return gespeicherter_export.dateiname, csv_bytes

    # -----------------------------------
    # Export (FBASC / hmd, sperrend) + Un-Export
    # -----------------------------------

    def exportiere_fbasc(
        self,
        kasse_id: int,
        bis_datum: str,
        exported_by: str,
        user_id: int = None,
        is_admin: bool = False,
    ) -> tuple[str, bytes]:
        """Exportiert die offenen Buchungen bis bis_datum als hmd-FBASC-Zip.

        Das Zip ist "plain": je Wirtschaftsjahr eine `fbasc_<Jahr>.hia` und alle Belege liegen flach im Root, dazu der
        Perioden-Kassenbericht als PDF. Belege werden pro Buchung in Feld 39 referenziert;
        Zusatzbelege und der Bericht bekommen je eine eigene 0,00-Zeile (hmd verkraftet das).
        Nach dem Rendern werden die Buchungen gesperrt (Export-Schutz).

        Raises:
            KeinExportrechtError: Wenn kein Exportrecht für die Kasse.
            ValueError: Wenn keine exportierbaren Buchungen vorhanden.
            FibuKassenExportFehler: Wenn Sachkonto/Gegenkonto fehlen.

        Returns:
            Tuple (dateiname, zip_bytes)
        """
        if user_id is not None:
            self._pruefe_exportrecht(kasse_id, user_id, is_admin)

        buchungen = self._export.get_nicht_exportierte_buchungen(kasse_id, bis_datum)
        if not buchungen:
            raise ValueError("Keine exportierbaren Buchungen im angegebenen Zeitraum.")

        kasse = self._kasse.get_kasse(kasse_id)
        von_datum = buchungen[0]["buchungsdatum"]
        einst = self._fibu_einstellungen.get()
        kostenstelle, kostentraeger = self._kasse_kost(kasse, einst)
        gegenkonto_map, kostentraeger_map = self._kategorie_konten(kasse_id, einst)

        fehler = self._fbasc_validieren(kasse, buchungen, gegenkonto_map)
        if fehler:
            raise FibuKassenExportFehler(fehler)

        # Export-Header (Dateiname erst mit echter ID) anlegen.
        export = KassenbuchExport(
            kasse_id=kasse_id, zeitraum_von=von_datum, zeitraum_bis=bis_datum,
            dateiname="pending", anzahl_buchungen=len(buchungen), format="fbasc",
        )
        gespeichert = self._export.create_export(export, exported_by)
        dateiname = f"{self._slug(kasse.name)}-export-{gespeichert.id}.zip"
        self._export.update_dateiname(gespeichert.id, dateiname)

        zip_bytes = self._baue_fbasc_zip(
            kasse, buchungen, von_datum, bis_datum,
            kostenstelle, kostentraeger, gegenkonto_map, kostentraeger_map, exported_by,
        )

        self._buchung.mark_buchungen_exportiert(
            [b["id"] for b in buchungen], gespeichert.id
        )
        return dateiname, zip_bytes

    def reexportiere_fbasc(
        self,
        export_id: int,
        user_id: int = None,
        is_admin: bool = False,
    ) -> tuple[str, bytes]:
        """Baut das FBASC-Zip eines abgeschlossenen Exports erneut (kein neuer Lauf,
        keine neue Sperre). Belege/Bericht werden aus dem aktuellen Stand rekonstruiert."""
        export = self._export.get_export(export_id)
        if user_id is not None:
            self._pruefe_exportrecht(export.kasse_id, user_id, is_admin)
        kasse = self._kasse.get_kasse(export.kasse_id)
        buchungen = self._export.get_buchungen_fuer_export(export_id)
        einst = self._fibu_einstellungen.get()
        kostenstelle, kostentraeger = self._kasse_kost(kasse, einst)
        gegenkonto_map, kostentraeger_map = self._kategorie_konten(export.kasse_id, einst)
        zip_bytes = self._baue_fbasc_zip(
            kasse, buchungen, export.zeitraum_von, export.zeitraum_bis,
            kostenstelle, kostentraeger, gegenkonto_map, kostentraeger_map, export.exportiert_von or "",
        )
        return export.dateiname, zip_bytes

    def zuruecknehmen_export(
        self,
        export_id: int,
        benutzer: str,
        user_id: int = None,
        is_admin: bool = False,
    ) -> dict:
        """Un-Export: den jüngsten Export einer Kasse zurücknehmen.

        Löst die Sperre aller Buchungen des Exports (sie erscheinen wieder in der
        Vorschau und sind editier-/stornierbar) und soft-deletet den Export-Header.
        Nur der jüngste Export einer Kasse ist erlaubt – ältere haben Datums-Folgen.

        Raises:
            KeyError: Wenn der Export nicht existiert.
            KeinExportrechtError: Wenn kein Exportrecht für die Kasse.
            ValueError: Wenn der Export nicht der jüngste der Kasse ist.
        """
        export = self._export.get_export(export_id)  # KeyError → 404
        if user_id is not None:
            self._pruefe_exportrecht(export.kasse_id, user_id, is_admin)
        if not self._export.is_latest_export(export_id):
            raise ValueError(
                "Nur der jüngste Export einer Kasse kann zurückgenommen werden."
            )
        anzahl = self._buchung.unmark_buchungen_exportiert(export_id)
        self._export.soft_delete(export_id, benutzer)
        return {"zurueckgenommen": export_id, "buchungen_wieder_offen": anzahl}

    # -- FBASC-Hilfen ------------------------------------------------------

    @staticmethod
    def _slug(name: str) -> str:
        return name.lower().replace(" ", "-")

    @staticmethod
    def _safe_basename(roh: str) -> str:
        """Dateisystem-/Zip-tauglicher Basisname (nur [A-Za-z0-9_-])."""
        s = re.sub(r"[^A-Za-z0-9_-]+", "-", roh).strip("-")
        return s or "beleg"

    def _kasse_kost(self, kasse: Kasse, einst) -> tuple:
        """Kostenstelle (Feld 07) aus der Abteilung der Kasse, sonst Verein-Default;
        Kostenträger (Feld 08) aus den Fibu-Einstellungen."""
        kostenstelle = None
        if kasse.abteilung_id is not None and self._abteilung is not None:
            try:
                kostenstelle = self._abteilung.get_abteilung(kasse.abteilung_id).kostenstelle
            except KeyError:
                kostenstelle = None
        if kostenstelle is None:
            kostenstelle = einst.verein_kostenstelle
        return kostenstelle, einst.default_kostentraeger

    def _kategorie_konten(self, kasse_id: int, einst) -> tuple[dict, dict]:
        """(gegenkonto_map, kostentraeger_map) je Kategorie-Name (casefold) für die Kasse.

        Die System-Kategorie „Kassendifferenz" (Differenzbuchung einer Zählung) gibt es
        nicht in der Kategorie-Verwaltung; ihr Gegenkonto kommt aus den Fibu-Einstellungen,
        ihr Kostenträger aus dem Default. Ein Kategorie-Kostenträger von None bedeutet
        „Default aus den Fibu-Einstellungen"."""
        kats = self._kategorie.list_for_kasse(kasse_id) if self._kategorie else []
        gegenkonto = {k.name.casefold(): k.gegenkonto for k in kats}
        gegenkonto.setdefault(KASSENDIFFERENZ_KATEGORIE.casefold(), einst.kassendifferenz_gegenkonto)
        kostentraeger = {k.name.casefold(): k.kostentraeger for k in kats}
        return gegenkonto, kostentraeger

    @staticmethod
    def _fbasc_validieren(kasse: Kasse, buchungen: list[dict], gegenkonto_map: dict) -> list[str]:
        """Sammelt Konfigurationsfehler (fehlendes Sachkonto/Gegenkonto)."""
        fehler: list[str] = []
        if not kasse.sachkonto:
            fehler.append(f"Kasse „{kasse.name}“ hat kein Sachkonto (Feld 00) hinterlegt.")
        fehlend = sorted({(b.get("kategorie") or "").strip()
                          for b in buchungen
                          if not gegenkonto_map.get((b.get("kategorie") or "").casefold())})
        for kat in fehlend:
            if kat.casefold() == KASSENDIFFERENZ_KATEGORIE.casefold():
                fehler.append("System-Kategorie „Kassendifferenz“ hat kein Gegenkonto – "
                              "bitte in den Fibu-Einstellungen setzen.")
            elif kat:
                fehler.append(f"Kategorie „{kat}“ hat kein Gegenkonto (Feld 01).")
            else:
                fehler.append("Buchung ohne Kategorie – kein Gegenkonto zuordenbar.")
        return fehler

    def _lese_anhang(self, anhang: KassenbuchungAnhang) -> bytes | None:
        """Beleg-Datei vom Datenträger lesen; fehlende Datei → None (wird übersprungen)."""
        if self._anhang_service is None:
            return None
        try:
            return (self._anhang_service.upload_path / anhang.stored_name).read_bytes()
        except OSError:
            logger.warning("Beleg-Datei fehlt beim Export: %s", anhang.stored_name)
            return None

    @staticmethod
    def _anhang_ext(anhang: KassenbuchungAnhang) -> str:
        ext = os.path.splitext(anhang.stored_name)[1] or os.path.splitext(anhang.original_name)[1]
        return ext.lower()

    def _baue_fbasc_zip(
        self, kasse: Kasse, buchungen: list[dict], von_datum: str, bis_datum: str,
        kostenstelle, kostentraeger, gegenkonto_map: dict, kostentraeger_map: dict, exported_by: str,
    ) -> bytes:
        """Rendert je Wirtschaftsjahr eine fbasc_<Jahr>.hia + sammelt Belege + Bericht in ein
        flaches Zip (alles im Root). Reicht der Zeitraum über einen Jahreswechsel, steht die
        0,00-Zeile des Berichts in der Datei des jüngsten Jahres (sie hängt an der letzten
        Buchung)."""
        positionen: list[FibuExportPosition] = []
        dateien: dict[str, bytes] = {}
        verwendet: set[str] = set()
        letzte_hauptzeile: FibuExportPosition | None = None

        for b in buchungen:
            kategorie = b.get("kategorie") or ""
            gegenkonto = gegenkonto_map.get(kategorie.casefold())
            # Kostenträger: Kategorie-Override, sonst Default aus den Fibu-Einstellungen.
            kt = kostentraeger_map.get(kategorie.casefold())
            eff_kostentraeger = kt if kt is not None else kostentraeger
            basis = self._eindeutiger_basis(b, verwendet)
            gelesen = [(a, c) for a in (self._anhang_repo.list_by_buchung(b["id"]) if self._anhang_repo else [])
                       if (c := self._lese_anhang(a)) is not None]
            primaer = None
            extras: list[tuple[int, str]] = []
            for i, (a, content) in enumerate(gelesen):
                fname = f"{basis}{self._anhang_ext(a)}" if i == 0 else f"{basis}-{i + 1}{self._anhang_ext(a)}"
                dateien[fname] = content
                if i == 0:
                    primaer = fname
                else:
                    extras.append((i + 1, fname))
            hauptzeile = self._fbasc_position(
                b, kasse, gegenkonto, kostenstelle, eff_kostentraeger, primaer)
            positionen.append(hauptzeile)
            letzte_hauptzeile = hauptzeile
            # Zusatzbelege: 0,00-Zeile auf DENSELBEN Konten wie ihre Buchung (kein Selbst-
            # buchungs-Split in der Fibu), trägt nur das weitere Dokument in Feld 39.
            for nr, fname in extras:
                positionen.append(replace(
                    hauptzeile, betrag=0.0, dokument=fname,
                    buchungstext=f"{hauptzeile.buchungstext} (Beleg {nr})"))

        # Perioden-Bericht: per Definition an die LETZTE Buchung des Exports (übernimmt
        # deren Konten) als 0,00-Zeile, die nur das Bericht-PDF trägt.
        bericht_name = f"bericht-{von_datum}-bis-{bis_datum}.pdf"
        dateien[bericht_name] = self._erzeuge_bericht_pdf(kasse, von_datum, bis_datum, exported_by)
        if letzte_hauptzeile is not None:
            positionen.append(replace(
                letzte_hauptzeile, betrag=0.0, dokument=bericht_name,
                buchungstext=f"Kassenbericht {von_datum} bis {bis_datum}"))

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for hia_name, hia in fibu_formatter.render_je_wirtschaftsjahr(positionen).items():
                zf.writestr(hia_name, hia)
            for fname, content in dateien.items():
                zf.writestr(fname, content)
        return buf.getvalue()

    def _eindeutiger_basis(self, b: dict, verwendet: set) -> str:
        basis = self._safe_basename(str(b.get("belegnummer") or f"buchung-{b['id']}"))
        kandidat, n = basis, 1
        while kandidat in verwendet:
            n += 1
            kandidat = f"{basis}-b{n}"
        verwendet.add(kandidat)
        return kandidat

    def _fbasc_position(
        self, b: dict, kasse: Kasse, gegenkonto, kostenstelle, kostentraeger, dokument,
    ) -> FibuExportPosition:
        """Eine Kassenbuchung → FBASC-Sachkonto-Zeile (Einnahme=S / Ausgabe=H)."""
        einnahme = b.get("einnahme_cent") or 0
        ausgabe = b.get("ausgabe_cent") or 0
        betrag = (einnahme if einnahme else ausgabe) / 100
        beleg = b.get("belegnummer") or f"buchung-{b['id']}"
        return FibuExportPosition(
            quelle_typ="kassenbuchung", quelle_id=b["id"], art="forderung",
            konto=kasse.sachkonto, gegenkonto=gegenkonto, betrag=betrag,
            soll_haben="S" if einnahme else "H", belegnummer=str(beleg),
            kontenart="S", kostenstelle=kostenstelle, kostentraeger=kostentraeger,
            belegdatum=b["buchungsdatum"], buchungstext=b.get("buchungstext") or "",
            bezeichnung=b.get("kategorie") or "", dokument=dokument,
        )

    def _erzeuge_bericht_pdf(self, kasse: Kasse, von_datum: str, bis_datum: str, erstellt_von: str) -> bytes:
        """Perioden-Kassenbericht als PDF (dieselbe Ausgabe wie der /bericht.pdf-Endpoint)."""
        daten = self.get_kassenbericht_daten(
            kasse.id, von_datum, bis_datum, include_storniert=True)
        buchungen_pdf = [
            {**asdict(e["buchung"]), "ist_storniert": e["buchung"].ist_storniert}
            for e in daten["buchungen"]
        ]
        return erstelle_kassenbuch_pdf(
            kasse_name=daten["kasse"].name, von_datum=von_datum, bis_datum=bis_datum,
            buchungen=buchungen_pdf, anfangsbestand_cent=daten["anfangsbestand_cent"],
            erstellt_von=erstellt_von, archiviert_bis=daten["archiviert_bis"],
        )

    # -----------------------------------
    # Kassenbericht-Daten (für PDF)
    # -----------------------------------

    def get_kassenbericht_daten(
        self,
        kasse_id: int,
        von_datum: str,
        bis_datum: str,
        include_storniert: bool = False,
        user_id: int = None,
        is_admin: bool = False,
    ) -> dict:
        """Gibt alle Daten für den PDF-Kassenbericht zurück.

        Raises:
            KeinLesezugriffError: Wenn kein Lesezugriff auf die Kasse.
        """
        if user_id is not None:
            self._pruefe_lesezugriff(kasse_id, user_id, is_admin)

        kasse = self._kasse.get_kasse(kasse_id)

        # Anfangsbestand: Bestand am Tag VOR von_datum
        from datetime import timedelta
        vortag = str(date.fromisoformat(von_datum) - timedelta(days=1))
        anfangsbestand_cent = self._kasse.get_bestand_zum_datum_cent(kasse_id, vortag)

        # Reicht der Zeitraum in bereits archivierte Buchungen zurück? Dann fehlen dort
        # Zeilen, während ihr Saldo im Anfangsbestand steckt – der Bericht muss das sagen,
        # sonst wirkt er nur unerklärlich lückenhaft (#189). `anfangsbestand_ab` ist der
        # erste NICHT mehr abgedeckte Tag, archiviert ist also alles bis zum Vortag.
        archiviert_bis = None
        if kasse.anfangsbestand_ab:
            letzter = str(date.fromisoformat(kasse.anfangsbestand_ab) - timedelta(days=1))
            if von_datum <= letzter:
                archiviert_bis = letzter

        buchungen = self._buchung.list_kassenbuchungen(
            kasse_id, von_datum, bis_datum, include_storniert=include_storniert
        )

        # Laufenden Bestand berechnen
        laufender_bestand = anfangsbestand_cent
        buchungen_mit_bestand = []
        for b in buchungen:
            laufender_bestand += b.einnahme_cent - b.ausgabe_cent
            buchungen_mit_bestand.append({
                "buchung": b,
                "bestand_cent": laufender_bestand,
            })

        # Kategorien-Summen
        kategorien: dict[str, dict] = {}
        for b in buchungen:
            if b.ist_storniert:
                continue
            k = b.kategorie
            if k not in kategorien:
                kategorien[k] = {"einnahmen_cent": 0, "ausgaben_cent": 0}
            kategorien[k]["einnahmen_cent"] += b.einnahme_cent
            kategorien[k]["ausgaben_cent"] += b.ausgabe_cent

        return {
            "kasse": kasse,
            "von_datum": von_datum,
            "bis_datum": bis_datum,
            "erstellt_am": date.today().isoformat(),
            "anfangsbestand_cent": anfangsbestand_cent,
            "endbestand_cent": laufender_bestand,
            "buchungen": buchungen_mit_bestand,
            "kategorien": kategorien,
            "archiviert_bis": archiviert_bis,
        }

    # -----------------------------------
    # Anhang-Operationen
    # -----------------------------------

    def add_anhang(
        self,
        buchung_id: int,
        original_name: str,
        mime_type: str,
        inhalt: bytes,
        hochgeladen_von: int,
    ) -> KassenbuchungAnhang:
        """Speichert einen Datei-Anhang für eine Kassenbuchung.

        Bilder werden automatisch herunterskaliert und als JPEG gespeichert.

        Raises:
            DateitypNichtErlaubtError: Wenn der MIME-Typ nicht erlaubt ist.
            DateiZuGrossError: Wenn die Datei die Maximalgröße überschreitet.
            IOError: Wenn das Schreiben auf die Festplatte fehlschlägt.
        """
        if mime_type.startswith('image/'):
            inhalt = self._anhang_service.bild_zu_jpeg(inhalt)
            original_name = os.path.splitext(original_name)[0] + '.jpg'
            mime_type = 'image/jpeg'

        self._anhang_service.validiere(mime_type, len(inhalt))
        db_anhang = self._anhang_repo.create(KassenbuchungAnhang(
            buchung_id=buchung_id,
            original_name=original_name,
            mime_type=mime_type,
            dateigroesse=len(inhalt),
            hochgeladen_von=hochgeladen_von,
        ))
        try:
            self._anhang_service.schreibe(db_anhang.stored_name, inhalt)
        except IOError:
            self._anhang_repo.mark_deleted(db_anhang.id, 'SYSTEM_FEHLER')
            raise
        return db_anhang

    def get_anhaenge(self, buchung_id: int) -> list[KassenbuchungAnhang]:
        return self._anhang_repo.list_by_buchung(buchung_id)

    def get_anhang(self, id: int) -> KassenbuchungAnhang | None:
        """Einzelner Anhang inkl. gelöschter – der Aufrufer entscheidet, was zählt.

        Wird für den Datei-Download gebraucht: Der Router prüft damit, ob der
        Anhang zur angefragten Buchung gehört, bevor er die Datei ausliefert.
        """
        return self._anhang_repo.get(id)

    def mark_anhang_deleted(self, id: int, deleted_by: str, *, buchung_id: int) -> bool:
        """False, wenn der Beleg fehlt, schon gelöscht ist oder an einer anderen Buchung hängt."""
        return self._anhang_repo.mark_deleted(id, deleted_by, buchung_id=buchung_id)

    # -----------------------------------
    # Zählprotokoll (Kassenzählung / Stückelung)
    # -----------------------------------

    @staticmethod
    def _normalisiere_stueckelung(stueckelung: dict) -> tuple[dict, int]:
        """Validiert die Stückelung und gibt (normalisierte Stückelung, ist_cent) zurück.

        Keys werden auf gültige EUR-Werte (in Cent) geprüft; nur Einträge mit Anzahl > 0
        bleiben erhalten (Keys als Strings für JSONB).

        Raises:
            ZaehlungUngueltigError: Bei unbekanntem Wert oder negativer Anzahl.
        """
        erlaubt = set(EURO_STUECKELUNG_CENT)
        norm: dict[str, int] = {}
        ist_cent = 0
        for wert, anzahl in (stueckelung or {}).items():
            try:
                w = int(wert)
                a = int(anzahl)
            except (TypeError, ValueError):
                raise ZaehlungUngueltigError(f"Ungültiger Stückelungs-Eintrag: {wert!r} → {anzahl!r}")
            if w not in erlaubt:
                raise ZaehlungUngueltigError(f"Unbekannter Münz-/Scheinwert: {w} Cent.")
            if a < 0:
                raise ZaehlungUngueltigError("Anzahl darf nicht negativ sein.")
            if a > 0:
                norm[str(w)] = a
                ist_cent += w * a
        return norm, ist_cent

    def erstelle_zaehlung(
        self,
        kasse_id: int,
        stueckelung: dict,
        created_by: str,
        notiz: str | None = None,
        ausloesende_buchung_id: int | None = None,
        kategorie: str | None = None,
        buchungstext: str | None = None,
        user_id: int = None,
        is_admin: bool = False,
    ) -> KassenZaehlung:
        """Erfasst eine Kassenzählung: legt die Zähl-/Differenzbuchung an, speichert das
        Protokoll und hängt das Zählprotokoll-PDF an die Buchung.

        Die Differenz (Ist − Soll, mit Soll = aktueller Buchbestand = „Altbestand") wird
        immer verbucht; `soll_cent` wird dabei eingefroren. Die Kategorie der Buchung ergibt
        sich nach Priorität:

        - `kategorie` gesetzt (Ticket #38, kategorie-getriebene Zählung): die Zählung *ist*
          die Buchung dieser Kategorie (z. B. Imbiss-Tageseinnahmen = Zählung − Altbestand).
          Die Kategorie muss zu den Stammdaten der Kasse gehören (wird validiert);
          `buchungstext` ist der Text der Buchung.
        - sonst `ausloesende_buchung_id` gesetzt: deren Kategorie (Kategorie-Trigger).
        - sonst: System-Kategorie „Kassendifferenz" (reiner Kassensturz/Abgleich).

        Bei Differenz 0 entsteht eine 0-€-Buchung als Träger des Protokolls.

        Raises:
            KeinSchreibzugriffError, ZaehlungUngueltigError, KategorieUngueltigError.
        """
        if self._zaehlung is None:
            raise RuntimeError("Zählungs-Repository nicht konfiguriert.")
        if user_id is not None:
            self._pruefe_schreibzugriff(kasse_id, user_id, is_admin)

        norm, ist_cent = self._normalisiere_stueckelung(stueckelung)
        soll_cent = self._kasse.get_bestand_cent(kasse_id)
        differenz_cent = ist_cent - soll_cent

        # Kategorie + Buchungstext der Zähl-Buchung bestimmen (Priorität siehe Docstring).
        text = (buchungstext or "").strip() or "Kassenzählung"
        if kategorie is not None:
            # Kategorie-getrieben: Membership gegen die Stammdaten prüfen (vor jeder Buchung,
            # damit bei ungültiger Kategorie nichts angelegt wird).
            self._validate_kategorie(kasse_id, kategorie)
            buchung_kategorie = kategorie
        elif ausloesende_buchung_id is not None:
            ausloeser = self._buchung.get_kassenbuchung(ausloesende_buchung_id)
            if ausloeser.kasse_id != kasse_id:
                raise ValueError("Auslösende Buchung gehört nicht zu dieser Kasse.")
            buchung_kategorie = ausloeser.kategorie or KASSENDIFFERENZ_KATEGORIE
        else:
            buchung_kategorie = KASSENDIFFERENZ_KATEGORIE

        # Zähl-/Differenzbuchung anlegen (Kategorie oben bereits validiert bzw. Systemkategorie
        # → create_buchung soll nicht erneut prüfen). Schreibzugriff ist oben geprüft.
        buchung = Kassenbuchung(
            kasse_id=kasse_id,
            buchungsdatum=date.today().isoformat(),
            buchungstext=text,
            kategorie=buchung_kategorie,
            einnahme_cent=differenz_cent if differenz_cent > 0 else 0,
            ausgabe_cent=-differenz_cent if differenz_cent < 0 else 0,
            notiz=notiz,
        )
        gespeicherte_buchung = self.create_buchung(
            buchung, created_by, skip_kategorie_validierung=True
        )

        # Protokoll speichern (verknüpft mit der Zähl-Buchung + ggf. auslösender Buchung).
        zaehlung = self._zaehlung.create(
            KassenZaehlung(
                kasse_id=kasse_id,
                ist_cent=ist_cent,
                soll_cent=soll_cent,
                differenz_cent=differenz_cent,
                stueckelung=norm,
                buchung_id=gespeicherte_buchung.id,
                ausloesende_buchung_id=ausloesende_buchung_id,
                notiz=notiz,
            ),
            created_by,
        )

        # Zählprotokoll-PDF erzeugen und an die Zähl-Buchung hängen (best-effort:
        # die Zählung selbst ist gebucht und darf an einem PDF-Fehler nicht scheitern).
        # Ob es geklappt hat, sagt `protokoll_anhang()` — die Oberfläche zeigt es an
        # und bietet „nachtragen" an, damit ein Fehlschlag nicht unbemerkt bleibt.
        if user_id is not None:
            try:
                self._haenge_zaehlprotokoll_an(
                    zaehlung, gespeicherte_buchung, hochgeladen_von=user_id
                )
            except Exception:
                logger.exception(
                    "Zählprotokoll-PDF konnte nicht erzeugt/angehängt werden (Zählung %s).",
                    zaehlung.id,
                )

        return zaehlung

    # -- Protokoll-PDF: erzeugen, anhängen, nachtragen ----------------------

    def _haenge_zaehlprotokoll_an(
        self, zaehlung: KassenZaehlung, buchung: Kassenbuchung, hochgeladen_von: int,
    ) -> KassenbuchungAnhang:
        """Baut das Zählprotokoll-PDF aus der gespeicherten Zählung und hängt es
        an deren Zähl-Buchung.

        Nimmt die Daten bewusst aus `zaehlung` (nicht aus den Aufruf-Parametern),
        damit ein nachträglicher Lauf dasselbe Protokoll erzeugt wie der erste.
        """
        if self._anhang_repo is None or self._anhang_service is None:
            raise RuntimeError("Anhang-Repository/-Service nicht konfiguriert.")
        kasse = self._kasse.get_kasse(zaehlung.kasse_id)
        pdf_bytes = erstelle_zaehlprotokoll_pdf(
            kasse_name=kasse.name,
            stueckelung=zaehlung.stueckelung or {},
            ist_cent=zaehlung.ist_cent,
            soll_cent=zaehlung.soll_cent,
            differenz_cent=zaehlung.differenz_cent,
            gezaehlt_am=zaehlung.created_at or "",
            gezaehlt_von=zaehlung.created_by or "",
            belegnummer=buchung.belegnummer or "",
            notiz=zaehlung.notiz or "",
        )
        return self.add_anhang(
            buchung_id=buchung.id,
            original_name=zaehlprotokoll_dateiname(zaehlung.id),
            mime_type="application/pdf",
            inhalt=pdf_bytes,
            hochgeladen_von=hochgeladen_von,
        )

    def protokoll_anhang(self, zaehlung: KassenZaehlung) -> KassenbuchungAnhang | None:
        """Der angehängte Protokoll-Beleg einer Zählung — None, wenn er fehlt.

        Erkannt wird er am Dateinamen, der die Zählungs-ID trägt; hochgeladene
        Belege an derselben Buchung zählen also nicht als Protokoll.
        """
        if self._anhang_repo is None or zaehlung.buchung_id is None:
            return None
        name = zaehlprotokoll_dateiname(zaehlung.id)
        for anhang in self._anhang_repo.list_by_buchung(zaehlung.buchung_id):
            if anhang.original_name == name:
                return anhang
        return None

    def protokoll_nachtragen(
        self, kasse_id: int, zaehlung_id: int, user_id: int, is_admin: bool = False,
    ) -> KassenbuchungAnhang:
        """Erzeugt das Zählprotokoll-PDF nachträglich und hängt es an die Zähl-Buchung.

        Idempotent: hängt es schon dran, kommt der vorhandene Anhang zurück. Gedacht
        für Zählungen, bei denen das Anhängen beim Buchen fehlgeschlagen ist.

        Raises:
            KeinSchreibzugriffError, KeyError (Zählung/Buchung unbekannt).
        """
        if self._zaehlung is None:
            raise RuntimeError("Zählungs-Repository nicht konfiguriert.")
        self._pruefe_schreibzugriff(kasse_id, user_id, is_admin)

        zaehlung = self._zaehlung.get(zaehlung_id)
        if zaehlung is None or zaehlung.deleted_at or zaehlung.kasse_id != kasse_id:
            raise KeyError(f"Zählung {zaehlung_id} nicht gefunden.")
        if zaehlung.buchung_id is None:
            raise KeyError(f"Zählung {zaehlung_id} hat keine Buchung.")

        vorhanden = self.protokoll_anhang(zaehlung)
        if vorhanden is not None:
            return vorhanden

        buchung = self._buchung.get_kassenbuchung(zaehlung.buchung_id)
        return self._haenge_zaehlprotokoll_an(zaehlung, buchung, hochgeladen_von=user_id)

    def list_zaehlungen(
        self, kasse_id: int, user_id: int = None, is_admin: bool = False,
    ) -> list[KassenZaehlung]:
        """Listet die Zählprotokolle einer Kasse (neueste zuerst).

        Raises:
            KeinLesezugriffError: Wenn kein Lesezugriff auf die Kasse.
        """
        if user_id is not None:
            self._pruefe_lesezugriff(kasse_id, user_id, is_admin)
        return self._zaehlung.list_for_kasse(kasse_id)
