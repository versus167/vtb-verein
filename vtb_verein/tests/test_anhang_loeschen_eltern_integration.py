"""Anhang löschen nur über das Elternobjekt, an dem er hängt (Sicherheitscheck 2026-12).

Die Lösch-Endpunkte für Ticket-Anhänge und Kassenbuch-Belege prüften das Recht am
Ticket bzw. an der Kasse/Buchung aus der URL – den Anhang selbst löschten sie aber
nur über seine ID. Mit Schreibrecht am *eigenen* Ticket (jeder Melder hat es) ließen
sich so die Anhänge *jedes* Tickets soft-löschen, auch interner; mit Schreibrecht
an der eigenen Kasse die Belege jeder anderen Kasse. Die IDs sind fortlaufend.

Der Abgleich steht jetzt im UPDATE selbst. Geprüft wird deshalb gegen echtes
PostgreSQL über die echten Router-Funktionen: Fremde ID → 404 und der Anhang bleibt
unberührt; eigene ID → gelöscht.

Läuft nur mit ``VTB_TEST_DATABASE_URL`` (leere Wegwerf-DB); VereinsDB legt das
Schema beim Connect an.
"""
import os
import sys
import tempfile
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.models.kasse import Kasse, Kassenbuchung  # noqa: E402
from app.models.ticket import Ticket, TicketBereich  # noqa: E402
from app.services import notification_service as ns  # noqa: E402
from backend.api import kassenbuch as kassen_api  # noqa: E402
from backend.api import tickets as tickets_api  # noqa: E402

_URL = os.getenv("VTB_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not _URL, reason="VTB_TEST_DATABASE_URL nicht gesetzt (Wegwerf-Postgres nötig)"
)


@pytest.fixture(scope="module")
def db():
    from app.db.datastore import VereinsDB
    with tempfile.TemporaryDirectory(prefix="vtb-anhang-loeschen-") as pfad:
        d = VereinsDB(_URL, upload_path=pfad)
        yield d
        d.close()


@pytest.fixture(autouse=True)
def _no_notify(monkeypatch):
    monkeypatch.setattr(ns.NotificationService, "send_notification_async",
                        staticmethod(lambda *a, **k: None))


def _aufraeumen(db):
    with db.cursor() as cur:
        cur.execute("TRUNCATE ticket_anhaenge, ticket_kommentare, ticket_kommentare_history, "
                    "tickets, tickets_history, ticket_bereiche, ticket_bereiche_history "
                    "RESTART IDENTITY CASCADE")
        cur.execute("TRUNCATE kassen, kassenbuchungen, kassenbuchung_anhaenge, "
                    "kasse_berechtigungen CASCADE")
        cur.execute("DELETE FROM users WHERE username LIKE 'al\\_%'")


@pytest.fixture(autouse=True)
def sauber(db):
    """Vorher und nachher: Die Konten dürfen nicht liegen bleiben – der Migrationstest in
    test_benutzer_ohne_zugang_integration setzt auf einen Stand zurück, der höchstens
    ein Konto ohne Mailadresse verträgt."""
    _aufraeumen(db)
    yield
    _aufraeumen(db)


def _konto(db, name):
    """Gewöhnliches Mitgliedskonto ohne Sonderrechte – so sieht der Angreifer aus."""
    u = db.users.create(name, f"{name}@example.de", "x", "mitglied", created_by="TEST")
    return SimpleNamespace(id=u.id, username=name, role="mitglied", active=True,
                           has_permission=lambda p: False)


def _geloescht(db, tabelle, anhang_id) -> bool:
    with db.cursor() as cur:
        cur.execute(f"SELECT deleted_at FROM {tabelle} WHERE id = %s", (anhang_id,))
        return cur.fetchone()["deleted_at"] is not None


# ------------------------------------------------------------------ Tickets
def _ticket_mit_anhang(db, melder, titel):
    bereich = db.tickets.create_bereich(TicketBereich(name=f"B-{titel}"), "test")
    t = db.tickets.create_ticket(Ticket(titel=titel, bereich_id=bereich.id,
                                        gemeldet_von=melder.id),
                                 created_by=melder.username, notify=False)
    a = db.tickets.add_anhang(t.id, None, "bild.png", "image/png", b"PNGDATEN",
                              hochgeladen_von=melder.id, notify=False)
    return t, a


def test_ticket_anhang_eines_fremden_tickets_bleibt_stehen(db):
    angreifer, opfer = _konto(db, "al_angreifer"), _konto(db, "al_opfer")
    eigenes, _ = _ticket_mit_anhang(db, angreifer, "eigenes")
    _, fremder_anhang = _ticket_mit_anhang(db, opfer, "fremdes")

    with pytest.raises(HTTPException) as e:
        tickets_api.delete_anhang(eigenes.id, fremder_anhang.id, angreifer, db)
    assert e.value.status_code == 404
    assert not _geloescht(db, "ticket_anhaenge", fremder_anhang.id)


def test_ticket_anhang_am_eigenen_ticket_wird_geloescht(db):
    melder = _konto(db, "al_melder")
    t, a = _ticket_mit_anhang(db, melder, "eigenes")
    tickets_api.delete_anhang(t.id, a.id, melder, db)
    assert _geloescht(db, "ticket_anhaenge", a.id)


# ---------------------------------------------------------------- Kassenbuch
def _buchung_mit_beleg(db, kassierer, kassenname):
    k = db.kassen.create_kasse(Kasse(name=kassenname, anfangsbestand_cent=0), created_by="TEST")
    db.kassenbuch._berechtigung.set_berechtigung(k.id, kassierer.id, True, True, False,
                                                 actor="TEST")
    nr = db.kassenbuch._buchung.get_naechste_belegnummer(k.id)
    b = db.kassenbuch._buchung.create_kassenbuchung(
        Kassenbuchung(kasse_id=k.id, buchungsdatum=date.today().isoformat(),
                      buchungstext="Test", kategorie="Sonstiges", einnahme_cent=100,
                      ausgabe_cent=0, belegnummer=nr),
        created_by="TEST")
    a = db.kassenbuch.add_anhang(buchung_id=b.id, original_name="beleg.pdf",
                                 mime_type="application/pdf", inhalt=b"%PDF-1.4 Beleg",
                                 hochgeladen_von=kassierer.id)
    return k, b, a


def test_beleg_einer_fremden_kasse_bleibt_stehen(db):
    angreifer, wart = _konto(db, "al_jugendkasse"), _konto(db, "al_hauptkasse")
    k_eigen, b_eigen, _ = _buchung_mit_beleg(db, angreifer, "Jugendkasse")
    _, _, fremder_beleg = _buchung_mit_beleg(db, wart, "Hauptkasse")

    with pytest.raises(HTTPException) as e:
        kassen_api.delete_anhang(k_eigen.id, b_eigen.id, fremder_beleg.id, angreifer, db)
    assert e.value.status_code == 404
    assert not _geloescht(db, "kassenbuchung_anhaenge", fremder_beleg.id)


def test_beleg_der_eigenen_buchung_wird_geloescht(db):
    kassierer = _konto(db, "al_kassierer")
    k, b, a = _buchung_mit_beleg(db, kassierer, "Abteilungskasse")
    kassen_api.delete_anhang(k.id, b.id, a.id, kassierer, db)
    assert _geloescht(db, "kassenbuchung_anhaenge", a.id)
