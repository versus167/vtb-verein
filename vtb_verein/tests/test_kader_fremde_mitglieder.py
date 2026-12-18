"""Kader-Pflege nimmt nur Mitglieder der Team-Abteilung (Sicherheitscheck 2026-12, D).

Wer einen Kader pflegt (Trainer/Betreuer ohne weitere Rechte, #121), durfte jede
beliebige `mitglied_id` eintragen. Über den Kader sah er danach Geburtsdaten
(`/termine/geburtstage`), und schon der Fehlversuch verriet das Eintrittsdatum
(Meldung von `zuordnungsbeginn_or_400`). Trainer nehmen weiter jedes Mitglied
ihrer Abteilung auf; abteilungsfremde nur, wer sie über `personen.read` ohnehin
sehen darf (Mitglied-Dialog der Geschäftsstelle).

Direkte Endpunkt-Aufrufe mit echtem `User` und Stub-DB.
"""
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

FUSSBALL, HANDBALL, VOLLEYBALL = 1, 2, 3
FB_ERSTE = 10
FB_SPIELER, HB_SPIELER, VB_SPIELER, GIBT_ES_NICHT = 100, 200, 300, 999
ABTEILUNG_VON = {FB_SPIELER: FUSSBALL, HB_SPIELER: HANDBALL, VB_SPIELER: VOLLEYBALL}


def _user(rechte=(), role='mitglied'):
    """rechte: Paare (permission, abteilung_id); abteilung_id=None = vereinsweit."""
    eff = compute_effective_permissions(
        [{'permission': p, 'abteilung_id': a} for p, a in rechte], [])
    return User(id=7, username='trainer', email=None, password_hash='', role=role, active=True,
                last_login=None, version=1, created_at='', created_by='', updated_at='',
                updated_by='', permissions=eff.keys(), effective=eff)


TRAINER = _user()   # Betreuer von FB_ERSTE, sonst keine Rechte
GESCHAEFTSSTELLE = _user([(Permission.PERSONEN_READ, None),
                          (Permission.MANNSCHAFTEN_WRITE, None)])
AL_HANDBALL = _user([(Permission.PERSONEN_READ, HANDBALL)])   # betreut zugleich FB_ERSTE
ADMIN = _user(role='admin')


class _Cursor:
    """Beantwortet die Scope-Abfrage aus `darf_mitglied` (mitglied_abteilung)."""

    def __init__(self):
        self._row = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params):
        assert 'mitglied_abteilung' in sql
        mid, erlaubt = params
        self._row = {'?column?': 1} if ABTEILUNG_VON.get(mid) in erlaubt else None

    def fetchone(self):
        return self._row


def _db():
    angelegt, gelesen = [], []

    def get_mitglied(mid):
        gelesen.append(mid)
        if mid not in ABTEILUNG_VON:
            raise KeyError(mid)
        return SimpleNamespace(id=mid, eintrittsdatum='2020-03-01', austrittsdatum=None)

    def create(mid, mannschaft_id, rolle, von, bis, created_by, spitzname=None):
        angelegt.append(mid)
        return MitgliedMannschaft(id=len(angelegt), mannschaft_id=mannschaft_id,
                                  mitglied_id=mid, rolle=rolle, von=von)

    return SimpleNamespace(
        angelegt=angelegt, gelesen=gelesen,
        conn=SimpleNamespace(cursor=_Cursor),
        get_mannschaft={FB_ERSTE: Mannschaft(id=FB_ERSTE, abteilung_id=FUSSBALL,
                                             name='FB 1')}.get,
        mannschaft_kader_verwalten_ids=lambda uid: {FB_ERSTE},
        mitglied_abteilung_exists_active=lambda mid, abt: ABTEILUNG_VON.get(mid) == abt,
        list_mannschaft_kader=lambda i: [],
        get_mitglied=get_mitglied,
        create_mitglied_mannschaft=create,
    )


def _einzeln(mid, von='2026-01-01'):
    return api.KaderCreate(mitglied_id=mid, von=von)


def _gesperrt(aufruf):
    with pytest.raises(HTTPException) as e:
        aufruf()
    assert e.value.status_code == 403
    return e.value


def test_trainer_nimmt_mitglieder_der_eigenen_abteilung_auf():
    db = _db()
    api.add_kader(FB_ERSTE, _einzeln(FB_SPIELER), TRAINER, db)
    assert api.add_kader_bulk(
        FB_ERSTE, api.BulkKaderCreate(mitglied_ids=[FB_SPIELER], von='2026-01-01'),
        TRAINER, db) == {'added': 1, 'skipped': 0}
    assert db.angelegt == [FB_SPIELER, FB_SPIELER]


def test_trainer_kann_kein_abteilungsfremdes_mitglied_eintragen():
    db = _db()
    _gesperrt(lambda: api.add_kader(FB_ERSTE, _einzeln(HB_SPIELER), TRAINER, db))
    assert db.angelegt == []


def test_fehlversuch_verraet_weder_eintrittsdatum_noch_existenz():
    """Ein Beginn vor dem Eintritt brachte früher eine 400 mit dem Eintrittsdatum;
    jetzt wird das fremde Mitglied gar nicht erst geladen. Eine unbekannte ID
    bekommt dieselbe Antwort wie eine fremde."""
    db = _db()
    fremd = _gesperrt(lambda: api.add_kader(
        FB_ERSTE, _einzeln(HB_SPIELER, von='2019-01-01'), TRAINER, db))
    unbekannt = _gesperrt(lambda: api.add_kader(FB_ERSTE, _einzeln(GIBT_ES_NICHT), TRAINER, db))
    assert db.gelesen == []
    assert fremd.detail == unbekannt.detail
    assert '2020' not in fremd.detail


def test_sammel_hinzufuegen_bricht_vor_dem_ersten_eintrag_ab():
    db = _db()
    _gesperrt(lambda: api.add_kader_bulk(
        FB_ERSTE, api.BulkKaderCreate(mitglied_ids=[FB_SPIELER, HB_SPIELER], von='2026-01-01'),
        TRAINER, db))
    assert db.angelegt == []


def test_wer_das_mitglied_sehen_darf_ordnet_auch_abteilungsfremd_zu():
    """Mitglied-Dialog: „Abteilungsfremdes Team – trotzdem zuordnen?" bleibt möglich."""
    for user in (GESCHAEFTSSTELLE, ADMIN):
        db = _db()
        api.add_kader(FB_ERSTE, _einzeln(HB_SPIELER), user, db)
        assert db.angelegt == [HB_SPIELER]


def test_personen_scope_gilt_nur_fuer_die_eigene_abteilung():
    """Abteilungsleiter Handball, der ein Fußball-Team betreut: Handballer darf er
    holen, Volleyballer nicht."""
    db = _db()
    api.add_kader(FB_ERSTE, _einzeln(HB_SPIELER), AL_HANDBALL, db)
    _gesperrt(lambda: api.add_kader(FB_ERSTE, _einzeln(VB_SPIELER), AL_HANDBALL, db))
    assert db.angelegt == [HB_SPIELER]
