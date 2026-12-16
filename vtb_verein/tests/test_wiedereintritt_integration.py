"""Wiedereintritt (#221) gegen echtes PostgreSQL (Schema v128).

Geprüft wird, was am SQL hängt: alles in einer Transaktion, welche Zuordnungen zum
alten Austritt enden (und welche nicht), dass Vorzeit und Mitglied in ihre History
schreiben, Versionskonflikt/Fachfehler ohne Teilstand, Fresh == Migriert und die
Archivierung mit dem Mitglied. Regel und Endpunkte: test_wiedereintritt.

Läuft nur mit ``VTB_TEST_DATABASE_URL`` (leere Wegwerf-DB).
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

_URL = os.getenv("VTB_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not _URL, reason="VTB_TEST_DATABASE_URL nicht gesetzt (Wegwerf-Postgres nötig)"
)

AUSTRITT = '2024-12-31'


@pytest.fixture(scope="module")
def db():
    from app.db.datastore import VereinsDB
    d = VereinsDB(_URL, upload_path="/tmp/vtb-wiedereintritt-uploads")
    yield d
    d.close()


@pytest.fixture(autouse=True)
def clean(db):
    def _wipe():
        with db.cursor() as cur:
            cur.execute(
                "TRUNCATE mitglied_vorzeit, mitglied_vorzeit_history, "
                "mitglied_abteilung, mitglied_abteilung_history, "
                "mitglied_funktion, mitglied_funktion_history, "
                "mitglied_mannschaft, mitglied_mannschaft_history, "
                "mannschaft, mannschaft_history, "
                "sepa_lauf_position, sepa_lauf_position_history, "
                "sepa_lauf, sepa_lauf_history RESTART IDENTITY CASCADE")
            cur.execute("DELETE FROM mitglied_history WHERE nachname='Wiedertest'")
            cur.execute("DELETE FROM mitglied WHERE nachname='Wiedertest'")
            cur.execute("DELETE FROM abteilung WHERE name LIKE 'Wieder-Abt%%'")
    _wipe()
    yield
    _wipe()


@pytest.fixture
def mitglied(db):
    """Ausgetretenes Mitglied 2010–2024 mit Zuordnungen in jedem Zustand."""
    with db.cursor() as cur:
        cur.execute("INSERT INTO abteilung (name,created_by,updated_by) "
                    "VALUES ('Wieder-Abt','t','t') RETURNING id")
        aid = cur.fetchone()['id']
        cur.execute("INSERT INTO mannschaft (abteilung_id,name,saison,created_by,updated_by) "
                    "VALUES (%s,'Erste','2024/25','t','t') RETURNING id", (aid,))
        team = cur.fetchone()['id']
        cur.execute("INSERT INTO mitglied (mitgliedsnummer,vorname,nachname,zahlungsart,"
                    "eintrittsdatum,austrittsdatum,created_by,updated_by) "
                    "VALUES (4711,'Willi','Wiedertest','lastschrift','2010-04-01',%s,'t','t') "
                    "RETURNING id, version", (AUSTRITT,))
        m = cur.fetchone()

        def abt(von, bis):
            cur.execute("INSERT INTO mitglied_abteilung (mitglied_id,abteilung_id,von,bis,"
                        "created_by,updated_by) VALUES (%s,%s,%s,%s,'t','t') RETURNING id",
                        (m['id'], aid, von, bis))
            return cur.fetchone()['id']

        ids = {
            'offen':        abt('2010-04-01', None),     # nur implizit am Austritt beendet
            'leer':         abt('2015-01-01', ''),       # Altbestand: leerer String statt NULL
            'ueber':        abt('2020-01-01', '2025-06-30'),   # endet nach dem Austritt
            'vorher_zu':    abt('2010-04-01', '2019-12-31'),   # schon vorher beendet
            'am_austritt':  abt('2020-01-01', AUSTRITT),
        }
        cur.execute("INSERT INTO mitglied_funktion (mitglied_id,abteilung_id,funktion,von,"
                    "created_by,updated_by) VALUES (%s,%s,'uebungsleiter','2018-01-01','t','t') "
                    "RETURNING id", (m['id'], aid))
        ids['funktion'] = cur.fetchone()['id']
        cur.execute("INSERT INTO mitglied_mannschaft (mitglied_id,mannschaft_id,rolle,von,"
                    "created_by,updated_by) VALUES (%s,%s,'spieler','2019-08-01','t','t') "
                    "RETURNING id", (m['id'], team))
        ids['team'] = cur.fetchone()['id']
    return {'id': m['id'], 'version': m['version'], 'abteilung_id': aid, **ids}


def _bis(db, tabelle, id):
    with db.cursor() as cur:
        cur.execute(f"SELECT bis, version FROM {tabelle} WHERE id = %s", (id,))
        return dict(cur.fetchone())


def test_wiedereintritt_legt_vorzeit_ab_und_beginnt_neue_zeit(db, mitglied):
    erg = db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2026-03-01', mitglied['version'], updated_by='pfleger')

    assert erg.vorzeit.eintrittsdatum == '2010-04-01'
    assert erg.vorzeit.austrittsdatum == AUSTRITT
    assert erg.vorzeit.created_by == 'pfleger'

    m = db.get_mitglied(mitglied['id'])
    assert (m.eintrittsdatum, m.austrittsdatum) == ('2026-03-01', None)
    assert m.mitgliedsnummer == 4711                    # dieselbe Person
    assert m.version == mitglied['version'] + 1

    assert [v.id for v in db.mitglied_vorzeiten.list_by_mitglied(mitglied['id'])] == [erg.vorzeit.id]


def test_offene_zuordnungen_enden_zum_alten_austritt(db, mitglied):
    erg = db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2026-03-01', mitglied['version'], updated_by='pfleger')

    # beendet: offen, leerer String, über den Austritt hinaus
    for key in ('offen', 'leer', 'ueber'):
        assert _bis(db, 'mitglied_abteilung', mitglied[key]) == {'bis': AUSTRITT, 'version': 2}, key
    # unberührt: schon vorher zu bzw. genau am Austritt zu
    assert _bis(db, 'mitglied_abteilung', mitglied['vorher_zu']) == {'bis': '2019-12-31', 'version': 1}
    assert _bis(db, 'mitglied_abteilung', mitglied['am_austritt']) == {'bis': AUSTRITT, 'version': 1}

    assert _bis(db, 'mitglied_funktion', mitglied['funktion'])['bis'] == AUSTRITT
    assert _bis(db, 'mitglied_mannschaft', mitglied['team'])['bis'] == AUSTRITT
    assert erg.beendet == {'mitglied_abteilung': 3, 'mitglied_funktion': 1,
                           'mitglied_mannschaft': 1}


def test_alles_landet_in_der_history(db, mitglied):
    erg = db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2026-03-01', mitglied['version'], updated_by='pfleger')
    with db.cursor() as cur:
        cur.execute("SELECT eintrittsdatum, austrittsdatum FROM mitglied_vorzeit_history "
                    "WHERE id = %s", (erg.vorzeit.id,))
        assert [tuple(r.values()) for r in cur.fetchall()] == [('2010-04-01', AUSTRITT)]
        cur.execute("SELECT eintrittsdatum, austrittsdatum, updated_by FROM mitglied_history "
                    "WHERE id = %s ORDER BY version DESC LIMIT 1", (mitglied['id'],))
        assert tuple(cur.fetchone().values()) == ('2026-03-01', None, 'pfleger')
        cur.execute("SELECT bis FROM mitglied_abteilung_history WHERE id = %s AND version = 2",
                    (mitglied['offen'],))
        assert cur.fetchone()['bis'] == AUSTRITT


def _unveraendert(db, mitglied):
    m = db.get_mitglied(mitglied['id'])
    assert (m.eintrittsdatum, m.austrittsdatum, m.version) == (
        '2010-04-01', AUSTRITT, mitglied['version'])
    assert db.mitglied_vorzeiten.list_by_mitglied(mitglied['id']) == []
    assert _bis(db, 'mitglied_abteilung', mitglied['offen'])['bis'] is None


def test_versionskonflikt_schreibt_nichts(db, mitglied):
    assert db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2026-03-01', mitglied['version'] + 5, updated_by='p') is None
    _unveraendert(db, mitglied)


def test_fachfehler_schreibt_nichts(db, mitglied):
    with pytest.raises(ValueError, match='nach dem Austritt'):
        db.mitglied_vorzeiten.wiedereintritt(
            mitglied['id'], AUSTRITT, mitglied['version'], updated_by='p')
    _unveraendert(db, mitglied)


def test_zweiter_wiedereintritt_ohne_erneuten_austritt_scheitert(db, mitglied):
    db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2026-03-01', mitglied['version'], updated_by='p')
    with pytest.raises(ValueError, match='setzt einen Austritt voraus'):
        db.mitglied_vorzeiten.wiedereintritt(
            mitglied['id'], '2027-01-01', mitglied['version'] + 1, updated_by='p')
    assert len(db.mitglied_vorzeiten.list_by_mitglied(mitglied['id'])) == 1


def test_geloeschte_vorzeit_verschwindet_aus_der_liste(db, mitglied):
    erg = db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2026-03-01', mitglied['version'], updated_by='p')
    assert db.mitglied_vorzeiten.mark_deleted(erg.vorzeit.id, deleted_by='p')
    assert db.mitglied_vorzeiten.list_by_mitglied(mitglied['id']) == []
    assert db.mitglied_vorzeiten.get(erg.vorzeit.id) is None
    assert not db.mitglied_vorzeiten.mark_deleted(erg.vorzeit.id, deleted_by='p')


# ------------------------------------------------------------ Schema & Prune
def _struktur(db):
    with db.cursor() as cur:
        ergebnis = []
        for tabelle in ('mitglied_vorzeit', 'mitglied_vorzeit_history'):
            cur.execute("SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                        "WHERE table_name = %s ORDER BY column_name", (tabelle,))
            ergebnis.append([tuple(r.values()) for r in cur.fetchall()])
            cur.execute("SELECT indexname, indexdef FROM pg_indexes "
                        "WHERE tablename = %s ORDER BY indexname", (tabelle,))
            ergebnis.append([tuple(r.values()) for r in cur.fetchall()])
        cur.execute("SELECT tgname FROM pg_trigger WHERE tgrelid = 'mitglied_vorzeit'::regclass "
                    "AND NOT tgisinternal ORDER BY tgname")
        ergebnis.append([r['tgname'] for r in cur.fetchall()])
    return ergebnis


# ------------------------------------------------- Abteilungen wiederaufleben
def _abteilung(db, name, geloescht=False):
    with db.cursor() as cur:
        cur.execute("INSERT INTO abteilung (name,deleted_at,created_by,updated_by) "
                    "VALUES (%s,%s,'t','t') RETURNING id",
                    (name, '2025-01-01' if geloescht else None))
        return cur.fetchone()['id']


def _zuordnen(db, mitglied_id, abteilung_id, von, bis):
    with db.cursor() as cur:
        cur.execute("INSERT INTO mitglied_abteilung (mitglied_id,abteilung_id,von,bis,"
                    "created_by,updated_by) VALUES (%s,%s,%s,%s,'t','t')",
                    (mitglied_id, abteilung_id, von, bis))


def test_vorschlag_sind_die_abteilungen_am_austrittstag(db, mitglied):
    frueher = _abteilung(db, 'Wieder-Abt Früher')
    weg = _abteilung(db, 'Wieder-Abt Gelöscht', geloescht=True)
    passiv = _abteilung(db, 'Wieder-Abt Passiv')
    _zuordnen(db, mitglied['id'], frueher, '2010-04-01', '2018-12-31')   # vorher zu
    _zuordnen(db, mitglied['id'], weg, '2010-04-01', None)              # Abteilung weg
    _zuordnen(db, mitglied['id'], passiv, '2016-01-01', AUSTRITT)       # am Austritt zu
    with db.cursor() as cur:
        cur.execute("INSERT INTO mitglied_funktion (mitglied_id,abteilung_id,funktion,von,"
                    "created_by,updated_by) VALUES (%s,%s,'passiv','2020-01-01','t','t')",
                    (mitglied['id'], passiv))

    vorschlag = db.mitglied_vorzeiten.abteilungen_beim_austritt(mitglied['id'])
    # Wieder-Abt hat mehrere Zeilen am Austrittstag – erscheint trotzdem nur einmal.
    assert [(v.abteilung_id, v.passiv) for v in vorschlag] == [
        (mitglied['abteilung_id'], False), (passiv, True)]


def test_ohne_austritt_kein_vorschlag(db, mitglied):
    with db.cursor() as cur:
        cur.execute("UPDATE mitglied SET austrittsdatum=NULL WHERE id=%s", (mitglied['id'],))
    assert db.mitglied_vorzeiten.abteilungen_beim_austritt(mitglied['id']) == []


def test_gewaehlte_abteilungen_beginnen_am_neuen_eintritt(db, mitglied):
    zweite = _abteilung(db, 'Wieder-Abt Zwei')
    erg = db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2026-03-01', mitglied['version'], updated_by='pfleger',
        abteilung_ids=(mitglied['abteilung_id'], zweite, mitglied['abteilung_id']))
    assert erg.zugeordnet == [mitglied['abteilung_id'], zweite]   # doppelt nur einmal
    with db.cursor() as cur:
        cur.execute("SELECT abteilung_id, von, bis, created_by FROM mitglied_abteilung "
                    "WHERE mitglied_id=%s AND von='2026-03-01' ORDER BY id", (mitglied['id'],))
        assert [tuple(r.values()) for r in cur.fetchall()] == [
            (mitglied['abteilung_id'], '2026-03-01', None, 'pfleger'),
            (zweite, '2026-03-01', None, 'pfleger')]
    # die alte Zeile ist trotzdem zum Austritt beendet – die Lücke bleibt sichtbar
    assert _bis(db, 'mitglied_abteilung', mitglied['offen'])['bis'] == AUSTRITT


def test_schon_vorab_zugeordnete_abteilung_wird_uebersprungen(db, mitglied):
    zweite = _abteilung(db, 'Wieder-Abt Zwei')
    _zuordnen(db, mitglied['id'], zweite, '2026-02-01', None)   # nach dem Austritt vorerfasst
    erg = db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2026-03-01', mitglied['version'], updated_by='pfleger',
        abteilung_ids=(zweite,))
    assert erg.zugeordnet == []
    with db.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM mitglied_abteilung "
                    "WHERE mitglied_id=%s AND abteilung_id=%s", (mitglied['id'], zweite))
        assert cur.fetchone()['n'] == 1


def test_geloeschte_abteilung_bricht_alles_ab(db, mitglied):
    weg = _abteilung(db, 'Wieder-Abt Gelöscht', geloescht=True)
    with pytest.raises(ValueError, match='gibt es nicht'):
        db.mitglied_vorzeiten.wiedereintritt(
            mitglied['id'], '2026-03-01', mitglied['version'], updated_by='pfleger',
            abteilung_ids=(mitglied['abteilung_id'], weg))
    m = db.get_mitglied(mitglied['id'])
    assert (m.austrittsdatum, m.version) == (AUSTRITT, mitglied['version'])
    assert db.mitglied_vorzeiten.list_by_mitglied(mitglied['id']) == []
    assert _bis(db, 'mitglied_abteilung', mitglied['offen'])['bis'] is None


# ---------------------------------------------------------------- SEPA-Mandat
def _sepa_einzug(db, mitglied_id, ausfuehrung, zurueckgenommen=False):
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO sepa_lauf (dateiname,message_id,ausfuehrungsdatum,glaeubiger_id,"
            "glaeubiger_name,glaeubiger_iban,deleted_at,created_by) "
            "VALUES ('x.xml',%s,%s,'DE98ZZZ09999999999','VTB','DE02120300000000202051',%s,'t') "
            "RETURNING id",
            (f'M{ausfuehrung}', ausfuehrung, '2025-01-01' if zurueckgenommen else None))
        lauf = cur.fetchone()['id']
        cur.execute(
            "INSERT INTO sepa_lauf_position (sepa_lauf_id,quelle_typ,quelle_id,mitglied_id,"
            "betrag_cent,end_to_end_id,mandatsref,mandatsdatum,iban,kontoinhaber,created_by) "
            "VALUES (%s,'beitrag',%s,%s,1000,'4711-x','4711','2010-04-01',"
            "'DE02120300000000202051','Willi Wiedertest','t')",
            (lauf, lauf, mitglied_id))   # je Lauf ein anderer Posten


def _mandat_am_mitglied(db, mitglied_id):
    m = db.get_mitglied(mitglied_id)
    return m.sepa_mandatsref, m.sepa_mandatsdatum


def test_gueltiges_mandat_wird_festgeschrieben(db, mitglied):
    """Ohne gespeicherte Werte leiten SEPA-Lauf/FBASC das Datum aus dem Eintritt ab –
    nach dem Wiedereintritt wäre das still ein anderes Mandat. Deshalb bleibt das
    alte ausdrücklich stehen."""
    erg = db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2027-12-31', mitglied['version'], updated_by='pfleger')
    assert erg.mandat.neu is False
    assert erg.mandat.letzter_einzug == AUSTRITT        # kein SEPA-Lauf → Austritt
    assert _mandat_am_mitglied(db, mitglied['id']) == ('4711', '2010-04-01')


def test_nach_mehr_als_36_monaten_neues_mandat(db, mitglied):
    erg = db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2028-01-01', mitglied['version'], updated_by='pfleger')
    assert erg.mandat.neu is True
    assert erg.mandat.alte_mandatsref == '4711'
    assert _mandat_am_mitglied(db, mitglied['id']) == ('4711-2', '2028-01-01')


def test_letzter_sepa_einzug_ist_der_bezug(db, mitglied):
    """Jahresbeitrag im November eingezogen, Austritt zum Jahresende: Die Frist läuft
    ab dem Einzug, nicht ab dem Austritt. Ein zurückgenommener Lauf zählt nicht."""
    _sepa_einzug(db, mitglied['id'], '2021-11-15')
    _sepa_einzug(db, mitglied['id'], '2023-11-15')
    _sepa_einzug(db, mitglied['id'], '2024-11-15', zurueckgenommen=True)
    erg = db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2026-12-01', mitglied['version'], updated_by='pfleger')
    assert erg.mandat.letzter_einzug == '2023-11-15'
    assert erg.mandat.neu is True
    assert _mandat_am_mitglied(db, mitglied['id']) == ('4711-2', '2026-12-01')


def test_vergebene_referenz_wird_uebersprungen(db, mitglied):
    with db.cursor() as cur:
        cur.execute("INSERT INTO mitglied (mitgliedsnummer,vorname,nachname,zahlungsart,"
                    "sepa_mandatsref,created_by,updated_by) "
                    "VALUES (9999,'Anna','Wiedertest','lastschrift','4711-2','t','t')")
    db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2028-01-01', mitglied['version'], updated_by='pfleger')
    assert _mandat_am_mitglied(db, mitglied['id'])[0] == '4711-3'


def test_ueberweiser_behaelt_seine_daten(db, mitglied):
    with db.cursor() as cur:
        cur.execute("UPDATE mitglied SET zahlungsart='ueberweisung' WHERE id=%s",
                    (mitglied['id'],))
    erg = db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2028-01-01', mitglied['version'], updated_by='pfleger')
    assert erg.mandat is None
    assert _mandat_am_mitglied(db, mitglied['id']) == (None, None)


# ------------------------------------------------------------------ Statistik
def test_statistik_zaehlt_ein_und_austritte_der_vorzeit(db, mitglied):
    """Der alte Austritt ist in seinem Jahr passiert – er zählt weiter, obwohl das
    Mitglied nach dem Wiedereintritt kein Austrittsdatum mehr trägt."""
    from datetime import date
    jahr = date.today().year
    with db.cursor() as cur:
        cur.execute("UPDATE mitglied SET austrittsdatum=%s WHERE id=%s",
                    (f'{jahr}-01-31', mitglied['id']))
    stat = db.statistik

    def zahlen():
        k = stat.kpis()
        e = {r['periode']: r for r in stat.mitglieder_entwicklung('jahr', 12)}
        return (k['eintritte_jahr'], k['austritte_jahr'],
                e[str(jahr)]['eintritte'], e[str(jahr)]['austritte'])

    vorher = zahlen()
    db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], f'{jahr}-02-01', mitglied['version'], updated_by='pfleger')
    nachher = zahlen()
    # Austritt bleibt gezählt (jetzt über die Vorzeit), der neue Eintritt kommt dazu.
    assert nachher == (vorher[0] + 1, vorher[1], vorher[2] + 1, vorher[3])


def test_migration_baut_dieselbe_struktur_wie_der_frischaufbau(db):
    vorher = _struktur(db)
    assert ('created_at', 'timestamp with time zone', 'NO') in vorher[0]
    assert vorher[-1] == ['trig_mitglied_vorzeit_audit_insert',
                          'trig_mitglied_vorzeit_audit_update']
    with db.cursor() as cur:
        cur.execute("DROP TABLE mitglied_vorzeit, mitglied_vorzeit_history")
    db._database._migrate_v127_to_v128()
    assert _struktur(db) == vorher
    db._database._migrate_v127_to_v128()        # wiederholbar
    assert _struktur(db) == vorher


def test_austritts_archivierung_nimmt_die_vorzeit_mit(db, mitglied):
    """Erst der LETZTE Austritt macht die Vorzeit fällig – mit dem Mitglied."""
    from app.services.prune_service import (ARCHIVE_REGISTRY, build_archive_child_delete_sql,
                                            build_archive_parent_delete_sql)
    db.mitglied_vorzeiten.wiedereintritt(
        mitglied['id'], '2025-03-01', mitglied['version'], updated_by='p')
    rule = next(r for r in ARCHIVE_REGISTRY if r.name == 'mitglied_austritt_alter')
    kind = next(c for c in rule.children if c.table == 'mitglied_vorzeit')
    stichtag = '2026-12-16'

    def lauf():
        with db.cursor() as cur:
            cur.execute(build_archive_child_delete_sql(rule, kind), ('prune-test', stichtag))
            cur.execute(build_archive_parent_delete_sql(rule), ('prune-test', stichtag))
            cur.execute("SELECT deleted_by FROM mitglied_vorzeit WHERE mitglied_id = %s",
                        (mitglied['id'],))
            return cur.fetchone()['deleted_by']

    assert lauf() is None              # wieder dabei: Vorzeit bleibt, Mitglied auch
    with db.cursor() as cur:           # erneuter Austritt, lange her
        cur.execute("UPDATE mitglied SET austrittsdatum = '2025-06-30' WHERE id = %s",
                    (mitglied['id'],))
    assert lauf() == 'prune-test'
