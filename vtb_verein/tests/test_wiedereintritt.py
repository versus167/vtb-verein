"""Wiedereintritt nach einem Austritt (#221) – Fachregel, Endpunkte, Prune.

Ohne Datenbank: die Regel `pruefe_wiedereintritt`, die Fehlerabbildung der
Endpunkte (mit Stubs, Muster wie test_gastspieler_api) und die Einträge in der
Prune-Registry. Was am SQL hängt (eine Transaktion, Zuordnungen beenden, History),
prüft test_wiedereintritt_integration.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from app.services.mitgliedschaft import (  # noqa: E402
    mandat_verfallen, neue_mandatsreferenz, pruefe_wiedereintritt,
)


# ------------------------------------------------------------------ Fachregel
def test_wiedereintritt_nach_dem_austritt_liefert_das_neue_datum():
    assert pruefe_wiedereintritt('2024-12-31', '2026-03-01') == '2026-03-01'
    # Zeitanteil/Leerraum wie überall in mitgliedschaft.py abgeschnitten
    assert pruefe_wiedereintritt('2024-12-31 ', '2025-01-01T00:00') == '2025-01-01'


def test_ohne_austritt_kein_wiedereintritt():
    with pytest.raises(ValueError, match='setzt einen Austritt voraus'):
        pruefe_wiedereintritt(None, '2026-03-01')
    with pytest.raises(ValueError, match='setzt einen Austritt voraus'):
        pruefe_wiedereintritt('', '2026-03-01')


@pytest.mark.parametrize('neu', ['2024-12-31', '2024-06-01'])
def test_wiedereintritt_am_oder_vor_dem_austrittstag_ist_keiner(neu):
    """Am Austrittstag ist man noch Mitglied – ein Eintritt am selben Tag ergäbe
    zwei überlappende Zeiten."""
    with pytest.raises(ValueError, match='muss nach dem Austritt'):
        pruefe_wiedereintritt('2024-12-31', neu)


@pytest.mark.parametrize('neu, text', [
    (None, 'erforderlich'),
    ('', 'erforderlich'),
    ('2026-02-30', 'kein gültiges Datum'),
])
def test_neues_eintrittsdatum_muss_ein_datum_sein(neu, text):
    with pytest.raises(ValueError, match=text):
        pruefe_wiedereintritt('2024-12-31', neu)


# ------------------------------------------------------------------ Endpunkte
# ---------------------------------------------------------------- SEPA-Mandat
@pytest.mark.parametrize('letzter, stichtag, verfallen', [
    ('2024-12-31', '2027-12-31', False),   # genau 36 Monate: noch gültig
    ('2024-12-31', '2028-01-01', True),    # mehr als 36 Monate
    ('2023-11-15', '2026-11-15', False),
    ('2023-11-15', '2026-11-16', True),
    ('2024-02-29', '2027-02-28', False),   # Schalttag → Monatsletzter
    ('2024-02-29', '2027-03-01', True),
    (None, '2028-01-01', False),           # ohne Datum keine Aussage
    ('', '2028-01-01', False),
])
def test_mandat_verfaellt_nach_mehr_als_36_monaten(letzter, stichtag, verfallen):
    assert mandat_verfallen(letzter, stichtag) is verfallen


def test_neue_mandatsreferenz_zaehlt_die_mitgliedszeit_und_weicht_aus():
    assert neue_mandatsreferenz('4711', 2, set()) == '4711-2'
    assert neue_mandatsreferenz('4711', 3, set()) == '4711-3'
    # schon vergeben (Import/Handpflege) → weiterzählen
    assert neue_mandatsreferenz('4711', 2, {'4711-2', '4711-3'}) == '4711-4'
    # nie „-1": das erste Mandat trug die nackte Basis
    assert neue_mandatsreferenz('4711', 1, set()) == '4711-2'


_ADMIN = SimpleNamespace(role='admin', username='chef', id=1,
                         has_permission=lambda p: True,
                         has_permission_global=lambda p: True,
                         has_permission_for_abteilung=lambda p, a: True,
                         allowed_abteilungen=lambda p: None)


def _abteilungsleiter(abteilung_id):
    """Personen-Schreibrecht nur für eine Abteilung."""
    return SimpleNamespace(
        role='mitglied', username='al', id=3,
        has_permission=lambda p: p in ('personen.read', 'personen.write'),
        has_permission_global=lambda p: False,
        has_permission_for_abteilung=lambda p, a: a == abteilung_id,
        allowed_abteilungen=lambda p: {abteilung_id})


def _db(ergebnis=None, fehler=None, vorhanden=True):
    from app.db.mitglied_vorzeit_repository import (
        MandatBeimWiedereintritt, MitgliedVorzeit, WiedereintrittErgebnis,
    )
    from app.models.mitglied import Mitglied
    aufrufe = []

    def get_mitglied(mid):
        if not vorhanden:
            raise KeyError(mid)
        return Mitglied(id=mid, vorname='W', nachname='E', eintrittsdatum='2026-03-01')

    def wiedereintritt(mid, datum, version, updated_by, abteilung_ids=()):
        aufrufe.append((mid, datum, version, updated_by, abteilung_ids))
        if fehler:
            raise fehler
        if ergebnis == 'ok':
            return WiedereintrittErgebnis(
                vorzeit=MitgliedVorzeit(id=1, mitglied_id=mid, eintrittsdatum='2010-01-01',
                                        austrittsdatum='2024-12-31'),
                beendet={'mitglied_abteilung': 2},
                mandat=MandatBeimWiedereintritt(
                    neu=True, mandatsref='4711-2', mandatsdatum='2028-01-01',
                    letzter_einzug='2024-12-31', alte_mandatsref='4711'),
                zugeordnet=list(abteilung_ids))
        return None

    def abteilungen_beim_austritt(mid):
        from app.db.mitglied_vorzeit_repository import AbteilungsVorschlag
        return [AbteilungsVorschlag(1, 'Volleyball', passiv=True),
                AbteilungsVorschlag(2, 'Tennis')]

    return SimpleNamespace(
        get_mitglied=get_mitglied,
        mitglied_vorzeiten=SimpleNamespace(
            wiedereintritt=wiedereintritt,
            abteilungen_beim_austritt=abteilungen_beim_austritt),
        aufrufe=aufrufe,
    )


def _daten(**kw):
    from backend.api.mitglieder import Wiedereintritt
    return Wiedereintritt(**{'eintrittsdatum': '2026-03-01', 'expected_version': 4, **kw})


def test_endpunkt_liefert_mitglied_vorzeit_und_beendete_zuordnungen():
    from backend.api import mitglieder as api
    db = _db(ergebnis='ok')
    antwort = api.wiedereintritt(5, _daten(), _ADMIN, db)
    assert db.aufrufe == [(5, '2026-03-01', 4, 'chef', ())]
    assert antwort['mitglied']['eintrittsdatum'] == '2026-03-01'
    assert antwort['vorzeit']['austrittsdatum'] == '2024-12-31'
    assert antwort['beendet'] == {'mitglied_abteilung': 2}
    assert antwort['mandat']['neu'] is True
    assert antwort['mandat']['mandatsref'] == '4711-2'


@pytest.mark.parametrize('db_args, code', [
    ({'vorhanden': False}, 404),
    ({'fehler': ValueError('muss nach dem Austritt liegen')}, 422),
    ({'ergebnis': None}, 409),          # Versionskonflikt
])
def test_endpunkt_bildet_fehler_ab(db_args, code):
    from backend.api import mitglieder as api
    with pytest.raises(HTTPException) as e:
        api.wiedereintritt(5, _daten(), _ADMIN, _db(**db_args))
    assert e.value.status_code == code


def test_ohne_schreibrecht_kein_wiedereintritt():
    from backend.api import mitglieder as api
    leser = SimpleNamespace(role='mitglied', username='leser', id=2,
                            has_permission=lambda p: p == 'personen.read',
                            has_permission_global=lambda p: False,
                            allowed_abteilungen=lambda p: None)
    db = _db(ergebnis='ok')
    with pytest.raises(HTTPException) as e:
        api.wiedereintritt(5, _daten(), leser, db)
    assert e.value.status_code == 403
    assert db.aufrufe == []


def test_endpunkt_reicht_die_abteilungen_durch():
    from backend.api import mitglieder as api
    db = _db(ergebnis='ok')
    antwort = api.wiedereintritt(5, _daten(abteilung_ids=[1, 2]), _ADMIN, db)
    assert db.aufrufe[0][4] == (1, 2)
    assert antwort['zugeordnet'] == [1, 2]


def test_fremde_abteilung_wird_abgelehnt_bevor_etwas_passiert(monkeypatch):
    from backend.api import mitglieder as api
    monkeypatch.setattr(api, 'require_mitglied', lambda *a, **k: None)
    db = _db(ergebnis='ok')
    with pytest.raises(HTTPException) as e:
        api.wiedereintritt(5, _daten(abteilung_ids=[1, 2]), _abteilungsleiter(1), db)
    assert e.value.status_code == 403
    assert db.aufrufe == []


def test_vorschlag_sagt_wo_man_zuordnen_darf(monkeypatch):
    from backend.api import mitglieder as api
    monkeypatch.setattr(api, 'require_mitglied', lambda *a, **k: None)
    vorschlag = api.wiedereintritt_abteilungen(5, _abteilungsleiter(1), _db())
    assert [(v['name'], v['passiv'], v['darf']) for v in vorschlag] == [
        ('Volleyball', True, True), ('Tennis', False, False)]


# ---------------------------------------------------------------------- Prune
def test_vorzeit_ist_prunebar_und_haengt_am_mitglied():
    """CLAUDE.md: Jede neue Soft-Delete-Tabelle gehört ins PRUNE_REGISTRY – und als
    Kind ans Mitglied, sonst hielte sie es über Tor 4 ewig im Papierkorb."""
    from app.services.prune_service import ARCHIVE_REGISTRY, PRUNE_REGISTRY
    entity = next(e for e in PRUNE_REGISTRY if e.name == 'mitglied_vorzeit')
    assert entity.history_table == 'mitglied_vorzeit_history'

    namen = [e.name for e in PRUNE_REGISTRY]
    assert namen.index('mitglied_vorzeit') < namen.index('mitglied')   # Blatt vor Wurzel

    mitglied = next(e for e in PRUNE_REGISTRY if e.name == 'mitglied')
    kind = next(c for c in mitglied.children if c.table == 'mitglied_vorzeit')
    assert kind.fk == 'mitglied_id' and kind.nachziehen

    austritt = next(r for r in ARCHIVE_REGISTRY if r.name == 'mitglied_austritt_alter')
    assert 'mitglied_vorzeit' in {c.table for c in austritt.children}
