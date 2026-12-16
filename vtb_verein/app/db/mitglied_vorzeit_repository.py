"""Frühere Mitgliedszeiten eines Mitglieds (Schema v128, Ticket #221).

Das Mitglied selbst trägt nur die laufende Zeit (eintrittsdatum/austrittsdatum).
Bei einem Wiedereintritt wandert die abgeschlossene Zeit hierher; ``wiedereintritt``
erledigt das zusammen mit dem Beenden der alten Zuordnungen in EINER Transaktion.
"""
from dataclasses import dataclass, field
from typing import Optional

from app.db.base_repository import BaseRepository
from app.services.mitgliedschaft import pruefe_wiedereintritt


@dataclass
class MitgliedVorzeit:
    id: Optional[int] = None
    mitglied_id: Optional[int] = None
    eintrittsdatum: Optional[str] = None
    austrittsdatum: Optional[str] = None
    version: int = 1
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None
    deleted_at: Optional[str] = None
    deleted_by: Optional[str] = None


@dataclass
class WiedereintrittErgebnis:
    vorzeit: MitgliedVorzeit
    # Je Zuordnungs-Tabelle, wie viele offene Zeilen zum alten Austritt beendet wurden.
    beendet: dict[str, int] = field(default_factory=dict)


# Zuordnungen, die heute nur IMPLIZIT über das Vereins-Austrittsdatum enden: Beitrag
# (`verein_bis`), Kader und Termine kappen ein offenes `bis` am Austritt. Fällt das
# Austrittsdatum beim Wiedereintritt weg, liefen sie rückwirkend durch die Lücke weiter
# – Abteilungsbeitrag für Monate, in denen niemand Mitglied war. Deshalb bekommen sie
# vorher ein echtes Ende.
_ZUORDNUNGS_TABELLEN = ("mitglied_abteilung", "mitglied_funktion", "mitglied_mannschaft")


class MitgliedVorzeitRepository(BaseRepository):

    _SELECT = """
        SELECT id, mitglied_id, eintrittsdatum, austrittsdatum, version,
               created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
        FROM mitglied_vorzeit
    """

    def list_by_mitglied(self, mitglied_id: int) -> list[MitgliedVorzeit]:
        """Aktive Vorzeiten, jüngste zuerst."""
        with self.cursor() as cur:
            cur.execute(
                self._SELECT + " WHERE mitglied_id = %s AND deleted_at IS NULL "
                "ORDER BY austrittsdatum DESC, id DESC",
                (mitglied_id,),
            )
            return [MitgliedVorzeit(**dict(r)) for r in cur.fetchall()]

    def get(self, id: int) -> Optional[MitgliedVorzeit]:
        with self.cursor() as cur:
            cur.execute(self._SELECT + " WHERE id = %s AND deleted_at IS NULL", (id,))
            row = cur.fetchone()
            return MitgliedVorzeit(**dict(row)) if row else None

    def mark_deleted(self, id: int, deleted_by: str) -> bool:
        with self.cursor() as cur:
            cur.execute(
                """
                UPDATE mitglied_vorzeit
                SET deleted_at = CURRENT_TIMESTAMP,
                    deleted_by = %s,
                    version = version + 1
                WHERE id = %s AND deleted_at IS NULL
                """,
                (deleted_by, id),
            )
            return cur.rowcount == 1

    def wiedereintritt(self, mitglied_id: int, eintrittsdatum: str,
                       expected_version: int,
                       updated_by: str) -> Optional[WiedereintrittErgebnis]:
        """Erneuter Eintritt nach einem Austritt – alles oder nichts:

        1. die bisherige Zeit (Eintritt–Austritt) als Vorzeit ablegen,
        2. offene Abteilungs-/Funktions-/Mannschafts-Zuordnungen zum alten Austritt
           beenden (s. ``_ZUORDNUNGS_TABELLEN``),
        3. am Mitglied das neue Eintrittsdatum setzen und den Austritt leeren.

        Die Mitgliedsnummer bleibt – es ist dieselbe Person. Neue Zuordnungen legt man
        danach wie bei einem Neueintritt an.

        None bei Versionskonflikt oder unbekanntem/gelöschtem Mitglied; ValueError,
        wenn die Fachregel (``pruefe_wiedereintritt``) verletzt ist.
        """
        with self.cursor() as cur:
            cur.execute(
                "SELECT eintrittsdatum, austrittsdatum, version FROM mitglied "
                "WHERE id = %s AND deleted_at IS NULL FOR UPDATE",
                (mitglied_id,),
            )
            m = cur.fetchone()
            if m is None or m['version'] != expected_version:
                return None
            neu = pruefe_wiedereintritt(m['austrittsdatum'], eintrittsdatum)
            austritt = m['austrittsdatum'].strip()[:10]

            cur.execute(
                """
                INSERT INTO mitglied_vorzeit
                    (mitglied_id, eintrittsdatum, austrittsdatum,
                     created_by, updated_at, updated_by)
                VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP, %s)
                RETURNING id
                """,
                (mitglied_id, m['eintrittsdatum'], austritt, updated_by, updated_by),
            )
            vorzeit_id = cur.fetchone()['id']

            beendet: dict[str, int] = {}
            for tabelle in _ZUORDNUNGS_TABELLEN:
                # Nur, was vor dem Austritt begonnen hat und darüber hinaus offen ist.
                cur.execute(
                    f"""
                    UPDATE {tabelle}
                    SET bis = %(aus)s,
                        version = version + 1,
                        updated_at = CURRENT_TIMESTAMP,
                        updated_by = %(by)s
                    WHERE mitglied_id = %(mid)s AND deleted_at IS NULL
                      AND (NULLIF(bis, '') IS NULL OR LEFT(bis, 10) > %(aus)s)
                      AND (NULLIF(von, '') IS NULL OR LEFT(von, 10) <= %(aus)s)
                    """,
                    {'aus': austritt, 'by': updated_by, 'mid': mitglied_id},
                )
                beendet[tabelle] = cur.rowcount

            cur.execute(
                """
                UPDATE mitglied
                SET eintrittsdatum = %s,
                    austrittsdatum = NULL,
                    version = version + 1,
                    updated_at = CURRENT_TIMESTAMP,
                    updated_by = %s
                WHERE id = %s
                """,
                (neu, updated_by, mitglied_id),
            )

            cur.execute(self._SELECT + " WHERE id = %s", (vorzeit_id,))
            return WiedereintrittErgebnis(
                vorzeit=MitgliedVorzeit(**dict(cur.fetchone())), beendet=beendet)
