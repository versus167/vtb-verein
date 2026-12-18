from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel
from typing import Optional
from app.models.permission import Permission
from app.services.user_service import UserService
from ..core.deps import CurrentUser, DB
from ..core.scope import require_person
from ..core.authz import (
    authorize_admin_konto, authorize_permission_delegation, authorize_role_assignment,
)
from ..core.validation import mailadresse_or_422
from .auth import _log_access
from .passkeys import _info as _passkey_info

router = APIRouter(prefix="/users", tags=["users"])

PERMISSION_GROUPS = [
    {
        'label': 'Personen', 'icon': 'people',
        'permissions': [
            (Permission.PERSONEN_READ,        'Ansehen'),
            (Permission.PERSONEN_WRITE,       'Bearbeiten'),
            (Permission.PERSONEN_DELETE,      'Löschen'),
            (Permission.PERSONEN_PERMISSIONS, 'Berechtigungen verwalten'),
            # Bewusst eigenständig neben 'Berechtigungen verwalten': schaltet nur
            # den Login frei (Rolle 'mitglied', kein Passwort), ohne Einblick in
            # Bankdaten und ohne Rechte- oder Stammdaten-Änderung.
            (Permission.PERSONEN_FREISCHALTEN, 'Zugang freischalten'),
        ],
    },
    {
        'label': 'Abteilungen', 'icon': 'account_tree',
        'permissions': [
            (Permission.ABTEILUNGEN_READ,   'Ansehen'),
            (Permission.ABTEILUNGEN_WRITE,  'Bearbeiten'),
            (Permission.ABTEILUNGEN_DELETE, 'Löschen'),
        ],
    },
    {
        'label': 'Mannschaften', 'icon': 'groups',
        'permissions': [
            (Permission.MANNSCHAFTEN_READ,   'Ansehen'),
            (Permission.MANNSCHAFTEN_WRITE,  'Bearbeiten'),
            (Permission.MANNSCHAFTEN_DELETE, 'Löschen'),
        ],
    },
    {
        'label': 'Beiträge', 'icon': 'euro',
        'permissions': [
            (Permission.BEITRAEGE_READ,      'Ansehen'),
            (Permission.BEITRAEGE_WRITE,     'Bearbeiten'),
            (Permission.BEITRAEGE_ABRECHNEN, 'Abrechnen'),
        ],
    },
    {
        'label': 'Gebühren', 'icon': 'receipt_long',
        'permissions': [
            (Permission.GEBUEHREN_READ,      'Ansehen'),
            (Permission.GEBUEHREN_WRITE,     'Bearbeiten'),
            (Permission.GEBUEHREN_ABRECHNEN, 'Abrechnen'),
        ],
    },
    {
        'label': 'Übungsleiter-Stunden', 'icon': 'schedule',
        'permissions': [
            (Permission.UL_STUNDEN_ERFASSEN,       'Erfassen (eigene)'),
            (Permission.UL_STUNDEN_ERFASSEN_FREMD, 'Erfassen für andere ÜL (Geschäftsstelle)'),
            (Permission.UL_STUNDEN_BESTAETIGEN,    'Bestätigen'),
            (Permission.UL_STUNDEN_VERWALTEN,      'Verwalten (Sätze, alle Abrechnungen)'),
        ],
    },
    {
        'label': 'Berichte', 'icon': 'bar_chart',
        'permissions': [
            (Permission.BERICHTE_READ,   'Ansehen'),
            (Permission.BERICHTE_EXPORT, 'Exportieren'),
        ],
    },
    {
        'label': 'Finanzbuchhaltung', 'icon': 'account_balance',
        'permissions': [
            (Permission.FIBU_EXPORT, 'Fibu-Export (Sollstellungen)'),
        ],
    },
    {
        'label': 'Rechnungen', 'icon': 'receipt_long',
        'permissions': [
            (Permission.RECHNUNGEN_EINREICHEN, 'Einreichen (Beleg + Kategorie)'),
            # Wirkt abteilungsgebunden, wenn es über eine Funktion mit Abteilung
            # geerbt wird (Regelfall 'abteilungsleiter'). Hier direkt vergeben gilt
            # es vereinsweit – dann darf der Inhaber quer über alle Abteilungen
            # freigeben.
            (Permission.RECHNUNGEN_FREIGEBEN, 'Freigeben (je Abteilung über Funktion)'),
            (Permission.RECHNUNGEN_VERWALTEN,
             'Verwalten (alle sehen, Kategorien, Export)'),
        ],
    },
    {
        'label': 'Verwaltung', 'icon': 'admin_panel_settings',
        'permissions': [
            (Permission.FUNKTIONEN_VERWALTEN, 'Funktionen verwalten'),
            (Permission.KASSEN_VERWALTEN,     'Kassen verwalten'),
            (Permission.SYSTEM_CONFIG,        'System-Konfiguration'),
            (Permission.SYSTEM_PROTOKOLL,     'Protokoll einsehen'),
        ],
    },
    {
        'label': 'Termine', 'icon': 'event',
        'permissions': [
            # Der reguläre Zugriff läuft NICHT hierüber, sondern über den Kader:
            # Betreuer/ÜL verwalten die Termine ihrer Mannschaft, Kader-Mitglieder
            # lesen sie. Dieses Recht gilt vereinsweit für ALLE Mannschaften und
            # schaltet zusätzlich den DFBnet-Spielplan-Import frei.
            (Permission.TERMINE_VERWALTEN,
             'Alle Termine verwalten (inkl. Spielplan-Import)'),
            (Permission.TERMINE_GAESTE_VEREINSWEIT,
             'Gäste aus dem ganzen Verein zu Terminen einladen'),
            (Permission.SPIELSTAETTEN_VERWALTEN,
             'Spielstätten pflegen (Plätze, Hallen)'),
            # Reines Leserecht für Platzwarte: Wer wann auf welchem eigenen Platz
            # ist, quer über alle Mannschaften. Die beiden Rechte darüber schließen
            # es ein, ebenso die Kader-Rollen Betreuer/Übungsleiter — für die
            # braucht es das Recht also nicht mehr
            # (backend/api/spielstaetten.py::_require_belegung).
            (Permission.SPIELSTAETTEN_BELEGUNG,
             'Belegungsplan der eigenen Plätze ansehen'),
        ],
    },
    {
        'label': 'Tickets', 'icon': 'confirmation_number',
        'permissions': [
            (Permission.TICKETS_ACCESS,             'Zugang'),
            (Permission.TICKETS_BEREICHE_VERWALTEN, 'Bereiche verwalten'),
        ],
    },
    {
        'label': 'Schließanlage', 'icon': 'lock',
        'permissions': [
            (Permission.SCHLIESSANLAGE_READ,      'Ansehen (Schlösser/Chips)'),
            (Permission.SCHLIESSANLAGE_OEFFNEN,   'Öffnen/Verriegeln (per App)'),
            (Permission.SCHLIESSANLAGE_VERWALTEN, 'Verwalten (Chips, Berechtigungen, Inventar)'),
            (Permission.SCHLIESSANLAGE_PROTOKOLL, 'Zutrittsprotokoll einsehen'),
        ],
    },
    {
        'label': 'Passwort-Tresor', 'icon': 'vpn_key',
        'permissions': [
            # Der Lese-/Schreibzugriff auf einzelne Tresore läuft NICHT hierüber, sondern
            # per-Tresor über die Freigaben (tresor_freigabe). Dieses Recht ist nur fürs
            # Verwalten: Tresore anlegen/löschen, Freigaben vergeben, alle Tresore sehen.
            (Permission.TRESOR_VERWALTEN, 'Verwalten (Tresore anlegen, Freigaben vergeben)'),
        ],
    },
]


def permission_groups_payload():
    """Statische Berechtigungsgruppen für die UI (Label + Keys je Gruppe)."""
    return [
        {
            'label': g['label'],
            'icon':  g['icon'],
            'permissions': [
                {'key': key, 'label': label}
                for key, label in g['permissions']
            ],
        }
        for g in PERMISSION_GROUPS
    ]


def _require_read(user):
    if not user.has_permission(Permission.PERSONEN_READ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Keine Leseberechtigung")

def _require_write(user):
    if not user.has_permission(Permission.PERSONEN_WRITE):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Keine Schreibberechtigung")

def _require_delete(user):
    if not user.has_permission(Permission.PERSONEN_DELETE):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Keine Löschberechtigung")

def _require_permissions(user):
    if not user.has_permission(Permission.PERSONEN_PERMISSIONS):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Keine Berechtigung für Berechtigungsverwaltung")


def _konto_ziel(user_id: int, user, db, *, aendern: bool = True):
    """Fremdes Konto, an dessen Zugang (Daten, Passwort, Passkeys) gearbeitet wird.

    Drei Prüfungen, die vorher fehlten bzw. nur zum Teil da waren:

    * das Recht ``personen.permissions`` überhaupt (großzügig, wie bisher),
    * der **Abteilungs-Scope**: Wer das Recht nur für eine Abteilung hat, kommt nur an
      Konten von Mitgliedern dieser Abteilung – dieselbe Regel wie
      ``personen.py::update_person_user``,
    * bei ``aendern`` die **Admin-Grenze** (:func:`authorize_admin_konto`): Ohne sie
      setzte ein Kontoverwalter einem Admin Passwort oder Login-Adresse und meldete
      sich als Admin an.
    """
    _require_permissions(user)
    require_person(user, db, user_id, Permission.PERSONEN_PERMISSIONS)
    target = db.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
    if aendern:
        authorize_admin_konto(user, target)
    return target


def _user_to_dict(u):
    return {
        'id':         u.id,
        'username':   u.username,
        'email':      u.email,
        'role':       u.role,
        'active':     u.active,
        'last_login': u.last_login,
        'last_seen':  u.last_seen,
        'version':    u.version,
        # Der Hash selbst geht nie raus – nur die Antwort auf „kann sich dieses Konto
        # überhaupt anmelden?". Ohne Mail UND ohne Passwort ist es ein Konto ohne
        # Zugang, das die Liste als solches kennzeichnet.
        'hat_passwort': bool(u.password_hash),
    }


# --- Schemas ---

class UserCreate(BaseModel):
    username: str
    # Leer erlaubt: Konto ohne Zugang (Schlüsselträger ohne App-Konto). Ein solches
    # Konto muss inaktiv sein – der UserService lehnt aktiv ohne Anmeldeweg ab.
    email: Optional[str] = None
    role: str
    active: bool = True
    password: Optional[str] = None


class UserUpdate(BaseModel):
    username: str
    email: Optional[str] = None
    role: str
    active: bool
    expected_version: int


class PasswordChange(BaseModel):
    new_password: str


class PermissionsUpdate(BaseModel):
    # Neues Format (Stufe C): Tri-State-Overrides.
    grants: list[str] | None = None
    denies: list[str] | None = None
    # Legacy-Format (vor Stufe C): nur Grants – weiterhin akzeptiert.
    permissions: list[str] | None = None


# --- Endpoints ---

@router.get("/")
def list_users(user: CurrentUser, db: DB):
    _require_read(user)
    service = UserService(db)
    return [_user_to_dict(u) for u in service.list_all()]


@router.get("/permission-groups")
def get_permission_groups(user: CurrentUser):
    _require_read(user)
    return permission_groups_payload()


def _quelle_label(src: dict) -> str:
    """Herkunft eines Rechts als Anzeigetext (wie die Chips der PermissionMatrix)."""
    if src['typ'] == 'sockel':
        return 'Sockel'
    if src['typ'] == 'funktion':
        name = src.get('funktion_name') or 'Funktion'
        return f"{name} ({src['abteilung_name']})" if src.get('abteilung_name') else name
    return 'individuell'


def rechte_uebersicht_payload(personen: list[dict], effektiv: dict, abteilung_namen: dict) -> dict:
    """Umkehrsicht der Rechte: je Permission-Key, wer es (effektiv) hat.

    personen        : [{'id', 'username', 'name', 'role', 'active'}] – lebende User
    effektiv        : user_id → EffectivePermissions
    abteilung_namen : abteilung_id → Name (für abteilungsgebundene Rechte)

    Admins zählen bewusst nicht als Inhaber: Sie haben jedes Recht über die Rolle,
    jede Zeile hätte sonst dieselben Namen. Die UI nennt sie einmal gesondert.
    """
    inhaber: dict[str, list[dict]] = {key: [] for key in Permission.all()}
    for p in personen:
        if p['role'] == 'admin':
            continue
        eff = effektiv.get(p['id'])
        if eff is None:
            continue
        for key in eff.keys():
            if key in eff.global_perms:
                scopes = 'global'
            else:
                scopes = sorted(abteilung_namen.get(a, f'#{a}') for a in eff.scoped.get(key, set()))
            quellen = sorted({_quelle_label(s) for s in eff.sources.get(key, [])})
            inhaber.setdefault(key, []).append(
                {'user_id': p['id'], 'scopes': scopes, 'quellen': quellen})
    from app.models.permission import BASE_PERMISSIONS
    return {
        'groups':   permission_groups_payload(),
        'sockel':   sorted(BASE_PERMISSIONS),
        'personen': personen,
        'inhaber':  inhaber,
    }


@router.get("/permission-overview")
def get_permission_overview(user: CurrentUser, db: DB):
    """Wer hat welches Recht? – Übersicht über alle Konten (nur Rechteverwaltung)."""
    _require_permissions(user)
    with db.conn.cursor() as cur:
        cur.execute("""
            SELECT u.id, u.username, u.role, u.active, m.vorname, m.nachname
            FROM users u
            LEFT JOIN mitglied m ON m.user_id = u.id AND m.deleted_at IS NULL
            WHERE u.deleted_at IS NULL
            ORDER BY COALESCE(m.nachname, u.username), COALESCE(m.vorname, '')
        """)
        rows = cur.fetchall()
    personen = [
        {
            'id': r['id'],
            'username': r['username'],
            'name': f"{r['nachname']}, {r['vorname']}" if r['nachname'] else None,
            'role': r['role'],
            'active': bool(r['active']),
        }
        for r in rows
    ]
    abteilung_namen = {a.id: a.name for a in db.list_abteilungen()}
    effektiv = db.permissions.get_effective_permissions_all()
    return rechte_uebersicht_payload(personen, effektiv, abteilung_namen)


@router.get("/{user_id}")
def get_user(user_id: int, user: CurrentUser, db: DB):
    _require_read(user)
    target = db.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
    return _user_to_dict(target)


@router.post("/", status_code=status.HTTP_201_CREATED)
def create_user(data: UserCreate, user: CurrentUser, db: DB):
    # Login-Account anlegen: nur mit dem Recht, Berechtigungen zu vergeben.
    _require_permissions(user)
    role = authorize_role_assignment(user, data.role)
    email = mailadresse_or_422(data.email)
    service = UserService(db)
    try:
        created = service.create(
            username=data.username,
            email=email,
            role=role,
            active=data.active,
            created_by=user.username,
            password=data.password,
            send_magic_link=data.active,
        )
        return _user_to_dict(created)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/{user_id}")
def update_user(user_id: int, data: UserUpdate, user: CurrentUser, db: DB):
    # Account-Daten ändern: nur mit dem Recht, Berechtigungen zu vergeben.
    target = _konto_ziel(user_id, user, db)
    role = authorize_role_assignment(user, data.role, current_role=target.role)
    email = mailadresse_or_422(data.email)
    service = UserService(db)
    try:
        service.update(
            user_id=user_id,
            username=data.username,
            email=email,
            role=role,
            active=data.active,
            updated_by=user.username,
            expected_version=data.expected_version,
        )
        return _user_to_dict(db.get_user_by_id(user_id))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{user_id}/password")
def change_password(user_id: int, data: PasswordChange, user: CurrentUser, db: DB):
    # Fremdes Account-Passwort setzen: nur mit dem Recht, Berechtigungen zu vergeben.
    _konto_ziel(user_id, user, db)
    service = UserService(db)
    try:
        service.change_password(user_id, data.new_password, updated_by=user.username)
        # Das Setzen des Passworts erhöht die User-version. Die neue Version mitgeben,
        # damit offene Bearbeiten-Dialoge ihr expected_version nachziehen können und
        # das anschließende Speichern nicht im Versionskonflikt endet.
        aktuell = db.get_user_by_id(user_id)
        return {"ok": True, "version": aktuell.version if aktuell else None}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(user_id: int, user: CurrentUser, db: DB):
    _require_delete(user)
    if user_id == user.id:
        raise HTTPException(status_code=400, detail="Eigenen Account nicht löschbar")
    service = UserService(db)
    try:
        service.delete(user_id, deleted_by=user.username)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _permissions_payload(target, db):
    """Effektive Rechte + Herkunft + Overrides eines Users (siehe BERECHTIGUNGEN.md)."""
    from app.models.permission import BASE_PERMISSIONS
    eff = db.permissions.get_effective_permissions(target.id)
    overrides = db.permissions.get_overrides_for_user(target.id)
    # Geerbt = aus Sockel oder Funktion (ohne individuelle Grants)
    inherited = sorted({
        key for key, srcs in eff.sources.items()
        if any(s['typ'] in ('sockel', 'funktion') for s in srcs)
    })
    effective = []
    for key in sorted(eff.keys()):
        scopes = 'global' if key in eff.global_perms else sorted(eff.scoped.get(key, set()))
        effective.append({'key': key, 'scopes': scopes})
    return {
        'user':      _user_to_dict(target),
        'base':      sorted(BASE_PERMISSIONS),
        'inherited': inherited,
        'sources':   eff.sources,
        'grants':    sorted(overrides['grants']),
        'denies':    sorted(overrides['denies']),
        'effective': effective,
    }


def _bestehende_grants(db, user_id: int) -> set[str]:
    """Bereits gesetzte individuelle Grants des Ziel-Users.

    Der Endpunkt setzt die Grants als Ganzes; geprüft wird deshalb nur, was
    *hinzukommt*. Sonst könnte ein Bearbeiter einen User, der schon ein Recht
    oberhalb seiner eigenen hat, überhaupt nicht mehr speichern – auch dann
    nicht, wenn er an diesem Recht gar nichts ändert.
    """
    return set(db.permissions.get_overrides_for_user(user_id)['grants'])


@router.get("/{user_id}/permissions")
def get_permissions(user_id: int, user: CurrentUser, db: DB):
    _require_read(user)
    target = db.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")
    return _permissions_payload(target, db)


@router.put("/{user_id}/permissions")
def set_permissions(user_id: int, data: PermissionsUpdate, user: CurrentUser, db: DB):
    _require_permissions(user)
    target = db.get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Benutzer nicht gefunden")

    valid = set(Permission.all())
    if data.grants is not None or data.denies is not None:
        grants = set(data.grants or [])
        denies = set(data.denies or [])
        unbekannt = (grants | denies) - valid
        if unbekannt:
            raise HTTPException(status_code=422, detail=f"Unbekannte Permission(s): {sorted(unbekannt)}")
        if grants & denies:
            raise HTTPException(status_code=422, detail=f"Permission gleichzeitig grant und deny: {sorted(grants & denies)}")
        # Delegationsregel: nur weitergeben, was man selbst hat. Individuelle
        # Grants wirken vereinsweit, also zählt hier auch nur das vereinsweite
        # Recht des Handelnden. Denies bleiben frei – wer Rechte *entzieht*,
        # verschafft sich keine.
        authorize_permission_delegation(user, grants - _bestehende_grants(db, user_id))
        db.permissions.set_overrides_for_user(user_id, grants, denies, actor=user.username)
    elif data.permissions is not None:
        # Legacy: nur Grants setzen (keine Denies)
        perms = set(data.permissions)
        unbekannt = perms - valid
        if unbekannt:
            raise HTTPException(status_code=422, detail=f"Unbekannte Permission(s): {sorted(unbekannt)}")
        authorize_permission_delegation(user, perms - _bestehende_grants(db, user_id))
        db.permissions.set_permissions_for_user(user_id, perms, actor=user.username)
    else:
        raise HTTPException(status_code=422, detail="grants/denies oder permissions erforderlich")

    return _permissions_payload(target, db)


# --- Passkeys eines Kontos (Admin-Sicht) ---
# Für den Notfall „Handy gestohlen/verloren": Wer Konten verwaltet, sieht die Passkeys
# eines Kontos und kann sie widerrufen. Gleiches Recht wie „Passwort setzen" – beides
# entscheidet darüber, wie man in ein fremdes Konto hineinkommt. Das Mitglied selbst
# verwaltet seine Passkeys im Profil (backend/api/passkeys.py).

@router.get("/{user_id}/passkeys")
def list_user_passkeys(user_id: int, user: CurrentUser, db: DB):
    # Nur ansehen: Die Admin-Grenze gilt fürs Ändern, der Scope aber auch hier.
    target = _konto_ziel(user_id, user, db, aendern=False)
    return [_passkey_info(r).model_dump() for r in db.webauthn.list_active_for_user(target.id)]


@router.delete("/{user_id}/passkeys/{passkey_id}")
def revoke_user_passkey(user_id: int, passkey_id: int, request: Request, user: CurrentUser, db: DB):
    target = _konto_ziel(user_id, user, db)
    if not db.webauthn.widerrufen(passkey_id, target.id, revoked_by=user.username):
        raise HTTPException(status_code=404, detail="Passkey nicht gefunden")
    _log_access(db, request, "passkey_revoked", user_id=target.id, username=target.username,
                detail=f"{passkey_id} · durch {user.username}")
    return {"ok": True}


@router.delete("/{user_id}/passkeys")
def revoke_all_user_passkeys(user_id: int, request: Request, user: CurrentUser, db: DB):
    target = _konto_ziel(user_id, user, db)
    anzahl = db.webauthn.widerrufen_alle_fuer_user(target.id, revoked_by=user.username)
    if anzahl:
        _log_access(db, request, "passkey_revoked", user_id=target.id, username=target.username,
                    detail=f"alle ({anzahl}) · durch {user.username}")
    return {"ok": True, "widerrufen": anzahl}
