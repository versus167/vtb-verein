"""Den Zugang eines Admin-Kontos ändert nur ein Admin (Sicherheitscheck 2026-12).

Vorher genügte ``personen.permissions`` – auch abteilungsgebunden –, um einem Admin
Passwort oder Login-Adresse zu setzen und sich danach als Admin anzumelden. Die
Admin-Grenze aus ``authorize_role_assignment`` (nur ein Admin vergibt das Flag)
war damit über einen Umweg ausgehebelt. Zusätzlich prüften die Endpunkte unter
``/api/users`` den Abteilungs-Scope nicht.

Geprüft wird an jeder Tür, durch die man in ein fremdes Konto kommt:
``users.py`` (Konto ändern, Passwort setzen, Passkeys) und ``personen.py``
(Konto ändern, Freischalt-Wege über ``_nur_mitgliedskonto``). Dazu der Gegencheck,
dass Admins und Nicht-Admin-Ziele weiter funktionieren.

Direkte Endpunkt-Aufrufe mit Stubs (Muster wie test_passkeys_admin_api).
"""
import sys
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from app.models.permission import BASE_PERMISSIONS, Permission  # noqa: E402
from backend.api import personen as personen_api  # noqa: E402
from backend.api import users as api  # noqa: E402

FUSSBALL, HANDBALL = 1, 2
ADMIN_ID, MITGLIED_ID, HANDBALLER_ID, OHNE_MITGLIED_ID = 1, 7, 8, 9


# --------------------------------------------------------------------- Stubs
def _kontoverwalter(scoped=None, role="mitglied"):
    """Handelnder mit personen.permissions – vereinsweit oder nur für `scoped`."""
    def allowed_abteilungen(p):
        if role == "admin" or scoped is None:
            return None
        return set(scoped) if p == Permission.PERSONEN_PERMISSIONS else set()

    return SimpleNamespace(
        id=99, username="vorstand", role=role, active=True,
        has_permission=lambda p: role == "admin" or p == Permission.PERSONEN_PERMISSIONS,
        has_permission_global=lambda p: role == "admin" or (
            scoped is None and p == Permission.PERSONEN_PERMISSIONS),
        allowed_abteilungen=allowed_abteilungen,
    )


class _Cursor:
    """Beantwortet die EXISTS-Abfrage aus scope.darf_mitglied."""

    def __init__(self, zuordnungen):
        self._zuordnungen = zuordnungen
        self._treffer = False

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params):
        mitglied_id, abteilungen = params
        self._treffer = any((mitglied_id, a) in self._zuordnungen for a in abteilungen)

    def fetchone(self):
        return {"?column?": 1} if self._treffer else None


class _WebAuthn:
    def __init__(self):
        self.widerrufen_von = []

    def list_active_for_user(self, user_id):
        return []

    def widerrufen(self, cred_id, user_id, revoked_by):
        self.widerrufen_von.append(user_id)
        return True

    def widerrufen_alle_fuer_user(self, user_id, revoked_by):
        self.widerrufen_von.append(user_id)
        return 1


def _db():
    """Admin (Fußball), Mitglied (Fußball), Handballer, Konto ohne Mitglied."""
    def konto(uid, name, role="mitglied"):
        return SimpleNamespace(id=uid, username=name, email=f"{name}@example.de", role=role,
                               active=True, last_login=None, last_seen=None, version=1,
                               password_hash="")

    konten = {
        ADMIN_ID: konto(ADMIN_ID, "admin", role="admin"),
        MITGLIED_ID: konto(MITGLIED_ID, "erika"),
        HANDBALLER_ID: konto(HANDBALLER_ID, "hans"),
        OHNE_MITGLIED_ID: konto(OHNE_MITGLIED_ID, "technik"),
    }
    mitglied_zu_user = {ADMIN_ID: 101, MITGLIED_ID: 107, HANDBALLER_ID: 108}
    zuordnungen = {(101, FUSSBALL), (107, FUSSBALL), (108, HANDBALL)}
    return SimpleNamespace(
        get_user_by_id=lambda uid: konten.get(uid),
        get_mitglied_by_user_id=lambda uid: (
            SimpleNamespace(id=mitglied_zu_user[uid]) if uid in mitglied_zu_user else None),
        conn=SimpleNamespace(cursor=lambda: _Cursor(zuordnungen)),
        webauthn=_WebAuthn(),
        access_log_repository=SimpleNamespace(log=lambda *a, **kw: None),
        permissions=SimpleNamespace(
            get_effective_permissions=lambda uid: dict.fromkeys(BASE_PERMISSIONS)),
    )


class _UserServiceStub:
    aufrufe: list = []

    def __init__(self, db):
        pass

    def change_password(self, user_id, new_password, updated_by):
        self.aufrufe.append(("password", user_id))
        return True

    def update(self, **kw):
        self.aufrufe.append(("update", kw["user_id"]))
        return True


@pytest.fixture
def user_service(monkeypatch):
    _UserServiceStub.aufrufe = []
    monkeypatch.setattr(api, "UserService", _UserServiceStub)
    return _UserServiceStub


def _request():
    return SimpleNamespace(client=SimpleNamespace(host="198.51.100.7"),
                           headers={"user-agent": "pytest"})


def _update(role="mitglied"):
    return api.UserUpdate(username="neu", email="neu@example.de", role=role,
                          active=True, expected_version=1)


# Alle Wege unter /api/users, die den Zugang eines Kontos ändern.
_AENDERN = {
    "passwort": lambda uid, u, db: api.change_password(
        uid, api.PasswordChange(new_password="geheim123"), u, db),
    # Rolle unverändert – so sieht der Angriff aus: nur Login-Adresse austauschen.
    "konto": lambda uid, u, db: api.update_user(
        uid, _update(role=db.get_user_by_id(uid).role), u, db),
    "passkey": lambda uid, u, db: api.revoke_user_passkey(uid, 1, _request(), u, db),
    "passkeys_alle": lambda uid, u, db: api.revoke_all_user_passkeys(uid, _request(), u, db),
}


# ------------------------------------------------------------ Admin-Grenze
@pytest.mark.parametrize("weg", _AENDERN)
def test_kontoverwalter_kommt_nicht_an_admin_zugang(weg, user_service):
    db = _db()
    with pytest.raises(HTTPException) as e:
        _AENDERN[weg](ADMIN_ID, _kontoverwalter(), db)
    assert e.value.status_code == 403
    assert user_service.aufrufe == [] and db.webauthn.widerrufen_von == []


@pytest.mark.parametrize("weg", _AENDERN)
def test_admin_darf_admin_zugang_aendern(weg, user_service):
    db = _db()
    _AENDERN[weg](ADMIN_ID, _kontoverwalter(role="admin"), db)


@pytest.mark.parametrize("weg", _AENDERN)
def test_kontoverwalter_darf_mitgliedskonto_weiter_aendern(weg, user_service):
    """Kein Regress: Der Regelfall „Vorstand setzt einem Mitglied das Passwort“."""
    _AENDERN[weg](MITGLIED_ID, _kontoverwalter(), _db())


def test_passkeys_eines_admins_ansehen_bleibt_erlaubt():
    """Nur ansehen verschafft keinen Zugang – die Grenze gilt fürs Ändern."""
    assert api.list_user_passkeys(ADMIN_ID, _kontoverwalter(), _db()) == []


# ---------------------------------------------------------- Abteilungs-Scope
@pytest.mark.parametrize("weg", _AENDERN)
def test_abteilungsgebundener_verwalter_nur_in_eigener_abteilung(weg, user_service):
    fussball = _kontoverwalter(scoped={FUSSBALL})
    _AENDERN[weg](MITGLIED_ID, fussball, _db())
    for fremd in (HANDBALLER_ID, OHNE_MITGLIED_ID):
        with pytest.raises(HTTPException) as e:
            _AENDERN[weg](fremd, fussball, _db())
        assert e.value.status_code == 403


def test_abteilungsgebundener_verwalter_kommt_nicht_an_admin_der_eigenen_abteilung(user_service):
    """Der Admin ist Fußballer – der Scope allein hielte den Fußball-Leiter nicht auf."""
    with pytest.raises(HTTPException) as e:
        _AENDERN["passwort"](ADMIN_ID, _kontoverwalter(scoped={FUSSBALL}), _db())
    assert e.value.status_code == 403


def test_passkeys_ansehen_beachtet_den_scope():
    with pytest.raises(HTTPException) as e:
        api.list_user_passkeys(HANDBALLER_ID, _kontoverwalter(scoped={FUSSBALL}), _db())
    assert e.value.status_code == 403


# ------------------------------------------------------- Wege über personen.py
def test_personen_konto_aendern_schont_admin():
    """PUT /api/personen/{id}/user – der Weg, den die Personen-Seite nutzt."""
    daten = personen_api.PersonUserUpdate(username="admin", email="ich@angreifer.de",
                                          role="admin", active=True, expected_version=1)
    with pytest.raises(HTTPException) as e:
        personen_api.update_person_user(ADMIN_ID, daten, _kontoverwalter(), _db())
    assert e.value.status_code == 403


def test_freischalt_wege_schonen_admin_auch_fuer_die_rechteverwaltung():
    """_nur_mitgliedskonto ließ personen.permissions vorher ohne jede Prüfung durch."""
    db = _db()
    with pytest.raises(HTTPException) as e:
        personen_api._nur_mitgliedskonto(_kontoverwalter(), db, db.get_user_by_id(ADMIN_ID))
    assert e.value.status_code == 403
    personen_api._nur_mitgliedskonto(_kontoverwalter(role="admin"), db, db.get_user_by_id(ADMIN_ID))
    personen_api._nur_mitgliedskonto(_kontoverwalter(), db, db.get_user_by_id(MITGLIED_ID))
