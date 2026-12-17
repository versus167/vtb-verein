"""mannschaften.* aus einer abteilungsgebundenen Funktion gilt nur für diese Abteilung.

Der Mannschaften-Router prüfte lange nur `has_permission()` – das ist auch dann
wahr, wenn das Recht bloß für eine Abteilung geerbt ist. Ein Abteilungsleiter
Fußball konnte damit Handball-Teams ändern, löschen und deren Kader pflegen; über
die Kandidatenliste kam er zudem an Namen und Geburtsdaten der Handballer, am
Scope des Personenbereichs vorbei.

Direkte Endpunkt-Aufrufe mit echtem `User` und Stub-DB.
"""
import re
import sys
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from app.db.mannschaft_repository import Mannschaft  # noqa: E402
from app.db.mitglied_mannschaft_repository import MitgliedMannschaft  # noqa: E402
from app.models.permission import Permission, compute_effective_permissions  # noqa: E402
from app.models.user import User  # noqa: E402
from backend.api import mannschaften as api  # noqa: E402

FUSSBALL, HANDBALL = 1, 2
FB_ERSTE, FB_ZWEITE, HB_ERSTE, OHNE_ABT = 10, 11, 20, 30
ALLE_RECHTE = (Permission.MANNSCHAFTEN_READ, Permission.MANNSCHAFTEN_WRITE,
               Permission.MANNSCHAFTEN_DELETE)


def _user(rechte=ALLE_RECHTE, abteilung_id=FUSSBALL, role='mitglied'):
    """Abteilungsleiter; abteilung_id=None = vereinsweite Funktion."""
    eff = compute_effective_permissions(
        [{'permission': p, 'abteilung_id': abteilung_id} for p in rechte], [])
    return User(id=7, username='al', email=None, password_hash='', role=role, active=True,
                last_login=None, version=1, created_at='', created_by='', updated_at='',
                updated_by='', permissions=eff.keys(), effective=eff)


def _db(kader_teams=(), kader_abteilungen=()):
    teams = {
        FB_ERSTE: Mannschaft(id=FB_ERSTE, abteilung_id=FUSSBALL, name='FB 1'),
        FB_ZWEITE: Mannschaft(id=FB_ZWEITE, abteilung_id=FUSSBALL, name='FB 2'),
        HB_ERSTE: Mannschaft(id=HB_ERSTE, abteilung_id=HANDBALL, name='HB 1'),
        OHNE_ABT: Mannschaft(id=OHNE_ABT, abteilung_id=None, name='Alt'),
    }
    geloescht = []
    return SimpleNamespace(
        geloescht=geloescht,
        list_mannschaften=lambda abt=None: list(teams.values()),
        get_mannschaft=teams.get,
        mannschaft_scope_abteilungen=lambda uid: set(kader_abteilungen),
        mannschaft_kader_verwalten_ids=lambda uid: set(kader_teams),
        list_abteilungen=lambda: [SimpleNamespace(id=FUSSBALL, name='Fußball'),
                                  SimpleNamespace(id=HANDBALL, name='Handball')],
        get_abteilung=lambda i: SimpleNamespace(id=i),
        create_mannschaft=lambda m, created_by: teams[FB_ERSTE],
        update_mannschaft=lambda m, updated_by: True,
        mannschaften=SimpleNamespace(set_aliasse=lambda *a: None),
        mannschaft_has_active_mitglieder=lambda i: False,
        mark_mannschaft_deleted=lambda i, deleted_by: geloescht.append(i),
        list_mannschaft_kader=lambda i: [],
        list_mannschaft_kandidaten=lambda i: [
            {'id': 1, 'vorname': 'A', 'nachname': 'B', 'geburtsdatum': '2000-01-01'}],
        list_mitglied_mannschaften=lambda mid: [
            MitgliedMannschaft(id=1, mannschaft_id=FB_ERSTE, abteilung_id=FUSSBALL),
            MitgliedMannschaft(id=2, mannschaft_id=HB_ERSTE, abteilung_id=HANDBALL)],
    )


def _gesperrt(aufruf):
    with pytest.raises(HTTPException) as e:
        aufruf()
    assert e.value.status_code == 403


def _update(abteilung_id):
    return api.MannschaftUpdate(abteilung_id=abteilung_id, name='X', expected_version=1)


# ------------------------------------------------------------------- Lesen
def test_liste_zeigt_nur_die_eigene_abteilung():
    assert {m['id'] for m in api.list_mannschaften(_user(), _db())} == {FB_ERSTE, FB_ZWEITE}


def test_vereinsweites_recht_und_admin_sehen_alles():
    for user in (_user(abteilung_id=None), _user(rechte=(), role='admin')):
        zeilen = api.list_mannschaften(user, _db())
        assert len(zeilen) == 4
        assert all(z['darf_bearbeiten'] and z['darf_loeschen'] and z['darf_kader_verwalten']
                   for z in zeilen)


def test_leserecht_und_kader_zugehoerigkeit_ergaenzen_sich():
    """Abteilungsleiter Fußball, der zugleich ein Handball-Team betreut: sieht beide
    Abteilungen, pflegt im Handball aber nur den Kader des eigenen Teams."""
    db = _db(kader_teams={HB_ERSTE}, kader_abteilungen={HANDBALL})
    zeilen = {m['id']: m for m in api.list_mannschaften(_user(), db)}
    assert set(zeilen) == {FB_ERSTE, FB_ZWEITE, HB_ERSTE}
    assert zeilen[HB_ERSTE]['darf_kader_verwalten'] is True
    assert zeilen[HB_ERSTE]['darf_bearbeiten'] is False
    assert zeilen[HB_ERSTE]['darf_loeschen'] is False


def test_fremder_kader_ist_gesperrt():
    _gesperrt(lambda: api.list_kader(HB_ERSTE, _user(), _db()))
    assert api.list_kader(FB_ERSTE, _user(), _db()) == []


def test_teams_eines_mitglieds_nur_aus_der_eigenen_abteilung():
    assert [z['id'] for z in api.list_fuer_mitglied(5, _user(), _db())] == [1]
    assert len(api.list_fuer_mitglied(5, _user(abteilung_id=None), _db())) == 2


# --------------------------------------------------------------- Schreiben
def test_anlegen_nur_in_der_eigenen_abteilung():
    api.create_mannschaft(api.MannschaftCreate(abteilung_id=FUSSBALL, name='N'), _user(), _db())
    _gesperrt(lambda: api.create_mannschaft(
        api.MannschaftCreate(abteilung_id=HANDBALL, name='N'), _user(), _db()))


def test_bearbeiten_und_verschieben_nur_innerhalb_der_eigenen_abteilung():
    api.update_mannschaft(FB_ERSTE, _update(FUSSBALL), _user(), _db())
    _gesperrt(lambda: api.update_mannschaft(HB_ERSTE, _update(HANDBALL), _user(), _db()))
    # weder ein fremdes Team zu sich holen noch das eigene abschieben
    _gesperrt(lambda: api.update_mannschaft(HB_ERSTE, _update(FUSSBALL), _user(), _db()))
    _gesperrt(lambda: api.update_mannschaft(FB_ERSTE, _update(HANDBALL), _user(), _db()))


def test_loeschen_nur_in_der_eigenen_abteilung():
    db = _db()
    _gesperrt(lambda: api.delete_mannschaft(HB_ERSTE, _user(), db))
    api.delete_mannschaft(FB_ERSTE, _user(), db)
    assert db.geloescht == [FB_ERSTE]


def test_team_ohne_abteilung_verlangt_das_vereinsweite_recht():
    _gesperrt(lambda: api.delete_mannschaft(OHNE_ABT, _user(), _db()))
    api.delete_mannschaft(OHNE_ABT, _user(abteilung_id=None), _db())


def test_kandidaten_fremder_abteilungen_bleiben_verborgen():
    """Die Liste trägt Geburtsdaten – der eigentliche Weg am Personen-Scope vorbei."""
    _gesperrt(lambda: api.list_kandidaten(HB_ERSTE, _user(), _db()))
    assert len(api.list_kandidaten(FB_ZWEITE, _user(), _db())) == 1


def test_leserecht_allein_erlaubt_keine_kaderpflege():
    nur_lesen = _user(rechte=(Permission.MANNSCHAFTEN_READ,))
    _gesperrt(lambda: api.list_kandidaten(FB_ERSTE, nur_lesen, _db()))
    assert not any(m['darf_kader_verwalten'] for m in api.list_mannschaften(nur_lesen, _db()))


def test_kader_betreuer_ohne_recht_pflegt_weiter_sein_team():
    """Kein Regress für #121."""
    db = _db(kader_teams={FB_ERSTE}, kader_abteilungen={FUSSBALL})
    ohne = _user(rechte=())
    assert len(api.list_kandidaten(FB_ERSTE, ohne, db)) == 1
    _gesperrt(lambda: api.list_kandidaten(FB_ZWEITE, ohne, db))


def test_formular_bietet_nur_schreibbare_abteilungen_an():
    assert [a['id'] for a in api.list_schreibbare_abteilungen(_user(), _db())] == [FUSSBALL]
    assert len(api.list_schreibbare_abteilungen(_user(abteilung_id=None), _db())) == 2
    _gesperrt(lambda: api.list_schreibbare_abteilungen(_user(rechte=()), _db()))


# -------------------------------------------------------------- Regression
def test_jeder_team_endpunkt_traegt_eine_scope_wache():
    """Ein neuer Endpunkt mit {mannschaft_id}, der nur has_permission prüft, risse
    die Lücke unauffällig wieder auf."""
    quelle = (_ROOT / 'backend' / 'api' / 'mannschaften.py').read_text()
    ohne = []
    for teil in re.split(r'\n(?=@router\.)', quelle):
        m = re.match(r'@router\.(\w+)\("([^"]*\{mannschaft_id\}[^"]*)"', teil)
        if m and not re.search(r'require_abteilung\(|_require_kader_write\(|_require_read_team\(', teil):
            ohne.append(f"{m.group(1).upper()} {m.group(2)}")
    assert ohne == []
