"""Repository für Terminserien (#95): wiederkehrende Vorlage + rollierende Materialisierung.

Der Generator erzeugt konkrete `termine`-Instanzen bis zum Horizont (HORIZONT_TAGE)
und merkt sich das Wasserzeichen `materialisiert_bis` je Serie. Zwei Schutzmechanismen
gegen Wiedergänger/Duplikate: (1) das Wasserzeichen wird nie rückwärts bewegt —
einzeln gelöschte/abgesagte Instanzen unterhalb werden nie neu erzeugt (auch
prune-sicher); (2) beim Erzeugen wird jedes Datum übersprungen, an dem die Serie
bereits eine aktive Instanz hat (relevant nach Kürzen+Wiederverlängern des Endes).

Der Takt steckt in `intervall_wochen` (1 = wöchentlich, 2 = 14-täglich). Gerechnet
wird ankerbasiert gegen `start_datum`, nicht durch Fortzählen vom Wasserzeichen —
deshalb bleibt die Phase auch nach Kürzen und Wiederverlängern des Endes erhalten.
An einer bestehenden Serie sind Wochentag und Takt NICHT änderbar: ein Taktwechsel
müsste materialisierte Instanzen verschwinden und andere entstehen lassen, was
`update()` (schreibt Werte um, erzeugt/löscht nichts) nicht leisten kann und soll.
Dafür gibt es `teilen()`: Die alte Serie endet vor einem Stichtag, ab dort setzt
eine neue mit eigenem Raster fort. Darüber laufen auch Änderungen „ab Datum X".

Serien-Änderungen wirken nur auf zukünftige Instanzen, die noch EXAKT den alten
Serienwerten entsprechen (IS NOT DISTINCT FROM) und 'geplant' sind — individuell
geänderte, abgesagte und vergangene bleiben unberührt. Serie löschen räumt dagegen
ALLE Instanzen ab heute ab (auch geänderte/abgesagte); Vergangenheit bleibt.
ACL (wer darf?) entscheidet die API-Schicht über die Kader-Rollen (TerminRepository).
"""
from datetime import date, timedelta
from typing import Optional

from app.models.termin_serie import TerminSerie
from app.db.base_repository import BaseRepository


# Rollierender Materialisierungs-Horizont (Tage im Voraus).
HORIZONT_TAGE = 56

# Serien nur für wiederkehrende Nicht-Spiel-Termine.
VALID_SERIE_TYPEN = ('training', 'sonstiges')

# Größter erlaubter Takt in Wochen (1 = wöchentlich … MAX = jede n-te Woche).
# Deckungsgleich mit dem CHECK auf termin_serie.intervall_wochen (Schema v121);
# beides zusammen ändern, wenn ein weiterer Takt dazukommt.
MAX_INTERVALL_WOCHEN = 2

_COLS = ("id, mannschaft_id, typ, beginn_zeit, ende_zeit, ort, spielstaette_id, treffpunkt, "
         "treffpunkt_zeit, beschreibung, start_datum, intervall_wochen, ende_datum, "
         "materialisiert_bis, version, created_at, created_by, updated_at, updated_by, "
         "deleted_at, deleted_by")

# Änderbare Fachfelder der Serie (start_datum/Wochentag und intervall_wochen
# bewusst NICHT dabei — beide definieren das Datumsraster, siehe Modul-Docstring).
_EDIT_FIELDS = ('typ', 'beginn_zeit', 'ende_zeit', 'ort', 'spielstaette_id', 'treffpunkt',
                'treffpunkt_zeit', 'beschreibung', 'ende_datum')

# Match „Instanz entspricht noch den Serienwerten %(prefix)s…" — Zeitanteil der
# Wandzeit 'YYYY-MM-DDTHH:MM': Datum = LEFT(beginn,10), Uhrzeit = SUBSTR(beginn,12).
_UNVERAENDERT = """
      AND typ = %({p}typ)s
      AND SUBSTR(beginn, 12) = %({p}beginn_zeit)s
      AND ende IS NOT DISTINCT FROM (CASE WHEN %({p}ende_zeit)s::text IS NULL
            THEN NULL ELSE LEFT(beginn, 10) || 'T' || %({p}ende_zeit)s END)
      AND ort IS NOT DISTINCT FROM %({p}ort)s
      AND spielstaette_id = %({p}spielstaette_id)s
      AND treffpunkt IS NOT DISTINCT FROM %({p}treffpunkt)s
      AND treffpunkt_zeit IS NOT DISTINCT FROM %({p}treffpunkt_zeit)s
      AND beschreibung IS NOT DISTINCT FROM %({p}beschreibung)s
"""


def _map(row) -> TerminSerie:
    return TerminSerie(
        id=row['id'], mannschaft_id=row['mannschaft_id'], typ=row['typ'],
        beginn_zeit=row['beginn_zeit'], ende_zeit=row['ende_zeit'], ort=row['ort'],
        spielstaette_id=row['spielstaette_id'], treffpunkt=row['treffpunkt'],
        treffpunkt_zeit=row['treffpunkt_zeit'],
        beschreibung=row['beschreibung'], start_datum=row['start_datum'],
        intervall_wochen=row['intervall_wochen'],
        ende_datum=row['ende_datum'], materialisiert_bis=row['materialisiert_bis'],
        version=row['version'], created_at=row['created_at'], created_by=row['created_by'],
        updated_at=row['updated_at'], updated_by=row['updated_by'],
        deleted_at=row['deleted_at'], deleted_by=row['deleted_by'],
    )


def erstes_datum_ab(start: str, intervall_wochen: int, ab: str) -> str:
    """Erstes Datum im Raster (Anker `start`, Takt) an oder nach `ab`."""
    anker = date.fromisoformat(start)
    stichtag = date.fromisoformat(ab)
    if stichtag <= anker:
        return start
    schritt = 7 * intervall_wochen
    k = -(-(stichtag - anker).days // schritt)       # aufrunden
    return (anker + timedelta(days=schritt * k)).isoformat()


def erster_wochentag_ab(ab: str, wochentag: int) -> str:
    """Erstes Datum an oder nach `ab` mit dem Wochentag (0 = Montag … 6 = Sonntag)."""
    stichtag = date.fromisoformat(ab)
    return (stichtag + timedelta(days=(wochentag - stichtag.weekday()) % 7)).isoformat()


def _im_raster(tag: str, start: str, intervall_wochen: int) -> bool:
    diff = (date.fromisoformat(tag) - date.fromisoformat(start)).days
    return diff >= 0 and diff % (7 * intervall_wochen) == 0


def _raster_teilmenge(neu_start: str, neu_iv: int, alt_start: str, alt_iv: int) -> bool:
    """Liegt jedes Datum des neuen Rasters (ab neu_start) auch im alten?

    Dann hat die alte Serie dort schon materialisiert, und ihr Wasserzeichen gilt
    für die neue mit — sonst kämen einzeln gelöschte Termine als Wiedergänger zurück."""
    diff = (date.fromisoformat(neu_start) - date.fromisoformat(alt_start)).days
    return neu_iv % alt_iv == 0 and diff % (7 * alt_iv) == 0


def _serien_daten(start: str, von_exkl: str, bis_inkl: str,
                  intervall_wochen: int = 1) -> list[str]:
    """Seriendaten im Takt `intervall_wochen` (Anker `start`), Fenster (von_exkl, bis_inkl].

    Ankerbasiert statt fortzählend: Das Ergebnis hängt allein an `start` und dem
    Takt, nie am Wasserzeichen. Nur so trifft eine 14-tägige Serie nach einer
    Lücke (Ende gekürzt, später verlängert) wieder dieselben Wochen."""
    anker = date.fromisoformat(start)
    schritt = 7 * intervall_wochen
    von = max(date.fromisoformat(von_exkl), anker - timedelta(days=schritt))
    bis = date.fromisoformat(bis_inkl)
    # erstes k mit anker + schritt*k > von
    k = max(0, (von - anker).days // schritt + 1)
    daten = []
    d = anker + timedelta(days=schritt * k)
    while d <= bis:
        if d > date.fromisoformat(von_exkl):
            daten.append(d.isoformat())
        d += timedelta(days=schritt)
    return daten


class TerminSerieRepository(BaseRepository):

    # ------------------------------------------------------------------ lesen
    def get(self, serie_id: int) -> Optional[TerminSerie]:
        with self.cursor() as cur:
            cur.execute(
                f"SELECT {_COLS} FROM termin_serie WHERE id = %s AND deleted_at IS NULL",
                (serie_id,),
            )
            row = cur.fetchone()
            return _map(row) if row else None

    def list_for_mannschaft(self, mannschaft_id: int) -> list[TerminSerie]:
        with self.cursor() as cur:
            cur.execute(
                f"""
                SELECT {_COLS} FROM termin_serie
                WHERE mannschaft_id = %s AND deleted_at IS NULL
                ORDER BY start_datum, beginn_zeit, id
                """,
                (mannschaft_id,),
            )
            return [_map(r) for r in cur.fetchall()]

    # ----------------------------------------------------------------- anlegen
    def create(self, mannschaft_id: int, typ: str, beginn_zeit: str,
               ende_zeit: Optional[str], ort: Optional[str], treffpunkt: Optional[str],
               treffpunkt_zeit: Optional[str], beschreibung: Optional[str],
               start_datum: str, ende_datum: Optional[str], created_by: str,
               *, spielstaette_id: int, intervall_wochen: int = 1) -> TerminSerie:
        """Serie anlegen; Wasserzeichen = gestern (Instanzen frühestens ab heute).
        Materialisiert wird separat (materialize_due) — die API ruft das direkt danach."""
        gestern = (date.today() - timedelta(days=1)).isoformat()
        with self.cursor() as cur:
            cur.execute(
                """
                INSERT INTO termin_serie (mannschaft_id, typ, beginn_zeit, ende_zeit,
                    ort, spielstaette_id, treffpunkt, treffpunkt_zeit, beschreibung,
                    start_datum, intervall_wochen, ende_datum, materialisiert_bis,
                    created_by, updated_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (mannschaft_id, typ, beginn_zeit, ende_zeit, ort, spielstaette_id,
                 treffpunkt, treffpunkt_zeit, beschreibung, start_datum,
                 intervall_wochen, ende_datum, gestern, created_by, created_by),
            )
            new_id = cur.fetchone()['id']
        return self.get(new_id)

    # ---------------------------------------------------------- Materialisierung
    def materialize_due(self, mannschaft_ids: Optional[list[int]] = None,
                        heute: Optional[str] = None) -> int:
        """Erzeugt fällige Instanzen aller (oder der übergebenen) Mannschaften bis
        zum Horizont. Idempotent und parallel-sicher: das Wasserzeichen wird per
        Vergleichs-UPDATE „geclaimt" (rowcount 0 ⇒ anderer Request war schneller).
        Gibt die Zahl der neu erzeugten Instanzen zurück."""
        tag = heute or date.today().isoformat()
        horizont = (date.fromisoformat(tag) + timedelta(days=HORIZONT_TAGE)).isoformat()
        erzeugt = 0
        with self.cursor() as cur:
            cur.execute(
                f"""
                SELECT {_COLS} FROM termin_serie
                WHERE deleted_at IS NULL
                  AND materialisiert_bis < LEAST(%(hor)s, COALESCE(ende_datum, %(hor)s))
                  AND (%(mids)s::int[] IS NULL OR mannschaft_id = ANY(%(mids)s))
                """,
                {"hor": horizont, "mids": mannschaft_ids},
            )
            serien = [_map(r) for r in cur.fetchall()]
            for s in serien:
                ziel = min(horizont, s.ende_datum) if s.ende_datum else horizont
                cur.execute(
                    "UPDATE termin_serie SET materialisiert_bis = %s "
                    "WHERE id = %s AND materialisiert_bis = %s AND deleted_at IS NULL",
                    (ziel, s.id, s.materialisiert_bis),
                )
                if cur.rowcount == 0:      # parallele Anfrage hat schon geclaimt
                    continue
                for d in _serien_daten(s.start_datum, s.materialisiert_bis, ziel,
                                       s.intervall_wochen):
                    cur.execute(
                        """
                        INSERT INTO termine (mannschaft_id, serie_id, typ, beginn, ende,
                            ort, spielstaette_id, treffpunkt, treffpunkt_zeit,
                            beschreibung, created_by, updated_by)
                        SELECT %(mid)s, %(sid)s, %(typ)s, %(beginn)s, %(ende)s,
                               %(ort)s, %(sst)s, %(tp)s, %(tpz)s, %(besch)s, %(usr)s, %(usr)s
                        WHERE NOT EXISTS (
                            SELECT 1 FROM termine
                            WHERE serie_id = %(sid)s AND LEFT(beginn, 10) = %(tag)s
                              AND deleted_at IS NULL
                        )
                        """,
                        {"mid": s.mannschaft_id, "sid": s.id, "typ": s.typ,
                         "beginn": f"{d}T{s.beginn_zeit}",
                         "ende": f"{d}T{s.ende_zeit}" if s.ende_zeit else None,
                         "ort": s.ort, "sst": s.spielstaette_id,
                         "tp": s.treffpunkt, "tpz": s.treffpunkt_zeit,
                         "besch": s.beschreibung, "usr": s.created_by, "tag": d},
                    )
                    erzeugt += cur.rowcount
        return erzeugt

    # ---------------------------------------------------------------- ändern
    def update(self, serie_id: int, typ: str, beginn_zeit: str,
               ende_zeit: Optional[str], ort: Optional[str], treffpunkt: Optional[str],
               treffpunkt_zeit: Optional[str], beschreibung: Optional[str],
               ende_datum: Optional[str], updated_by: str,
               expected_version: int, heute: Optional[str] = None,
               *, spielstaette_id: int) -> bool:
        """Serie fortschreiben UND die neuen Werte auf zukünftige, noch unveränderte,
        geplante Instanzen anwenden. Reihenfolge: erst Instanzen jenseits eines
        gekürzten Endes löschen (Match gegen ALTE Werte), dann die verbleibenden
        umschreiben. Wasserzeichen wird bei Ende-Kürzung mit heruntergeklemmt,
        damit eine spätere Verlängerung wieder nachmaterialisiert."""
        tag = heute or date.today().isoformat()
        with self.cursor() as cur:
            cur.execute(
                f"SELECT {_COLS} FROM termin_serie "
                "WHERE id = %s AND deleted_at IS NULL AND version = %s",
                (serie_id, expected_version),
            )
            row = cur.fetchone()
            if row is None:
                return False
            alt = _map(row)
            alt_params = {f"alt_{f}": getattr(alt, f) for f in
                          ('typ', 'beginn_zeit', 'ende_zeit', 'ort', 'spielstaette_id',
                           'treffpunkt', 'treffpunkt_zeit', 'beschreibung')}

            # 1) Serie selbst (version-Guard erneut im WHERE — Transaktion hält den Stand)
            cur.execute(
                """
                UPDATE termin_serie SET typ=%(typ)s, beginn_zeit=%(beginn_zeit)s,
                    ende_zeit=%(ende_zeit)s, ort=%(ort)s,
                    spielstaette_id=%(spielstaette_id)s, treffpunkt=%(treffpunkt)s,
                    treffpunkt_zeit=%(treffpunkt_zeit)s, beschreibung=%(beschreibung)s,
                    ende_datum=%(ende_datum)s,
                    materialisiert_bis = LEAST(materialisiert_bis,
                                               COALESCE(%(ende_datum)s, materialisiert_bis)),
                    version = version + 1, updated_at = CURRENT_TIMESTAMP,
                    updated_by = %(usr)s
                WHERE id = %(sid)s AND deleted_at IS NULL AND version = %(ver)s
                """,
                {"typ": typ, "beginn_zeit": beginn_zeit, "ende_zeit": ende_zeit,
                 "ort": ort, "spielstaette_id": spielstaette_id,
                 "treffpunkt": treffpunkt, "treffpunkt_zeit": treffpunkt_zeit,
                 "beschreibung": beschreibung, "ende_datum": ende_datum,
                 "usr": updated_by, "sid": serie_id, "ver": expected_version},
            )
            if cur.rowcount == 0:
                return False

            # 2) Ende gekürzt: unveränderte geplante Instanzen dahinter soft-löschen
            if ende_datum is not None and (alt.ende_datum is None or ende_datum < alt.ende_datum):
                cur.execute(
                    f"""
                    UPDATE termine SET deleted_at = CURRENT_TIMESTAMP,
                        deleted_by = %(usr)s, version = version + 1
                    WHERE serie_id = %(sid)s AND deleted_at IS NULL
                      AND status = 'geplant' AND LEFT(beginn, 10) > %(ende)s
                      {_UNVERAENDERT.format(p='alt_')}
                    """,
                    {"sid": serie_id, "usr": updated_by, "ende": ende_datum, **alt_params},
                )

            # 3) Zukünftige unveränderte geplante Instanzen auf die neuen Werte heben
            cur.execute(
                f"""
                UPDATE termine SET typ = %(typ)s,
                    beginn = LEFT(beginn, 10) || 'T' || %(beginn_zeit)s,
                    ende = (CASE WHEN %(ende_zeit)s::text IS NULL
                            THEN NULL ELSE LEFT(beginn, 10) || 'T' || %(ende_zeit)s END),
                    ort = %(ort)s, spielstaette_id = %(spielstaette_id)s,
                    treffpunkt = %(treffpunkt)s,
                    treffpunkt_zeit = %(treffpunkt_zeit)s, beschreibung = %(beschreibung)s,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP,
                    updated_by = %(usr)s
                WHERE serie_id = %(sid)s AND deleted_at IS NULL
                  AND status = 'geplant' AND LEFT(beginn, 10) >= %(tag)s
                  {_UNVERAENDERT.format(p='alt_')}
                """,
                {"typ": typ, "beginn_zeit": beginn_zeit, "ende_zeit": ende_zeit,
                 "ort": ort, "spielstaette_id": spielstaette_id,
                 "treffpunkt": treffpunkt, "treffpunkt_zeit": treffpunkt_zeit,
                 "beschreibung": beschreibung, "usr": updated_by, "sid": serie_id,
                 "tag": tag, **alt_params},
            )
            return True

    # ---------------------------------------------------------------- teilen
    def teilen(self, serie_id: int, expected_version: int, ab_datum: str,
               neu_start: str, intervall_wochen: int, typ: str, beginn_zeit: str,
               ende_zeit: Optional[str], ort: Optional[str], treffpunkt: Optional[str],
               treffpunkt_zeit: Optional[str], beschreibung: Optional[str],
               ende_datum: Optional[str], updated_by: str,
               *, spielstaette_id: int) -> Optional[tuple[TerminSerie, int]]:
        """Serie ab `ab_datum` mit neuen Werten fortsetzen — auch mit anderem
        Wochentag/Takt. Die alte Serie endet am Vortag, eine neue beginnt am
        ersten Termin `neu_start` (die API rechnet ihn aus Stichtag + Raster aus).

        Was mit den Instanzen der alten Serie ab dem Stichtag passiert:
        * Datum liegt im neuen Raster → wandert in die neue Serie (Zusagen
          bleiben dran); unveränderte geplante bekommen die neuen Werte.
        * sonst unverändert geplant oder abgesagt → soft-gelöscht (den Termin gibt
          es so nicht mehr; wie beim Löschen der Serie).
        * sonst individuell geändert → bleibt als Einzeltermin stehen (serie_id
          NULL). Das hat jemand bewusst so eingetragen.
        Liegt der Stichtag nicht nach dem Start der alten Serie, bleibt von ihr
        nichts übrig — sie wird soft-gelöscht.

        Rückgabe: (neue Serie, Zahl der als Einzeltermin behaltenen) oder None
        bei Versionskonflikt. Materialisiert wird separat (materialize_due)."""
        vortag = (date.fromisoformat(ab_datum) - timedelta(days=1)).isoformat()
        with self.cursor() as cur:
            cur.execute(
                f"SELECT {_COLS} FROM termin_serie "
                "WHERE id = %s AND deleted_at IS NULL AND version = %s FOR UPDATE",
                (serie_id, expected_version),
            )
            row = cur.fetchone()
            if row is None:
                return None
            alt = _map(row)
            alt_params = {f"alt_{f}": getattr(alt, f) for f in
                          ('typ', 'beginn_zeit', 'ende_zeit', 'ort', 'spielstaette_id',
                           'treffpunkt', 'treffpunkt_zeit', 'beschreibung')}

            # 1) Neue Serie. Wasserzeichen: Ist das neue Raster Teil des alten, hat
            #    die alte dort schon erzeugt (und Gelöschtes muss gelöscht bleiben).
            wasserzeichen = vortag
            if _raster_teilmenge(neu_start, intervall_wochen,
                                 alt.start_datum, alt.intervall_wochen):
                wasserzeichen = max(vortag, alt.materialisiert_bis)
            cur.execute(
                """
                INSERT INTO termin_serie (mannschaft_id, typ, beginn_zeit, ende_zeit,
                    ort, spielstaette_id, treffpunkt, treffpunkt_zeit, beschreibung,
                    start_datum, intervall_wochen, ende_datum, materialisiert_bis,
                    created_by, updated_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (alt.mannschaft_id, typ, beginn_zeit, ende_zeit, ort, spielstaette_id,
                 treffpunkt, treffpunkt_zeit, beschreibung, neu_start,
                 intervall_wochen, ende_datum, wasserzeichen, updated_by, updated_by),
            )
            neu_id = cur.fetchone()['id']

            # 2) Instanzen der alten Serie ab dem Stichtag verteilen
            cur.execute(
                f"""
                SELECT id, LEFT(beginn, 10) AS tag,
                       (status = 'geplant' {_UNVERAENDERT.format(p='alt_')}) AS unveraendert,
                       status
                FROM termine
                WHERE serie_id = %(sid)s AND deleted_at IS NULL
                  AND LEFT(beginn, 10) >= %(ab)s
                """,
                {"sid": serie_id, "ab": ab_datum, **alt_params},
            )
            umhaengen, angleichen, loeschen, abloesen = [], [], [], []
            for r in cur.fetchall():
                if (_im_raster(r['tag'], neu_start, intervall_wochen)
                        and (ende_datum is None or r['tag'] <= ende_datum)):
                    (angleichen if r['unveraendert'] else umhaengen).append(r['id'])
                elif r['unveraendert'] or r['status'] != 'geplant':
                    loeschen.append(r['id'])
                else:
                    abloesen.append(r['id'])

            cur.execute(
                """
                UPDATE termine SET serie_id = %(neu)s, version = version + 1,
                    updated_at = CURRENT_TIMESTAMP, updated_by = %(usr)s
                WHERE id = ANY(%(ids)s)
                """,
                {"neu": neu_id, "usr": updated_by, "ids": umhaengen},
            )
            cur.execute(
                """
                UPDATE termine SET serie_id = %(neu)s, typ = %(typ)s,
                    beginn = LEFT(beginn, 10) || 'T' || %(beginn_zeit)s,
                    ende = (CASE WHEN %(ende_zeit)s::text IS NULL
                            THEN NULL ELSE LEFT(beginn, 10) || 'T' || %(ende_zeit)s END),
                    ort = %(ort)s, spielstaette_id = %(spielstaette_id)s,
                    treffpunkt = %(treffpunkt)s,
                    treffpunkt_zeit = %(treffpunkt_zeit)s, beschreibung = %(beschreibung)s,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP,
                    updated_by = %(usr)s
                WHERE id = ANY(%(ids)s)
                """,
                {"neu": neu_id, "typ": typ, "beginn_zeit": beginn_zeit,
                 "ende_zeit": ende_zeit, "ort": ort, "spielstaette_id": spielstaette_id,
                 "treffpunkt": treffpunkt, "treffpunkt_zeit": treffpunkt_zeit,
                 "beschreibung": beschreibung, "usr": updated_by, "ids": angleichen},
            )
            cur.execute(
                """
                UPDATE termine SET deleted_at = CURRENT_TIMESTAMP,
                    deleted_by = %(usr)s, version = version + 1
                WHERE id = ANY(%(ids)s)
                """,
                {"usr": updated_by, "ids": loeschen},
            )
            cur.execute(
                """
                UPDATE termine SET serie_id = NULL, version = version + 1,
                    updated_at = CURRENT_TIMESTAMP, updated_by = %(usr)s
                WHERE id = ANY(%(ids)s)
                """,
                {"usr": updated_by, "ids": abloesen},
            )

            # 3) Alte Serie am Vortag enden lassen — oder ganz weg, wenn sie bis
            #    dahin nicht einmal begonnen hat.
            cur.execute(
                """
                UPDATE termin_serie SET ende_datum = %(vortag)s,
                    materialisiert_bis = LEAST(materialisiert_bis, %(vortag)s),
                    deleted_at = CASE WHEN start_datum > %(vortag)s
                                      THEN CURRENT_TIMESTAMP END,
                    deleted_by = CASE WHEN start_datum > %(vortag)s THEN %(usr)s END,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP,
                    updated_by = %(usr)s
                WHERE id = %(sid)s
                """,
                {"vortag": vortag, "usr": updated_by, "sid": serie_id},
            )
        return self.get(neu_id), len(abloesen)

    # ---------------------------------------------------------------- löschen
    def mark_deleted(self, serie_id: int, deleted_by: str,
                     heute: Optional[str] = None) -> bool:
        """Serie soft-löschen + ALLE Instanzen ab heute (auch individuell geänderte
        und abgesagte). Vergangene Instanzen bleiben als Historie stehen."""
        tag = heute or date.today().isoformat()
        with self.cursor() as cur:
            cur.execute(
                "UPDATE termin_serie SET deleted_at = CURRENT_TIMESTAMP, "
                "deleted_by = %s, version = version + 1 "
                "WHERE id = %s AND deleted_at IS NULL",
                (deleted_by, serie_id),
            )
            if cur.rowcount == 0:
                return False
            cur.execute(
                "UPDATE termine SET deleted_at = CURRENT_TIMESTAMP, "
                "deleted_by = %s, version = version + 1 "
                "WHERE serie_id = %s AND deleted_at IS NULL AND LEFT(beginn, 10) >= %s",
                (deleted_by, serie_id, tag),
            )
            return True
