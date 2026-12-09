"""Meldung von Fremdbuchungen in der Teamkasse gegen echtes PostgreSQL (Schema v127).

Geprüft wird, was am SQL hängt: Wer vorgemerkt wird (nicht der Auslöser, nur
Konten mit Benutzer, Paare ganz), dass die Ruhepause je Konto gilt, das Abhaken,
Fresh == Migriert und die Aufräumregel. Der Text selbst steht in
test_clubdeckel_meldung.

Läuft nur mit ``VTB_TEST_DATABASE_URL`` (leere Wegwerf-DB).
"""
import os
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # Repo-Root für backend.*

_URL = os.getenv("VTB_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not _URL, reason="VTB_TEST_DATABASE_URL nicht gesetzt (Wegwerf-Postgres nötig)"
)

LASTWEEK = (date.today() - timedelta(days=7)).isoformat()


@pytest.fixture(scope="module")
def db():
    from app.db.datastore import VereinsDB
    d = VereinsDB(_URL, upload_path="/tmp/vtb-clubdeckel-meldung-uploads")
    yield d
    d.close()


@pytest.fixture(autouse=True)
def clean(db):
    def _wipe():
        with db.cursor() as cur:
            cur.execute(
                "TRUNCATE clubdeckel_meldung, clubdeckel_buchung, clubdeckel_buchung_history, "
                "clubdeckel_artikel, clubdeckel_artikel_history, "
                "clubdeckel_gruppe, clubdeckel_gruppe_history, "
                "clubdeckel_event, clubdeckel_event_history, "
                "clubdeckel, clubdeckel_history, termine, termine_history, "
                "mitglied_mannschaft, mitglied_mannschaft_history, "
                "mannschaft, mannschaft_history RESTART IDENTITY CASCADE")
            cur.execute("DELETE FROM mitglied_history WHERE nachname='Meldetest'")
            cur.execute("DELETE FROM mitglied WHERE nachname='Meldetest'")
            cur.execute("DELETE FROM users WHERE username LIKE 'meldetester%'")
            cur.execute("DELETE FROM abteilung WHERE name='Melde-Abt'")
    _wipe()
    yield
    _wipe()


def _mannschaft(db):
    with db.cursor() as cur:
        cur.execute("INSERT INTO abteilung (name,created_by,updated_by) "
                    "VALUES ('Melde-Abt','t','t') RETURNING id")
        aid = cur.fetchone()['id']
        cur.execute("INSERT INTO mannschaft (abteilung_id,name,saison,created_by,updated_by) "
                    "VALUES (%s,'Erste','2026/27','t','t') RETURNING id", (aid,))
        return cur.fetchone()['id']


def _person(db, mannschaft_id, vorname, mit_konto=True):
    """Kader-Mitglied, auf Wunsch mit Benutzerkonto; gibt (user|None, mitglied_id)."""
    with db.cursor() as cur:
        user = None
        if mit_konto:
            username = f"meldetester_{vorname.lower()}"
            cur.execute("INSERT INTO users (username,email,password_hash,role,active,"
                        "created_by,updated_by) VALUES (%s,%s,'x','mitglied',1,'t','t') "
                        "RETURNING id", (username, f"{username}@x.de"))
            user = SimpleNamespace(id=cur.fetchone()['id'], username=username)
        cur.execute("INSERT INTO mitglied (vorname,nachname,zahlungsart,user_id,created_by,"
                    "updated_by) VALUES (%s,'Meldetest','sonstiges',%s,'t','t') RETURNING id",
                    (vorname, user.id if user else None))
        mid = cur.fetchone()['id']
        cur.execute("INSERT INTO mitglied_mannschaft (mitglied_id,mannschaft_id,rolle,von,"
                    "created_by,updated_by) VALUES (%s,%s,'spieler',%s,'t','t')",
                    (mid, mannschaft_id, LASTWEEK))
    return user, mid


@pytest.fixture
def team(db):
    """Teamkasse mit Wart Willi, Spieler Paul, Spielerin Anna und Ole ohne Konto."""
    man = _mannschaft(db)
    deckel = db.clubdeckel.create(man, 'Teamkasse Erste', 't')
    willi, willi_mid = _person(db, man, 'Willi')
    paul, paul_mid = _person(db, man, 'Paul')
    anna, anna_mid = _person(db, man, 'Anna')
    _, ole_mid = _person(db, man, 'Ole', mit_konto=False)
    return SimpleNamespace(deckel=deckel, man=man, willi=willi, willi_mid=willi_mid,
                           paul=paul, paul_mid=paul_mid, anna=anna, anna_mid=anna_mid,
                           ole_mid=ole_mid)


def _konsum(db, t, mitglied_id, by, preis='2.50', verkaeufer=None):
    return db.clubdeckel_buchungen.create_konsum(
        t.deckel.id, mitglied_id, None, 'Bier', 1, Decimal(preis), verkaeufer, by)


def _offen(db):
    with db.cursor() as cur:
        cur.execute("SELECT b.mitglied_id, m.aktion, m.akteur FROM clubdeckel_meldung m "
                    "JOIN clubdeckel_buchung b ON b.id = m.buchung_id "
                    "WHERE m.gemeldet_at IS NULL ORDER BY m.id")
        return [(r['mitglied_id'], r['aktion'], r['akteur']) for r in cur.fetchall()]


def _merken(db, aktion, akteur, **kw):
    return db.clubdeckel_meldungen.vormerken(aktion, akteur.username, akteur.id, **kw)


# --------------------------------------------------------------- Vormerken
def test_selbstbuchung_bleibt_stumm(db, team):
    b = _konsum(db, team, team.paul_mid, team.paul.username)
    assert _merken(db, 'gebucht', team.paul, buchung_ids=[b.id]) == 0
    assert _offen(db) == []


def test_buchung_des_warts_wird_fuer_den_inhaber_vorgemerkt(db, team):
    b = _konsum(db, team, team.paul_mid, team.willi.username)
    assert _merken(db, 'gebucht', team.willi, buchung_ids=[b.id]) == 1
    assert _offen(db) == [(team.paul_mid, 'gebucht', team.willi.username)]


def test_konto_ohne_benutzer_wird_nicht_vorgemerkt(db, team):
    b = _konsum(db, team, team.ole_mid, team.willi.username)
    assert _merken(db, 'gebucht', team.willi, buchung_ids=[b.id]) == 0


def test_strich_beim_mitglieds_verkaeufer_meldet_den_verkaeufer_nicht(db, team):
    # Paul nimmt sich selbst eine Wurst bei Anna: Anna verkauft über den Deckel
    # und soll nicht zu jeder Wurst eine Nachricht bekommen.
    b = _konsum(db, team, team.paul_mid, team.paul.username, verkaeufer=team.anna_mid)
    assert _merken(db, 'gebucht', team.paul, buchung_ids=[b.id]) == 0
    # Bucht der Wart den Strich, erfährt nur der Käufer davon.
    b = _konsum(db, team, team.paul_mid, team.willi.username, verkaeufer=team.anna_mid)
    assert _merken(db, 'gebucht', team.willi, buchung_ids=[b.id]) == 1
    assert _offen(db) == [(team.paul_mid, 'gebucht', team.willi.username)]


def test_an_verkauf_zwischen_mitgliedern_meldet_beide_seiten(db, team):
    ref = db.clubdeckel_buchungen.create_an_verkauf(
        team.deckel.id, team.paul_mid, team.anna_mid, False, Decimal('15'),
        'Trikot', team.willi.username)
    assert _merken(db, 'gebucht', team.willi, paar_refs=[ref]) == 2
    assert {m for m, _, _ in _offen(db)} == {team.paul_mid, team.anna_mid}


def test_zahlung_meldet_beide_seiten_ausser_dem_ausloeser(db, team):
    ref = db.clubdeckel_buchungen.create_zahlung(
        team.deckel.id, team.paul_mid, team.anna_mid, Decimal('20'), 'bar',
        team.willi.username)
    assert _merken(db, 'gebucht', team.willi, paar_refs=[ref]) == 2
    ref2 = db.clubdeckel_buchungen.create_zahlung(
        team.deckel.id, team.paul_mid, team.willi_mid, Decimal('5'), None,
        team.willi.username)
    assert _merken(db, 'gebucht', team.willi, paar_refs=[ref2]) == 1


def test_storno_eines_paares_meldet_die_gegenseite_mit(db, team):
    ref = db.clubdeckel_buchungen.create_zahlung(
        team.deckel.id, team.paul_mid, team.anna_mid, Decimal('20'), None,
        team.willi.username)
    with db.cursor() as cur:
        cur.execute("SELECT min(id) AS id FROM clubdeckel_buchung WHERE paar_ref = %s",
                    (ref,))
        eine = cur.fetchone()['id']
    assert db.clubdeckel_buchungen.storno(eine, team.willi.username)
    assert _merken(db, 'storniert', team.willi, buchung_ids=[eine]) == 2
    assert {m for m, _, _ in _offen(db)} == {team.paul_mid, team.anna_mid}


def test_storno_eines_deckel_strichs_meldet_nur_den_kaeufer(db, team):
    b = _konsum(db, team, team.paul_mid, team.willi.username, verkaeufer=team.anna_mid)
    assert db.clubdeckel_buchungen.storno(b.id, team.willi.username)
    assert _merken(db, 'storniert', team.willi, buchung_ids=[b.id]) == 1
    assert _offen(db) == [(team.paul_mid, 'storniert', team.willi.username)]


def test_sammlung_wird_je_teilnehmer_vorgemerkt(db, team):
    event = db.clubdeckel_events.create(team.deckel.id, 'Grillfest', Decimal('5'),
                                        None, 't')
    ids = db.clubdeckel_buchungen.buche_event_ids(
        team.deckel.id, team.man, event.id, event.name, event.betrag, None,
        team.willi.username)
    assert len(ids) == 4
    # Willi (Auslöser) und Ole (kein Konto) fallen heraus.
    assert _merken(db, 'gebucht', team.willi, buchung_ids=ids) == 2
    storniert = db.clubdeckel_buchungen.storno_event_ids(team.deckel.id, event.id,
                                                         team.willi.username)
    assert sorted(storniert) == sorted(ids)


# --------------------------------------------------------- Fällig & Abhaken
def test_ruhepause_gilt_je_konto(db, team):
    for _ in range(2):
        b = _konsum(db, team, team.paul_mid, team.willi.username)
        _merken(db, 'gebucht', team.willi, buchung_ids=[b.id])
    b = _konsum(db, team, team.anna_mid, team.willi.username)
    _merken(db, 'gebucht', team.willi, buchung_ids=[b.id])
    assert db.clubdeckel_meldungen.faellige(30) == []
    with db.cursor() as cur:
        # Pauls ERSTER Strich ist alt, der zweite frisch: Das Konto wartet noch.
        # Annas einziger Strich ist alt: Ihr Konto ist dran.
        cur.execute("UPDATE clubdeckel_meldung SET created_at = now() - interval '1 hour' "
                    "WHERE id IN (SELECT min(m.id) FROM clubdeckel_meldung m "
                    "             JOIN clubdeckel_buchung b ON b.id = m.buchung_id "
                    "             GROUP BY b.mitglied_id)")
    faellig = db.clubdeckel_meldungen.faellige(30)
    assert [z['mitglied_id'] for z in faellig] == [team.anna_mid]
    z = faellig[0]
    assert z['user_id'] == team.anna.id
    assert z['akteur_name'] == 'Willi Meldetest'
    assert z['akteur_mitglied_id'] == team.willi_mid
    assert (z['typ'], z['artikel_name'], z['betrag']) == ('konsum', 'Bier', Decimal('-2.50'))
    assert len(db.clubdeckel_meldungen.faellige(0)) == 3


def test_als_gemeldet_hakt_einmal_ab(db, team):
    b = _konsum(db, team, team.paul_mid, team.willi.username)
    _merken(db, 'gebucht', team.willi, buchung_ids=[b.id])
    ids = [z['meldung_id'] for z in db.clubdeckel_meldungen.faellige(0)]
    assert db.clubdeckel_meldungen.als_gemeldet(ids) == 1
    assert db.clubdeckel_meldungen.als_gemeldet(ids) == 0
    assert db.clubdeckel_meldungen.faellige(0) == []
    assert db.clubdeckel_meldungen.anzahl_offen() == 0


def test_lauf_ende_zu_ende(db, team, monkeypatch):
    from app.services import clubdeckel_meldung_service as svc
    from app.services.notification_service import NotificationService
    gesendet = []
    monkeypatch.setattr(NotificationService, 'send_notification', staticmethod(
        lambda user, titel, text, push_service=None, url='/':
            gesendet.append((user.username, titel, text)) or True))
    for _ in range(3):
        b = _konsum(db, team, team.paul_mid, team.willi.username)
        _merken(db, 'gebucht', team.willi, buchung_ids=[b.id])
    weg = _konsum(db, team, team.paul_mid, team.willi.username, preis='9.99')
    _merken(db, 'gebucht', team.willi, buchung_ids=[weg.id])
    db.clubdeckel_buchungen.storno(weg.id, team.willi.username)
    _merken(db, 'storniert', team.willi, buchung_ids=[weg.id])

    stat = svc.run_meldungslauf(db, 0)
    assert stat['gesendet'] == 1
    ((wer, titel, text),) = gesendet
    assert wer == team.paul.username
    assert titel == 'Teamkasse Erste: Buchungen auf deinem Konto'
    assert text == ("Willi Meldetest hat gebucht:\n- 3× Bier: −7,50 €\n\n"
                    "Dein Stand jetzt: −7,50 €")
    assert svc.run_meldungslauf(db, 0)['konten'] == 0


# ------------------------------------------------------------ Schema & Prune
def _struktur(db):
    with db.cursor() as cur:
        cur.execute("SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                    "WHERE table_name = 'clubdeckel_meldung' ORDER BY column_name")
        spalten = [tuple(r.values()) for r in cur.fetchall()]
        cur.execute("SELECT indexname, indexdef FROM pg_indexes "
                    "WHERE tablename = 'clubdeckel_meldung' ORDER BY indexname")
        indexe = [tuple(r.values()) for r in cur.fetchall()]
        cur.execute("SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'clubdeckel_meldung'::regclass ORDER BY conname")
        constraints = [r['conname'] for r in cur.fetchall()]
    return spalten, indexe, constraints


def test_migration_baut_dieselbe_struktur_wie_der_frischaufbau(db):
    vorher = _struktur(db)
    assert ('created_at', 'timestamp with time zone', 'NO') in vorher[0]
    with db.cursor() as cur:
        cur.execute("DROP TABLE clubdeckel_meldung")
    db._database._migrate_v126_to_v127()
    assert _struktur(db) == vorher
    db._database._migrate_v126_to_v127()       # wiederholbar
    assert _struktur(db) == vorher


def test_prune_regel_trifft_nur_erledigtes_und_abgelaufenes(db, team):
    from app.services.prune_service import LOG_BY_NAME, build_log_delete_sql
    rule = LOG_BY_NAME['clubdeckel_meldung']
    ids = []
    for _ in range(3):
        b = _konsum(db, team, team.paul_mid, team.willi.username)
        _merken(db, 'gebucht', team.willi, buchung_ids=[b.id])
        ids.append(b.id)
    with db.cursor() as cur:
        # alt und erledigt | alt, aber nie verschickt | frisch erledigt
        cur.execute("UPDATE clubdeckel_meldung SET created_at = now() - interval '200 days', "
                    "gemeldet_at = now() - interval '199 days' WHERE buchung_id = %s", (ids[0],))
        cur.execute("UPDATE clubdeckel_meldung SET created_at = now() - interval '200 days' "
                    "WHERE buchung_id = %s", (ids[1],))
        cur.execute("UPDATE clubdeckel_meldung SET gemeldet_at = now() "
                    "WHERE buchung_id = %s", (ids[2],))
        cur.execute(build_log_delete_sql(rule), (90,))
        cur.execute("SELECT buchung_id FROM clubdeckel_meldung")
        rest = [r['buchung_id'] for r in cur.fetchall()]
    assert rest == [ids[2]]
