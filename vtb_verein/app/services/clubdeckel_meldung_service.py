"""Meldung von Fremdbuchungen in der Teamkasse (Schema v127).

Wer auf seinem Teamkassen-Konto eine Buchung findet, die er nicht selbst
gemacht hat, soll davon erfahren — der Transparenz halber. Typisch ist der Wart
am Tresen, dazu Zahlungen, An-/Verkäufe, Sammlungen und Stornos. Die API merkt
solche Buchungen in `clubdeckel_meldung` vor (backend/api/clubdeckel.py,
`_fremd_melden`); dieser Lauf verschickt sie. Nicht gemeldet wird die
Verkäufer-Gutschrift zu Strichen über den Deckel (s. ClubdeckelMeldungRepository).

Gebündelt je Konto (Teamkasse × Mitglied) und erst, wenn dort eine Weile Ruhe
war (`ruhe_minuten`): Am Tresen tippt der Wart Strich für Strich, eine Nachricht
je Bier wäre Lärm. Was sich in diesem Fenster gegenseitig aufhebt (Fehltipp und
sofortige Rücknahme), fällt ganz heraus.

Kein Abschalter: Die Meldung ist bewusst für alle an (Entscheidung 2026-12-09).
Der Kanal ist der, den der Empfänger im Profil gewählt hat.
"""
from __future__ import annotations

import logging
from collections import OrderedDict
from decimal import Decimal
from typing import Callable, Optional

from app.db.clubdeckel_meldung_repository import (
    AKTION_GEBUCHT, AKTION_STORNIERT, AKTION_WIEDERHERGESTELLT)

logger = logging.getLogger(__name__)

TEAMKASSE_URL = '/teamkasse'

# Vorgabe der Ruhepause in Minuten. Lang genug, dass ein Abend am Tresen nicht
# in zehn Einzelmeldungen zerfällt, kurz genug, dass die Nachricht noch zum
# Abend gehört. Der Sidecar kann sie per Env überschreiben.
RUHE_MINUTEN = 30

_UEBERSCHRIFT = {
    AKTION_GEBUCHT: 'hat gebucht',
    AKTION_STORNIERT: 'hat storniert',
    AKTION_WIEDERHERGESTELLT: 'hat wiederhergestellt',
}

# Ob die Buchung vor bzw. nach einer Aktion aktiv ist — Grundlage dafür, was
# sich innerhalb eines Bündels gegenseitig aufhebt.
_AKTIV_VOR = {AKTION_GEBUCHT: False, AKTION_STORNIERT: True,
              AKTION_WIEDERHERGESTELLT: False}
_AKTIV_NACH = {AKTION_GEBUCHT: True, AKTION_STORNIERT: False,
               AKTION_WIEDERHERGESTELLT: True}


# ------------------------------------------------------------------ Formatierung
def format_euro(betrag) -> str:
    """Decimal('-7.5') → '−7,50 €', Decimal('20') → '+20,00 €'."""
    wert = Decimal(betrag or 0).quantize(Decimal('0.01'))
    zahl = f"{abs(wert):,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')
    if wert < 0:
        return f"−{zahl} €"
    return f"+{zahl} €" if wert > 0 else f"{zahl} €"


def _mit_notiz(text: str, notiz: Optional[str]) -> str:
    return f"{text} ({notiz})" if notiz else text


def buchungstext(z: dict) -> str:
    """Eine Buchung in Worten, aus Sicht des Kontoinhabers."""
    typ = z.get('typ')
    menge = z.get('menge') or 1
    artikel = z.get('artikel_name')
    gegen = z.get('gegen_name') or 'Team'
    notiz = z.get('notiz')
    if typ == 'konsum':
        return f"{menge}× {artikel or 'Artikel'}"
    if typ == 'verkauf':
        if artikel:
            return f"{menge}× {artikel} an {gegen}"
        return _mit_notiz(f"Verkauf an {gegen}", notiz)
    if typ == 'kauf':
        return _mit_notiz(f"Kauf bei {gegen}", notiz)
    if typ == 'einkauf':
        return _mit_notiz("Verkauf ans Team", notiz)
    if typ == 'zahlung':
        # Zahler-Zeile ist positiv (Schuld sinkt), Empfänger-Zeile negativ.
        richtung = (f"Zahlung an {gegen}" if Decimal(z.get('betrag') or 0) > 0
                    else f"Zahlung von {gegen} erhalten")
        return _mit_notiz(richtung, notiz)
    if typ == 'event':
        return f"Sammlung „{notiz}“" if notiz else "Sammlung"
    if typ == 'beitrag':
        monat = z.get('beitrag_monat') or ''
        if len(monat) == 7:
            monat = f"{monat[5:]}/{monat[:4]}"
        return f"Monatsbeitrag {monat}".strip()
    if typ == 'vortrag':
        return "Saldovortrag"
    return _mit_notiz(typ or 'Buchung', notiz)


def akteur_anzeige(z: dict, spitznamen: dict[int, str]) -> str:
    """Wer hat gebucht — Spitzname im Team, sonst voller Name, sonst Login."""
    mid = z.get('akteur_mitglied_id')
    if mid is not None and spitznamen.get(mid):
        return spitznamen[mid]
    return z.get('akteur_name') or z.get('akteur') or 'Jemand'


# --------------------------------------------------------------------- Bündeln
def netto(zeilen: list[dict]) -> list[dict]:
    """Verdichtet die Meldungen EINES Kontos auf das, was sich wirklich geändert hat.

    Je Buchung zählt nur der Weg vom Stand vor der ersten bis nach der letzten
    Meldung: Gebucht und gleich wieder storniert hebt sich auf, ebenso storniert
    und wiederhergestellt. Übrig bleibt je Buchung höchstens ein Eintrag; als
    Akteur gilt der der letzten Meldung. Reihenfolge wie die erste Meldung.
    """
    je_buchung: OrderedDict[int, list[dict]] = OrderedDict()
    for z in zeilen:
        je_buchung.setdefault(z['buchung_id'], []).append(z)
    ergebnis = []
    for folge in je_buchung.values():
        erste, letzte = folge[0]['aktion'], folge[-1]['aktion']
        if _AKTIV_VOR[erste] == _AKTIV_NACH[letzte]:
            continue
        eintrag = dict(folge[-1])
        eintrag['aktion'] = AKTION_STORNIERT if not _AKTIV_NACH[letzte] else erste
        ergebnis.append(eintrag)
    return ergebnis


def _zeilen_je_abschnitt(eintraege: list[dict]) -> list[str]:
    """Gleiche Striche zusammenfassen: 3× Bier statt dreimal 1× Bier."""
    gruppen: OrderedDict[tuple, dict] = OrderedDict()
    for e in eintraege:
        if e.get('typ') in ('konsum', 'verkauf') and e.get('artikel_name'):
            schluessel = (e['typ'], e['artikel_name'], e.get('gegen_name'))
        else:
            schluessel = ('einzeln', e['buchung_id'])
        g = gruppen.get(schluessel)
        if g is None:
            gruppen[schluessel] = dict(e, menge=e.get('menge') or 1,
                                       betrag=Decimal(e.get('betrag') or 0))
        else:
            g['menge'] += e.get('menge') or 1
            g['betrag'] += Decimal(e.get('betrag') or 0)
    return [f"- {buchungstext(g)}: {format_euro(g['betrag'])}" for g in gruppen.values()]


def nachricht(eintraege: list[dict], deckel_name: str, saldo,
              spitznamen: Optional[dict[int, str]] = None) -> tuple[str, str]:
    """Titel und Text der Sammelmeldung für ein Konto.

    Abschnitte je (Aktion, Akteur) in der Reihenfolge ihres ersten Auftretens;
    die Beträge stehen so da, wie die Buchung selbst lautet. Was ein Storno fürs
    Konto heißt, zeigt der Stand am Ende.
    """
    spitznamen = spitznamen or {}
    abschnitte: OrderedDict[tuple, list[dict]] = OrderedDict()
    for e in eintraege:
        abschnitte.setdefault((e['aktion'], akteur_anzeige(e, spitznamen)), []).append(e)
    teile = []
    for (aktion, wer), liste in abschnitte.items():
        teile.append("\n".join([f"{wer} {_UEBERSCHRIFT[aktion]}:"]
                               + _zeilen_je_abschnitt(liste)))
    teile.append(f"Dein Stand jetzt: {format_euro(saldo)}")
    titel = f"{deckel_name}: Buchungen auf deinem Konto"
    return titel, "\n\n".join(teile)


# ------------------------------------------------------------------------ Lauf
def run_meldungslauf(db, ruhe_minuten: int = RUHE_MINUTEN, trocken: bool = False,
                     log: Optional[Callable[[str], None]] = None) -> dict[str, int]:
    """Verschickt alle fälligen Sammelmeldungen.

    Je Konto eine Nachricht. Abgehakt wird jedes abgearbeitete Konto, auch wenn
    am Ende nichts zu sagen war oder die Zustellung scheiterte: Die Meldung ist
    best-effort wie alle Benachrichtigungen, ein Wiederholen bei jedem Tick
    brächte bei einem Konto ohne erreichbaren Kanal nur Dauerschleifen.
    `trocken` zeigt nur, was rausginge — ohne Versand und ohne Abhaken.
    """
    from app.services.notification_service import NotificationService

    log = log or (lambda _msg: None)
    stat = {'konten': 0, 'gesendet': 0, 'aufgehoben': 0, 'ohne_empfaenger': 0,
            'fehlgeschlagen': 0}
    konten: OrderedDict[tuple, list[dict]] = OrderedDict()
    for z in db.clubdeckel_meldungen.faellige(ruhe_minuten):
        konten.setdefault((z['deckel_id'], z['mitglied_id']), []).append(z)

    spitznamen_cache: dict[int, dict[int, str]] = {}
    for (deckel_id, mitglied_id), zeilen in konten.items():
        stat['konten'] += 1
        ids = [z['meldung_id'] for z in zeilen]
        eintraege = netto(zeilen)
        user_id = zeilen[-1].get('user_id')
        user = db.users.get_by_id(user_id) if user_id else None
        if not eintraege:
            stat['aufgehoben'] += 1
        elif not (user and user.active):
            stat['ohne_empfaenger'] += 1
        else:
            deckel = db.clubdeckel.get(deckel_id)
            if deckel is not None and deckel.mannschaft_id not in spitznamen_cache:
                spitznamen_cache[deckel.mannschaft_id] = db.mannschaft_spitznamen(
                    deckel.mannschaft_id)
            spitznamen = spitznamen_cache.get(deckel.mannschaft_id, {}) if deckel else {}
            titel, text = nachricht(
                eintraege, deckel.name if deckel else 'Teamkasse',
                db.clubdeckel_buchungen.saldo_for_mitglied(deckel_id, mitglied_id),
                spitznamen)
            if trocken:
                log(f"→ {user.username}: {titel}\n{text}\n")
                continue
            try:
                ok = NotificationService.send_notification(
                    user, titel, text, push_service=db.push, url=TEAMKASSE_URL)
            except Exception:
                logger.exception("Teamkassen-Meldung an %s fehlgeschlagen", user.username)
                ok = False
            stat['gesendet' if ok else 'fehlgeschlagen'] += 1
        if not trocken:
            db.clubdeckel_meldungen.als_gemeldet(ids)
    return stat
