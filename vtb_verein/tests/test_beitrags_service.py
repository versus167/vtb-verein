"""
Tests für die anteilige Beitragsberechnung (BeitragsService).

Fachregel (vom Anwender bestätigt):
- Monatsweise Abrechnung: jeder Kalendermonat im Turnus, in dem das Mitglied
  mindestens einen Tag aktiv war, zählt als voller `betrag_pro_monat`.
- Angefangener Monat zählt voll, der Austrittsmonat zählt mit.
"""
from datetime import date
from types import SimpleNamespace

from app.models.beitrag import Beitragsregel
from app.services.beitrags_service import (
    BeitragsService,
    VorschauPosition,
    zeitraum_monate,
    zeitraum_label,
    faelligkeitsdatum,
    parse_datum,
    aktive_monate_menge,
    funktions_monats_restriktion,
    aufhol_quartale,
    betroffene_mitglieder_sql,
    perioden_im_quartal,
    quartal_start,
    quartal_verschieben,
    RUECKGRIFF_MINIMUM,
    _letzter_tag,
)

# Q4/2026 als durchgängiger Beispiel-Zeitraum: Okt, Nov, Dez 2026
Q4 = [(2026, 10), (2026, 11), (2026, 12)]


class TestZeitraumMonate:
    def test_quartal_q4(self):
        assert zeitraum_monate('quartal', date(2026, 10, 1)) == Q4
        # Stichtag irgendwo im Quartal liefert dieselben Monate
        assert zeitraum_monate('quartal', date(2026, 11, 23)) == Q4

    def test_quartal_q1(self):
        assert zeitraum_monate('quartal', date(2026, 2, 15)) == [(2026, 1), (2026, 2), (2026, 3)]

    def test_monat(self):
        assert zeitraum_monate('monat', date(2026, 7, 9)) == [(2026, 7)]

    def test_halbjahr(self):
        assert zeitraum_monate('halbjahr', date(2026, 3, 1)) == [(2026, m) for m in range(1, 7)]
        assert zeitraum_monate('halbjahr', date(2026, 9, 1)) == [(2026, m) for m in range(7, 13)]

    def test_jahr(self):
        assert zeitraum_monate('jahr', date(2026, 5, 5)) == [(2026, m) for m in range(1, 13)]

    def test_anzahl_passt_zum_einzug_faktor(self):
        # Voller Zeitraum = Faktor aus betrag_pro_einzug (monat=1, quartal=3, …)
        assert len(zeitraum_monate('monat', date(2026, 1, 1))) == 1
        assert len(zeitraum_monate('quartal', date(2026, 1, 1))) == 3
        assert len(zeitraum_monate('halbjahr', date(2026, 1, 1))) == 6
        assert len(zeitraum_monate('jahr', date(2026, 1, 1))) == 12


class TestParseDatum:
    def test_iso(self):
        assert parse_datum('2026-11-15') == date(2026, 11, 15)

    def test_mit_zeitanteil(self):
        assert parse_datum('2026-11-15T08:30:00') == date(2026, 11, 15)

    def test_leer_und_none(self):
        assert parse_datum('') is None
        assert parse_datum(None) is None

    def test_ungueltig(self):
        assert parse_datum('unbekannt') is None
        assert parse_datum('2026-13-40') is None


class TestLetzterTag:
    def test_normal(self):
        assert _letzter_tag(2026, 11) == date(2026, 11, 30)

    def test_dezember(self):
        assert _letzter_tag(2026, 12) == date(2026, 12, 31)

    def test_februar_schaltjahr(self):
        assert _letzter_tag(2024, 2) == date(2024, 2, 29)
        assert _letzter_tag(2026, 2) == date(2026, 2, 28)


class TestAktiveMonateMenge:
    def _anzahl(self, von, bis):
        return len(aktive_monate_menge(Q4, von, bis))

    def test_durchgehend_aktiv(self):
        # Eintritt lange vorher, kein Austritt → voller Zeitraum (3 Monate)
        assert aktive_monate_menge(Q4, date(2020, 1, 1), None) == set(Q4)
        # Komplett offenes Intervall
        assert aktive_monate_menge(Q4, None, None) == set(Q4)

    def test_eintritt_mitten_im_quartal(self):
        # Eintritt 15.11. → Nov + Dez = 2 (angefangener Monat zählt)
        assert aktive_monate_menge(Q4, date(2026, 11, 15), None) == {(2026, 11), (2026, 12)}
        assert self._anzahl(date(2026, 11, 15), None) == 2

    def test_austritt_mitten_im_quartal(self):
        # Austritt 10.11. → Okt + Nov = 2 (Austrittsmonat zählt mit)
        assert aktive_monate_menge(Q4, None, date(2026, 11, 10)) == {(2026, 10), (2026, 11)}
        assert self._anzahl(None, date(2026, 11, 10)) == 2

    def test_ein_und_austritt_im_selben_quartal(self):
        # 20.10. – 05.11. → Okt + Nov = 2
        assert self._anzahl(date(2026, 10, 20), date(2026, 11, 5)) == 2

    def test_nur_ein_monat(self):
        # Eintritt 01.12., kein Austritt → nur Dez
        assert aktive_monate_menge(Q4, date(2026, 12, 1), None) == {(2026, 12)}
        # Eintritt am letzten Tag des Monats → Monat zählt trotzdem voll
        assert aktive_monate_menge(Q4, date(2026, 12, 31), None) == {(2026, 12)}

    def test_eintritt_nach_zeitraum(self):
        # Eintritt erst im Folgejahr → keine Monate
        assert self._anzahl(date(2027, 1, 5), None) == 0

    def test_austritt_vor_zeitraum(self):
        # Austritt vor Quartalsbeginn → keine Monate
        assert self._anzahl(None, date(2026, 9, 30)) == 0

    def test_austritt_am_monatsersten_zaehlt(self):
        # bis = 01.11. → Austrittsmonat November zählt → Okt + Nov
        assert aktive_monate_menge(Q4, None, date(2026, 11, 1)) == {(2026, 10), (2026, 11)}

    def test_betrag_ist_vielfaches_des_monatsbeitrags(self):
        # betrag_pro_monat × Monate – keine krummen Cent-Beträge
        betrag_pro_monat = 12.50
        anzahl = self._anzahl(date(2026, 11, 15), None)   # 2 Monate
        assert round(betrag_pro_monat * anzahl, 2) == 25.00


class TestVorschauAnteilig:
    """Orchestrierung von vorschau() mit anteiliger Berechnung (Fake-DB)."""

    def _service(self, regel, rows):
        db = SimpleNamespace(
            beitragsregeln=SimpleNamespace(list_aktive=lambda s: [regel]),
            sollstellungen=SimpleNamespace(exists=lambda mid, rid, z: False),
        )
        svc = BeitragsService(db)
        # DB-abhängige Helfer durch die vorbereiteten Daten ersetzen.
        svc._betroffene_mitglieder = lambda r, s, ps, pe, mid=None: rows
        svc._mitglied_abteilungen = lambda ids: {}
        return svc

    def test_anteilige_betraege_pro_mitglied(self):
        regel = Beitragsregel(id=1, name='Verein', abteilung_id=None,
                              betrag_pro_monat=10.0, einzug_turnus='quartal')
        rows = [
            # durchgehend aktiv → 3 Monate → 30 €
            {'id': 1, 'vorname': 'A', 'nachname': 'Voll', 'iban': None,
             'aktiv_von': '2020-01-01', 'aktiv_bis': None},
            # Eintritt 15.11. → Nov+Dez → 20 €
            {'id': 2, 'vorname': 'B', 'nachname': 'Neu', 'iban': None,
             'aktiv_von': '2026-11-15', 'aktiv_bis': None},
            # Austritt 10.11. → Okt+Nov → 20 €
            {'id': 3, 'vorname': 'C', 'nachname': 'Weg', 'iban': None,
             'aktiv_von': '2019-01-01', 'aktiv_bis': '2026-11-10'},
            # Eintritt erst 2027 → 0 Monate → keine Position
            {'id': 4, 'vorname': 'D', 'nachname': 'Spaeter', 'iban': None,
             'aktiv_von': '2027-01-05', 'aktiv_bis': None},
        ]
        positionen = self._service(regel, rows).vorschau('2026-10-01')

        by_id = {p.mitglied_id: p for p in positionen}
        assert set(by_id) == {1, 2, 3}            # Mitglied 4 fällt raus
        assert (by_id[1].betrag, by_id[1].anzahl_monate) == (30.0, 3)
        assert (by_id[2].betrag, by_id[2].anzahl_monate) == (20.0, 2)
        assert (by_id[3].betrag, by_id[3].anzahl_monate) == (20.0, 2)
        assert all(p.monate_im_zeitraum == 3 for p in positionen)
        assert by_id[2].zeitraum == '2026-Q4'

    def test_mitgliedsnummer_wandert_in_die_position(self):
        # Grundlage der Debitor-Spalte in der Abrechnungs-Vorschau (Fibu-Basis +
        # Mitgliedsnummer). Ohne Nummer bleibt das Feld None – kein Konto, keine Anzeige.
        regel = Beitragsregel(id=1, name='Verein', abteilung_id=None,
                              betrag_pro_monat=10.0, einzug_turnus='quartal')
        rows = [
            {'id': 1, 'mitgliedsnummer': 4711, 'vorname': 'A', 'nachname': 'Mit', 'iban': None,
             'aktiv_von': '2020-01-01', 'aktiv_bis': None},
            {'id': 2, 'mitgliedsnummer': None, 'vorname': 'B', 'nachname': 'Ohne', 'iban': None,
             'aktiv_von': '2020-01-01', 'aktiv_bis': None},
        ]
        by_id = {p.mitglied_id: p for p in self._service(regel, rows).vorschau('2026-10-01')}
        assert by_id[1].mitglied_nummer == 4711
        assert by_id[2].mitglied_nummer is None

    def test_vereinsaustritt_deckelt_abteilungsbeitrag(self):
        # Ticket #18 Nachtrag: Austritt aus dem Verein (30.06.) beendet implizit
        # die Abteilungsmitgliedschaft – auch wenn dort kein bis-Datum steht.
        regel = Beitragsregel(id=9, name='Abt', abteilung_id=5,
                              betrag_pro_monat=11.0, einzug_turnus='quartal')
        rows = [
            {'id': 1, 'vorname': 'Ben', 'nachname': 'M', 'iban': None,
             'aktiv_von': '2014-11-01', 'aktiv_bis': None,
             'verein_bis': '2026-06-30'},
        ]
        # Q3 (Jul–Sep): nach dem Vereinsaustritt → keine Position mehr
        assert self._service(regel, rows).vorschau('2026-07-01') == []
        # Q2 (Apr–Jun): noch voll aktiv → 3 Monate
        positionen = self._service(regel, rows).vorschau('2026-04-01')
        assert len(positionen) == 1
        assert (positionen[0].anzahl_monate, positionen[0].betrag) == (3, 33.0)

    def test_vereinsaustritt_im_quartal_zaehlt_anteilig(self):
        # Austritt 10.08. → Austrittsmonat zählt mit: Jul+Aug = 2 Monate
        regel = Beitragsregel(id=9, name='Abt', abteilung_id=5,
                              betrag_pro_monat=11.0, einzug_turnus='quartal')
        rows = [
            {'id': 1, 'vorname': 'Ben', 'nachname': 'M', 'iban': None,
             'aktiv_von': '2014-11-01', 'aktiv_bis': None,
             'verein_bis': '2026-08-10'},
        ]
        positionen = self._service(regel, rows).vorschau('2026-07-01')
        assert (positionen[0].anzahl_monate, positionen[0].betrag) == (2, 22.0)

    def test_frueheres_abteilungsende_hat_vorrang(self):
        # bis (31.07.) liegt vor dem Vereinsaustritt (30.09.) → bis gewinnt: Jul = 1 Monat
        regel = Beitragsregel(id=9, name='Abt', abteilung_id=5,
                              betrag_pro_monat=11.0, einzug_turnus='quartal')
        rows = [
            {'id': 1, 'vorname': 'Ben', 'nachname': 'M', 'iban': None,
             'aktiv_von': '2014-11-01', 'aktiv_bis': '2026-07-31',
             'verein_bis': '2026-09-30'},
        ]
        positionen = self._service(regel, rows).vorschau('2026-07-01')
        assert (positionen[0].anzahl_monate, positionen[0].betrag) == (1, 11.0)

    def test_mehrere_intervalle_werden_vereinigt(self):
        # Zwei Mitgliedschafts-Zeilen desselben Mitglieds: Monate vereinigen,
        # nicht summieren. Okt (aus Zeile 1) + Dez (aus Zeile 2) = 2 Monate.
        regel = Beitragsregel(id=7, name='Abt', abteilung_id=5,
                              betrag_pro_monat=10.0, einzug_turnus='quartal')
        rows = [
            {'id': 1, 'vorname': 'A', 'nachname': 'X', 'iban': None,
             'aktiv_von': '2026-10-01', 'aktiv_bis': '2026-10-31'},
            {'id': 1, 'vorname': 'A', 'nachname': 'X', 'iban': None,
             'aktiv_von': '2026-12-01', 'aktiv_bis': '2026-12-31'},
        ]
        positionen = self._service(regel, rows).vorschau('2026-10-01')
        assert len(positionen) == 1
        assert positionen[0].anzahl_monate == 2
        assert positionen[0].betrag == 20.0


class TestFunktionsMonatsRestriktion:
    """Reine Berechnung der Einschluss-/Ausnahme-Monate je Mitglied (zeitraumgenau)."""

    def test_einschluss_zeitraumgenau(self):
        # Trainer-Funktion endet 10.11. → Einschluss-Monate = Okt + Nov (Austrittsmonat zählt)
        regel = Beitragsregel(id=1, bedingung_funktionen=['Trainer'], bedingung_abteilung_ids=[None])
        rows = [{'mitglied_id': 1, 'funktion': 'Trainer', 'von': '2020-01-01', 'bis': '2026-11-10'}]
        res = funktions_monats_restriktion(regel, {1}, Q4, rows)
        assert res[1]['incl'] == {(2026, 10), (2026, 11)}
        assert res[1]['excl'] == set()

    def test_einschluss_ohne_funktion_leer_schliesst_aus(self):
        # Bedingung gesetzt, Mitglied hat die Funktion nie → incl leer (nicht None) → 0 Monate
        regel = Beitragsregel(id=1, bedingung_funktionen=['Trainer'], bedingung_abteilung_ids=[None])
        res = funktions_monats_restriktion(regel, {7}, Q4, [])
        assert res[7]['incl'] == set()

    def test_keine_einschluss_funktion_incl_none(self):
        # Nur Ausnahme: incl None (= keine Einschränkung über Einschlüsse), excl zeitraumgenau
        regel = Beitragsregel(id=1, ausnahme_funktionen=['Ehrenmitglied'], ausnahme_abteilung_ids=[None])
        rows = [{'mitglied_id': 1, 'funktion': 'Ehrenmitglied', 'von': '2026-11-15', 'bis': None}]
        res = funktions_monats_restriktion(regel, {1}, Q4, rows)
        assert res[1]['incl'] is None
        assert res[1]['excl'] == {(2026, 11), (2026, 12)}

    def test_einschluss_paar_meint_die_abteilung_der_funktion(self):
        # „Spieler in Abteilung 5" – die Funktions-Zeile trägt die Abteilung, und
        # ihr Zeitraum entscheidet: ab Dez eingetragen → nur Dez.
        regel = Beitragsregel(id=1, bedingung_funktionen=['Spieler'], bedingung_abteilung_ids=[5])
        funktion_rows = [{'mitglied_id': 1, 'funktion': 'Spieler', 'abteilung_id': 5,
                          'von': '2026-12-01', 'bis': None}]
        assert funktions_monats_restriktion(regel, {1}, Q4, funktion_rows)[1]['incl'] == {(2026, 12)}

    def test_funktion_einer_anderen_abteilung_trifft_nicht(self):
        """Bis v105 wurde die Abteilungs*mitgliedschaft* geprüft: Wer für Volleyball
        Übungsleiter, aber in Tischtennis Mitglied war, erfüllte eine Bedingung
        „ÜL + Tischtennis". Bei ÜL fiel das kaum auf – bei `passiv` ist es genau
        der Unterschied."""
        regel = Beitragsregel(id=1, bedingung_funktionen=['UEL'], bedingung_abteilung_ids=[5])
        rows = [{'mitglied_id': 1, 'funktion': 'UEL', 'abteilung_id': 9,
                 'von': '2020-01-01', 'bis': None}]
        assert funktions_monats_restriktion(regel, {1}, Q4, rows)[1]['incl'] == set()

    def test_vereinsweit_eingetragene_funktion_gilt_auch_fuer_eine_abteilung(self):
        """Eine Funktion ohne Abteilung gilt überall – sonst könnte man „passiv im
        ganzen Verein" nicht ausdrücken."""
        regel = Beitragsregel(id=1, ausnahme_funktionen=['passiv'], ausnahme_abteilung_ids=[5])
        rows = [{'mitglied_id': 1, 'funktion': 'passiv', 'abteilung_id': None,
                 'von': '2020-01-01', 'bis': None}]
        assert funktions_monats_restriktion(regel, {1}, Q4, rows)[1]['excl'] == set(Q4)

    def test_mehrere_einschluesse_vereinigt(self):
        # Funktion A nur Okt, Funktion B nur Dez → Vereinigung Okt + Dez
        regel = Beitragsregel(id=1, bedingung_funktionen=['A', 'B'], bedingung_abteilung_ids=[None, None])
        rows = [
            {'mitglied_id': 1, 'funktion': 'A', 'von': '2026-10-01', 'bis': '2026-10-31'},
            {'mitglied_id': 1, 'funktion': 'B', 'von': '2026-12-01', 'bis': None},
        ]
        res = funktions_monats_restriktion(regel, {1}, Q4, rows)
        assert res[1]['incl'] == {(2026, 10), (2026, 12)}

    def test_ausnahme_ohne_funktion_meint_die_mitgliedschaft(self):
        # „Nicht für Mitglieder von Abteilung 5": monatsgenau, weitere Abteilungen egal
        regel = Beitragsregel(id=1, ausnahme_funktionen=[None], ausnahme_abteilung_ids=[5])
        mitgliedschaften = [
            {'mitglied_id': 1, 'abteilung_id': 5, 'von': '2026-11-15', 'bis': None},
            {'mitglied_id': 1, 'abteilung_id': 9, 'von': '2020-01-01', 'bis': None},
            {'mitglied_id': 2, 'abteilung_id': 9, 'von': '2020-01-01', 'bis': None},
        ]
        res = funktions_monats_restriktion(regel, {1, 2}, Q4, [], mitgliedschaften)
        assert res[1] == {'incl': None, 'excl': {(2026, 11), (2026, 12)}}
        assert res[2] == {'incl': None, 'excl': set()}

    def test_bedingung_ohne_funktion_meint_die_mitgliedschaft(self):
        regel = Beitragsregel(id=1, bedingung_funktionen=[None], bedingung_abteilung_ids=[5])
        mitgliedschaften = [{'mitglied_id': 1, 'abteilung_id': 5, 'von': None, 'bis': None}]
        res = funktions_monats_restriktion(regel, {1, 2}, Q4, [], mitgliedschaften)
        assert res[1]['incl'] == set(Q4)
        assert res[2]['incl'] == set()


class TestVorschauMitFunktionen:
    """Integration: vorschau() mit zeitraumgenauen Funktions-/Ausnahme-Bedingungen (Fake-DB)."""

    def _service(self, regel, rows, funktion_rows):
        db = SimpleNamespace(
            beitragsregeln=SimpleNamespace(list_aktive=lambda s: [regel]),
            sollstellungen=SimpleNamespace(exists=lambda mid, rid, z: False),
        )
        svc = BeitragsService(db)
        svc._betroffene_mitglieder = lambda r, s, ps, pe, mid=None: rows
        svc._mitglied_abteilungen = lambda ids: {}
        svc._funktion_intervalle = lambda ids, fn: [
            r for r in funktion_rows if r['mitglied_id'] in ids and r['funktion'] in fn]
        return svc

    def test_einschluss_funktion_schraenkt_monate_ein(self):
        # Vereinsbeitrag nur für Trainer; Funktion endet 10.11. → Okt+Nov = 2 Monate = 20 €
        regel = Beitragsregel(id=1, name='Verein', abteilung_id=None,
                              betrag_pro_monat=10.0, einzug_turnus='quartal',
                              bedingung_funktionen=['Trainer'], bedingung_abteilung_ids=[None])
        rows = [{'id': 1, 'vorname': 'A', 'nachname': 'T', 'iban': None,
                 'aktiv_von': '2020-01-01', 'aktiv_bis': None}]
        funktion_rows = [{'mitglied_id': 1, 'funktion': 'Trainer',
                          'von': '2020-01-01', 'bis': '2026-11-10'}]
        positionen = self._service(regel, rows, funktion_rows).vorschau('2026-10-01')
        assert len(positionen) == 1
        assert (positionen[0].anzahl_monate, positionen[0].betrag) == (2, 20.0)

    def test_ohne_geforderte_funktion_keine_position(self):
        regel = Beitragsregel(id=1, name='Verein', abteilung_id=None,
                              betrag_pro_monat=10.0, einzug_turnus='quartal',
                              bedingung_funktionen=['Trainer'], bedingung_abteilung_ids=[None])
        rows = [{'id': 2, 'vorname': 'B', 'nachname': 'K', 'iban': None,
                 'aktiv_von': '2020-01-01', 'aktiv_bis': None}]
        assert self._service(regel, rows, funktion_rows=[]).vorschau('2026-10-01') == []

    def test_ausnahme_funktion_zieht_monate_ab(self):
        # Ehrenmitglied ab 15.11. → Nov+Dez fallen weg → nur Okt = 1 Monat = 10 €
        regel = Beitragsregel(id=1, name='Verein', abteilung_id=None,
                              betrag_pro_monat=10.0, einzug_turnus='quartal',
                              ausnahme_funktionen=['Ehrenmitglied'], ausnahme_abteilung_ids=[None])
        rows = [{'id': 1, 'vorname': 'A', 'nachname': 'E', 'iban': None,
                 'aktiv_von': '2020-01-01', 'aktiv_bis': None}]
        funktion_rows = [{'mitglied_id': 1, 'funktion': 'Ehrenmitglied',
                          'von': '2026-11-15', 'bis': None}]
        positionen = self._service(regel, rows, funktion_rows).vorschau('2026-10-01')
        assert (positionen[0].anzahl_monate, positionen[0].betrag) == (1, 10.0)

    def test_ausnahme_ganzer_zeitraum_keine_position(self):
        regel = Beitragsregel(id=1, name='Verein', abteilung_id=None,
                              betrag_pro_monat=10.0, einzug_turnus='quartal',
                              ausnahme_funktionen=['Ehrenmitglied'], ausnahme_abteilung_ids=[None])
        rows = [{'id': 1, 'vorname': 'A', 'nachname': 'E', 'iban': None,
                 'aktiv_von': '2020-01-01', 'aktiv_bis': None}]
        funktion_rows = [{'mitglied_id': 1, 'funktion': 'Ehrenmitglied',
                          'von': '2020-01-01', 'bis': None}]
        assert self._service(regel, rows, funktion_rows).vorschau('2026-10-01') == []


class _FakeCursor:
    """Minimaler Cursor, der die letzte SQL/Parameter festhält und [] liefert."""
    def __init__(self):
        self.sql = None
        self.params = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.sql = sql
        self.params = params

    def fetchall(self):
        return []


class TestBetroffeneMitgliederSQL:
    """
    Regressionsschutz für den NULL-Datums-Bug (Tickets #18/#19): offene
    Mitgliedschaften (bis/austritt IS NULL) bzw. fehlende Eintritts-/von-Daten
    dürfen vom Vorfilter NICHT ausgeschlossen werden. Ohne echte DB wird die
    generierte WHERE-Klausel geprüft.
    """
    def _sql_fuer(self, regel):
        cur = _FakeCursor()
        db = SimpleNamespace(conn=SimpleNamespace(cursor=lambda: cur))
        BeitragsService(db)._betroffene_mitglieder(
            regel, '2026-04-15', date(2026, 4, 1), date(2026, 6, 30))
        return cur.sql

    def test_abteilung_schliesst_offene_mitgliedschaften_nicht_aus(self):
        sql = self._sql_fuer(Beitragsregel(id=1, abteilung_id=5, einzug_turnus='quartal'))
        assert 'ma.bis IS NULL' in sql
        assert 'ma.von IS NULL' in sql
        # Das fehlerhafte NOT(... AND ...)-Muster darf nicht zurückkommen.
        assert 'NOT (ma.bis' not in sql
        assert 'NOT (ma.von' not in sql

    def test_abteilung_beruecksichtigt_vereinsaustritt(self):
        # Vereinsaustritt beendet implizit die Abteilungsmitgliedschaft:
        # austrittsdatum muss selektiert und vorgefiltert werden.
        sql = self._sql_fuer(Beitragsregel(id=1, abteilung_id=5, einzug_turnus='quartal'))
        assert 'm.austrittsdatum AS verein_bis' in sql
        assert 'm.austrittsdatum IS NULL' in sql

    def test_verein_schliesst_aktive_mitglieder_nicht_aus(self):
        sql = self._sql_fuer(Beitragsregel(id=2, abteilung_id=None, einzug_turnus='quartal'))
        assert 'm.austrittsdatum IS NULL' in sql
        assert 'm.eintrittsdatum IS NULL' in sql
        assert 'NOT (m.austrittsdatum' not in sql

    def test_einzel_vorschau_filtert_auf_mitglied(self):
        # Einzel-Vorschau (Ticket #53): mitglied_id grenzt direkt in der SQL ein,
        # als erster Parameter (Klausel direkt nach 'm.deleted_at IS NULL').
        cur = _FakeCursor()
        db = SimpleNamespace(conn=SimpleNamespace(cursor=lambda: cur))
        BeitragsService(db)._betroffene_mitglieder(
            Beitragsregel(id=2, abteilung_id=None, einzug_turnus='quartal'),
            '2026-04-15', date(2026, 4, 1), date(2026, 6, 30), 42)
        assert 'm.id = %s' in cur.sql
        assert cur.params[0] == 42

    def test_ohne_mitglied_kein_id_filter(self):
        sql = self._sql_fuer(Beitragsregel(id=2, abteilung_id=None, einzug_turnus='quartal'))
        assert 'm.id = %s' not in sql


class TestDashboardAggregation:
    """Aggregation der Projektion zu Summen/Zahlern je Bereich (Fake-vorschau)."""

    def _pos(self, mid, abt_id, abt_name, betrag):
        return VorschauPosition(
            mitglied_id=mid, mitglied_vorname='', mitglied_nachname='',
            mitglied_iban=None, beitragsregel_id=1, beitragsregel_name='',
            beitragsregel_abteilung_id=abt_id, beitragsregel_abteilung_name=abt_name,
            betrag=betrag, zahler_typ='mitglied', zeitraum='2026-Q4',
            faelligkeitsdatum='2026-12-31', bereits_vorhanden=False)

    def _dashboard(self, positionen):
        svc = BeitragsService(SimpleNamespace())
        svc.vorschau = lambda s: positionen
        return svc.dashboard('2026-10-01')

    def test_summen_und_distinct_zahler(self):
        positionen = [
            self._pos(1, None, None, 30.0),     # Vereinsbeitrag
            self._pos(2, None, None, 20.0),
            self._pos(1, 5, 'Turnen', 15.0),    # Mitglied 1 zusätzlich in Abteilung 5
            self._pos(3, 5, 'Turnen', 15.0),
        ]
        erg = self._dashboard(positionen)

        assert erg.zeitraum == '2026-Q4'
        assert erg.gesamt_summe == 80.0
        assert erg.gesamt_zahler == 3            # Mitglieder 1, 2, 3 – distinct
        assert erg.gesamt_positionen == 4

        # Vereinsbeitrag steht vorn und bekommt einen Ersatznamen.
        verein = erg.gruppen[0]
        assert verein.abteilung_id is None
        assert verein.abteilung_name == 'Vereinsbeitrag'
        assert (verein.summe, verein.anzahl_zahler, verein.anzahl_positionen) == (50.0, 2, 2)

        turnen = erg.gruppen[1]
        assert turnen.abteilung_id == 5
        assert (turnen.summe, turnen.anzahl_zahler) == (30.0, 2)

    def test_leer(self):
        erg = self._dashboard([])
        assert erg.gruppen == []
        assert (erg.gesamt_summe, erg.gesamt_zahler, erg.gesamt_positionen) == (0, 0, 0)


class TestZeitraumLabelUndFaelligkeit:
    def test_label(self):
        assert zeitraum_label('quartal', date(2026, 11, 1)) == '2026-Q4'
        assert zeitraum_label('monat', date(2026, 1, 9)) == '2026-01'

    def test_faelligkeit_quartal(self):
        # Letzter Tag des Quartals
        assert faelligkeitsdatum('quartal', date(2026, 11, 1)) == '2026-12-31'

    def test_faelligkeit_jahr(self):
        assert faelligkeitsdatum('jahr', date(2026, 5, 1)) == '2026-12-31'


class TestQuartalsHelfer:
    def test_quartal_start(self):
        assert quartal_start(date(2026, 6, 23)) == date(2026, 4, 1)
        assert quartal_start(date(2026, 1, 1)) == date(2026, 1, 1)
        assert quartal_start(date(2026, 12, 31)) == date(2026, 10, 1)

    def test_quartal_verschieben(self):
        assert quartal_verschieben(date(2026, 4, 1), 1) == date(2026, 7, 1)
        assert quartal_verschieben(date(2026, 1, 1), -1) == date(2025, 10, 1)
        assert quartal_verschieben(date(2026, 10, 1), 1) == date(2027, 1, 1)
        assert quartal_verschieben(date(2026, 7, 1), 0) == date(2026, 7, 1)


class TestAufholQuartale:
    def test_untergrenze_dominiert_zum_start(self):
        # Heute Q2 2026: selbst große Rückschau reicht nie vor RUECKGRIFF_MINIMUM.
        assert aufhol_quartale(date(2026, 6, 23), 4) == [date(2026, 4, 1)]
        assert RUECKGRIFF_MINIMUM == date(2026, 4, 1)

    def test_rueckschau_eins_nimmt_vorquartal_mit(self):
        # Q4 2026, eine Quartals-Rückschau → Q3 + Q4.
        assert aufhol_quartale(date(2026, 11, 1), 1) == [date(2026, 7, 1), date(2026, 10, 1)]

    def test_rueckschau_null_nur_aktuelles_quartal(self):
        assert aufhol_quartale(date(2026, 11, 1), 0) == [date(2026, 10, 1)]

    def test_negative_rueckschau_wie_null(self):
        assert aufhol_quartale(date(2026, 11, 1), -5) == [date(2026, 10, 1)]

    def test_grosse_rueckschau_clamped_auf_untergrenze(self):
        # Q1 2027, Rückschau 8 → würde bis 2025 reichen, wird auf Q2 2026 begrenzt.
        assert aufhol_quartale(date(2027, 2, 1), 8) == [
            date(2026, 4, 1), date(2026, 7, 1), date(2026, 10, 1), date(2027, 1, 1)]


class TestPeriodenImQuartal:
    def test_quartal(self):
        assert perioden_im_quartal('quartal', date(2026, 4, 1)) == [date(2026, 4, 1)]

    def test_monat(self):
        assert perioden_im_quartal('monat', date(2026, 4, 1)) == [
            date(2026, 4, 1), date(2026, 5, 1), date(2026, 6, 1)]
        # Auch das letzte Quartal bleibt im Jahr (Okt/Nov/Dez).
        assert perioden_im_quartal('monat', date(2026, 10, 1)) == [
            date(2026, 10, 1), date(2026, 11, 1), date(2026, 12, 1)]

    def test_halbjahr_und_jahr_degenerieren_auf_quartalsstart(self):
        assert perioden_im_quartal('halbjahr', date(2026, 7, 1)) == [date(2026, 7, 1)]
        assert perioden_im_quartal('jahr', date(2026, 7, 1)) == [date(2026, 7, 1)]


class TestVorschauAufholen:
    """Aufhol-Vorschau über mehrere Quartale (Fake-DB)."""

    def _service(self, regel, rows, vorhanden=()):
        vorhanden = set(vorhanden)   # Menge der bereits abgerechneten Zeiträume
        db = SimpleNamespace(
            beitragsregeln=SimpleNamespace(list_aktive=lambda s: [regel]),
            sollstellungen=SimpleNamespace(exists=lambda mid, rid, z: z in vorhanden),
        )
        svc = BeitragsService(db)
        svc._betroffene_mitglieder = lambda r, s, ps, pe, mid=None: rows
        svc._mitglied_abteilungen = lambda ids: {}
        return svc

    def _regel(self):
        return Beitragsregel(id=1, name='Verein', abteilung_id=None,
                             betrag_pro_monat=10.0, einzug_turnus='quartal')

    def _rows(self):  # durchgehend aktiv → 3 Monate je Quartal → 30 €
        return [{'id': 1, 'vorname': 'A', 'nachname': 'Voll', 'iban': None,
                 'aktiv_von': '2020-01-01', 'aktiv_bis': None}]

    def test_holt_alle_quartale_im_fenster(self):
        # bis Q4 2026, Rückschau 4 → Untergrenze greift: Q2, Q3, Q4 2026.
        positionen = self._service(self._regel(), self._rows()).vorschau_aufholen('2026-10-01', 4)
        assert sorted(p.zeitraum for p in positionen) == ['2026-Q2', '2026-Q3', '2026-Q4']
        assert all(p.betrag == 30.0 for p in positionen)

    def test_bereits_vorhandene_markiert(self):
        positionen = self._service(self._regel(), self._rows(),
                                   vorhanden={'2026-Q3'}).vorschau_aufholen('2026-10-01', 4)
        by_zr = {p.zeitraum: p for p in positionen}
        assert by_zr['2026-Q3'].bereits_vorhanden is True
        assert by_zr['2026-Q2'].bereits_vorhanden is False
        assert by_zr['2026-Q4'].bereits_vorhanden is False

    def test_keine_doppelten_positionen(self):
        # Pro (Mitglied, Regel, Zeitraum) genau eine Position.
        positionen = self._service(self._regel(), self._rows()).vorschau_aufholen('2026-10-01', 4)
        schluessel = [(p.mitglied_id, p.beitragsregel_id, p.zeitraum) for p in positionen]
        assert len(schluessel) == len(set(schluessel))


class TestAbteilungsbeitragUndPassive:
    """Wer zahlt den Abteilungsbeitrag?

    Seit v105 steht das nicht mehr als Kennzeichen an der Zuordnung, sondern als
    Funktion `passiv` – ausgewertet über Bedingung/Ausnahme der Regel und damit
    zeitraumgenau. Die gebaute Abfrage darf davon nichts mehr wissen; geprüft wird
    sie statt des Ergebnisses, weil ein Fehler sonst erst bei einer echten
    Abrechnung auffiele, also frühestens ein Quartal später.
    """

    START, ENDE = date(2026, 7, 1), date(2026, 9, 30)

    def _sql(self, **kwargs):
        regel = Beitragsregel(id=1, name='Abt', abteilung_id=5,
                              betrag_pro_monat=10.0, **kwargs)
        return betroffene_mitglieder_sql(regel, '2026-07-01', self.START, self.ENDE)

    def test_die_abfrage_kennt_keinen_status_mehr(self):
        sql, params = self._sql()
        assert 'ma.status' not in sql
        assert 'passiv' not in params

    def test_abteilungsregel_greift_weiter_ueber_die_zuordnung(self):
        # Der Zeitraum der Zuordnung bleibt die Grundlage – nur das Kennzeichen ist weg.
        sql, _ = self._sql()
        assert 'JOIN mitglied_abteilung ma' in sql
        assert 'ma.abteilung_id = %s' in sql

    def test_vereinsbeitrag_joint_die_zuordnung_gar_nicht(self):
        regel = Beitragsregel(id=1, name='Verein', abteilung_id=None, betrag_pro_monat=10.0)
        sql, params = betroffene_mitglieder_sql(regel, '2026-07-01', self.START, self.ENDE)
        assert 'mitglied_abteilung' not in sql
        assert 'passiv' not in params

    def test_parameter_reihenfolge_passt_zu_den_platzhaltern(self):
        # %s-Zahl und Parameter-Zahl müssen übereinstimmen, sonst wirft psycopg
        # erst zur Laufzeit – und zwar mitten in der Abrechnung.
        for kwargs in ({}, {'bedingung_alter_min': 18, 'bedingung_alter_max': 65}):
            sql, params = self._sql(**kwargs)
            assert sql.count('%s') == len(params), kwargs
