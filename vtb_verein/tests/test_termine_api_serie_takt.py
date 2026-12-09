"""Schreib-Schema des Serien-Takts (backend/api/termine.py, Schema v121).

Das Verhalten des Generators prüft test_termin_serie_integration gegen echtes
Postgres. Hier geht es nur um den API-Vertrag, und der trägt diese Entscheidungen:

* Ohne Angabe bleibt es wöchentlich – ein Client, der den Takt nicht kennt,
  darf keine 14-tägige Serie erzeugen; auch beim Bearbeiten heißt „kein Takt"
  „wie bisher".
* Wochentag und Takt einer bestehenden Serie schreibt `update()` nie um (es
  erzeugt und löscht keine Instanzen). Ein Wechsel – ebenso eine Änderung erst
  ab einem späteren Stichtag – teilt die Serie (`teilen()`).
* Bleibt das Raster gleich, zählt die neue Serie am alten Anker weiter, sonst
  kippte die Phase einer 14-täglichen Serie.
"""
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

# Repo-Wurzel für den backend.*-Import ergänzen (backend/ ist kein app-Paket).
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from app.models.termin_serie import TerminSerie  # noqa: E402
from backend.api import termine as api  # noqa: E402

_PFLICHT = dict(beginn_zeit="18:30", spielstaette_id=3, start_datum="2026-09-16")


def test_ohne_angabe_woechentlich():
    assert api.SerieCreate(**_PFLICHT).intervall_wochen == 1


def test_14_taegig_erlaubt():
    assert api.SerieCreate(**_PFLICHT, intervall_wochen=2).intervall_wochen == 2


@pytest.mark.parametrize("wert", [0, api.MAX_INTERVALL_WOCHEN + 1])
def test_takt_ausserhalb_der_grenzen(wert):
    with pytest.raises(ValidationError):
        api.SerieCreate(**_PFLICHT, intervall_wochen=wert)


def test_update_ohne_takt_heisst_wie_bisher():
    """Ein Client, der Wochentag/Takt nicht kennt, darf nichts daran ändern."""
    s = api.SerieUpdate(beginn_zeit="18:30", spielstaette_id=3, expected_version=1)
    assert s.intervall_wochen is None and s.wochentag is None and s.gueltig_ab is None


@pytest.mark.parametrize("feld,wert", [("wochentag", 7), ("wochentag", -1),
                                       ("intervall_wochen", 0),
                                       ("intervall_wochen", api.MAX_INTERVALL_WOCHEN + 1)])
def test_update_grenzen(feld, wert):
    with pytest.raises(ValidationError):
        api.SerieUpdate(beginn_zeit="18:30", spielstaette_id=3, expected_version=1,
                        **{feld: wert})


# ------------------------------------------------- Umschreiben oder Teilen?
_HEUTE = date.today()
# Serie läuft seit gut drei Wochen, immer am Wochentag von heute.
_START = (_HEUTE - timedelta(days=21)).isoformat()
_WT = _HEUTE.weekday()
_ADMIN = SimpleNamespace(role='admin', username='admin', id=1,
                         has_permission=lambda p: True)


def _serie(**kw):
    werte = dict(id=10, mannschaft_id=5, typ='training', beginn_zeit='19:00',
                 ende_zeit=None, ort='Halle', spielstaette_id=3, treffpunkt=None,
                 treffpunkt_zeit=None, beschreibung=None, start_datum=_START,
                 intervall_wochen=1, ende_datum=None, materialisiert_bis=_START,
                 version=4, created_at='x', created_by='t', updated_at='x',
                 updated_by='t')
    werte.update(kw)
    return TerminSerie(**werte)


def _db(serie):
    aufrufe = []

    def update(*a, **kw):
        aufrufe.append(('update', a, kw))
        return True

    def teilen(*a, **kw):
        aufrufe.append(('teilen', a, kw))
        return serie, 2

    db = SimpleNamespace(
        termin_serien=SimpleNamespace(get=lambda sid: serie, update=update,
                                      teilen=teilen, materialize_due=lambda m: 0),
        spielstaetten=SimpleNamespace(get=lambda i: SimpleNamespace(platzhalter=None)),
        aufrufe=aufrufe,
    )
    return db


def _update(serie, **kw):
    werte = dict(beginn_zeit=serie.beginn_zeit, spielstaette_id=3, ort=serie.ort,
                 expected_version=serie.version)
    werte.update(kw)
    return api.SerieUpdate(**werte)


def test_ohne_stichtag_wird_umgeschrieben():
    s = _serie()
    db = _db(s)
    antwort = api.update_serie(s.id, _update(s, beginn_zeit='19:30'), _ADMIN, db)
    assert [a[0] for a in db.aufrufe] == ['update']
    assert antwort['geteilt'] is False


def test_stichtag_in_der_zukunft_teilt_und_haelt_die_phase():
    s = _serie(intervall_wochen=2)
    db = _db(s)
    ab = (_HEUTE + timedelta(days=8)).isoformat()   # Tag nach dem übernächsten Serientag
    antwort = api.update_serie(s.id, _update(s, beginn_zeit='19:30', gueltig_ab=ab),
                               _ADMIN, db)
    (art, args, _), = db.aufrufe
    assert art == 'teilen'
    serie_id, version, stichtag, neu_start, takt = args[:5]
    assert (serie_id, version, stichtag, takt) == (s.id, s.version, ab, 2)
    # Anker _START, 14-täglich: Serientage heute+7, heute+21, … – heute+7 liegt vor
    # dem Stichtag, also geht es ab heute+21 weiter (nicht ab dem nächsten Wochentag).
    assert neu_start == (_HEUTE + timedelta(days=21)).isoformat()
    assert antwort['geteilt'] is True and antwort['beibehalten'] == 2


def test_stichtag_ohne_geaenderte_werte_schreibt_nur_um():
    """Nur das Serienende verschoben – dafür braucht es keine zweite Serie."""
    s = _serie()
    db = _db(s)
    ab = (_HEUTE + timedelta(days=10)).isoformat()
    ende = (_HEUTE + timedelta(days=60)).isoformat()
    api.update_serie(s.id, _update(s, gueltig_ab=ab, ende_datum=ende), _ADMIN, db)
    assert [a[0] for a in db.aufrufe] == ['update']


def test_wochentagwechsel_teilt_ab_heute():
    s = _serie()
    db = _db(s)
    neuer_wt = (_WT + 2) % 7
    api.update_serie(s.id, _update(s, wochentag=neuer_wt), _ADMIN, db)
    (art, args, _), = db.aufrufe
    assert art == 'teilen'
    assert args[2] == _HEUTE.isoformat()
    assert args[3] == (_HEUTE + timedelta(days=2)).isoformat()


def test_stichtag_in_der_vergangenheit_abgelehnt():
    s = _serie()
    with pytest.raises(HTTPException) as e:
        api.update_serie(s.id, _update(s, beginn_zeit='20:00',
                                       gueltig_ab=(_HEUTE - timedelta(days=1)).isoformat()),
                         _ADMIN, _db(s))
    assert e.value.status_code == 422


def test_serienende_vor_erstem_termin_abgelehnt():
    s = _serie()
    with pytest.raises(HTTPException) as e:
        api.update_serie(s.id, _update(s, wochentag=(_WT + 3) % 7,
                                       ende_datum=(_HEUTE + timedelta(days=1)).isoformat()),
                         _ADMIN, _db(s))
    assert e.value.status_code == 422


def test_beendete_serie_laesst_sich_nicht_dahinter_teilen():
    s = _serie(ende_datum=(_HEUTE + timedelta(days=3)).isoformat())
    with pytest.raises(HTTPException) as e:
        api.update_serie(s.id, _update(s, beginn_zeit='20:00',
                                       gueltig_ab=(_HEUTE + timedelta(days=7)).isoformat()),
                         _ADMIN, _db(s))
    assert e.value.status_code == 422
