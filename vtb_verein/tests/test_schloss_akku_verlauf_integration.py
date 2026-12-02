"""
Integrationstests des Akku-Verlaufs (TuerSchlossRepository.akku_verlauf) gegen echtes
PostgreSQL.

Der Verlauf wird aus `tuer_schloss_history` rekonstruiert – also aus dem Audit-Trigger,
der Fenster-Funktion und dem Zeitstempel-Typ nach `_normalize_audit_timestamps`. Das
lässt sich nur gegen das reale Schema prüfen.

Läuft nur, wenn ``VTB_TEST_DATABASE_URL`` auf eine LEERE Wegwerf-DB zeigt.
"""
import os

import pytest

_URL = os.getenv("VTB_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not _URL, reason="VTB_TEST_DATABASE_URL nicht gesetzt (Wegwerf-Postgres nötig)"
)


@pytest.fixture(scope="module")
def db():
    from app.db.datastore import VereinsDB
    d = VereinsDB(_URL, upload_path="/tmp/vtb-akku-verlauf-uploads")
    yield d
    d.close()


@pytest.fixture(autouse=True)
def clean(db):
    with db.cursor() as cur:
        cur.execute("TRUNCATE tuer_schloss, tuer_schloss_status_log RESTART IDENTITY CASCADE")
        cur.execute("TRUNCATE tuer_schloss_history RESTART IDENTITY")
    yield


def _sync(db, akku, stand, *, online=True):
    return db.tuer_schloesser.upsert_inventory(
        ttlock_lock_id=4711, name="Halle", lock_mac="AA", ttlock_gateway_id=1,
        gateway_online=online, akku_prozent=akku, akku_stand_at=stand,
    )


def _prozente(db, sid, **kw):
    return [p["prozent"] for p in db.tuer_schloesser.akku_verlauf(sid, **kw)]


def test_nur_akku_aenderungen_werden_messpunkte(db):
    sid = _sync(db, 100, "2026-01-01T00:00:00+00:00")
    _sync(db, 100, "2026-01-01T00:00:00+00:00")             # No-Op → keine Version
    _sync(db, 100, "2026-01-01T00:00:00+00:00", online=False)  # nur Gateway
    db.tuer_schloesser.update_cursor_and_event(               # nur Sync-Cursor
        sid, serverdate=123, letztes_event_at="2026-01-02T08:00:00", letztes_event_type=1)
    _sync(db, 95, "2026-02-01T00:00:00+00:00", online=False)
    _sync(db, 95, "2026-03-01T00:00:00+00:00", online=False)  # neue Messung, gleicher Wert
    _sync(db, 80, "2026-04-01T00:00:00+00:00", online=False)

    punkte = db.tuer_schloesser.akku_verlauf(sid)
    assert [p["prozent"] for p in punkte] == [100, 95, 95, 80]
    assert punkte[-1]["gemessen_at"] == "2026-04-01T00:00:00+00:00"
    assert all(p["erfasst_at"] for p in punkte)


def test_ohne_akkuwert_kein_messpunkt(db):
    sid = _sync(db, None, None)
    assert _prozente(db, sid) == []
    _sync(db, 60, "2026-05-01T00:00:00+00:00")
    assert _prozente(db, sid) == [60]


def test_letzter_punkt_vor_dem_fenster_bleibt_als_ausgangswert(db):
    sid = _sync(db, 100, "2025-01-01T00:00:00+00:00")
    _sync(db, 90, "2025-06-01T00:00:00+00:00")
    _sync(db, 70, "2026-05-01T00:00:00+00:00")
    # Die ersten beiden Versionen künstlich alt machen (der Trigger stempelt "jetzt").
    with db.cursor() as cur:
        cur.execute("UPDATE tuer_schloss_history SET created_at = now() - interval '400 days', "
                    "updated_at = now() - interval '400 days' WHERE id = %s AND version = 1", (sid,))
        cur.execute("UPDATE tuer_schloss_history SET updated_at = now() - interval '200 days' "
                    "WHERE id = %s AND version = 2", (sid,))
    # 30-Tage-Fenster: 90 % (vor dem Fenster, jüngster) als Ausgangswert, 70 % im Fenster
    assert _prozente(db, sid, tage=30) == [90, 70]
    # Ein Jahr: 90 % liegt jetzt im Fenster, 100 % ist der letzte Punkt davor.
    assert _prozente(db, sid, tage=365) == [100, 90, 70]


def test_anderes_schloss_bleibt_aussen_vor(db):
    sid = _sync(db, 50, "2026-05-01T00:00:00+00:00")
    db.tuer_schloesser.upsert_inventory(
        ttlock_lock_id=4712, name="Kabine", lock_mac="BB", ttlock_gateway_id=1,
        gateway_online=True, akku_prozent=10, akku_stand_at="2026-05-01T00:00:00+00:00")
    assert _prozente(db, sid) == [50]
