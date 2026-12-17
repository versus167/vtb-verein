"""Bankdaten sieht nur, wer Mitglieder pflegt oder abrechnet.

`personen.read` zeigte den kompletten Datensatz samt IBAN – auch Abteilungsleitern,
die ihre Mitglieder nur ansehen sollen. Geprüft wird über alle Wege, auf denen der
Datensatz das Backend verlässt: Listen, Einzelabruf, Historie und Papierkorb.

Der zweite Teil braucht ``VTB_TEST_DATABASE_URL`` (leere Wegwerf-DB).
"""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest  # noqa: E402

from app.models.mitglied import Mitglied  # noqa: E402
from app.models.permission import Permission, compute_effective_permissions  # noqa: E402
from app.models.user import User  # noqa: E402
from backend.api import mitglieder, personen  # noqa: E402
from backend.core.scope import bankdaten_filtern  # noqa: E402

IBAN = 'DE89370400440532013000'
_URL = os.getenv("VTB_TEST_DATABASE_URL")
braucht_db = pytest.mark.skipif(
    not _URL, reason="VTB_TEST_DATABASE_URL nicht gesetzt (Wegwerf-Postgres nötig)")


def _user(*rechte, role='mitglied', uid=7):
    """rechte: (permission, abteilung_id|None)"""
    eff = compute_effective_permissions(
        [{'permission': p, 'abteilung_id': a} for p, a in rechte], [])
    return User(id=uid, username='leser', email=None, password_hash='', role=role, active=True,
                last_login=None, version=1, created_at='', created_by='', updated_at='',
                updated_by='', permissions=eff.keys(), effective=eff)


# ------------------------------------------------------------- ohne Datenbank
def test_gefilterte_felder_sind_leer_und_gekennzeichnet():
    voll = {'id': 1, 'iban': IBAN, 'sepa_mandatsref': 'M1', 'zahlungsart': 'lastschrift'}
    assert bankdaten_filtern(voll, True) == {**voll, 'bankdaten_sichtbar': True}
    assert bankdaten_filtern(voll, False) == {
        'id': 1, 'iban': None, 'sepa_mandatsref': None, 'zahlungsart': 'lastschrift',
        'bankdaten_sichtbar': False}
    assert voll['iban'] == IBAN, 'das Original bleibt unverändert'


def test_vergessene_angabe_zeigt_zu_wenig_statt_zu_viel():
    zeile = personen._person_row(None, Mitglied(id=1, iban=IBAN), [], [])
    assert zeile['mitglied']['iban'] is None


def test_eigenes_profil_zeigt_die_eigenen_bankdaten():
    db = SimpleNamespace(get_mitglied_by_user_id=lambda uid: Mitglied(id=1, iban=IBAN))
    assert personen.get_mein_mitglied(_user(), db)['iban'] == IBAN


# -------------------------------------------------------------- mit Datenbank
@pytest.fixture(scope="module")
def db():
    from app.db.datastore import VereinsDB
    d = VereinsDB(_URL, upload_path="/tmp/vtb-bankdaten-uploads")
    yield d
    d.close()


def _aufraeumen(db):
    """Vorher und nachher: Andere Tests zählen Mitglieder vereinsweit."""
    with db.cursor() as cur:
        cur.execute("DELETE FROM mitglied_abteilung WHERE mitglied_id IN "
                    "(SELECT id FROM mitglied WHERE vorname='BankTest')")
        cur.execute("DELETE FROM mitglied WHERE vorname='BankTest'")
        cur.execute("DELETE FROM abteilung WHERE name LIKE 'BT-%'")


@pytest.fixture
def daten(db):
    """Ein Mitglied je Abteilung, beide mit Bankverbindung und einer IBAN-Änderung."""
    _aufraeumen(db)
    with db.cursor() as cur:
        abt, mitglied = {}, {}
        for name in ('BT-Fussball', 'BT-Handball'):
            cur.execute("INSERT INTO abteilung (name,created_by,updated_by) "
                        "VALUES (%s,'t','t') RETURNING id", (name,))
            abt[name] = cur.fetchone()['id']
            cur.execute("INSERT INTO mitglied (vorname,nachname,zahlungsart,iban,bic,kontoinhaber,"
                        "sepa_mandatsref,eintrittsdatum,created_by,updated_by) "
                        "VALUES ('BankTest',%s,'lastschrift','DE02120300000000202051','BYLADEM1',"
                        "'Geheim','MANDAT-GEHEIM','2020-01-01','t','t') RETURNING id", (name,))
            mitglied[name] = cur.fetchone()['id']
            cur.execute("INSERT INTO mitglied_abteilung (mitglied_id,abteilung_id,von,created_by,"
                        "updated_by) VALUES (%s,%s,'2020-01-01','t','t')",
                        (mitglied[name], abt[name]))
            cur.execute("UPDATE mitglied SET iban=%s, version=version+1 WHERE id=%s",
                        (IBAN, mitglied[name]))
    yield SimpleNamespace(fussball=abt['BT-Fussball'], handball=abt['BT-Handball'],
                          fb=mitglied['BT-Fussball'], hb=mitglied['BT-Handball'])
    _aufraeumen(db)


def _zeilen(liste):
    """mitglied_id → Mitglied-Teil, nur Testdaten."""
    teile = [z.get('mitglied', z) for z in liste]
    return {m['id']: m for m in teile if m and m['vorname'] == 'BankTest'}


def _ohne_bankdaten(antwort):
    text = json.dumps(antwort, default=str)
    return not any(g in text for g in (IBAN, 'DE02120300000000202051', 'BYLADEM1', 'Geheim',
                                       'MANDAT-GEHEIM'))


@braucht_db
def test_reiner_leser_bekommt_nirgends_bankdaten(db, daten):
    al = _user((Permission.PERSONEN_READ, daten.fussball))
    for liste in (personen.list_personen(al, db), mitglieder.list_mitglieder(al, db)):
        zeilen = _zeilen(liste)
        assert set(zeilen) == {daten.fb}
        assert zeilen[daten.fb]['bankdaten_sichtbar'] is False
        assert _ohne_bankdaten(liste)
    assert _ohne_bankdaten(mitglieder.get_mitglied(daten.fb, al, db))

    historie = personen.get_mitglied_history_direkt(daten.fb, al, db)
    assert _ohne_bankdaten(historie)
    # dass sich etwas geändert hat, bleibt nachvollziehbar
    assert [h['bankdaten_geaendert'] for h in historie['mitglied']] == [False, True]


@braucht_db
@pytest.mark.parametrize('recht', [Permission.PERSONEN_WRITE, Permission.BEITRAEGE_READ])
def test_pflege_und_abrechnung_sehen_sie_weiterhin(db, daten, recht):
    user = _user((Permission.PERSONEN_READ, None), (recht, None))
    assert _zeilen(personen.list_personen(user, db))[daten.hb]['iban'] == IBAN
    assert _zeilen(mitglieder.list_mitglieder(user, db))[daten.hb]['iban'] == IBAN
    assert mitglieder.get_mitglied(daten.hb, user, db)['iban'] == IBAN
    historie = personen.get_mitglied_history_direkt(daten.hb, user, db)['mitglied']
    assert historie[-1]['iban'] == IBAN


@braucht_db
def test_schreibrecht_fuer_eine_abteilung_zeigt_nur_deren_bankdaten(db, daten):
    """Vereinsweit lesen, aber nur Fußball pflegen."""
    user = _user((Permission.PERSONEN_READ, None), (Permission.PERSONEN_WRITE, daten.fussball))
    zeilen = _zeilen(personen.list_personen(user, db))
    assert zeilen[daten.fb]['iban'] == IBAN
    assert zeilen[daten.hb]['iban'] is None and zeilen[daten.hb]['bankdaten_sichtbar'] is False


@braucht_db
def test_papierkorb_und_wiederherstellen(db, daten):
    """Löschrecht allein macht niemanden zum Kontenverwalter."""
    db.mark_mitglied_deleted(daten.fb, 't')
    nur_loeschen = _user((Permission.PERSONEN_DELETE, None))
    papierkorb = personen.list_deleted_personen(nur_loeschen, db)
    assert daten.fb in _zeilen(papierkorb) and _ohne_bankdaten(papierkorb)
    admin = _user(role='admin')
    assert _zeilen(personen.list_deleted_personen(admin, db))[daten.fb]['iban'] == IBAN
    assert _ohne_bankdaten(personen.restore_mitglied_ohne_user(daten.fb, nur_loeschen, db))
