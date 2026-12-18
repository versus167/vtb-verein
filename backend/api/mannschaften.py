from dataclasses import asdict
from datetime import date
from typing import Optional

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from app.models.permission import Permission
from app.db.mannschaft_repository import Mannschaft
from app.db.mitglied_mannschaft_repository import VALID_ROLLEN
from ..core.deps import CurrentUser, DB
from ..core.scope import darf_mitglied, require_abteilung
from ..core.validation import zuordnungsbeginn_or_400

router = APIRouter(tags=["mannschaften"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class MannschaftCreate(BaseModel):
    abteilung_id: int
    name: str
    saison: Optional[str] = None
    beschreibung: Optional[str] = None
    # DFBnet-Zuordnung (#95): Name UND Mannschaftsart, denn derselbe Teamname
    # kommt im Spielplan-Export in mehreren Altersklassen vor. `dfbnet_aliasse`
    # deckt Spielgemeinschaften ab (Ersetzen-Semantik).
    dfbnet_name: Optional[str] = None
    dfbnet_mannschaftsart: Optional[str] = None
    dfbnet_aliasse: list[str] = []


class MannschaftUpdate(MannschaftCreate):
    expected_version: int


class KaderCreate(BaseModel):
    mitglied_id: int
    rolle: str = 'spieler'
    von: Optional[str] = None
    bis: Optional[str] = None
    spitzname: Optional[str] = None


class SpitznameUpdate(BaseModel):
    spitzname: Optional[str] = None


class KaderUpdate(BaseModel):
    rolle: str
    von: Optional[str] = None
    bis: Optional[str] = None
    expected_version: int


class BulkKaderCreate(BaseModel):
    mitglied_ids: list[int]
    rolle: str = 'spieler'
    von: str


# ---------------------------------------------------------------------------
# Helfer
# ---------------------------------------------------------------------------

def _require_read(user):
    if not user.has_permission(Permission.MANNSCHAFTEN_READ):
        raise HTTPException(status_code=403, detail="Keine Leseberechtigung für Mannschaften")

def _require_write(user):
    if not user.has_permission(Permission.MANNSCHAFTEN_WRITE):
        raise HTTPException(status_code=403, detail="Keine Schreibberechtigung für Mannschaften")

def _require_delete(user):
    if not user.has_permission(Permission.MANNSCHAFTEN_DELETE):
        raise HTTPException(status_code=403, detail="Keine Löschberechtigung für Mannschaften")

def _dfbnet_wert(wert):
    """Leere Eingaben zu NULL – sonst kollidiert der Unique-Index über die
    DFBnet-Identität beim zweiten Team ohne Zuordnung."""
    return (wert or '').strip() or None


def _validate_rolle(rolle: str):
    if rolle not in VALID_ROLLEN:
        raise HTTPException(status_code=422, detail=f"Ungültige Rolle. Erlaubt: {VALID_ROLLEN}")


# --- Scoped Zugriff ----------------------------------------------------------
# Zwei Quellen, die sich ergänzen:
#   1. mannschaften.* aus einer abteilungsgebundenen Funktion (Abteilungsleiter)
#      gilt nur für die Teams dieser Abteilung; vereinsweite Rechte für alle.
#   2. Kader-ÜL/Betreuer (#121) sehen auch ohne das Recht die Teams ihrer
#      Abteilung und pflegen den Kader der eigenen Teams.
# Team anlegen/bearbeiten/löschen läuft ausschließlich über 1.

def _read_scope_abteilungen(user, db):
    """None = darf alle Mannschaften lesen (vereinsweites Recht); sonst die Menge
    der Abteilungs-IDs, aus Leserecht und Kader-Zugehörigkeit zusammen."""
    erlaubt = user.allowed_abteilungen(Permission.MANNSCHAFTEN_READ)
    if erlaubt is None:
        return None
    return erlaubt | db.mannschaft_scope_abteilungen(user.id)


def _require_read_team(user, db, m):
    scope = _read_scope_abteilungen(user, db)
    if scope is not None and m.abteilung_id not in scope:
        raise HTTPException(status_code=403, detail="Kein Zugriff auf diese Mannschaft")


def _require_kader_write(user, db, mannschaft_id: int):
    """Kader pflegen: Schreibrecht für die Abteilung des Teams oder dort selbst
    ÜL/Betreuer."""
    erlaubt = user.allowed_abteilungen(Permission.MANNSCHAFTEN_WRITE)
    if erlaubt is None or mannschaft_id in db.mannschaft_kader_verwalten_ids(user.id):
        return
    m = db.get_mannschaft(mannschaft_id) if erlaubt else None
    if m is None or m.abteilung_id not in erlaubt:
        raise HTTPException(status_code=403, detail="Keine Berechtigung, diesen Kader zu bearbeiten")


def _require_kader_kandidat(user, db, m, mitglied_ids):
    """Nur Mitglieder in den Kader, die der Handelnde ohnehin sehen darf.

    Wer den Kader pflegt, darf jedes Mitglied der Abteilung des Teams eintragen.
    Abteilungsfremde nur, wer das Mitglied über `personen.read` (im eigenen Scope)
    sehen darf — der Mitglied-Dialog im Personenbereich ordnet sie bewusst zu.
    Sonst könnte ein Kader-ÜL beliebige Vereinsmitglieder eintragen und über den
    Kader (Geburtstage, Kandidaten-Listen) deren Daten lesen.

    Die Prüfung läuft VOR `zuordnungsbeginn_or_400`: Dessen Fehlermeldung nennt
    das Eintrittsdatum, und nicht existente IDs liefern hier dieselbe 403 wie
    fremde — so lässt sich weder das eine noch das andere abfragen.
    """
    for mid in mitglied_ids:
        if db.mitglied_abteilung_exists_active(mid, m.abteilung_id):
            continue
        if darf_mitglied(user, db, mid, Permission.PERSONEN_READ):
            continue
        raise HTTPException(status_code=403,
                            detail="Dieses Mitglied gehört nicht zur Abteilung der Mannschaft")


SPITZNAME_MAX = 40


def _spitzname_or_422(spitzname: Optional[str]) -> Optional[str]:
    """Spitzname prüfen — leer heißt „keiner", nicht „Fehler".

    Die Länge ist begrenzt, weil der Spitzname in der Teamkasse an die Stelle des
    Namens tritt: In den Tresen-Kacheln und der Saldenliste steht dafür eine
    Zeile zur Verfügung, ein Roman darin würde die Fläche sprengen.
    """
    wert = (spitzname or '').strip()
    if len(wert) > SPITZNAME_MAX:
        raise HTTPException(
            status_code=422,
            detail=f"Spitzname darf höchstens {SPITZNAME_MAX} Zeichen haben",
        )
    return wert or None


def _alter_jahrgang(geburtsdatum):
    """(alter_in_jahren, geburtsjahr) aus 'YYYY-MM-DD'; (None, None) wenn fehlt/ungültig."""
    if not geburtsdatum:
        return None, None
    try:
        d = date.fromisoformat(str(geburtsdatum)[:10])
    except (ValueError, TypeError):
        return None, None
    today = date.today()
    alter = today.year - d.year - ((today.month, today.day) < (d.month, d.day))
    return alter, d.year


# ---------------------------------------------------------------------------
# Mannschaften
# ---------------------------------------------------------------------------

@router.get("/mannschaften")
def list_mannschaften(user: CurrentUser, db: DB, abteilung_id: Optional[int] = None):
    scope = _read_scope_abteilungen(user, db)
    if scope is not None and not scope:
        raise HTTPException(status_code=403, detail="Keine Leseberechtigung für Mannschaften")
    schreiben = user.allowed_abteilungen(Permission.MANNSCHAFTEN_WRITE)
    loeschen = user.allowed_abteilungen(Permission.MANNSCHAFTEN_DELETE)
    eigene_teams = set() if schreiben is None else db.mannschaft_kader_verwalten_ids(user.id)
    out = []
    for m in db.list_mannschaften(abteilung_id):
        if scope is not None and m.abteilung_id not in scope:
            continue
        d = asdict(m)
        # Je Team statt global: Die Oberfläche kennt nur „hat das Recht", nicht,
        # für welche Abteilung es gilt.
        d['darf_bearbeiten'] = schreiben is None or m.abteilung_id in schreiben
        d['darf_loeschen'] = loeschen is None or m.abteilung_id in loeschen
        d['darf_kader_verwalten'] = d['darf_bearbeiten'] or m.id in eigene_teams
        out.append(d)
    return out


@router.get("/mannschaften/abteilungen")
def list_schreibbare_abteilungen(user: CurrentUser, db: DB):
    """Abteilungen, in denen der User Teams anlegen darf – Auswahl im Formular."""
    _require_write(user)
    erlaubt = user.allowed_abteilungen(Permission.MANNSCHAFTEN_WRITE)
    return [{'id': a.id, 'name': a.name} for a in db.list_abteilungen()
            if erlaubt is None or a.id in erlaubt]


def _require_aktive_abteilung(db, abteilung_id: int):
    """Gegenstück zum Lösch-Guard der Abteilung: kein Team in einer gelöschten
    oder fehlenden Abteilung anlegen/dorthin verschieben (get kennt nur aktive
    und wirft sonst KeyError)."""
    try:
        db.get_abteilung(abteilung_id)
    except KeyError:
        raise HTTPException(status_code=422, detail="Abteilung nicht gefunden oder gelöscht")


@router.post("/mannschaften", status_code=status.HTTP_201_CREATED)
def create_mannschaft(data: MannschaftCreate, user: CurrentUser, db: DB):
    _require_write(user)
    if not data.name.strip():
        raise HTTPException(status_code=422, detail="Name ist erforderlich")
    require_abteilung(user, data.abteilung_id, Permission.MANNSCHAFTEN_WRITE)
    _require_aktive_abteilung(db, data.abteilung_id)
    m = Mannschaft(abteilung_id=data.abteilung_id, name=data.name.strip(),
                   saison=data.saison, beschreibung=data.beschreibung,
                   dfbnet_name=_dfbnet_wert(data.dfbnet_name),
                   dfbnet_mannschaftsart=_dfbnet_wert(data.dfbnet_mannschaftsart))
    neu = db.create_mannschaft(m, created_by=user.username)
    db.mannschaften.set_aliasse(neu.id, data.dfbnet_aliasse, user.username)
    return asdict(db.get_mannschaft(neu.id))


@router.put("/mannschaften/{mannschaft_id}")
def update_mannschaft(mannschaft_id: int, data: MannschaftUpdate, user: CurrentUser, db: DB):
    _require_write(user)
    m = db.get_mannschaft(mannschaft_id)
    if m is None:
        raise HTTPException(status_code=404, detail="Mannschaft nicht gefunden")
    require_abteilung(user, m.abteilung_id, Permission.MANNSCHAFTEN_WRITE)
    if data.abteilung_id != m.abteilung_id:
        # Auch das Ziel prüfen: kein Team in eine fremde Abteilung schieben.
        require_abteilung(user, data.abteilung_id, Permission.MANNSCHAFTEN_WRITE)
        _require_aktive_abteilung(db, data.abteilung_id)
    m.abteilung_id = data.abteilung_id
    m.name = data.name.strip()
    m.saison = data.saison
    m.beschreibung = data.beschreibung
    m.dfbnet_name = _dfbnet_wert(data.dfbnet_name)
    m.dfbnet_mannschaftsart = _dfbnet_wert(data.dfbnet_mannschaftsart)
    m.version = data.expected_version
    if not db.update_mannschaft(m, updated_by=user.username):
        raise HTTPException(status_code=409, detail="Versionskonflikt – bitte Seite neu laden")
    db.mannschaften.set_aliasse(mannschaft_id, data.dfbnet_aliasse, user.username)
    return asdict(db.get_mannschaft(mannschaft_id))


@router.delete("/mannschaften/{mannschaft_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_mannschaft(mannschaft_id: int, user: CurrentUser, db: DB):
    _require_delete(user)
    m = db.get_mannschaft(mannschaft_id)
    if m is None:
        raise HTTPException(status_code=404, detail="Mannschaft nicht gefunden")
    require_abteilung(user, m.abteilung_id, Permission.MANNSCHAFTEN_DELETE)
    if db.mannschaft_has_active_mitglieder(mannschaft_id):
        raise HTTPException(status_code=400, detail="Mannschaft hat noch Kader-Mitglieder – bitte zuerst entfernen")
    db.mark_mannschaft_deleted(mannschaft_id, deleted_by=user.username)


# ---------------------------------------------------------------------------
# Kader (Mitglied <-> Mannschaft)
# ---------------------------------------------------------------------------

@router.get("/mannschaften/{mannschaft_id}/mitglieder")
def list_kader(mannschaft_id: int, user: CurrentUser, db: DB):
    m = db.get_mannschaft(mannschaft_id)
    if m is None:
        raise HTTPException(status_code=404, detail="Mannschaft nicht gefunden")
    _require_read_team(user, db, m)
    return [asdict(z) for z in db.list_mannschaft_kader(mannschaft_id)]


@router.get("/mannschaften/{mannschaft_id}/kandidaten")
def list_kandidaten(mannschaft_id: int, user: CurrentUser, db: DB):
    """Mitglieder der Team-Abteilung, die noch nicht in diesem Team sind (für Sammel-Hinzufügen).
    Inkl. Alter/Jahrgang und aktueller Mannschaften; sortiert: ohne Team zuerst, dann nach Team/Alter."""
    if db.get_mannschaft(mannschaft_id) is None:
        raise HTTPException(status_code=404, detail="Mannschaft nicht gefunden")
    _require_kader_write(user, db, mannschaft_id)
    out = []
    for r in db.list_mannschaft_kandidaten(mannschaft_id):
        alter, jahrgang = _alter_jahrgang(r.get('geburtsdatum'))
        out.append({
            'id': r['id'], 'vorname': r['vorname'], 'nachname': r['nachname'],
            'geburtsdatum': r.get('geburtsdatum'),
            'alter': alter, 'jahrgang': jahrgang,
            'teams': r.get('teams') or [],
        })
    out.sort(key=lambda c: (
        1 if c['teams'] else 0,
        c['teams'][0].lower() if c['teams'] else '',
        c['alter'] if c['alter'] is not None else 999,
        (c['nachname'] or '').lower(), (c['vorname'] or '').lower(),
    ))
    return out


@router.post("/mannschaften/{mannschaft_id}/mitglieder", status_code=status.HTTP_201_CREATED)
def add_kader(mannschaft_id: int, data: KaderCreate, user: CurrentUser, db: DB):
    _require_kader_write(user, db, mannschaft_id)
    _validate_rolle(data.rolle)
    if not (data.von or '').strip():
        raise HTTPException(status_code=422, detail="Zeitraum-Beginn (Von) ist erforderlich")
    m = db.get_mannschaft(mannschaft_id)
    if m is None:
        raise HTTPException(status_code=404, detail="Mannschaft nicht gefunden")
    _require_kader_kandidat(user, db, m, [data.mitglied_id])
    zuordnungsbeginn_or_400(db, data.mitglied_id, data.von)
    z = db.create_mitglied_mannschaft(
        data.mitglied_id, mannschaft_id, data.rolle, data.von, data.bis,
        created_by=user.username, spitzname=_spitzname_or_422(data.spitzname),
    )
    return asdict(z)


@router.post("/mannschaften/{mannschaft_id}/mitglieder/bulk", status_code=status.HTTP_201_CREATED)
def add_kader_bulk(mannschaft_id: int, data: BulkKaderCreate, user: CurrentUser, db: DB):
    """Mehrere Mitglieder auf einmal zum Kader hinzufügen (gleiche Rolle + Von)."""
    _require_kader_write(user, db, mannschaft_id)
    _validate_rolle(data.rolle)
    if not (data.von or '').strip():
        raise HTTPException(status_code=422, detail="Zeitraum-Beginn (Von) ist erforderlich")
    m = db.get_mannschaft(mannschaft_id)
    if m is None:
        raise HTTPException(status_code=404, detail="Mannschaft nicht gefunden")
    # Alle IDs vorab prüfen, damit ein fremdes Mitglied nicht erst nach einem
    # Teil der Einträge abbricht.
    _require_kader_kandidat(user, db, m, data.mitglied_ids)
    existing = {z.mitglied_id for z in db.list_mannschaft_kader(mannschaft_id)}
    added, skipped = 0, 0
    for mid in data.mitglied_ids:
        if mid in existing:
            skipped += 1
            continue
        zuordnungsbeginn_or_400(db, mid, data.von)
        db.create_mitglied_mannschaft(mid, mannschaft_id, data.rolle, data.von, None,
                                      created_by=user.username)
        existing.add(mid)
        added += 1
    return {'added': added, 'skipped': skipped}


@router.put("/mannschaften/{mannschaft_id}/mitglieder/{zuordnung_id}")
def update_kader(mannschaft_id: int, zuordnung_id: int, data: KaderUpdate,
                 user: CurrentUser, db: DB):
    _require_kader_write(user, db, mannschaft_id)
    _validate_rolle(data.rolle)
    if not (data.von or '').strip():
        raise HTTPException(status_code=422, detail="Zeitraum-Beginn (Von) ist erforderlich")
    z = db.get_mitglied_mannschaft(zuordnung_id)
    if z is None or z.mannschaft_id != mannschaft_id:
        raise HTTPException(status_code=404, detail="Kader-Zuordnung nicht gefunden")
    zuordnungsbeginn_or_400(db, z.mitglied_id, data.von)
    ok = db.update_mitglied_mannschaft(
        zuordnung_id, data.rolle, data.von, data.bis,
        updated_by=user.username, expected_version=data.expected_version,
    )
    if not ok:
        raise HTTPException(status_code=409, detail="Versionskonflikt – bitte Seite neu laden")
    return asdict(db.get_mitglied_mannschaft(zuordnung_id))


@router.put("/mannschaften/{mannschaft_id}/spitznamen/{mitglied_id}")
def set_spitzname(mannschaft_id: int, mitglied_id: int, data: SpitznameUpdate,
                  user: CurrentUser, db: DB):
    """Spitznamen eines Kader-Mitglieds setzen oder löschen (#194).

    Adressiert wird das Mitglied, nicht die Zuordnung: Wer Spieler UND Betreuer
    ist, hat zwei Kader-Zeilen, soll aber einen Spitznamen haben — das
    Repository schreibt ihn deshalb auf alle aktiven Zuordnungen.

    Bewusst ohne `expected_version`: Ein Spitzname ist ein einzelnes Textfeld
    ohne Bezug zu Rolle oder Zeitraum, und er hängt an mehreren Zeilen mit je
    eigener Version. Wer als Letzter speichert, gewinnt.

    Berechtigt sind dieselben, die den Kader pflegen — Betreuer und
    Übungsleiter der Mannschaft. Ein Personen-Recht ist bewusst nicht nötig:
    Der Spitzname ist ein Mannschaftsdatum, kein Stammdatum.
    """
    _require_kader_write(user, db, mannschaft_id)
    if db.get_mannschaft(mannschaft_id) is None:
        raise HTTPException(status_code=404, detail="Mannschaft nicht gefunden")
    ok = db.set_mitglied_mannschaft_spitzname(
        mannschaft_id, mitglied_id, _spitzname_or_422(data.spitzname),
        updated_by=user.username,
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Mitglied steht nicht im Kader dieser Mannschaft")
    return {'mitglied_id': mitglied_id,
            'spitzname': db.mannschaft_spitznamen(mannschaft_id).get(mitglied_id)}


@router.delete("/mannschaften/{mannschaft_id}/mitglieder/{zuordnung_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_kader(mannschaft_id: int, zuordnung_id: int, user: CurrentUser, db: DB):
    _require_kader_write(user, db, mannschaft_id)
    z = db.get_mitglied_mannschaft(zuordnung_id)
    if z is None or z.mannschaft_id != mannschaft_id:
        raise HTTPException(status_code=404, detail="Kader-Zuordnung nicht gefunden")
    db.mark_mitglied_mannschaft_deleted(zuordnung_id, deleted_by=user.username)


@router.get("/mitglieder/{mitglied_id}/mannschaften")
def list_fuer_mitglied(mitglied_id: int, user: CurrentUser, db: DB):
    _require_read(user)
    scope = _read_scope_abteilungen(user, db)
    return [asdict(z) for z in db.list_mitglied_mannschaften(mitglied_id)
            if scope is None or z.abteilung_id in scope]
