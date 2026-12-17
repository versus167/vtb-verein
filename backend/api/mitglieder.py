from dataclasses import asdict
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, field_validator, model_validator
from typing import Optional
from datetime import date

from app.models.mitglied import validate_status
from app.services.beitrags_service import betroffene_zeitraeume
from app.models.permission import Permission
from ..core.deps import CurrentUser, DB
from ..core.scope import (
    bankdaten_filtern, bankdaten_mitglied_ids, darf_bankdaten,
    require_abteilung, require_mitglied, visible_mitglied_ids,
)
from ..core.validation import iban_or_422

router = APIRouter(prefix="/mitglieder", tags=["mitglieder"])


class MitgliedCreate(BaseModel):
    vorname: str
    nachname: str
    mitgliedsnummer: Optional[int] = None
    geburtsdatum: Optional[str] = None
    geschlecht: Optional[str] = None        # 'm' | 'w' | 'd'
    strasse: Optional[str] = None
    plz: Optional[str] = None
    ort: Optional[str] = None
    land: Optional[str] = None
    email: Optional[str] = None
    telefon: Optional[str] = None
    eintrittsdatum: Optional[str] = None
    austrittsdatum: Optional[str] = None
    # Nur die Form der Mitgliedschaft (#173): Ausgetreten steht im Austrittsdatum.
    status: str = "aktiv"
    art: str = "mitglied"                   # 'mitglied' | 'gastspieler' (#95 Teil 2)
    zahlungsart: str = ""
    iban: Optional[str] = None
    bic: Optional[str] = None
    kontoinhaber: Optional[str] = None
    abgerechnet_bis: Optional[str] = None
    trainerlizenz_nr: Optional[str] = None
    qualifikation: Optional[str] = None
    trainerlizenz_gueltig_bis: Optional[str] = None
    trainerlizenz_gueltig_von: Optional[str] = None

    @field_validator('geburtsdatum', 'eintrittsdatum', 'austrittsdatum', 'abgerechnet_bis',
                     'trainerlizenz_gueltig_bis', 'trainerlizenz_gueltig_von',
                     'trainerlizenz_nr', mode='before')
    @classmethod
    def empty_str_to_none(cls, v): return None if v == '' else v

    @field_validator('art')
    @classmethod
    def _art_gueltig(cls, v):
        if v not in ('mitglied', 'gastspieler'):
            raise ValueError("art muss 'mitglied' oder 'gastspieler' sein")
        return v

    @field_validator('status')
    @classmethod
    def _status_gueltig(cls, v):
        return validate_status(v)

    @model_validator(mode='after')
    def _lizenz_gekoppelt(self):
        """Trainerlizenz-Nr, Gültig-von und Gültig-bis dürfen nur GEMEINSAM gesetzt sein
        (alle drei oder keins). Verhindert, dass z. B. eine Nr ohne Gültigkeitsdatum still
        als 'ohne Lizenz' abgerechnet wird (#63)."""
        gesetzt = [bool(self.trainerlizenz_nr),
                   bool(self.trainerlizenz_gueltig_von),
                   bool(self.trainerlizenz_gueltig_bis)]
        if any(gesetzt) and not all(gesetzt):
            raise ValueError(
                "Trainerlizenz nur vollständig: Lizenz-Nr., Gültig-von und Gültig-bis "
                "müssen zusammen ausgefüllt sein (oder alle leer)."
            )
        if all(gesetzt) and self.trainerlizenz_gueltig_von > self.trainerlizenz_gueltig_bis:
            raise ValueError("Lizenz: 'Gültig von' darf nicht nach 'Gültig bis' liegen.")
        return self


def _require_read(user):
    if not user.has_permission(Permission.PERSONEN_READ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Keine Leseberechtigung")


def _require_write(user):
    if not user.has_permission(Permission.PERSONEN_WRITE):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Keine Schreibberechtigung")


def _require_delete(user):
    if not user.has_permission(Permission.PERSONEN_DELETE):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Keine Löschberechtigung")


def _require_eintrittsdatum(data):
    """Jede Person im Personenstamm braucht ein Eintrittsdatum (Ticket #29) –
    bei Gastspielern ist das der Beginn der Gastspielgenehmigung."""
    if not (data.eintrittsdatum or '').strip():
        raise HTTPException(status_code=422, detail="Eintrittsdatum ist erforderlich")


@router.get("/")
def list_mitglieder(user: CurrentUser, db: DB):
    _require_read(user)
    mitglieder = db.list_mitglieder()
    visible = visible_mitglied_ids(user, db)  # Abteilungs-Scope (Stufe E)
    if visible is not None:
        mitglieder = [m for m in mitglieder if m.id in visible]
    bank_ids = bankdaten_mitglied_ids(user, db)
    return [bankdaten_filtern(asdict(m), bank_ids is None or m.id in bank_ids)
            for m in mitglieder]


@router.get("/{mitglied_id}")
def get_mitglied(mitglied_id: int, user: CurrentUser, db: DB):
    _require_read(user)
    require_mitglied(user, db, mitglied_id)
    m = db.get_mitglied(mitglied_id)
    if m is None:
        raise HTTPException(status_code=404, detail="Mitglied nicht gefunden")
    return bankdaten_filtern(asdict(m), darf_bankdaten(user, db, mitglied_id))


@router.post("/", status_code=status.HTTP_201_CREATED)
def create_mitglied(data: MitgliedCreate, user: CurrentUser, db: DB):
    _require_write(user)
    _require_eintrittsdatum(data)
    data.iban = iban_or_422(data.iban)
    from app.models.mitglied import Mitglied
    if data.mitgliedsnummer is None:
        # Gastspieler verbrauchen keine Mitgliedsnummer (bleibt NULL)
        if data.art == 'mitglied':
            data.mitgliedsnummer = db.get_next_mitgliedsnummer()
    elif not db.is_mitgliedsnummer_available(data.mitgliedsnummer):
        raise HTTPException(status_code=400, detail="Mitgliedsnummer bereits vergeben")
    m = Mitglied(**data.model_dump())
    created = db.create_mitglied(m, created_by=user.username)
    return asdict(created)


@router.put("/{mitglied_id}")
def update_mitglied(mitglied_id: int, data: MitgliedCreate, user: CurrentUser, db: DB):
    _require_write(user)
    require_mitglied(user, db, mitglied_id, Permission.PERSONEN_WRITE)
    _require_eintrittsdatum(data)
    data.iban = iban_or_422(data.iban)
    existing = db.get_mitglied(mitglied_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Mitglied nicht gefunden")
    for field, value in data.model_dump().items():
        setattr(existing, field, value)
    existing.id = mitglied_id
    # Umwandlung Gastspieler → Vereinsmitglied: jetzt gehört eine Mitgliedsnummer dazu
    if existing.art == 'mitglied' and existing.mitgliedsnummer is None:
        existing.mitgliedsnummer = db.get_next_mitgliedsnummer()
    success = db.update_mitglied(existing, updated_by=user.username)
    if not success:
        raise HTTPException(status_code=409, detail="Versionskonflikt – bitte neu laden")
    return asdict(db.get_mitglied(mitglied_id))


@router.delete("/{mitglied_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_mitglied(mitglied_id: int, user: CurrentUser, db: DB):
    _require_delete(user)
    require_mitglied(user, db, mitglied_id, Permission.PERSONEN_DELETE)
    existing = db.get_mitglied(mitglied_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Mitglied nicht gefunden")
    db.mark_mitglied_deleted(mitglied_id, deleted_by=user.username)


@router.get("/{mitglied_id}/abrechnung-betroffen")
def abrechnung_betroffen(mitglied_id: int, ab: str, user: CurrentUser, db: DB):
    """Welche bereits abgerechneten Zeiträume ein Wechsel zum Stichtag `ab`
    nachträglich verändert – Grundlage für die Warnung im Bearbeiten-Dialog.

    Absichtlich **ohne Beträge**: Wer Personen pflegen darf, muss deshalb noch
    keine Beitragsdaten sehen. Für die Warnung reicht, welcher Zeitraum betroffen
    ist; die Sollstellungen selbst bearbeitet ohnehin nur, wer das Recht dazu hat.
    Einen Bezahlt-Zustand gibt es hier nicht – Zahlung und Ausgleich führt die
    Fibu, nicht diese App.
    """
    _require_write(user)
    require_mitglied(user, db, mitglied_id, Permission.PERSONEN_WRITE)
    try:
        stichtag = date.fromisoformat(ab.strip()[:10])
    except (ValueError, AttributeError):
        raise HTTPException(status_code=422, detail=f"Stichtag ({ab}) ist kein gültiges Datum.")
    labels = {s.zeitraum for s in db.sollstellungen.list_by_mitglied(mitglied_id)}
    return {'zeitraeume': betroffene_zeitraeume(labels, stichtag)}


# ---------------------------------------------------------------------------
# Wiedereintritt / frühere Mitgliedszeiten (#221)
# ---------------------------------------------------------------------------

class Wiedereintritt(BaseModel):
    eintrittsdatum: str
    expected_version: int
    # Abteilungen, die ab dem neuen Eintritt wieder zugeordnet werden (Vorschlag aus
    # GET …/wiedereintritt/abteilungen, im Dialog abwählbar).
    abteilung_ids: list[int] = []


@router.get("/{mitglied_id}/vorzeiten")
def list_vorzeiten(mitglied_id: int, user: CurrentUser, db: DB):
    """Frühere, abgeschlossene Mitgliedszeiten – jüngste zuerst."""
    _require_read(user)
    require_mitglied(user, db, mitglied_id)
    return [asdict(v) for v in db.mitglied_vorzeiten.list_by_mitglied(mitglied_id)]


@router.get("/{mitglied_id}/wiedereintritt/abteilungen")
def wiedereintritt_abteilungen(mitglied_id: int, user: CurrentUser, db: DB):
    """Vorschlag fürs Wiederaufleben: die Abteilungen am Austrittstag.

    ``darf`` sagt, ob der Bearbeiter dort zuordnen darf – dieselbe Prüfung wie beim
    normalen Zuordnen (``require_abteilung``). Was er nicht darf, zeigt der Dialog
    abgewählt und gesperrt, statt es still wegzulassen.
    """
    _require_read(user)
    require_mitglied(user, db, mitglied_id)
    return [
        {**asdict(v),
         'darf': user.has_permission_for_abteilung(Permission.PERSONEN_WRITE, v.abteilung_id)}
        for v in db.mitglied_vorzeiten.abteilungen_beim_austritt(mitglied_id)
    ]


@router.post("/{mitglied_id}/wiedereintritt")
def wiedereintritt(mitglied_id: int, data: Wiedereintritt, user: CurrentUser, db: DB):
    """Erneuter Eintritt eines ausgetretenen Mitglieds.

    Nicht einfach das Austrittsdatum leeren: Bliebe das alte Eintrittsdatum stehen,
    holte der Beitragslauf die Lückenmonate nach, und Zuordnungen ohne eigenes Ende –
    die bisher nur der Vereinsaustritt gekappt hat – liefen rückwirkend weiter. Die
    Aktion legt deshalb die alte Zeit als Vorzeit ab, beendet die offenen Zuordnungen
    zum alten Austritt (auch abteilungsübergreifend: sie waren mit dem Austritt
    ohnehin vorbei, das wird nur ausdrücklich) und beginnt eine neue Zeit. Bei
    Lastschrift-Zahlern wird nach mehr als 36 Monaten ohne Einzug ein neues
    SEPA-Mandat angelegt (s. ``MitgliedVorzeitRepository._mandat``).
    """
    _require_write(user)
    require_mitglied(user, db, mitglied_id, Permission.PERSONEN_WRITE)
    for abteilung_id in data.abteilung_ids:
        require_abteilung(user, abteilung_id, Permission.PERSONEN_WRITE)
    try:
        db.get_mitglied(mitglied_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Mitglied nicht gefunden")
    try:
        ergebnis = db.mitglied_vorzeiten.wiedereintritt(
            mitglied_id, data.eintrittsdatum, data.expected_version,
            updated_by=user.username, abteilung_ids=tuple(data.abteilung_ids))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if ergebnis is None:
        raise HTTPException(status_code=409, detail="Versionskonflikt – bitte Seite neu laden")
    return {
        'mitglied': asdict(db.get_mitglied(mitglied_id)),
        'vorzeit': asdict(ergebnis.vorzeit),
        'beendet': ergebnis.beendet,
        # Lastschrift-Zahler: altes Mandat festgeschrieben oder neues angelegt (36 Monate).
        'mandat': asdict(ergebnis.mandat) if ergebnis.mandat else None,
        'zugeordnet': ergebnis.zugeordnet,
    }


@router.delete("/{mitglied_id}/vorzeiten/{vorzeit_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_vorzeit(mitglied_id: int, vorzeit_id: int, user: CurrentUser, db: DB):
    """Eine irrtümlich angelegte Vorzeit entfernen (Soft-Delete).

    Macht den Wiedereintritt selbst NICHT rückgängig – Ein-/Austrittsdatum und die
    beendeten Zuordnungen korrigiert man bei Bedarf von Hand."""
    _require_delete(user)
    require_mitglied(user, db, mitglied_id, Permission.PERSONEN_DELETE)
    vorzeit = db.mitglied_vorzeiten.get(vorzeit_id)
    if vorzeit is None or vorzeit.mitglied_id != mitglied_id:
        raise HTTPException(status_code=404, detail="Vorzeit nicht gefunden")
    db.mitglied_vorzeiten.mark_deleted(vorzeit_id, deleted_by=user.username)
