"""Fachregeln rund um die Vereinsmitgliedschaft (framework-agnostisch).

Eine Zuordnung (Abteilung/Funktion/Mannschaft) gehört immer zur aktiven
Vereinsmitgliedschaft: Ihr Beginn darf weder vor dem Vereinseintritt noch – da
der Vereinsaustritt alles beendet – nach dem Vereinsaustritt liegen.
"""
from datetime import date
from typing import Optional


def pruefe_von_in_mitgliedschaft(eintrittsdatum: Optional[str],
                                 austrittsdatum: Optional[str],
                                 von: Optional[str]) -> None:
    """Stellt sicher, dass der Beginn `von` innerhalb der Vereinsmitgliedschaft
    liegt. Erwartet ISO-Datumsstrings (YYYY-MM-DD); ohne `von` ist nichts zu
    prüfen. Wirft ValueError bei Verletzung.
    """
    if not (von or '').strip():
        return
    v = von.strip()[:10]
    eintritt = (eintrittsdatum or '').strip()[:10]
    if eintritt and v < eintritt:
        raise ValueError(
            f"Beginn ({v}) darf nicht vor dem Vereinseintritt ({eintritt}) liegen."
        )
    austritt = (austrittsdatum or '').strip()[:10]
    if austritt and v > austritt:
        raise ValueError(
            f"Beginn ({v}) darf nicht nach dem Vereinsaustritt ({austritt}) liegen."
        )


def _iso(wert: Optional[str]) -> str:
    return (wert or '').strip()[:10]


def zuordnung_beendet(bis: Optional[str], heute: Optional[date] = None) -> bool:
    """Ob eine Zuordnung abgelaufen ist. Am Ende-Tag selbst gilt sie noch."""
    ende = _iso(bis)
    return bool(ende) and ende < (heute or date.today()).isoformat()


def pruefe_wechselstichtag(von: Optional[str], bis: Optional[str],
                           ab: Optional[str]) -> None:
    """Prüft den Stichtag eines Wechsels: ab diesem Tag gilt die neue Zuordnung,
    die bisherige endet am Vortag.

    Der Stichtag ist **immer ein Monatserster**, und das ist keine Kosmetik: Die
    Beitragsrechnung zählt einen Monat voll, sobald ihn ein Zeitraum an einem
    einzigen Tag berührt (`aktive_monate_menge`) – und zwar für beide Zeilen. Ein
    Schnitt zum 15. legt den Monat damit in die alte *und* in die neue Zeile: bei
    zwei beitragspflichtigen Abteilungen doppelt berechnet, bei aktiv → passiv
    voll berechnet. Beides ohne Fehlermeldung, weil rechnerisch alles aufgeht.

    Wirft ValueError mit erklärendem Text.
    """
    stichtag = _iso(ab)
    if not stichtag:
        raise ValueError("Stichtag (Ab) ist erforderlich.")
    try:
        tag = date.fromisoformat(stichtag)
    except ValueError:
        raise ValueError(f"Stichtag ({stichtag}) ist kein gültiges Datum.")
    if tag.day != 1:
        raise ValueError(
            f"Stichtag ({stichtag}) muss ein Monatserster sein – sonst zählt der "
            "Monat in beiden Zeilen und wird doppelt berechnet."
        )
    beginn = _iso(von)
    if beginn and stichtag <= beginn:
        raise ValueError(
            f"Stichtag ({stichtag}) muss nach dem Beginn der bisherigen Zuordnung "
            f"({beginn}) liegen – davor wäre es eine Korrektur, kein Wechsel."
        )
    ende = _iso(bis)
    if ende and stichtag > ende:
        raise ValueError(
            f"Stichtag ({stichtag}) liegt nach dem Ende der bisherigen "
            f"Zuordnung ({ende})."
        )


def pruefe_wiedereintritt(austrittsdatum: Optional[str],
                          neues_eintrittsdatum: Optional[str]) -> str:
    """Prüft einen Wiedereintritt (#221) und gibt das neue Eintrittsdatum (ISO)
    zurück.

    Ein Wiedereintritt setzt einen Austritt voraus und beginnt **nach** ihm: Am
    Austrittstag ist man noch Mitglied (Statistik, Beitrag), ein Eintritt am selben
    Tag ergäbe also zwei Zeiten, die sich überlappen. Wer bloß eine Kündigung
    zurücknimmt, ist nie weg gewesen – der leert das Austrittsdatum, das ist kein
    Wiedereintritt.

    Wirft ValueError mit erklärendem Text.
    """
    austritt = _iso(austrittsdatum)
    if not austritt:
        raise ValueError(
            "Kein Austrittsdatum – ein Wiedereintritt setzt einen Austritt voraus."
        )
    neu = _iso(neues_eintrittsdatum)
    if not neu:
        raise ValueError("Neues Eintrittsdatum ist erforderlich.")
    try:
        date.fromisoformat(neu)
    except ValueError:
        raise ValueError(f"Eintrittsdatum ({neu}) ist kein gültiges Datum.")
    if neu <= austritt:
        raise ValueError(
            f"Der Wiedereintritt ({neu}) muss nach dem Austritt ({austritt}) liegen. "
            "Wer nur die Kündigung zurücknimmt, leert stattdessen das Austrittsdatum."
        )
    return neu


# Ein SEPA-Lastschriftmandat verfällt, wenn 36 Monate lang nichts darüber eingezogen
# wurde (SEPA-Regelwerk). Danach braucht es ein neues, unterschriebenes Mandat.
MANDAT_VERFALL_MONATE = 36


def _plus_monate(iso: str, monate: int) -> date:
    d = date.fromisoformat(iso[:10])
    jahr, monat = divmod(d.month - 1 + monate, 12)
    jahr += d.year
    monat += 1
    tag = d.day
    while True:
        try:
            return date(jahr, monat, tag)
        except ValueError:   # 31. → letzter Tag des Zielmonats (auch 29.02.)
            tag -= 1


def mandat_verfallen(letzter_einzug: Optional[str], stichtag: Optional[str]) -> bool:
    """Ist ein Mandat zum ``stichtag`` verfallen? Ja, wenn seit dem letzten Einzug
    **mehr als** 36 Monate liegen. Ohne Datum lässt sich nichts sagen → False."""
    einzug, tag = _iso(letzter_einzug), _iso(stichtag)
    if not einzug or not tag:
        return False
    try:
        return date.fromisoformat(tag) > _plus_monate(einzug, MANDAT_VERFALL_MONATE)
    except ValueError:
        return False


def neue_mandatsreferenz(basis: str, laufende_nr: int, vergeben: set[str]) -> str:
    """Mandatsreferenz für ein neues Mandat derselben Person: ``<basis>-<nr>``.

    ``laufende_nr`` ist die Nummer der Mitgliedszeit (2 beim ersten Wiedereintritt) –
    so sieht man der Referenz an, zu welcher Zeit das Mandat gehört. Ist sie schon
    vergeben (Import, Handpflege), wird weitergezählt: Eine Referenz darf beim
    Gläubiger nur ein Mandat bezeichnen.
    """
    nr = max(laufende_nr, 2)
    while f"{basis}-{nr}" in vergeben:
        nr += 1
    return f"{basis}-{nr}"
