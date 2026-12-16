"""Frühere Mitgliedszeiten eines Mitglieds (Schema v128, Ticket #221).

Das Mitglied selbst trägt nur die laufende Zeit (eintrittsdatum/austrittsdatum).
Bei einem Wiedereintritt wandert die abgeschlossene Zeit hierher; ``wiedereintritt``
erledigt das zusammen mit dem Beenden der alten Zuordnungen in EINER Transaktion.
"""
from dataclasses import dataclass, field
from typing import Optional

from app.db.base_repository import BaseRepository
from app.db.funktion_repository import FUNKTION_PASSIV
from app.services.mitgliedschaft import (
    mandat_verfallen, neue_mandatsreferenz, pruefe_wiedereintritt,
)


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
class MandatBeimWiedereintritt:
    """Was mit dem SEPA-Mandat eines Lastschrift-Zahlers passiert ist."""
    neu: bool                       # True = neues Mandat angelegt (altes verfallen)
    mandatsref: Optional[str]
    mandatsdatum: Optional[str]
    letzter_einzug: Optional[str]   # Bezugsdatum der 36-Monats-Frist
    alte_mandatsref: Optional[str] = None


@dataclass
class WiedereintrittErgebnis:
    vorzeit: MitgliedVorzeit
    # Je Zuordnungs-Tabelle, wie viele offene Zeilen zum alten Austritt beendet wurden.
    beendet: dict[str, int] = field(default_factory=dict)
    # Nur bei zahlungsart='lastschrift', sonst None.
    mandat: Optional[MandatBeimWiedereintritt] = None
    # Abteilungen, die ab dem neuen Eintritt wieder zugeordnet wurden (IDs).
    zugeordnet: list[int] = field(default_factory=list)


@dataclass
class AbteilungsVorschlag:
    """Eine Abteilung, der jemand am Austrittstag angehörte – Vorschlag fürs
    Wiederaufleben beim Wiedereintritt."""
    abteilung_id: int
    name: str
    # Am Austrittstag passiv geführt. Wird NICHT mit übernommen (wirkt auf den
    # Beitrag) – nur angezeigt, damit man es bewusst neu entscheidet.
    passiv: bool = False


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

    def abteilungen_beim_austritt(self, mitglied_id: int) -> list[AbteilungsVorschlag]:
        """Abteilungen, denen das Mitglied am (gespeicherten) Austrittstag angehörte.

        Am Austrittstag selbst zählt eine Zuordnung noch (wie überall: von/bis
        einschließlich). Gelöschte Abteilungen fallen heraus – dorthin kann niemand
        zurück. Ohne Austrittsdatum gibt es nichts vorzuschlagen.
        """
        with self.cursor() as cur:
            cur.execute(
                f"""
                SELECT DISTINCT a.id AS abteilung_id, a.name,
                       EXISTS (
                           SELECT 1 FROM mitglied_funktion mf
                           WHERE mf.mitglied_id = m.id AND mf.deleted_at IS NULL
                             AND mf.funktion = '{FUNKTION_PASSIV}'
                             AND (mf.abteilung_id IS NULL OR mf.abteilung_id = a.id)
                             AND (NULLIF(mf.von, '') IS NULL OR LEFT(mf.von, 10) <= aus.tag)
                             AND (NULLIF(mf.bis, '') IS NULL OR LEFT(mf.bis, 10) >= aus.tag)
                       ) AS passiv
                FROM mitglied m
                CROSS JOIN LATERAL (SELECT LEFT(m.austrittsdatum, 10) AS tag) aus
                JOIN mitglied_abteilung ma
                  ON ma.mitglied_id = m.id AND ma.deleted_at IS NULL
                JOIN abteilung a ON a.id = ma.abteilung_id AND a.deleted_at IS NULL
                WHERE m.id = %s AND m.deleted_at IS NULL
                  AND NULLIF(m.austrittsdatum, '') IS NOT NULL
                  AND (NULLIF(ma.von, '') IS NULL OR LEFT(ma.von, 10) <= aus.tag)
                  AND (NULLIF(ma.bis, '') IS NULL OR LEFT(ma.bis, 10) >= aus.tag)
                ORDER BY a.name
                """,
                (mitglied_id,),
            )
            return [AbteilungsVorschlag(**dict(r)) for r in cur.fetchall()]

    def wiedereintritt(self, mitglied_id: int, eintrittsdatum: str,
                       expected_version: int, updated_by: str,
                       abteilung_ids: tuple[int, ...] = ()) -> Optional[WiedereintrittErgebnis]:
        """Erneuter Eintritt nach einem Austritt – alles oder nichts:

        1. die bisherige Zeit (Eintritt–Austritt) als Vorzeit ablegen,
        2. offene Abteilungs-/Funktions-/Mannschafts-Zuordnungen zum alten Austritt
           beenden (s. ``_ZUORDNUNGS_TABELLEN``),
        3. am Mitglied das neue Eintrittsdatum setzen und den Austritt leeren,
        4. bei Lastschrift-Zahlern das SEPA-Mandat klären (s. ``_mandat``),
        5. die gewählten ``abteilung_ids`` ab dem neuen Eintritt unbefristet zuordnen
           (s. ``_abteilungen_zuordnen``). Die Berechtigung je Abteilung prüft der
           Aufrufer.

        Die Mitgliedsnummer bleibt – es ist dieselbe Person. Funktionen und
        Mannschaften legt man danach wie bei einem Neueintritt an.

        None bei Versionskonflikt oder unbekanntem/gelöschtem Mitglied; ValueError,
        wenn die Fachregel (``pruefe_wiedereintritt``) verletzt ist.
        """
        with self.cursor() as cur:
            cur.execute(
                "SELECT eintrittsdatum, austrittsdatum, version, mitgliedsnummer, "
                "zahlungsart, sepa_mandatsref, sepa_mandatsdatum FROM mitglied "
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

            mandat = self._mandat(cur, mitglied_id, m, austritt, neu)
            zugeordnet = self._abteilungen_zuordnen(
                cur, mitglied_id, abteilung_ids, neu, updated_by)

            cur.execute(
                """
                UPDATE mitglied
                SET eintrittsdatum = %s,
                    austrittsdatum = NULL,
                    sepa_mandatsref = %s,
                    sepa_mandatsdatum = %s,
                    version = version + 1,
                    updated_at = CURRENT_TIMESTAMP,
                    updated_by = %s
                WHERE id = %s
                """,
                (neu,
                 mandat.mandatsref if mandat else m['sepa_mandatsref'],
                 mandat.mandatsdatum if mandat else m['sepa_mandatsdatum'],
                 updated_by, mitglied_id),
            )

            cur.execute(self._SELECT + " WHERE id = %s", (vorzeit_id,))
            return WiedereintrittErgebnis(
                vorzeit=MitgliedVorzeit(**dict(cur.fetchone())), beendet=beendet,
                mandat=mandat, zugeordnet=zugeordnet)

    @staticmethod
    def _abteilungen_zuordnen(cur, mitglied_id: int, abteilung_ids, neu: str,
                              updated_by: str) -> list[int]:
        """Neue Zuordnung je Abteilung ab ``neu``, unbefristet.

        Bewusst eine NEUE Zeile statt die alte zu verlängern: Die alte endet am
        Austritt, die Lücke bleibt sichtbar und der Abteilungsbeitrag beginnt erst
        mit dem neuen Eintritt. Eine Abteilung, der jemand ab ``neu`` ohnehin
        angehört (vorab angelegt), wird übersprungen; eine unbekannte oder gelöschte
        bricht alles ab (ValueError → Rollback).
        """
        zugeordnet: list[int] = []
        for aid in dict.fromkeys(abteilung_ids):      # Reihenfolge behalten, doppelt raus
            cur.execute("SELECT name FROM abteilung WHERE id = %s AND deleted_at IS NULL",
                        (aid,))
            if cur.fetchone() is None:
                raise ValueError(f"Abteilung {aid} gibt es nicht (mehr).")
            cur.execute(
                """
                SELECT 1 FROM mitglied_abteilung
                WHERE mitglied_id = %s AND abteilung_id = %s AND deleted_at IS NULL
                  AND (NULLIF(bis, '') IS NULL OR LEFT(bis, 10) >= %s)
                """,
                (mitglied_id, aid, neu),
            )
            if cur.fetchone():
                continue
            cur.execute(
                """
                INSERT INTO mitglied_abteilung
                    (mitglied_id, abteilung_id, von, bis, created_by, updated_at, updated_by)
                VALUES (%s, %s, %s, NULL, %s, CURRENT_TIMESTAMP, %s)
                """,
                (mitglied_id, aid, neu, updated_by, updated_by),
            )
            zugeordnet.append(aid)
        return zugeordnet

    @staticmethod
    def _mandat(cur, mitglied_id: int, m: dict, austritt: str,
                neu: str) -> Optional[MandatBeimWiedereintritt]:
        """SEPA-Mandat beim Wiedereintritt – nur für Lastschrift-Zahler.

        Fehlt Referenz oder Datum am Mitglied, leiten SEPA-Lauf und FBASC-Export sie
        ab (Mitgliedsnummer bzw. **Eintrittsdatum**). Das neue Eintrittsdatum würde
        also still zum Datum eines Mandats, das nie neu unterschrieben wurde. Deshalb
        wird hier immer ausdrücklich gespeichert:

        - **Mandat noch gültig** (≤ 36 Monate seit dem letzten Einzug): die bisherigen,
          ggf. abgeleiteten Werte festschreiben – es bleibt dasselbe Mandat.
        - **verfallen**: neues Mandat mit neuer Referenz (``<Nummer>-<Zeit-Nr.>``) und
          dem neuen Eintrittsdatum als Mandatsdatum. Beides geht mit dem nächsten
          SEPA-Lauf und FBASC-Export hinaus (dort Feld 47/48 → hmd überschreibt).

        Letzter Einzug = jüngster nicht zurückgenommener SEPA-Lauf mit einem Posten des
        Mitglieds; ohne einen solchen der alte Austritt (bis dahin lief der Beitrag).
        """
        if (m['zahlungsart'] or '').strip() != 'lastschrift':
            return None
        nummer = m['mitgliedsnummer']
        alt_ref = (m['sepa_mandatsref'] or '').strip() or (
            str(nummer) if nummer is not None else None)
        alt_datum = ((m['sepa_mandatsdatum'] or '').strip()
                     or (m['eintrittsdatum'] or '').strip())[:10] or None

        cur.execute(
            """
            SELECT MAX(LEFT(l.ausfuehrungsdatum, 10)) AS letzter
            FROM sepa_lauf_position p
            JOIN sepa_lauf l ON l.id = p.sepa_lauf_id
            WHERE p.mitglied_id = %s
              AND p.deleted_at IS NULL AND l.deleted_at IS NULL
            """,
            (mitglied_id,),
        )
        letzter = cur.fetchone()['letzter'] or austritt

        if not mandat_verfallen(letzter, neu):
            return MandatBeimWiedereintritt(
                neu=False, mandatsref=alt_ref, mandatsdatum=alt_datum,
                letzter_einzug=letzter, alte_mandatsref=alt_ref)

        basis = str(nummer) if nummer is not None else alt_ref
        if not basis:
            # Weder Nummer noch Referenz – nichts, woraus sich ein Mandat bilden ließe;
            # der SEPA-Lauf weist das Mitglied ohnehin als nicht einziehbar aus.
            return MandatBeimWiedereintritt(
                neu=False, mandatsref=None, mandatsdatum=alt_datum,
                letzter_einzug=letzter)
        cur.execute(
            "SELECT COUNT(*) AS n FROM mitglied_vorzeit "
            "WHERE mitglied_id = %s AND deleted_at IS NULL",
            (mitglied_id,),
        )
        laufende_nr = cur.fetchone()['n'] + 1   # Vorzeiten (inkl. der neuen) + jetzt
        cur.execute(
            "SELECT DISTINCT sepa_mandatsref AS ref FROM mitglied "
            "WHERE sepa_mandatsref LIKE %s",
            (basis.replace('%', r'\%').replace('_', r'\_') + '-%',),
        )
        vergeben = {r['ref'] for r in cur.fetchall()} | {alt_ref or ''}
        return MandatBeimWiedereintritt(
            neu=True, mandatsref=neue_mandatsreferenz(basis, laufende_nr, vergeben),
            mandatsdatum=neu, letzter_einzug=letzter, alte_mandatsref=alt_ref)
