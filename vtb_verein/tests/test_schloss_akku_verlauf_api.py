"""
API-Ebene des Akku-Verlaufs je Schloss (backend/api/schliessanlage.py).

Die Rekonstruktion aus der History prüft der Integrationstest; hier geht es um das,
was der Endpunkt entscheidet: Lese-Recht je Schloss (Scope), 404 und die
Begrenzung des Zeitfensters auf das, was die History hergibt.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from app.models.permission import Permission  # noqa: E402
from backend.api import schliessanlage as api  # noqa: E402

READ = Permission.SCHLIESSANLAGE_READ


def _user(*perms, abteilungen=()):
    keys = set(perms)
    return SimpleNamespace(
        id=1, username='pruefer', role='mitglied', active=True,
        has_permission=lambda p: p in keys,
        has_permission_global=lambda p: p in keys,
        has_permission_for_abteilung=lambda p, a: p in keys or a in abteilungen,
    )


def _db(aufrufe, *, schloss=SimpleNamespace(id=7, abteilung_id=None)):
    def akku_verlauf(schloss_id, *, tage):
        aufrufe.append({'schloss_id': schloss_id, 'tage': tage})
        return [{'prozent': 90, 'gemessen_at': None, 'erfasst_at': None}]
    return SimpleNamespace(
        tuer_schloesser=SimpleNamespace(get=lambda i: schloss, akku_verlauf=akku_verlauf),
        schliessanlage_einstellungen=SimpleNamespace(
            get=lambda: SimpleNamespace(akku_ticket_schwelle=25)),
    )


def test_ohne_leserecht_kein_verlauf():
    with pytest.raises(HTTPException) as e:
        api.schloss_akku_verlauf(7, _user(Permission.SCHLIESSANLAGE_PROTOKOLL), _db([]))
    assert e.value.status_code == 403


def test_leserecht_bekommt_punkte_und_schwelle():
    aufrufe = []
    antwort = api.schloss_akku_verlauf(7, _user(READ), _db(aufrufe))
    assert antwort['schwelle'] == 25 and antwort['tage'] == 365
    assert antwort['punkte'][0]['prozent'] == 90
    assert aufrufe == [{'schloss_id': 7, 'tage': 365}]


def test_abteilungsgebundenes_leserecht_nur_fuer_schloesser_seiner_abteilung():
    schloss = SimpleNamespace(id=7, abteilung_id=3)
    # Seitenrecht ja (has_permission), vereinsweit nein → der Abteilungs-Scope entscheidet
    fremd = _user(abteilungen={9})
    eigen = _user(abteilungen={3})
    for u in (fremd, eigen):
        u.has_permission = lambda p: p == READ
    with pytest.raises(HTTPException) as e:
        api.schloss_akku_verlauf(7, fremd, _db([], schloss=schloss))
    assert e.value.status_code == 403
    assert api.schloss_akku_verlauf(7, eigen, _db([], schloss=schloss))['punkte']


def test_unbekanntes_schloss_ist_404():
    with pytest.raises(HTTPException) as e:
        api.schloss_akku_verlauf(7, _user(READ), _db([], schloss=None))
    assert e.value.status_code == 404


def test_zeitfenster_wird_auf_ein_jahr_begrenzt():
    aufrufe = []
    api.schloss_akku_verlauf(7, _user(READ), _db(aufrufe), tage=5000)
    api.schloss_akku_verlauf(7, _user(READ), _db(aufrufe), tage=0)
    assert [a['tage'] for a in aufrufe] == [365, 1]
