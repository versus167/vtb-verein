"""Meldung von Fremdbuchungen in der Teamkasse: Bündeln, Text, Lauf (ohne DB).

Die Auswahl, WER vorgemerkt wird (nicht der Auslöser, nur Konten mit Benutzer,
Paare ganz), prüft test_clubdeckel_meldung_integration gegen echtes SQL.
"""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services import clubdeckel_meldung_service as svc


def _z(buchung_id, aktion='gebucht', **kw):
    """Eine Zeile, wie ClubdeckelMeldungRepository.faellige() sie liefert."""
    base = dict(meldung_id=buchung_id * 10 + len(aktion), buchung_id=buchung_id,
                aktion=aktion, akteur='wart', akteur_name='Willi Wart',
                akteur_mitglied_id=12, deckel_id=7, mitglied_id=11, user_id=5,
                typ='konsum', menge=1, betrag=Decimal('-2.50'), artikel_name='Bier',
                gegen_name='Team', notiz=None, beitrag_monat=None)
    base.update(kw)
    return base


# ------------------------------------------------------------------ Formatierung
@pytest.mark.parametrize('wert, text', [
    (Decimal('-7.5'), '−7,50 €'),
    (Decimal('20'), '+20,00 €'),
    (Decimal('0'), '0,00 €'),
    (Decimal('-1234.5'), '−1.234,50 €'),
    (None, '0,00 €'),
])
def test_format_euro(wert, text):
    assert svc.format_euro(wert) == text


@pytest.mark.parametrize('zeile, text', [
    (dict(typ='konsum', menge=3, artikel_name='Bier'), '3× Bier'),
    (dict(typ='verkauf', menge=2, artikel_name='Bratwurst', gegen_name='Paul Muster'),
     '2× Bratwurst an Paul Muster'),
    (dict(typ='verkauf', artikel_name=None, gegen_name='Paul Muster', notiz='Trikot'),
     'Verkauf an Paul Muster (Trikot)'),
    (dict(typ='kauf', gegen_name='Team', notiz='Kiste'), 'Kauf bei Team (Kiste)'),
    (dict(typ='einkauf', notiz=None), 'Verkauf ans Team'),
    (dict(typ='zahlung', betrag=Decimal('20'), gegen_name='Kassenwart', notiz='bar'),
     'Zahlung an Kassenwart (bar)'),
    (dict(typ='zahlung', betrag=Decimal('-20'), gegen_name='Paul Muster'),
     'Zahlung von Paul Muster erhalten'),
    (dict(typ='event', notiz='60. Geburtstag Klaus'), 'Sammlung „60. Geburtstag Klaus“'),
    (dict(typ='beitrag', beitrag_monat='2026-11'), 'Monatsbeitrag 11/2026'),
])
def test_buchungstext(zeile, text):
    assert svc.buchungstext(zeile) == text


def test_akteur_bevorzugt_den_spitznamen_im_team():
    z = _z(1)
    assert svc.akteur_anzeige(z, {12: 'Willi'}) == 'Willi'
    assert svc.akteur_anzeige(z, {}) == 'Willi Wart'
    assert svc.akteur_anzeige(dict(z, akteur_name=None), {}) == 'wart'


# --------------------------------------------------------------------- Bündeln
def test_netto_laesst_einfache_buchungen_stehen():
    assert [e['buchung_id'] for e in svc.netto([_z(1), _z(2)])] == [1, 2]


def test_netto_fehltipp_und_ruecknahme_heben_sich_auf():
    assert svc.netto([_z(1), _z(2), _z(1, 'storniert')]) == [_z(2)]


def test_netto_storno_und_wiederherstellen_heben_sich_auf():
    assert svc.netto([_z(1, 'storniert'), _z(1, 'wiederhergestellt')]) == []


def test_netto_gebucht_storniert_wiederhergestellt_bleibt_gebucht():
    (e,) = svc.netto([_z(1), _z(1, 'storniert'), _z(1, 'wiederhergestellt', akteur='b')])
    assert e['aktion'] == 'gebucht' and e['akteur'] == 'b'


def test_netto_storno_einer_alten_buchung_bleibt_storno():
    (e,) = svc.netto([_z(1, 'storniert')])
    assert e['aktion'] == 'storniert'


# ----------------------------------------------------------------------- Text
def test_nachricht_fasst_gleiche_striche_zusammen():
    titel, text = svc.nachricht([_z(1), _z(2), _z(3, artikel_name='Bratwurst',
                                                 betrag=Decimal('-2.00'))],
                                'Teamkasse Erste', Decimal('-9.00'))
    assert titel == 'Teamkasse Erste: Buchungen auf deinem Konto'
    assert text == ("Willi Wart hat gebucht:\n"
                    "- 2× Bier: −5,00 €\n"
                    "- 1× Bratwurst: −2,00 €\n\n"
                    "Dein Stand jetzt: −9,00 €")


def test_nachricht_trennt_abschnitte_nach_aktion_und_akteur():
    _, text = svc.nachricht(
        [_z(1), _z(2, 'storniert', menge=1),
         _z(3, typ='zahlung', betrag=Decimal('20'), gegen_name='Kassenwart',
            akteur='kw', akteur_name='Karl Kasse', akteur_mitglied_id=13)],
        'Teamkasse Erste', Decimal('17.50'), {12: 'Willi'})
    assert text.split("\n\n") == [
        "Willi hat gebucht:\n- 1× Bier: −2,50 €",
        "Willi hat storniert:\n- 1× Bier: −2,50 €",
        "Karl Kasse hat gebucht:\n- Zahlung an Kassenwart: +20,00 €",
        "Dein Stand jetzt: +17,50 €",
    ]


# ------------------------------------------------------------------------ Lauf
class _FakeDb:
    def __init__(self, zeilen, user=None):
        self._zeilen = zeilen
        self.abgehakt = []
        self.clubdeckel_meldungen = SimpleNamespace(
            faellige=lambda ruhe: list(self._zeilen),
            als_gemeldet=lambda ids: self.abgehakt.extend(ids) or len(ids))
        user = user if user is not None else SimpleNamespace(
            id=5, username='spieler', active=True)
        self.users = SimpleNamespace(get_by_id=lambda uid: user if uid == user.id else None)
        self.clubdeckel = SimpleNamespace(get=lambda did: SimpleNamespace(
            id=did, name='Teamkasse Erste', mannschaft_id=3))
        self.clubdeckel_buchungen = SimpleNamespace(
            saldo_for_mitglied=lambda did, mid: Decimal('-5.00'))
        self.mannschaft_spitznamen = lambda mid: {12: 'Willi'}
        self.push = object()


@pytest.fixture
def versand(monkeypatch):
    from app.services.notification_service import NotificationService
    gesendet = []

    def fake(user, titel, text, push_service=None, url='/'):
        gesendet.append(SimpleNamespace(user=user, titel=titel, text=text, url=url))
        return True
    monkeypatch.setattr(NotificationService, 'send_notification', staticmethod(fake))
    return gesendet


def test_lauf_schickt_je_konto_eine_nachricht_und_hakt_ab(versand):
    db = _FakeDb([_z(1), _z(2), _z(3, mitglied_id=99, user_id=None)])
    stat = svc.run_meldungslauf(db, 30)
    assert stat == {'konten': 2, 'gesendet': 1, 'aufgehoben': 0,
                    'ohne_empfaenger': 1, 'fehlgeschlagen': 0}
    (n,) = versand
    assert n.user.username == 'spieler' and n.url == '/teamkasse'
    assert n.text.startswith("Willi hat gebucht:\n- 2× Bier: −5,00 €")
    # Auch das Konto ohne Empfänger ist erledigt – sonst käme es jeden Tick wieder.
    assert sorted(db.abgehakt) == sorted(z['meldung_id'] for z in db._zeilen)


def test_lauf_schweigt_wenn_sich_alles_aufhebt(versand):
    db = _FakeDb([_z(1), _z(1, 'storniert')])
    assert svc.run_meldungslauf(db, 30)['aufgehoben'] == 1
    assert versand == [] and len(db.abgehakt) == 2


def test_lauf_ueberspringt_gesperrte_konten(versand):
    db = _FakeDb([_z(1)], user=SimpleNamespace(id=5, username='x', active=False))
    assert svc.run_meldungslauf(db, 30)['ohne_empfaenger'] == 1
    assert versand == []


def test_trockenlauf_verschickt_nichts_und_hakt_nichts_ab(versand):
    db = _FakeDb([_z(1)])
    ausgabe = []
    svc.run_meldungslauf(db, 30, trocken=True, log=ausgabe.append)
    assert versand == [] and db.abgehakt == []
    assert 'spieler' in ausgabe[0]


def test_fehlgeschlagener_versand_wird_trotzdem_abgehakt(monkeypatch):
    from app.services.notification_service import NotificationService
    monkeypatch.setattr(NotificationService, 'send_notification',
                        staticmethod(lambda *a, **k: False))
    db = _FakeDb([_z(1)])
    assert svc.run_meldungslauf(db, 30)['fehlgeschlagen'] == 1
    assert len(db.abgehakt) == 1
