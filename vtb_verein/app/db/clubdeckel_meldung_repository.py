"""Warteschlange der Fremdbuchungs-Meldungen der Teamkasse (Schema v127).

Bucht jemand auf ein Teamkassen-Konto, der nicht dessen Inhaber ist, merkt die
API die Buchung hier vor. Der Sidecar holt sie über `faellige()` ab, sobald auf
dem Konto eine Weile Ruhe war, und hakt sie mit `als_gemeldet()` ab — gebündelt,
damit ein Abend am Tresen eine Nachricht ergibt und nicht eine je Strich.

„Konto" heißt hier: Teamkasse × Mitglied. Empfänger ist das Benutzerkonto des
Mitglieds (mitglied.user_id); wer keins hat, wird gar nicht erst vorgemerkt.
"""
from typing import Iterable, Optional

from app.db.base_repository import BaseRepository

AKTION_GEBUCHT = 'gebucht'
AKTION_STORNIERT = 'storniert'
AKTION_WIEDERHERGESTELLT = 'wiederhergestellt'


class ClubdeckelMeldungRepository(BaseRepository):

    def vormerken(self, aktion: str, akteur: str, akteur_user_id: Optional[int],
                  buchung_ids: Iterable[int] = (),
                  paar_refs: Iterable[str] = ()) -> int:
        """Merkt die genannten Buchungen für ihre Kontoinhaber vor.

        Paare (Zahlung, An-/Verkauf zwischen Mitgliedern) zählen immer ganz: Eine
        id aus einem Paar zieht die Gegenzeile mit, so wie storno()/restore() es
        auch tun — die Gegenseite ist schließlich genauso betroffen. Übersprungen
        werden Konten ohne Benutzerkonto und das des Auslösers selbst: Wer für
        sich bucht, muss davon nicht erfahren.

        Ausgenommen ist die Verkäufer-Gegenzeile eines Strichs über den Deckel
        ('verkauf' gepaart mit 'konsum', Artikelgruppe mit Mitglieds-Verkäufer):
        Wer am Tresen Bratwurst verkauft, will nicht zu jeder hören, die weggeht.
        Ein vom Wart erfasster An-/Verkauf ist dagegen kein Strich und meldet
        beide Seiten. Gibt die Zahl der Vormerkungen zurück.
        """
        ids = [int(i) for i in buchung_ids]
        refs = [str(r) for r in paar_refs if r]
        if not ids and not refs:
            return 0
        with self.cursor() as cur:
            cur.execute(
                """
                INSERT INTO clubdeckel_meldung (buchung_id, aktion, akteur)
                SELECT b.id, %(aktion)s, %(akteur)s
                FROM clubdeckel_buchung b
                JOIN mitglied m ON m.id = b.mitglied_id
                WHERE (b.id = ANY(%(ids)s::int[])
                       OR b.paar_ref = ANY(%(refs)s::text[])
                       OR b.paar_ref IN (SELECT p.paar_ref FROM clubdeckel_buchung p
                                         WHERE p.id = ANY(%(ids)s::int[])
                                           AND p.paar_ref IS NOT NULL))
                  AND m.user_id IS NOT NULL
                  AND m.user_id IS DISTINCT FROM %(akteur_user_id)s::int
                  AND NOT (b.typ = 'verkauf' AND EXISTS (
                      SELECT 1 FROM clubdeckel_buchung k
                      WHERE k.paar_ref = b.paar_ref AND k.typ = 'konsum'))
                """,
                {"aktion": aktion, "akteur": akteur, "akteur_user_id": akteur_user_id,
                 "ids": ids, "refs": refs},
            )
            return cur.rowcount

    def faellige(self, ruhe_minuten: int) -> list[dict]:
        """Offene Meldungen aller Konten, auf denen seit `ruhe_minuten` nichts
        Neues vorgemerkt wurde — mit allem, was die Nachricht braucht.

        Die Ruhe gilt je Konto (Teamkasse × Mitglied), nicht je Zeile: Kommt am
        Tresen alle zehn Minuten ein Strich dazu, wartet das ganze Konto, bis der
        Abend vorbei ist. Sortiert nach Konto und Zeitpunkt.
        """
        with self.cursor() as cur:
            cur.execute(
                """
                WITH offen AS (
                    SELECT mel.id AS meldung_id, mel.aktion, mel.akteur,
                           mel.created_at, mel.buchung_id,
                           b.deckel_id, b.mitglied_id, b.typ, b.menge, b.betrag,
                           b.artikel_name, b.gegen_name, b.notiz, b.beitrag_monat,
                           m.user_id,
                           max(mel.created_at) OVER (
                               PARTITION BY b.deckel_id, b.mitglied_id) AS zuletzt
                    FROM clubdeckel_meldung mel
                    JOIN clubdeckel_buchung b ON b.id = mel.buchung_id
                    JOIN mitglied m ON m.id = b.mitglied_id
                    WHERE mel.gemeldet_at IS NULL
                )
                SELECT o.*,
                       (SELECT am.id FROM users au
                        JOIN mitglied am ON am.user_id = au.id
                                        AND am.deleted_at IS NULL
                        WHERE au.username = o.akteur
                        ORDER BY am.id LIMIT 1) AS akteur_mitglied_id,
                       (SELECT am.vorname || ' ' || am.nachname FROM users au
                        JOIN mitglied am ON am.user_id = au.id
                                        AND am.deleted_at IS NULL
                        WHERE au.username = o.akteur
                        ORDER BY am.id LIMIT 1) AS akteur_name
                FROM offen o
                WHERE o.zuletzt <= CURRENT_TIMESTAMP - make_interval(mins => %s)
                ORDER BY o.deckel_id, o.mitglied_id, o.created_at, o.meldung_id
                """,
                (int(ruhe_minuten),),
            )
            return [dict(r) for r in cur.fetchall()]

    def als_gemeldet(self, meldung_ids: Iterable[int]) -> int:
        """Hakt Meldungen ab — auch solche, aus denen am Ende keine Nachricht
        wurde (gegenseitig aufgehoben, kein Konto mehr)."""
        ids = [int(i) for i in meldung_ids]
        if not ids:
            return 0
        with self.cursor() as cur:
            cur.execute(
                "UPDATE clubdeckel_meldung SET gemeldet_at = CURRENT_TIMESTAMP "
                "WHERE id = ANY(%s::bigint[]) AND gemeldet_at IS NULL",
                (ids,),
            )
            return cur.rowcount

    def anzahl_offen(self) -> int:
        with self.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM clubdeckel_meldung "
                        "WHERE gemeldet_at IS NULL")
            return cur.fetchone()['n']
