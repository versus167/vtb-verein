"""
Tests für den Fibu-Delta-Export (Format hmd FBASC):
- Formatter (reine Zeilen-/Feldlogik)
- FibuExportService (Konten-Auflösung, Delta/Soll-Haben, Validierung, Export-Lauf)
- Beleg-Beilage: ÜL-Honorare bringen ihren Stundennachweis als PDF ins Export-Zip
"""
import io
import zipfile
from types import SimpleNamespace

import pytest

from app.models.fibu import FibuEinstellungen, FibuExportPosition, FibuExport
from app.models.ul_stunden import ULAbrechnung, ULStunde
from app.services import fibu_formatter as ff
from app.services.fibu_export_service import (
    FibuExportService, FibuExportFehler, personenkonto, beleg_dateiname, belegnummer)


# ---------------------------------------------------------------------------
# Formatter
# ---------------------------------------------------------------------------

def _pos(**kw):
    base = dict(konto=70005, gegenkonto='4000', betrag=10.0, soll_haben='S',
                belegnummer='B1', kostenstelle=12, kostentraeger=1,
                belegdatum='2026-12-31', faelligkeitsdatum='2026-12-31',
                buchungstext='Beitrag 2026-Q4', suchname='5', nachname='Müller',
                vorname='Anna', strasse='Weg 1', plz='12345', ort='Stadt', land='DE',
                iban='DE00', bic='XBIC', mandatsref='M1', mandatsdatum='2025-01-02',
                lastschrifteinzug=1, mailadresse='anna@example.org', kontoinhaber='Max Vormund')
    base.update(kw)
    return FibuExportPosition(**base)


class TestFormatterFelder:
    def test_feldanzahl_und_positionen(self):
        f = ff.felder(_pos())
        assert len(f) == 71
        assert f[0] == '70005'        # Kontonummer
        assert f[1] == '4000'         # Gegenkonto
        assert f[2] == '10,00'        # Betrag mit Komma
        assert f[3] == 'S'            # Soll/Haben
        assert f[4] == 'B1'           # Belegnummer
        assert f[5] == ''             # Belegnummer 2 (nur bei sprechender Belegnummer)
        assert f[7] == '12'           # Kostenstelle
        assert f[8] == '1'            # Kostenträger
        assert f[10] == '31.12.2026'  # Belegdatum TT.MM.JJJJ
        assert f[11] == '31.12.2026'  # Fälligkeitsdatum
        assert f[17] == 'E'           # Währung
        assert f[19] == 'D'           # Kontenart Debitor
        assert f[20] == '5'           # Suchname
        assert f[22] == 'Müller'      # Name
        assert f[40] == 'DE00'        # IBAN
        assert f[43] == 'Anna'        # Vorname
        assert f[47] == 'M1'          # Mandatsreferenz
        assert f[48] == '02.01.2025'  # Datum Mandatsreferenz
        assert f[59] == 'anna@example.org'  # Mailadresse
        assert f[70] == 'Max Vormund'       # abweichender Kontoinhaber

    def test_gesperrte_felder_52_bis_58_leer(self):
        f = ff.felder(_pos())
        assert all(f[i] == '' for i in range(52, 59))

    def test_betrag_immer_positiv(self):
        assert ff.felder(_pos(betrag=-7.5))[2] == '7,50'

    def test_kostentraeger_nur_mit_kostenstelle(self):
        f = ff.felder(_pos(kostenstelle=None, kostentraeger=1))
        assert f[7] == '' and f[8] == ''

    def test_lastschrift_leer_ohne_kennzeichen(self):
        assert ff.felder(_pos(lastschrifteinzug=None))[36] == ''
        assert ff.felder(_pos(lastschrifteinzug=1))[36] == '1'

    def test_lastschrift_aus_wird_als_null_geschrieben(self):
        # 0 ist ein echter Wert (hmd schaltet damit die Lastschrift ab), nicht „leer".
        assert ff.felder(_pos(lastschrifteinzug=0))[36] == '0'

    def test_land_fallback_de(self):
        assert ff.felder(_pos(land=None))[27] == 'DE'
        assert ff.felder(_pos(land='Deutschland'))[27] == 'DE'  # zu lang → Fallback

    def test_buchungstext_wird_bei_250_zeichen_gekappt(self):
        """Feld 12 fasst 250 Zeichen – eine längere Zeile wäre ungültig."""
        f = ff.felder(_pos(buchungstext='B' * 300))
        assert len(f[12]) == 250

    def test_buchungstext_kappt_hinten(self):
        """Gekappt wird der Name, nicht die Bezeichnung – deshalb steht er hinten."""
        text = 'Vereinsbeitrag 2026-Q4 ' + 'X' * 300
        assert ff.felder(_pos(buchungstext=text))[12].startswith('Vereinsbeitrag 2026-Q4 ')

    def test_normaler_buchungstext_bleibt_unangetastet(self):
        assert ff.felder(_pos(buchungstext='Vereinsbeitrag 2026-Q4 Müller, Anna'))[12] \
            == 'Vereinsbeitrag 2026-Q4 Müller, Anna'

    def test_separator_wird_entschaerft(self):
        # Ein Semikolon im Namen darf die Spaltenzahl nicht sprengen.
        assert ';' not in ff.felder(_pos(nachname='A;B'))[22]


class TestFormatterRender:
    def test_zeile_mindestens_29_felder(self):
        assert len(ff.render_zeile(_pos()).split(';')) >= 29

    def test_render_crlf_und_utf8(self):
        data = ff.render([_pos(nachname='Groß'), _pos(belegnummer='B2')])
        assert isinstance(data, bytes)
        text = data.decode('utf-8')
        assert text.count('\r\n') == 2          # je Satz ein CRLF
        assert 'Groß' in text

    def test_dateiname(self):
        assert ff.FBASC_DATEINAME == 'fbasc.hia'
        assert ff.dateiname(2026) == 'fbasc_2026.hia'
        assert ff.dateiname(None) == 'fbasc.hia'


class TestJeWirtschaftsjahr:
    """Die Fibu liest eine Datei nur in ein Wirtschaftsjahr ein – je Jahr eine Datei."""

    def test_ein_jahr_eine_datei(self):
        dateien = ff.render_je_wirtschaftsjahr([_pos(belegdatum='2026-03-01'),
                                                _pos(belegdatum='2026-12-31')])
        assert list(dateien) == ['fbasc_2026.hia']
        assert dateien['fbasc_2026.hia'].decode('utf-8').count('\r\n') == 2

    def test_jahreswechsel_trennt_nach_belegdatum(self):
        dateien = ff.render_je_wirtschaftsjahr([
            _pos(belegdatum='2026-01-02', belegnummer='B3'),
            _pos(belegdatum='2025-12-31', belegnummer='B1'),
            _pos(belegdatum='2026-01-05', belegnummer='B4'),
        ])
        assert list(dateien) == ['fbasc_2025.hia', 'fbasc_2026.hia']   # aufsteigend
        z2025 = dateien['fbasc_2025.hia'].decode('utf-8').strip().split('\r\n')
        z2026 = dateien['fbasc_2026.hia'].decode('utf-8').strip().split('\r\n')
        assert [z.split(';')[4] for z in z2025] == ['B1']
        # Reihenfolge innerhalb eines Jahres bleibt erhalten.
        assert [z.split(';')[4] for z in z2026] == ['B3', 'B4']

    def test_datetime_und_timestamp_strings_zaehlen_nach_ihrem_jahr(self):
        from datetime import datetime
        assert ff.wirtschaftsjahr(_pos(belegdatum=datetime(2025, 12, 31, 23, 0))) == 2025
        assert ff.wirtschaftsjahr(_pos(belegdatum='2027-01-01 00:30:00+00')) == 2027

    def test_ohne_belegdatum_faellt_auf_den_alten_namen_zurueck(self):
        dateien = ff.render_je_wirtschaftsjahr([_pos(belegdatum=None),
                                                _pos(belegdatum='2026-05-05')])
        assert list(dateien) == ['fbasc_2026.hia', 'fbasc.hia']

    def test_ohne_positionen_eine_leere_datei(self):
        assert ff.render_je_wirtschaftsjahr([]) == {'fbasc.hia': b''}


# ---------------------------------------------------------------------------
# Service-Fixtures
# ---------------------------------------------------------------------------

def _row(**kw):
    base = dict(
        quelle_typ='beitrag', quelle_id=1, periode='2026-Q4', betrag_soll=30.0,
        belegdatum='2026-06-21', mitglied_id=10, mitgliedsnummer=5, vorname='Anna',
        nachname='Müller', strasse='Weg 1', plz='12345', ort='Stadt', land='DE',
        iban='DE00', bic='XBIC', zahlungsart='lastschrift', kontoinhaber=None,
        email='anna@example.org',
        sepa_mandatsref='M1', sepa_mandatsdatum='2025-01-02',
        eintrittsdatum='2024-03-15',
        quelle_name='Vereinsbeitrag', zahler_typ='mitglied', gegenkonto='4000',
        steuerschluessel=None, abteilung_id=None, abteilung_kostenstelle=None,
        quelle_kostenstelle=None, quelle_kostentraeger=None,
        # Grund einer Gegenbuchung (Storno vs. gelöscht) – Standard: lebender Posten
        quelle_status='offen', quelle_deleted_at=None,
    )
    base.update(kw)
    return base


def _einst(**kw):
    base = dict(debitor_konto_basis=70000, default_gegenkonto='4999',
                default_steuerschluessel=None, verein_kostenstelle=12,
                default_kostentraeger=1, ul_aufwand_konto='4200',
                ul_kreditor_konto_basis=80000)
    base.update(kw)
    return FibuEinstellungen(**base)


def _ul_row(**kw):
    """Rohzeile einer bestätigten ÜL-Abrechnung, wie sie das Repository liefert
    (Betrag = Summe Stunden × Satz bereits in SQL berechnet, Belegdatum = bestaetigt_am)."""
    base = dict(
        quelle_typ='ul_abrechnung', quelle_id=1, periode='2026-01-01 – 2026-03-31',
        betrag_soll=315.0, belegdatum='2026-04-05 10:00:00+00',
        mitglied_id=20, mitgliedsnummer=7, vorname='Annett', nachname='Wagner',
        strasse='Turnweg 2', plz='01067', ort='Dresden', land='DE',
        iban='DE12', bic='YBIC', kontoinhaber=None, email='annett@example.org',
        quelle_name='Aerobic', abteilung_id=3, abteilung_kostenstelle=44,
        quelle_status='bestaetigt', quelle_deleted_at=None,
    )
    base.update(kw)
    return base


class _FibuExporteStub:
    def __init__(self, neu, gegen):
        self._neu, self._gegen = neu, gegen
        self.calls = []
        self.storno_calls = []
        self.un_export_calls = []
        self.exporte = {}          # id -> FibuExport (für get_export)
        self.latest_id = None      # is_latest()-Antwort
        self.storno_lauf = None    # find_storno_lauf()-Antwort

    def list_neue_positionen(self):
        return self._neu

    def list_gegenbuchungen(self):
        return self._gegen

    def get_positionen_fuer_export(self, export_id):
        return self._neu, self._gegen

    def create_export(self, **kw):
        self.calls.append(kw)
        return FibuExport(id=1, dateiname=kw['dateiname'],
                          anzahl_positionen=kw['anzahl_positionen'],
                          summe_cent=kw['summe_cent'])

    def get_export(self, export_id):
        if export_id in self.exporte:
            return self.exporte[export_id]
        raise KeyError(export_id)

    def is_latest(self, export_id):
        return export_id == self.latest_id

    def find_storno_lauf(self, original_id):
        return self.storno_lauf

    def un_export(self, export_id, *, benutzer):
        self.un_export_calls.append((export_id, benutzer))
        return 3

    def create_storno_lauf(self, **kw):
        self.storno_calls.append(kw)
        return FibuExport(id=99, dateiname=kw['dateiname'],
                          anzahl_positionen=kw['anzahl_positionen'],
                          summe_cent=kw['summe_cent'],
                          storno_von_export_id=kw['original_id'])


_VEREIN = {'name': 'TV Musterstadt', 'strasse': 'Hauptstr. 1',
           'plz_ort': '12345 Musterstadt', 'registrier_nr': 'VR 42'}


def _abrechnung(id=1, nachname='Wagner', **kw):
    """Bestätigte Abrechnung, wie sie der Beleg-Bau aus dem Repository zieht."""
    base = dict(id=id, mitglied_id=20, abteilung_id=3, zeitraum_von='2026-01-01',
                zeitraum_bis='2026-03-31', status='bestaetigt', verguetung_pro_stunde=15.0,
                mitglied_vorname='Annett', mitglied_nachname=nachname, mitglied_iban='DE12',
                abteilung_name='Aerobic')
    base.update(kw)
    return ULAbrechnung(**base)


class _UlAbrechnungenStub:
    """Fake von db.ul_abrechnungen für den Stundennachweis-Beleg."""

    def __init__(self, abrechnungen=None):
        self._abr = {a.id: a for a in (abrechnungen or [])}

    def get(self, id):
        return self._abr.get(id)

    def list_stunden(self, id):
        return [ULStunde(datum='2026-01-07', stunden=2.0, wochentag=3),
                ULStunde(datum='2026-01-14', stunden=2.0, wochentag=3)]


def _service(neu=None, gegen=None, einst=None, abrechnungen=None):
    stub = _FibuExporteStub(neu or [], gegen or [])
    db = SimpleNamespace(
        fibu_einstellungen=SimpleNamespace(get=lambda: einst or _einst()),
        fibu_exporte=stub,
        ul_abrechnungen=_UlAbrechnungenStub(abrechnungen),
        ul_saetze=SimpleNamespace(resolve=lambda *a, **k: None),
        get_mitglied=lambda mid: None,
        get_user_by_username=lambda name: None,
    )
    return FibuExportService(db, verein=_VEREIN), stub


def _zip_namen(inhalt: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(inhalt)) as zf:
        return zf.namelist()


def _hia_zeilen(datei) -> list[str]:
    """Buchungszeilen aller fbasc_<Jahr>.hia – egal ob flach oder im Zip geliefert."""
    if datei.ist_zip:
        with zipfile.ZipFile(io.BytesIO(datei.inhalt)) as zf:
            roh = b''.join(zf.read(n) for n in zf.namelist() if n.endswith('.hia'))
    else:
        roh = datei.inhalt
    return roh.decode('utf-8').strip().split('\r\n')


# ---------------------------------------------------------------------------
# Konten-Auflösung
# ---------------------------------------------------------------------------

class TestPersonenkonto:
    """Geteilte Konto-Formel – auch die Debitor-Spalte der Beitragsvorschau rechnet damit."""

    def test_basis_plus_nummer(self):
        assert personenkonto(70000, 5) == 70005

    def test_ohne_basis_oder_ohne_nummer_kein_konto(self):
        assert personenkonto(None, 5) is None
        assert personenkonto(70000, None) is None

    def test_basis_null_ist_eine_echte_basis(self):
        # 0 ist ein gültiger Offset und darf nicht wie "nicht konfiguriert" wirken.
        assert personenkonto(0, 5) == 5


class TestBuchungstext:
    """Der Buchungstext trägt den Namen der Person am Ende: Auf dem Kontoauszug
    der Fibu stand sonst nur die Bezeichnung, und wer gemeint ist, verriet erst
    das Personenkonto."""

    def test_name_steht_hinter_der_bezeichnung(self):
        svc, _ = _service(neu=[_row(vorname='Anna', nachname='Müller')])
        p = svc.vorschau()['forderungen'][0]
        assert p.buchungstext == 'Vereinsbeitrag 2026-Q4 Müller, Anna (B1)'

    def test_bezeichnung_bleibt_ohne_namen(self):
        """Die Bezeichnung trägt die Vorschau-Liste – dort steht der Name schon
        in einer eigenen Spalte."""
        svc, _ = _service(neu=[_row()])
        assert svc.vorschau()['forderungen'][0].bezeichnung == 'Vereinsbeitrag 2026-Q4'

    def test_ohne_vorname_nur_nachname(self):
        svc, _ = _service(neu=[_row(vorname=None, nachname='Müller')])
        assert svc.vorschau()['forderungen'][0].buchungstext == 'Vereinsbeitrag 2026-Q4 Müller (B1)'

    def test_ohne_namen_kein_doppeltes_leerzeichen(self):
        svc, _ = _service(neu=[_row(vorname=None, nachname=None)])
        assert svc.vorschau()['forderungen'][0].buchungstext == 'Vereinsbeitrag 2026-Q4 (B1)'

    def test_gegenbuchung_traegt_den_namen_ebenso(self):
        """Sonst ließe sich die Gegenbuchung im Kontoauszug nicht zuordnen."""
        svc, _ = _service(gegen=[_row(vorname='Anna', nachname='Müller',
                                      quelle_status='storniert')])
        assert svc.vorschau()['gegenbuchungen'][0].buchungstext \
            == 'Storno Vereinsbeitrag 2026-Q4 Müller, Anna (B1)'


class TestGegenbuchungsGrund:
    """Vorn im Buchungstext steht, warum gegengebucht wird. Storno und Löschen
    ergeben dieselbe Haben-Zeile, bedeuten aber Verschiedenes: Gelöschtes kommt
    beim nächsten Abrechnungslauf wieder, Storniertes nicht."""

    def test_stornierter_posten_meldet_storno(self):
        svc, _ = _service(gegen=[_row(quelle_status='storniert')])
        assert svc.vorschau()['gegenbuchungen'][0].buchungstext.startswith('Storno ')

    def test_geloeschter_posten_meldet_geloescht(self):
        svc, _ = _service(gegen=[_row(quelle_deleted_at='2026-07-01T10:00:00+00')])
        assert svc.vorschau()['gegenbuchungen'][0].buchungstext.startswith('Gelöscht ')

    def test_geloescht_schlaegt_storno(self):
        """Erst storniert, dann gelöscht: Das Löschen ist der jüngere Vorgang."""
        svc, _ = _service(gegen=[_row(quelle_status='storniert',
                                      quelle_deleted_at='2026-07-01T10:00:00+00')])
        assert svc.vorschau()['gegenbuchungen'][0].buchungstext.startswith('Gelöscht ')

    def test_forderung_bekommt_keinen_vermerk(self):
        svc, _ = _service(neu=[_row()])
        text = svc.vorschau()['forderungen'][0].buchungstext
        assert not text.startswith('Storno') and not text.startswith('Gelöscht')

    def test_ul_gegenbuchung_meldet_storno(self):
        """ÜL-Abrechnungen kennen kein 'storniert' – dort ist jeder Status außer
        'bestaetigt' der Grund."""
        svc, _ = _service(gegen=[_ul_row(quelle_status='offen')])
        assert svc.vorschau()['gegenbuchungen'][0].buchungstext.startswith('Storno ')

    def test_ul_honorar_traegt_den_uebungsleiter(self):
        svc, _ = _service(neu=[_ul_row(vorname='Annett', nachname='Wagner')])
        p = svc.vorschau()['forderungen'][0]
        assert p.buchungstext.endswith('Wagner, Annett')
        assert p.buchungstext.startswith('ÜL-Honorar Aerobic')

    def test_ul_honorar_buchungstext_enthaelt_zeitraum(self):
        # Der Kontoauszug soll ohne Blick in die Abrechnung zeigen, für welchen
        # Zeitraum gezahlt wird – auch bei der 0,00-€-Buchung ohne Vergütung.
        svc, _ = _service(neu=[_ul_row(quelle_name='Aerobic',
                                       periode='2026-01-01 – 2026-03-31',
                                       vorname='Annett', nachname='Wagner',
                                       betrag_soll=0.0, verguetungsart='ohne_verguetung')])
        p = svc.vorschau()['forderungen'][0]
        assert p.buchungstext == 'ÜL-Honorar Aerobic 2026-01-01 – 2026-03-31 Wagner, Annett'


class TestBelegnummer:
    """Feld 04 steht über die hmd im Lastschrifttext und ist zugleich der
    OPOS-Schlüssel: sprechend je Zeitraum/Datum, alte Läufe behalten B<id>/G<id>."""

    @pytest.mark.parametrize('zeitraum, erwartet', [
        ('2026-Q3', 'Beitrag-26Q3'), ('2026-H2', 'Beitrag-26H2'),
        ('2026-09', 'Beitrag-2609'), ('2026', 'Beitrag-26'),
    ])
    def test_beitrag_nach_zeitraum(self, zeitraum, erwartet):
        assert belegnummer(_row(quelle_id=7, periode=zeitraum)) == (erwartet, 'B7')

    def test_gebuehr_nach_belegdatum(self):
        assert belegnummer(_row(quelle_typ='gebuehr', quelle_id=9, periode=None,
                                belegdatum='2026-09-26')) == ('Gebuehr-260926', 'G9')

    def test_ohne_zeitraum_oder_datum_bleibt_die_kennung(self):
        assert belegnummer(_row(quelle_id=7, periode='irgendwas')) == ('B7', 'B7')
        assert belegnummer(_row(quelle_typ='gebuehr', quelle_id=9,
                                belegdatum=None)) == ('G9', 'G9')

    def test_lauf_vor_v124_behaelt_die_alte_nummer(self):
        """Sonst gliche die Gegenbuchung einer schon eingelesenen Forderung
        nichts mehr aus – und ein Re-Download lieferte eine andere Datei."""
        assert belegnummer(_row(quelle_id=7, belegnummer_schema='id')) == ('B7', 'B7')

    def test_kennung_in_feld_05_und_im_buchungstext(self):
        svc, _ = _service(neu=[_row(quelle_id=7)])
        p = svc.vorschau()['forderungen'][0]
        assert p.belegnummer2 == 'B7'
        assert p.buchungstext.endswith('(B7)')
        assert ff.felder(p)[5] == 'B7'

    def test_alte_nummer_ohne_zusaetze(self):
        svc, _ = _service(gegen=[_row(quelle_id=7, belegnummer_schema='id',
                                      quelle_status='storniert')])
        p = svc.vorschau()['gegenbuchungen'][0]
        assert p.belegnummer == 'B7' and p.belegnummer2 is None
        assert p.buchungstext == 'Storno Vereinsbeitrag 2026-Q4 Müller, Anna'

    def test_beitraege_eines_zeitraums_teilen_die_nummer(self):
        svc, _ = _service(neu=[_row(quelle_id=1), _row(quelle_id=2, quelle_name='Abteilung')])
        f = svc.vorschau()['forderungen']
        assert f[0].belegnummer == f[1].belegnummer == 'Beitrag-26Q4'
        assert (f[0].belegnummer2, f[1].belegnummer2) == ('B1', 'B2')

    def test_ul_honorar_bleibt_u_id(self):
        svc, _ = _service(neu=[_row(quelle_typ='ul_abrechnung', quelle_id=3,
                                    quelle_name='Aerobic')])
        assert svc.vorschau()['forderungen'][0].belegnummer == 'U3'


class TestAufloesung:
    def test_debitor_konto_basis_plus_nummer(self):
        svc, _ = _service(neu=[_row(mitgliedsnummer=5)])
        p = svc.vorschau()['forderungen'][0]
        assert p.konto == 70005

    def test_soll_haben_und_belegnummer(self):
        svc, _ = _service(neu=[_row(quelle_typ='beitrag', quelle_id=7)],
                          gegen=[_row(quelle_typ='gebuehr', quelle_id=9, gegenkonto='4100')])
        v = svc.vorschau()
        assert v['forderungen'][0].soll_haben == 'S'
        assert v['forderungen'][0].belegnummer == 'Beitrag-26Q4'
        assert v['gegenbuchungen'][0].soll_haben == 'H'
        assert v['gegenbuchungen'][0].belegnummer == 'Gebuehr-260621'

    def test_gegenkonto_fallback_auf_default(self):
        svc, _ = _service(neu=[_row(gegenkonto=None)])
        assert svc.vorschau()['forderungen'][0].gegenkonto == '4999'

    def test_kostenstelle_verein_default_ohne_abteilung(self):
        svc, _ = _service(neu=[_row(abteilung_id=None, abteilung_kostenstelle=None)])
        assert svc.vorschau()['forderungen'][0].kostenstelle == 12

    def test_kostenstelle_aus_abteilung(self):
        svc, _ = _service(neu=[_row(abteilung_id=3, abteilung_kostenstelle=44)])
        assert svc.vorschau()['forderungen'][0].kostenstelle == 44

    def test_kostenstelle_gebuehr_override_schlaegt_abteilung(self):
        svc, _ = _service(neu=[_row(quelle_typ='gebuehr', abteilung_id=3,
                                    abteilung_kostenstelle=44, quelle_kostenstelle=99)])
        assert svc.vorschau()['forderungen'][0].kostenstelle == 99

    def test_belegdatum_abrechnung_und_faelligkeit_plus_10(self):
        # Belegdatum = Abrechnungsdatum (hier created_at als Timestamp -> nur Datumsanteil),
        # Fälligkeit = Belegdatum + 10 Tage.
        svc, _ = _service(neu=[_row(belegdatum='2026-06-21 17:30:00.123+00')])
        p = svc.vorschau()['forderungen'][0]
        assert p.belegdatum == '2026-06-21'
        assert p.faelligkeitsdatum == '2026-07-01'

    def test_belegdatum_und_mandatsdatum_als_datetime_objekt(self):
        # Postgres liefert seit der TIMESTAMPTZ-/DATE-Umstellung (v51) datetime/date-Objekte
        # statt ISO-Strings. Diese müssen ebenso auf den reinen Datumsanteil normalisiert
        # werden (Regression: 'datetime.datetime' object is not subscriptable).
        from datetime import date, datetime, timezone
        svc, _ = _service(neu=[_row(
            belegdatum=datetime(2026, 6, 21, 17, 30, tzinfo=timezone.utc),
            sepa_mandatsdatum=date(2025, 1, 2),
        )])
        p = svc.vorschau()['forderungen'][0]
        assert p.belegdatum == '2026-06-21'
        assert p.faelligkeitsdatum == '2026-07-01'
        assert p.mandatsdatum == '2025-01-02'
        # Bis in die gerenderte FBASC-Zeile (Feld 48 = Mandatsdatum) durchformatiert.
        assert ff.render_zeile(p).split(';')[48] == '02.01.2025'

    def test_lastschrift_ohne_iban_leer(self):
        svc, _ = _service(neu=[_row(iban=None, sepa_mandatsref=None)])
        assert svc.vorschau()['forderungen'][0].lastschrifteinzug is None

    def test_mandatsref_gespeichert_hat_vorrang(self):
        svc, _ = _service(neu=[_row(sepa_mandatsref='ALT-9', sepa_mandatsdatum='2020-01-01')])
        p = svc.vorschau()['forderungen'][0]
        assert p.mandatsref == 'ALT-9' and p.mandatsdatum == '2020-01-01'

    def test_mandatsref_fallback_aus_mitgliedsnummer(self):
        # Neues Lastschrift-Mitglied ohne gespeichertes Mandat: Referenz = Mitgliedsnummer,
        # Datum = Eintrittsdatum, Lastschrift-Kennzeichen gesetzt (IBAN vorhanden).
        svc, _ = _service(neu=[_row(mitgliedsnummer=42, sepa_mandatsref=None,
                                    sepa_mandatsdatum=None, eintrittsdatum='2026-05-01')])
        p = svc.vorschau()['forderungen'][0]
        assert p.mandatsref == '42'
        assert p.mandatsdatum == '2026-05-01'
        assert p.lastschrifteinzug == 1

    def test_ueberweiser_ohne_lastschrift_und_ohne_mandatsfallback(self):
        # Überweiser mit IBAN: Feld 36 = 0 (hmd schaltet die Lastschrift ab, #213) und
        # keine aus der Mitgliedsnummer abgeleitete Mandatsreferenz.
        svc, _ = _service(neu=[_row(zahlungsart='ueberweisung', sepa_mandatsref=None,
                                    sepa_mandatsdatum=None)])
        p = svc.vorschau()['forderungen'][0]
        assert p.lastschrifteinzug == 0
        assert ff.render_zeile(p).split(';')[36] == '0'
        assert p.mandatsref is None
        assert p.mandatsdatum is None

    def test_ueberweiser_behaelt_echtes_gespeichertes_mandat(self):
        # Ein real gespeichertes Mandat bleibt erhalten, die Lastschrift ist aber aus.
        svc, _ = _service(neu=[_row(zahlungsart='sonstiges', sepa_mandatsref='ECHT-7')])
        p = svc.vorschau()['forderungen'][0]
        assert p.mandatsref == 'ECHT-7'
        assert p.lastschrifteinzug == 0

    def test_ohne_zahlungsart_bleibt_feld_36_leer(self):
        # Nicht gesetzte Zahlungsart: Die App weiß nichts Belastbares (der Dialog zeigt
        # sie als Lastschrift) → leer lassen, hmd ändert dann nichts.
        for leer in ('', None, '  '):
            svc, _ = _service(neu=[_row(zahlungsart=leer)])
            p = svc.vorschau()['forderungen'][0]
            assert p.lastschrifteinzug is None
            assert ff.render_zeile(p).split(';')[36] == ''

    def test_mailadresse_wird_uebernommen(self):
        svc, _ = _service(neu=[_row(email='kontakt@example.org')])
        assert svc.vorschau()['forderungen'][0].mailadresse == 'kontakt@example.org'

    def test_abw_kontoinhaber_nur_wenn_abweichend(self):
        # Kontoinhaber gleich Mitgliedsname -> kein abweichender Kontoinhaber (Feld 70 leer).
        svc, _ = _service(neu=[_row(vorname='Anna', nachname='Müller', kontoinhaber='Anna Müller')])
        assert svc.vorschau()['forderungen'][0].kontoinhaber is None
        # Abweichender Name -> wird übernommen.
        svc, _ = _service(neu=[_row(vorname='Anna', nachname='Müller', kontoinhaber='Max Vormund')])
        assert svc.vorschau()['forderungen'][0].kontoinhaber == 'Max Vormund'


# ---------------------------------------------------------------------------
# Anzahl offen (Badge-Hinweis)
# ---------------------------------------------------------------------------

class TestAnzahlOffen:
    def test_stimmt_mit_der_vorschau_ueberein(self):
        """Die Badge-Zahl ist die Anzahl Positionen der Vorschau: normale Posten
        einzeln, abteilungs-getragene als Soll/Haben-Paar, ÜL-Honorar einzeln."""
        svc, _ = _service(
            neu=[_row(quelle_id=1),
                 _row(quelle_id=2, zahler_typ='abteilung'),
                 _ul_row(quelle_id=3)],
            gegen=[_row(quelle_id=4, quelle_status='storniert')],
        )
        v = svc.vorschau()
        assert svc.anzahl_offen() == len(v['forderungen']) + len(v['gegenbuchungen']) == 5

    def test_leer_ohne_offene_posten(self):
        svc, _ = _service()
        assert svc.anzahl_offen() == 0


# ---------------------------------------------------------------------------
# Validierung
# ---------------------------------------------------------------------------

class TestValidierung:
    def test_fehlende_mitgliedsnummer(self):
        svc, _ = _service(neu=[_row(mitgliedsnummer=None)])
        fehler = svc.vorschau()['fehler']
        assert len(fehler) == 1 and 'Mitgliedsnummer' in fehler[0]['problem']

    def test_fehlendes_gegenkonto_ohne_default(self):
        svc, _ = _service(neu=[_row(gegenkonto=None)], einst=_einst(default_gegenkonto=None))
        fehler = svc.vorschau()['fehler']
        assert len(fehler) == 1 and 'Gegenkonto' in fehler[0]['problem']

    def test_fehlende_konto_basis(self):
        svc, _ = _service(neu=[_row()], einst=_einst(debitor_konto_basis=None))
        fehler = svc.vorschau()['fehler']
        assert 'Debitor-Konto-Basis' in fehler[0]['problem']

    def test_alles_konfiguriert_keine_fehler(self):
        svc, _ = _service(neu=[_row()])
        assert svc.vorschau()['fehler'] == []


# ---------------------------------------------------------------------------
# Abteilungs-getragene Beiträge (zahler_typ='abteilung') – Kostenstellen-Umbuchung
# ---------------------------------------------------------------------------

def _abt_row(**kw):
    base = dict(zahler_typ='abteilung', abteilung_id=3, abteilung_kostenstelle=20, betrag_soll=30.0)
    base.update(kw)
    return _row(**base)


class TestAbteilungUmbuchung:
    def test_einbuchung_und_gegenbuchung_als_paar(self):
        svc, _ = _service(neu=[_abt_row(quelle_id=1)])
        f = svc.vorschau()['forderungen']
        assert len(f) == 2
        ein, gegen = f
        # Einbuchung: Soll, Kostenstelle Verein (12), kein Lastschrifteinzug (kein Geld fließt).
        assert ein.soll_haben == 'S' and ein.kostenstelle == 12
        assert ein.lastschrifteinzug is None
        # Gegenbuchung: Haben, Kostenstelle Abteilung (20).
        assert gegen.soll_haben == 'H' and gegen.kostenstelle == 20
        assert gegen.lastschrifteinzug is None
        # Gleiches Erlöskonto/Debitor/Betrag/Belegnummer → ausgleichendes OPOS-Paar.
        assert ein.konto == gegen.konto == 70005
        assert ein.gegenkonto == gegen.gegenkonto == '4000'
        assert ein.betrag == gegen.betrag == 30.0
        assert ein.belegnummer == gegen.belegnummer == 'Beitrag-26Q4'

    def test_umbuchungspaar_eines_ueberweisers_ohne_feld_36(self):
        # Reine Kostenstellen-Umbuchung: auch für Überweiser keine 0 – die Zeilen
        # sagen nichts über den Einzug aus.
        svc, _ = _service(neu=[_abt_row(quelle_id=1, zahlungsart='ueberweisung')])
        assert [p.lastschrifteinzug for p in svc.vorschau()['forderungen']] == [None, None]

    def test_export_rendert_zwei_zeilen_mit_getauschter_kostenstelle(self):
        svc, stub = _service(neu=[_abt_row(quelle_id=1)])
        export, datei = svc.exportieren(erstellt_von='admin')
        zeilen = _hia_zeilen(datei)
        assert len(zeilen) == 2
        assert zeilen[0].split(';')[3] == 'S' and zeilen[0].split(';')[7] == '12'  # Einbuchung/Verein
        assert zeilen[1].split(';')[3] == 'H' and zeilen[1].split(';')[7] == '20'  # Gegenb./Abteilung
        # Netto fließt nichts; Quellzeile genau einmal gestempelt.
        assert stub.calls[0]['summe_cent'] == 0
        assert stub.calls[0]['anzahl_positionen'] == 2
        assert stub.calls[0]['neu_ids'] == {'beitrag': [1], 'gebuehr': [], 'ul_abrechnung': []}

    def test_storno_dreht_beide_zeilen_um(self):
        # Stornierter/gelöschter Abteilungs-Posten → Gegenbuchungs-Paar mit invertiertem S/H.
        svc, _ = _service(gegen=[_abt_row(quelle_id=1)])
        g = svc.vorschau()['gegenbuchungen']
        assert len(g) == 2
        ein, gegen = g
        assert ein.soll_haben == 'H' and ein.kostenstelle == 12
        assert gegen.soll_haben == 'S' and gegen.kostenstelle == 20

    def test_fehler_ohne_abteilungskostenstelle(self):
        svc, _ = _service(neu=[_abt_row(abteilung_kostenstelle=None)])
        fehler = svc.vorschau()['fehler']
        assert len(fehler) == 1 and 'Kostenstelle' in fehler[0]['problem']

    def test_fehler_ohne_abteilung(self):
        # Beitragsregel: weder eigene Abteilung noch über die Bedingung ableitbar.
        svc, _ = _service(neu=[_abt_row(abteilung_id=None, abteilung_kostenstelle=None)])
        fehler = svc.vorschau()['fehler']
        assert len(fehler) == 1 and 'weder die Regel' in fehler[0]['problem']

    def test_abteilung_aus_bedingung_abgeleitet_bucht_paar(self):
        # Vereinsbeitrag ohne eigene Abteilung: das Repository hat die tragende Abteilung aus
        # der Bedingung aufgelöst (abteilung_id/-kostenstelle gesetzt) → Paar wie gewohnt,
        # keine Fehler.
        svc, _ = _service(neu=[_abt_row(abteilung_id=7, abteilung_kostenstelle=20)])
        v = svc.vorschau()
        assert v['fehler'] == []
        ein, gegen = v['forderungen']
        assert ein.kostenstelle == 12 and gegen.kostenstelle == 20

    def test_fehler_bei_mehrdeutiger_abteilung(self):
        # Bedingung nennt mehrere Abteilungen → nicht eindeutig zuordenbar (Repository-Flag).
        svc, _ = _service(neu=[_abt_row(abteilung_id=None, abteilung_kostenstelle=None,
                                        abteilung_mehrdeutig=True)])
        fehler = svc.vorschau()['fehler']
        assert len(fehler) == 1 and 'mehrere' in fehler[0]['problem']

    def test_fehler_gebuehr_ohne_abteilung_nennt_gebuehr(self):
        # Gebühren haben keine Bedingung → eigene, gebührenspezifische Fehlermeldung.
        svc, _ = _service(neu=[_abt_row(quelle_typ='gebuehr', quelle_id=4,
                                        abteilung_id=None, abteilung_kostenstelle=None)])
        fehler = svc.vorschau()['fehler']
        assert len(fehler) == 1 and 'Gebühr' in fehler[0]['problem']

    def test_konto_fehler_nicht_doppelt_gemeldet(self):
        # Beide Positionen teilen denselben Konto-Fehler → darf nur einmal erscheinen.
        svc, _ = _service(neu=[_abt_row(mitgliedsnummer=None)])
        fehler = svc.vorschau()['fehler']
        assert len(fehler) == 1 and 'Mitgliedsnummer' in fehler[0]['problem']


# ---------------------------------------------------------------------------
# ÜL-Honorar (quelle_typ='ul_abrechnung') – Kreditor-Buchung (gegenläufig zum Debitor)
# ---------------------------------------------------------------------------

class TestUlHonorar:
    def test_kreditor_konto_gegenkonto_soll_haben(self):
        # Forderung = neue, bestätigte Abrechnung → Kreditor im HABEN, Aufwand als Gegenkonto.
        svc, _ = _service(neu=[_ul_row(quelle_id=1, mitgliedsnummer=7)])
        p = svc.vorschau()['forderungen'][0]
        assert p.konto == 80007            # Kreditor-Basis + Mitgliedsnummer
        assert p.gegenkonto == '4200'      # ÜL-Aufwandskonto (Soll-Sachkonto)
        assert p.soll_haben == 'H'
        assert p.kontenart == 'K'
        assert p.belegnummer == 'U1'

    def test_betrag_kostenstelle_aus_abteilung_und_kein_lastschrift(self):
        svc, _ = _service(neu=[_ul_row(betrag_soll=315.0, abteilung_kostenstelle=44)])
        p = svc.vorschau()['forderungen'][0]
        assert p.betrag == 315.0
        assert p.kostenstelle == 44        # aus der Abteilung übernommen
        assert p.kostentraeger == 1        # Default
        # Der Verein zahlt den ÜL per Überweisung → kein Lastschrifteinzug, kein Mandat.
        assert p.lastschrifteinzug is None
        assert p.mandatsref is None and p.mandatsdatum is None

    def test_belegdatum_aus_bestaetigung_und_faelligkeit_plus_10(self):
        svc, _ = _service(neu=[_ul_row(belegdatum='2026-04-05 10:00:00+00')])
        p = svc.vorschau()['forderungen'][0]
        assert p.belegdatum == '2026-04-05'
        assert p.faelligkeitsdatum == '2026-04-15'

    def test_bezeichnung_enthaelt_abteilung_und_zeitraum(self):
        svc, _ = _service(neu=[_ul_row(quelle_name='Aerobic', periode='2026-01-01 – 2026-03-31')])
        assert svc.vorschau()['forderungen'][0].bezeichnung == 'ÜL-Honorar Aerobic 2026-01-01 – 2026-03-31'

    def test_gegenbuchung_dreht_auf_soll(self):
        svc, _ = _service(gegen=[_ul_row(quelle_id=1)])
        g = svc.vorschau()['gegenbuchungen'][0]
        assert g.soll_haben == 'S' and g.kontenart == 'K'

    def test_gerenderte_zeile_hat_kontenart_K(self):
        svc, _ = _service(neu=[_ul_row()])
        p = svc.vorschau()['forderungen'][0]
        assert ff.render_zeile(p).split(';')[19] == 'K'

    def test_validierung_kreditor_basis_fehlt(self):
        svc, _ = _service(neu=[_ul_row()], einst=_einst(ul_kreditor_konto_basis=None))
        fehler = svc.vorschau()['fehler']
        assert len(fehler) == 1 and 'Kreditor-Konto-Basis' in fehler[0]['problem']

    def test_validierung_aufwandskonto_fehlt(self):
        svc, _ = _service(neu=[_ul_row()], einst=_einst(ul_aufwand_konto=None))
        fehler = svc.vorschau()['fehler']
        assert len(fehler) == 1 and 'Aufwandskonto' in fehler[0]['problem']

    def test_validierung_betrag_null(self):
        svc, _ = _service(neu=[_ul_row(betrag_soll=0.0)])
        fehler = svc.vorschau()['fehler']
        assert len(fehler) == 1 and 'kein Honorar' in fehler[0]['problem']

    def test_ohne_verguetung_0_euro_ist_kein_fehler(self):
        # Reiner Stundennachweis (verguetungsart='ohne_verguetung'): 0,00 € ist hier
        # gewollt, nicht die Fehlermeldung eines fehlenden Satzes.
        svc, _ = _service(neu=[_ul_row(betrag_soll=0.0, verguetungsart='ohne_verguetung')])
        v = svc.vorschau()
        assert v['fehler'] == []
        p = v['forderungen'][0]
        assert p.betrag == 0.0
        assert p.dokument  # Aufstellung hängt trotzdem dran

    def test_validierung_fehlende_mitgliedsnummer(self):
        svc, _ = _service(neu=[_ul_row(mitgliedsnummer=None)])
        fehler = svc.vorschau()['fehler']
        assert len(fehler) == 1 and 'Mitgliedsnummer' in fehler[0]['problem']

    def test_alles_konfiguriert_keine_fehler(self):
        svc, _ = _service(neu=[_ul_row()])
        assert svc.vorschau()['fehler'] == []

    def test_export_stempelt_ul_ids_und_summe_negativ(self):
        svc, stub = _service(neu=[_ul_row(quelle_id=1, betrag_soll=315.0)],
                             abrechnungen=[_abrechnung(id=1)])
        export, datei = svc.exportieren(erstellt_von='admin')
        kw = stub.calls[0]
        assert kw['neu_ids'] == {'beitrag': [], 'gebuehr': [], 'ul_abrechnung': [1]}
        assert kw['anzahl_positionen'] == 1
        # Haben-Buchung → Netto-Summe negativ.
        assert kw['summe_cent'] == -31500
        assert _hia_zeilen(datei)[0].split(';')[3] == 'H'


# ---------------------------------------------------------------------------
# Export-Lauf
# ---------------------------------------------------------------------------

class TestExportieren:
    def test_partitioniert_neu_und_storno_ids(self):
        svc, stub = _service(
            neu=[_row(quelle_typ='beitrag', quelle_id=1),
                 _row(quelle_typ='gebuehr', quelle_id=2, gegenkonto='4100')],
            gegen=[_row(quelle_typ='beitrag', quelle_id=3)],
        )
        export, datei = svc.exportieren(erstellt_von='admin')
        assert datei.inhalt and datei.name.endswith('.hia')
        kw = stub.calls[0]
        assert kw['neu_ids'] == {'beitrag': [1], 'gebuehr': [2], 'ul_abrechnung': []}
        assert kw['storno_ids'] == {'beitrag': [3], 'gebuehr': [], 'ul_abrechnung': []}
        assert kw['anzahl_positionen'] == 3

    def test_summe_cent_netto(self):
        svc, stub = _service(
            neu=[_row(quelle_id=1, betrag_soll=30.0)],
            gegen=[_row(quelle_id=2, betrag_soll=10.0)],
        )
        svc.exportieren(erstellt_von='admin')
        assert stub.calls[0]['summe_cent'] == 3000 - 1000

    def test_abbruch_bei_validierungsfehler(self):
        svc, stub = _service(neu=[_row(mitgliedsnummer=None)])
        with pytest.raises(FibuExportFehler):
            svc.exportieren(erstellt_von='admin')
        assert stub.calls == []  # kein Lauf angelegt

    def test_abbruch_wenn_nichts_zu_exportieren(self):
        svc, _ = _service(neu=[], gegen=[])
        with pytest.raises(ValueError):
            svc.exportieren(erstellt_von='admin')


# ---------------------------------------------------------------------------
# Lauf-Storno: Un-Export (Rücknahme) und Gegenbuchungs-Lauf
# ---------------------------------------------------------------------------

class TestZuruecknehmen:
    def test_un_export_des_juengsten_laufs(self):
        svc, stub = _service(neu=[_row()])
        stub.exporte = {5: FibuExport(id=5)}
        stub.latest_id = 5
        result = svc.zuruecknehmen(5, benutzer='admin')
        assert result == {'zurueckgenommen': 5, 'positionen_wieder_offen': 3}
        assert stub.un_export_calls == [(5, 'admin')]

    def test_nicht_juengster_lauf_abgelehnt(self):
        svc, stub = _service(neu=[_row()])
        stub.exporte = {5: FibuExport(id=5)}
        stub.latest_id = 7  # 5 ist nicht der jüngste
        with pytest.raises(ValueError):
            svc.zuruecknehmen(5, benutzer='admin')
        assert stub.un_export_calls == []

    def test_unbekannter_lauf(self):
        svc, stub = _service(neu=[_row()])
        with pytest.raises(KeyError):
            svc.zuruecknehmen(123, benutzer='admin')


class TestGegenbuchungsLauf:
    def test_storno_tauscht_soll_haben_und_summe(self):
        # Original: eine Forderung (S) über 30 € → Gegenbuchung (H), Netto-Summe negativ.
        svc, stub = _service(neu=[_row(quelle_typ='beitrag', quelle_id=1, betrag_soll=30.0)])
        stub.exporte = {5: FibuExport(id=5)}
        export, datei = svc.stornieren(5, benutzer='admin')
        assert export.storno_von_export_id == 5
        assert stub.storno_calls[0]['original_id'] == 5
        assert stub.storno_calls[0]['summe_cent'] == -3000
        # Erste Buchungszeile muss Haben sein (Feld 03), Original war Soll.
        assert _hia_zeilen(datei)[0].split(';')[3] == 'H'

    def test_storno_lauf_vermerkt_storno_im_buchungstext(self):
        """Hier ist die Sollstellung selbst unverändert offen – storniert wird der
        ganze Lauf. Der Vermerk kann also nicht aus der Zeile stammen."""
        svc, stub = _service(neu=[_row(quelle_status='offen', quelle_deleted_at=None)])
        stub.exporte = {5: FibuExport(id=5)}
        _, datei = svc.stornieren(5, benutzer='admin')
        assert _hia_zeilen(datei)[0].split(';')[12].startswith('Storno ')

    def test_re_download_storno_lauf_rekonstruiert_aus_original(self):
        svc, stub = _service(neu=[_row(quelle_typ='beitrag', quelle_id=1)])
        stub.exporte = {99: FibuExport(id=99, storno_von_export_id=5)}
        datei = svc.re_download(99)
        assert _hia_zeilen(datei)[0].split(';')[3] == 'H'

    def test_doppel_storno_abgelehnt(self):
        svc, stub = _service(neu=[_row()])
        stub.exporte = {5: FibuExport(id=5)}
        stub.storno_lauf = FibuExport(id=99, storno_von_export_id=5)  # schon storniert
        with pytest.raises(ValueError):
            svc.stornieren(5, benutzer='admin')
        assert stub.storno_calls == []

    def test_storno_eines_storno_laufs_abgelehnt(self):
        svc, stub = _service(neu=[_row()])
        stub.exporte = {9: FibuExport(id=9, storno_von_export_id=5)}  # selbst ein Storno-Lauf
        with pytest.raises(ValueError):
            svc.stornieren(9, benutzer='admin')

    def test_storno_ohne_positionen_abgelehnt(self):
        svc, stub = _service(neu=[], gegen=[])
        stub.exporte = {5: FibuExport(id=5)}
        with pytest.raises(ValueError):
            svc.stornieren(5, benutzer='admin')


# ---------------------------------------------------------------------------
# Beleg-Beilage (ÜL-Stundennachweis)
# ---------------------------------------------------------------------------

class TestBelegDateiname:
    """Der Name verbindet Buchung und Datei: Feld 39 nennt ihn, im Zip liegt er."""

    def test_beginnt_mit_der_belegnummer(self):
        assert beleg_dateiname(12, 'Wagner') == 'U12-Stundennachweis-Wagner.pdf'

    def test_umlaute_bleiben_erhalten(self):
        # Die fbasc.hia ist UTF-8 und Zip-Einträge tragen ihr eigenes UTF-8-Flag –
        # der Name muss also nicht entstellt werden.
        assert beleg_dateiname(3, 'Süß-Meier') == 'U3-Stundennachweis-Süß-Meier.pdf'

    def test_ohne_nachname_bleibt_die_belegnummer(self):
        assert beleg_dateiname(7, None) == 'U7-Stundennachweis.pdf'

    def test_sonderzeichen_sprengen_weder_zip_noch_feld(self):
        """';' ist das Feldtrennzeichen, '/' machte im Zip einen Ordner auf."""
        assert beleg_dateiname(9, 'A;B/C') == 'U9-Stundennachweis-A-B-C.pdf'


class TestBelegBeilage:
    def test_ul_lauf_kommt_als_zip_mit_stundennachweis(self):
        svc, _ = _service(neu=[_ul_row(quelle_id=4, nachname='Wagner')],
                          abrechnungen=[_abrechnung(id=4)])
        _, datei = svc.exportieren(erstellt_von='admin')
        assert datei.ist_zip and datei.name.endswith('.zip')
        assert _zip_namen(datei.inhalt) == ['fbasc_2026.hia', 'U4-Stundennachweis-Wagner.pdf']

    def test_beigelegter_beleg_ist_ein_pdf(self):
        svc, _ = _service(neu=[_ul_row(quelle_id=4)], abrechnungen=[_abrechnung(id=4)])
        _, datei = svc.exportieren(erstellt_von='admin')
        with zipfile.ZipFile(io.BytesIO(datei.inhalt)) as zf:
            pdf = zf.read('U4-Stundennachweis-Wagner.pdf')
        assert pdf[:4] == b'%PDF' and len(pdf) > 1000

    def test_feld_39_nennt_die_beiliegende_datei(self):
        svc, _ = _service(neu=[_ul_row(quelle_id=4)], abrechnungen=[_abrechnung(id=4)])
        _, datei = svc.exportieren(erstellt_von='admin')
        assert _hia_zeilen(datei)[0].split(';')[39] == 'U4-Stundennachweis-Wagner.pdf'

    def test_umlaut_im_namen_kommt_in_datei_und_feld_39_gleich_an(self):
        """Beide Seiten sind UTF-8; entscheidend ist, dass Zip-Eintrag und Feld 39
        denselben Namen tragen – sonst findet die Fibu den Beleg nicht."""
        svc, _ = _service(neu=[_ul_row(quelle_id=4, nachname='Süß')],
                          abrechnungen=[_abrechnung(id=4, nachname='Süß')])
        _, datei = svc.exportieren(erstellt_von='admin')
        assert _zip_namen(datei.inhalt)[1] == 'U4-Stundennachweis-Süß.pdf'
        assert _hia_zeilen(datei)[0].split(';')[39] == 'U4-Stundennachweis-Süß.pdf'

    def test_lauf_ohne_ul_bleibt_eine_flache_datei(self):
        """Beiträge und Gebühren haben nichts anzuhängen – kein Zip um nichts herum.
        Die Datei heißt nach ihrem Wirtschaftsjahr."""
        svc, stub = _service(neu=[_row()])
        _, datei = svc.exportieren(erstellt_von='admin')
        assert not datei.ist_zip and datei.name == 'fbasc_2026.hia'
        assert stub.calls[0]['dateiname'] == 'fbasc_2026.hia'
        assert _hia_zeilen(datei)[0].split(';')[39] == ''

    def test_lauf_ueber_den_jahreswechsel_kommt_als_zip_je_jahr(self):
        svc, stub = _service(neu=[_row(quelle_id=1, belegdatum='2025-12-30'),
                                  _row(quelle_id=2, belegdatum='2026-01-02')])
        _, datei = svc.exportieren(erstellt_von='admin')
        assert datei.ist_zip and datei.name.startswith('fbasc_') and datei.name.endswith('.zip')
        assert _zip_namen(datei.inhalt) == ['fbasc_2025.hia', 'fbasc_2026.hia']
        assert stub.calls[0]['dateiname'] == datei.name

    def test_ul_belege_neben_mehreren_jahresdateien(self):
        svc, _ = _service(neu=[_row(quelle_id=1, belegdatum='2025-12-30'),
                               _ul_row(quelle_id=4)],
                          abrechnungen=[_abrechnung(id=4)])
        _, datei = svc.exportieren(erstellt_von='admin')
        assert _zip_namen(datei.inhalt) == ['fbasc_2025.hia', 'fbasc_2026.hia',
                                            'U4-Stundennachweis-Wagner.pdf']

    def test_dateiname_des_laufs_steht_im_header(self):
        svc, stub = _service(neu=[_ul_row(quelle_id=4)], abrechnungen=[_abrechnung(id=4)])
        _, datei = svc.exportieren(erstellt_von='admin')
        assert stub.calls[0]['dateiname'] == datei.name

    def test_fehlender_beleg_leert_feld_39_statt_ins_leere_zu_zeigen(self):
        """Ohne Abrechnung (z. B. weggeräumt) gibt es kein PDF – dann darf die Buchung
        auch keins nennen, sonst sucht die Fibu eine Datei, die nicht existiert."""
        svc, _ = _service(neu=[_ul_row(quelle_id=4)], abrechnungen=[])
        _, datei = svc.exportieren(erstellt_von='admin')
        assert not datei.ist_zip
        assert _hia_zeilen(datei)[0].split(';')[39] == ''

    def test_nur_der_fehlende_beleg_faellt_weg(self):
        svc, _ = _service(neu=[_ul_row(quelle_id=4), _ul_row(quelle_id=5, nachname='Kern')],
                          abrechnungen=[_abrechnung(id=4)])
        _, datei = svc.exportieren(erstellt_von='admin')
        assert _zip_namen(datei.inhalt) == ['fbasc_2026.hia', 'U4-Stundennachweis-Wagner.pdf']
        felder = [z.split(';') for z in _hia_zeilen(datei)]
        assert felder[0][39] == 'U4-Stundennachweis-Wagner.pdf'
        assert felder[1][39] == ''

    def test_gegenbuchung_bekommt_den_beleg_ebenso(self):
        """Auch die Rücknahme eines Honorars gehört belegt."""
        svc, _ = _service(gegen=[_ul_row(quelle_id=4, quelle_status='abgelehnt')],
                          abrechnungen=[_abrechnung(id=4, status='abgelehnt')])
        _, datei = svc.exportieren(erstellt_von='admin')
        assert 'U4-Stundennachweis-Wagner.pdf' in _zip_namen(datei.inhalt)

    def test_storno_lauf_legt_den_beleg_erneut_bei(self):
        svc, stub = _service(neu=[_ul_row(quelle_id=4)], abrechnungen=[_abrechnung(id=4)])
        stub.exporte = {5: FibuExport(id=5)}
        _, datei = svc.stornieren(5, benutzer='admin')
        assert datei.name.startswith('fbasc_storno_') and datei.ist_zip
        assert 'U4-Stundennachweis-Wagner.pdf' in _zip_namen(datei.inhalt)

    def test_re_download_eines_alten_laufs_wird_zum_zip(self):
        """Läufe von vor der Beleg-Beilage stehen als „.hia" im Header – die Endung
        entscheidet sich beim Rendern neu, sonst hieße ein Zip `.hia`."""
        svc, stub = _service(neu=[_ul_row(quelle_id=4)], abrechnungen=[_abrechnung(id=4)])
        stub.exporte = {7: FibuExport(id=7, dateiname='fbasc_2026-05-01.hia')}
        datei = svc.re_download(7)
        assert datei.name == 'fbasc_2026-05-01.zip'
        assert 'U4-Stundennachweis-Wagner.pdf' in _zip_namen(datei.inhalt)

    def test_ein_beleg_je_abrechnung_auch_bei_mehreren_zeilen(self):
        svc, stub = _service(neu=[_ul_row(quelle_id=4)], abrechnungen=[_abrechnung(id=4)])
        stub.exporte = {5: FibuExport(id=5)}
        # Storno-Lauf rendert Forderung + Gegenbuchung derselben Quelle.
        stub._gegen = [_ul_row(quelle_id=4, quelle_status='abgelehnt')]
        _, datei = svc.stornieren(5, benutzer='admin')
        assert _zip_namen(datei.inhalt).count('U4-Stundennachweis-Wagner.pdf') == 1

    def test_vorschau_erzeugt_keine_belege(self):
        """Die Vorschau läuft bei jedem Seitenaufruf – sie darf keine PDFs bauen."""
        svc, _ = _service(neu=[_ul_row(quelle_id=4)], abrechnungen=[_abrechnung(id=4)])
        gerufen = []
        svc._ul_beleg = lambda quelle_id: gerufen.append(quelle_id)
        svc.vorschau()
        assert gerufen == []
