"""Geburtstage einer Mannschaft nur im eigenen Personen-Scope (Sicherheitscheck 2026-12, E).

`_darf_geburtstage_sehen` ließ jedes `personen.read` gelten, auch ein bloß für eine
Abteilung geerbtes. Ein Abteilungsleiter Handball mit `termine.verwalten` sah damit
die Geburtsdaten aller Fußball-Teams. Jetzt gilt: Kader-Zugehörigkeit, oder
`personen.read` vereinsweit bzw. für die Abteilung des Teams.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.db.mannschaft_repository import Mannschaft  # noqa: E402
from app.models.permission import Permission, compute_effective_permissions  # noqa: E402
from app.models.user import User  # noqa: E402
from backend.api.termine import _darf_geburtstage_sehen  # noqa: E402

FUSSBALL, HANDBALL = 1, 2
FB_ERSTE, HB_ERSTE = 10, 20


def _user(rechte=(), role='mitglied'):
    eff = compute_effective_permissions(
        [{'permission': p, 'abteilung_id': a} for p, a in rechte], [])
    return User(id=7, username='u', email=None, password_hash='', role=role, active=True,
                last_login=None, version=1, created_at='', created_by='', updated_at='',
                updated_by='', permissions=eff.keys(), effective=eff)


def _db(kader=()):
    teams = {FB_ERSTE: Mannschaft(id=FB_ERSTE, abteilung_id=FUSSBALL, name='FB 1'),
             HB_ERSTE: Mannschaft(id=HB_ERSTE, abteilung_id=HANDBALL, name='HB 1')}
    return SimpleNamespace(
        get_mannschaft=teams.get,
        termine=SimpleNamespace(
            get_access_for_user=lambda uid, mid: 'lesen' if mid in kader else None),
    )


def test_abteilungsgebundenes_personenrecht_oeffnet_nur_die_eigene_abteilung():
    al_handball = _user([(Permission.PERSONEN_READ, HANDBALL),
                         (Permission.TERMINE_VERWALTEN, None)])
    assert _darf_geburtstage_sehen(_db(), al_handball, HB_ERSTE) is True
    assert _darf_geburtstage_sehen(_db(), al_handball, FB_ERSTE) is False


def test_vereinsweites_personenrecht_und_admin_sehen_jedes_team():
    for user in (_user([(Permission.PERSONEN_READ, None)]), _user(role='admin')):
        assert _darf_geburtstage_sehen(_db(), user, FB_ERSTE) is True


def test_kader_sieht_die_eigene_mannschaft_ohne_personenrecht():
    assert _darf_geburtstage_sehen(_db(kader={FB_ERSTE}), _user(), FB_ERSTE) is True
    assert _darf_geburtstage_sehen(_db(kader={FB_ERSTE}), _user(), HB_ERSTE) is False


def test_termin_verwalter_ohne_personenrecht_sieht_keine_geburtstage():
    verwalter = _user([(Permission.TERMINE_VERWALTEN, None)])
    assert _darf_geburtstage_sehen(_db(), verwalter, FB_ERSTE) is False
