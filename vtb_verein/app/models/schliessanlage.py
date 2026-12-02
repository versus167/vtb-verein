"""
Datenmodelle für die Zutrittskontrolle / das Schließsystem (TT-Lock), Schema v57.

Die App ist Orchestrierungsschicht über der TTLock-Cloud (Quelle der Wahrheit):

- TTLockKonto:      Single-Row-Laufzeitstatus (Tokens/Sync) des einen Vereinskontos.
- TuerSchloss:      gespiegeltes Schloss-Inventar inkl. Status (Akku, letztes Event).
- SchluesselChip:   physischer Chip ↔ Mitglied (ausgegeben) ODER Standort (Pool-Chip).
- TuerBerechtigung: Chip an einem Schloss = eine TTLock-IC-Card (pro Schloss eigene cardId).
- TuerZutrittLog:   append-only Zutrittslog (dedupe über ttlock_record_id = recordId).

Ausnahme: ein Schloss mit `quelle='extern'` hängt NICHT an der Cloud (eigene Anlage,
gleiche Chips). Dort gibt es keine lockId, keine recordId und kein Fernöffnen – sein
Log kommt per CSV-Import und wird über `SchluesselChip.externe_kennung` auf Chip →
Mitglied aufgelöst (s. `services/zutritt_import_service.py`).

`record_type` ist der TTLock-Code der Öffnungs-/Verriegelungsmethode; `record_type_label`
mappt ihn auf einen lesbaren Text (vollständiger Schlüssel aus der TTLock-Doc, 2026-06).
"""
from dataclasses import dataclass
from typing import Optional


# recordType → lesbare Methode. Vollständig aus der TTLock-Doc
# (euopen.ttlock.com/doc/api/v3/lockRecord/list). Unbekannte Codes → '?<n>'.
RECORD_TYPES: dict[int, str] = {
    1: 'App',
    2: 'Parklücke berührt',
    3: 'Gateway (remote)',
    4: 'Passcode',
    5: 'Parksperre hoch',
    6: 'Parksperre runter',
    7: 'IC-Karte',
    8: 'Fingerprint',
    9: 'Armband',
    10: 'mech. Schlüssel',
    11: 'Bluetooth-Verriegeln',
    12: 'Gateway (remote)',
    29: 'Unerwartet entriegelt',
    30: 'Türmagnet zu',
    31: 'Türmagnet auf',
    32: 'Von innen geöffnet',
    33: 'Verriegelt (Fingerprint)',
    34: 'Verriegelt (Passcode)',
    35: 'Verriegelt (IC-Karte)',
    36: 'Verriegelt (mech. Schlüssel)',
    37: 'Fernbedienung',
    44: 'Sabotage-Alarm',
    45: 'Auto-Lock',
    46: 'Entriegeln (Unlock-Key)',
    47: 'Verriegeln (Lock-Key)',
    48: 'Mehrf. Falsch-Passcode',
}

# recordType-Codes, die ein Öffnen per IC-Karte sind (Kartennummer → Chip auflösbar).
IC_CARD_RECORD_TYPES = frozenset({7, 35})

# Sicherheitsrelevante recordType-Codes → Benachrichtigung an Admins (Phase 4).
# 44 = Sabotage-Alarm, 48 = mehrfach falscher Passcode.
ALARM_RECORD_TYPES = frozenset({44, 48})

# recordType-Codes, die ein ÖFFNEN sind – die Grundgesamtheit der Auswertung (#161).
# Bewusst eine Positivliste: Verriegeln (11, 33–36, 47), Türmagnet (30/31), Parksperre
# (2, 5, 6), Auto-Lock (45) und Alarme (44/48) sind keine Öffnungen und würden die
# Rangliste sonst verfälschen. Unbekannte Codes zählen nicht mit; Zeilen aus einer
# Fremdanlage ohne erkannten Typ (record_type IS NULL, quelle='extern') schon – das
# betrifft nur Altbestand: Seit der Import Nicht-Öffnungen aussortiert
# (`extern_ist_oeffnung`), schreibt er solche Zeilen nicht mehr.
OEFFNUNG_RECORD_TYPES = frozenset({1, 3, 4, 7, 8, 9, 10, 12, 29, 32, 37, 46})

# recordType-Codes einer Gateway-Fernöffnung (v3/lock/unlock). Öffnungen über UNSERE App
# laufen so und erscheinen in der Cloud nur unter dem TTLock-Sammelkonto – der auslösende
# VTB-User lässt sich per Korrelation mit dem access_log ('schliessanlage_unlock')
# auflösen (Phase-5-Teil B). 3/12 = „Gateway (remote)".
GATEWAY_REMOTE_RECORD_TYPES = frozenset({3, 12})

# Herkunft eines Schlosses bzw. einer Log-Zeile. 'ttlock' = an der Cloud (Inventar/Logs
# kommen aus dem Sync); 'extern' = eigenständige Fremdanlage, die nur dieselben Chips
# akzeptiert (Tor-Einfahrt) – ihr Log kommt per CSV-Import, Fernöffnen gibt es dort nicht.
QUELLE_TTLOCK = 'ttlock'
QUELLE_EXTERN = 'extern'

# 'Unlock Type' der Fremdanlage → TTLock-recordType. Der Import führt die fremden
# Bezeichnungen auf dieselben Codes zurück, damit Auswertung und Anzeige nicht je
# Herkunft zwei Vokabulare kennen müssen; der Originaltext bleibt in `raw` erhalten.
_EXTERN_UNLOCK_TYPES: tuple[tuple[str, int], ...] = (
    ('karte', 7),          # 'Karte entsperren'
    ('card', 7),
    ('finger', 8),
    ('passwort', 4),
    ('passcode', 4),
    ('code', 4),
    ('app', 1),
    ('schlüssel', 10),
    ('key', 10),
)


def extern_record_type(unlock_type: Optional[str]) -> Optional[int]:
    """'Unlock Type' aus dem Fremd-Export auf einen recordType abbilden; None,
    wenn die Bezeichnung unbekannt ist (dann trägt nur `methode` den Originaltext)."""
    text = (unlock_type or '').strip().lower()
    if not text:
        return None
    for stichwort, code in _EXTERN_UNLOCK_TYPES:
        if stichwort in text:
            return code
    return None


def extern_ist_oeffnung(unlock_type: Optional[str]) -> bool:
    """Ist eine Zeile des Fremd-Exports ein Öffnen? Positivliste über den recordType:
    Die Anlage exportiert je nach Filter auch Zustandsmeldungen ('Sperrstatus' –
    ohne Konto, ohne Chip), und die dürfen nicht als Zutritt im Protokoll landen.
    Ein unbekannter Typ zählt deshalb NICHT als Öffnung; der Import-Bericht nennt
    ihn mit Anzahl, damit eine echte neue Öffnungsart auffällt und ergänzt wird."""
    return extern_record_type(unlock_type) in OEFFNUNG_RECORD_TYPES


# Credential-Typen am Schloss (read-only Inventar, 1:1 aus der Cloud gespiegelt).
CRED_FINGERPRINT = 'fingerprint'
CRED_PASSCODE = 'passcode'
CRED_EKEY = 'ekey'
CRED_IC = 'ic'
CREDENTIAL_TYPEN = (CRED_FINGERPRINT, CRED_PASSCODE, CRED_EKEY, CRED_IC)

CREDENTIAL_TYP_LABELS: dict[str, str] = {
    CRED_FINGERPRINT: 'Fingerprint',
    CRED_PASSCODE: 'Passcode',
    CRED_EKEY: 'App-/eKey',
    CRED_IC: 'IC-Karte',
}


def credential_typ_label(typ: Optional[str]) -> str:
    """Lesbarer Text zu einem Credential-Typ; Unbekanntes unverändert zurück."""
    return CREDENTIAL_TYP_LABELS.get(typ or '', typ or '-')

# Chip-Status
CHIP_AKTIV = 'aktiv'
CHIP_GESPERRT = 'gesperrt'
CHIP_VERLOREN = 'verloren'

# Berechtigungs-Sync-Status (Chip ↔ Schloss-Card in der Cloud)
SYNC_PENDING = 'pending'
SYNC_AKTIV = 'aktiv'
SYNC_FEHLER = 'fehler'
SYNC_GESPERRT = 'gesperrt'


def record_type_label(record_type: Optional[int]) -> str:
    """Lesbarer Text zu einem recordType; unbekannte Codes als '?<n>'."""
    if record_type is None:
        return '-'
    return RECORD_TYPES.get(record_type, f'?{record_type}')


@dataclass
class TTLockKonto:
    """Laufzeitstatus des einen Vereins-TTLock-Kontos (Secrets liegen NUR in der Env)."""
    id: Optional[int] = None
    endpoint: str = 'https://euapi.ttlock.com'
    ttlock_uid: Optional[int] = None
    access_token: Optional[str] = None
    refresh_token: Optional[str] = None
    token_expires_at: Optional[str] = None
    letzter_sync_at: Optional[str] = None
    # Takt-Merker des Sync-Sidecars (#61) – getrennt vom angezeigten `letzter_sync_at`,
    # weil an ihnen die Fälligkeit der beiden Läufe hängt.
    letzter_voll_sync_at: Optional[str] = None
    letzter_log_sync_at: Optional[str] = None
    version: int = 1
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None


@dataclass
class TuerSchloss:
    """Gespiegeltes Schloss/Tür-Inventar (aus v3/lock/list) oder externes Schloss."""
    id: Optional[int] = None
    ttlock_lock_id: Optional[int] = None          # NULL bei quelle='extern'
    quelle: str = QUELLE_TTLOCK
    name: str = ""
    standort: Optional[str] = None
    abteilung_id: Optional[int] = None            # NULL = vereinsweit (Scope)
    ttlock_gateway_id: Optional[int] = None
    gateway_online: Optional[bool] = None         # aus v3/gateway/list (isOnline)
    lock_mac: Optional[str] = None
    akku_prozent: Optional[int] = None
    akku_stand_at: Optional[str] = None
    aktiv: bool = True
    notiz: Optional[str] = None
    letzter_log_serverdate: Optional[int] = None  # Sync-Cursor (ms)
    letztes_event_at: Optional[str] = None        # Status-Snapshot (letzter Schließvorgang)
    letztes_event_type: Optional[int] = None
    # Offene Akku-Meldung: Nummer des automatisch erzeugten Tickets (v110). Gesetzt,
    # solange der Akku unter der eingestellten Schwelle liegt – verhindert, dass
    # jeder Sync-Lauf ein weiteres Ticket erzeugt. Bewusst ohne FK auf `tickets`
    # (s. database.py): zeigt der Merker nach einem Prune ins Leere, ist das folgenlos.
    akku_ticket_id: Optional[int] = None
    # per Subquery befüllt: seit wann gilt der aktuelle gateway_online-Status (#82)
    gateway_online_seit: Optional[str] = None
    # per Subquery befüllt: wer den letzten Vorgang ausgelöst hat (Mitglied > Chip >
    # Cloud-Credential-Name > TTLock-Konto) — Anzeige "vor 12 min · IC-Karte – Max M."
    letztes_event_wer: Optional[str] = None
    # per JOIN befüllt (Anzeige)
    abteilung_name: Optional[str] = None
    version: int = 1
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None
    deleted_at: Optional[str] = None
    deleted_by: Optional[str] = None



# Grenzen des Sync-Takts (#61). Die Untergrenzen schützen die TTLock-Cloud vor einem
# versehentlich sehr engen Takt, die Obergrenzen den Verein vor einer Anlage, die sich
# faktisch nicht mehr meldet: Bei 6 h ist ein Alarm im ungünstigsten Fall sechs Stunden
# alt, bevor ihn jemand sieht.
SYNC_INTERVALL_STUNDEN_MIN, SYNC_INTERVALL_STUNDEN_MAX = 1, 6
LOGS_INTERVALL_MINUTEN_MIN, LOGS_INTERVALL_MINUTEN_MAX = 5, 240


@dataclass
class SchliessanlageEinstellungen:
    """Stammdaten des Bereichs Schließanlage (Single-Row, id=1).

    Zwei Dinge: die Akku-Überwachung – wohin eine automatische Meldung geht und ab
    welchem Ladestand sie fällig ist (`akku_ticket_bereich_id` ist gleichzeitig der
    Ein-/Aus-Schalter, ohne Bereich wird kein Ticket erzeugt) – und der Takt des
    Hintergrund-Syncs.

    Der Takt hat zwei Werte, weil der Sync zwei verschieden teure Hälften hat: Der
    volle Lauf spiegelt Inventar, IC-Karten und Credentials und prüft Soll gegen Ist;
    der Log-Lauf holt nur die Zutrittslogs – und damit die Alarme. Deshalb kann der
    Log-Takt eng sein, ohne dass die teuren Abfragen häufiger laufen.
    """
    id: int = 1
    akku_ticket_bereich_id: Optional[int] = None
    akku_ticket_schwelle: int = 20
    akku_ticket_prioritaet: str = "normal"
    sync_intervall_stunden: int = 4
    logs_intervall_minuten: int = 15
    version: int = 1
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None


@dataclass
class SchluesselChip:
    """Physischer Chip ↔ Inhaber (Mitglied ODER Benutzer) ODER Standort (Pool-Chip)."""
    id: Optional[int] = None
    kartennummer: str = ""
    bezeichnung: Optional[str] = None
    # Kontoname desselben Chips in einer Fremdanlage ('Unlock Account' im Tor-Export) –
    # nur darüber lässt sich deren Log auf Chip → Mitglied auflösen.
    externe_kennung: Optional[str] = None
    mitglied_id: Optional[int] = None             # Inhaber, falls personalisiert ausgegeben
    # Inhaber ohne Mitgliedsdatensatz (Platzwart, Hausmeister, Gastverein): App-Konto
    # statt Mitgliedschaft. Immer nur EINES von beiden – wer beides ist, hängt am
    # Mitglied (dort hängen Log-Auflösung und Self-Service).
    user_id: Optional[int] = None
    aufbewahrungsort: Optional[str] = None        # Standard-Standort, falls nicht personalisiert
    status: str = CHIP_AKTIV
    # per JOIN befüllt (Anzeige)
    mitglied_vorname: Optional[str] = None
    mitglied_nachname: Optional[str] = None
    mitgliedsnummer: Optional[int] = None
    user_username: Optional[str] = None
    version: int = 1
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None
    deleted_at: Optional[str] = None
    deleted_by: Optional[str] = None


@dataclass
class ChipGruppe:
    """Rechtegruppe: bündelt Schlösser und wird Chips dauerhaft zugeordnet (#169).

    Am Schloss selbst gibt es keine Gruppen – TTLock kennt nur die einzelne
    IC-Karte. Die Gruppe ist der SOLL-Zustand, aus dem der Abgleich die
    `TuerBerechtigung`en anlegt und entzieht."""
    id: Optional[int] = None
    name: str = ""
    beschreibung: Optional[str] = None
    # per Subquery befüllt (Anzeige/Übersicht)
    anzahl_schloesser: int = 0
    anzahl_chips: int = 0
    # nur im Detail befüllt
    schloss_ids: Optional[list[int]] = None
    version: int = 1
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None
    deleted_at: Optional[str] = None
    deleted_by: Optional[str] = None


@dataclass
class TuerBerechtigung:
    """Chip an einem Schloss = eine TTLock-IC-Card (pro Schloss eigene cardId)."""
    id: Optional[int] = None
    chip_id: int = 0
    schloss_id: int = 0
    ttlock_card_id: Optional[int] = None          # cardId (pro Schloss), NULL solange pending
    gueltig_von: Optional[str] = None             # NULL = unbefristet
    gueltig_bis: Optional[str] = None
    sync_status: str = SYNC_PENDING
    sync_fehler: Optional[str] = None
    erteilt_von: Optional[int] = None
    # Herkunft: aus welcher Rechtegruppe stammt diese Berechtigung (#169). NULL =
    # von Hand erteilt – daran rührt der Gruppen-Abgleich nie.
    gruppe_id: Optional[int] = None
    # per JOIN befüllt (Anzeige)
    gruppe_name: Optional[str] = None
    schloss_name: Optional[str] = None
    chip_bezeichnung: Optional[str] = None
    kartennummer: Optional[str] = None
    # Status des Chips (aktiv/gesperrt/verloren). Er entscheidet, ob diese Zeile
    # überhaupt eine Tür öffnet – deshalb gehört er in jede Berechtigungsliste:
    # Ohne ihn stünde an der Tür eines verlorenen Chips weiter „aktiv".
    chip_status: Optional[str] = None
    mitglied_id: Optional[int] = None
    mitglied_vorname: Optional[str] = None
    mitglied_nachname: Optional[str] = None
    version: int = 1
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None
    deleted_at: Optional[str] = None
    deleted_by: Optional[str] = None


@dataclass
class TuerAppBerechtigung:
    """Kurzzeitige App-Betätigungs-Berechtigung: User darf Schloss befristet per App
    öffnen – ohne Chip (Self-Service-Sonderfall, getrennt von TuerBerechtigung)."""
    id: Optional[int] = None
    user_id: int = 0
    schloss_id: int = 0
    gueltig_von: Optional[str] = None             # NULL = ab sofort
    gueltig_bis: Optional[str] = None             # NULL = unbefristet
    grund: Optional[str] = None
    erteilt_von: Optional[int] = None
    # per JOIN befüllt (Anzeige)
    schloss_name: Optional[str] = None
    user_username: Optional[str] = None
    erteilt_von_username: Optional[str] = None
    version: int = 1
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None
    deleted_at: Optional[str] = None
    deleted_by: Optional[str] = None


@dataclass
class TuerCredential:
    """Read-only gespiegeltes Credential am Schloss (Fingerprint/Passcode/eKey/IC-Karte).

    Cloud-Mirror: je Schloss + Typ wird die TTLock-Liste 1:1 gespiegelt, damit auch
    Credential-Typen sichtbar werden, die NICHT über unsere App liefen (Fingerprints/
    Funk-Keys = bisheriger blinder Fleck). Kein History/Soft-Delete – pro Schloss+Typ
    ersetzt der Sync die Cloud-Liste autoritativ. Dazwischen zieht die App nach, was
    sie selbst ans Schloss geschrieben hat (nur IC-Karten), damit der Soll-Ist-Abgleich
    nicht bis zum nächsten Sync eine erledigte Abweichung behauptet."""
    id: Optional[int] = None
    schloss_id: int = 0
    typ: str = CRED_FINGERPRINT                    # fingerprint | passcode | ekey | ic
    ttlock_credential_id: Optional[int] = None     # fingerprintId/keyboardPwdId/keyId/cardId
    name: Optional[str] = None                     # *Name aus der Cloud
    detail: Optional[str] = None                   # eKey-User / Kartennummer (typabhängig)
    gueltig_von: Optional[str] = None              # aus startDate (ms) – NULL = unbefristet
    gueltig_bis: Optional[str] = None              # aus endDate (ms)
    gesehen_am: Optional[str] = None               # letzter Sync, der das Credential bestätigte
    raw: Optional[dict] = None
    created_at: Optional[str] = None
    # per JOIN befüllt (Anzeige)
    schloss_name: Optional[str] = None


@dataclass
class TuerZutrittLog:
    """Append-only Zutrittslog.

    Zwei Herkünfte, eine Tabelle: TTLock-Records (aus v3/lockRecord/list, dedupe über
    `ttlock_record_id`) und importierte Zeilen einer Fremdanlage (`quelle='extern'`,
    dedupe über Schloss + `lock_date` + `extern_konto`). Alles darunter – Auswertung,
    Anzeige, Prune – behandelt beide gleich."""
    id: Optional[int] = None
    ttlock_record_id: Optional[int] = None        # NULL bei quelle='extern'
    schloss_id: int = 0
    quelle: str = QUELLE_TTLOCK
    extern_konto: Optional[str] = None            # 'Unlock Account' der Fremdanlage
    record_type: Optional[int] = None
    record_type_from_lock: Optional[int] = None
    methode: Optional[str] = None                 # record_type_label(record_type)
    erfolg: Optional[bool] = None
    credential: Optional[str] = None              # keyboardPwd (Kartennummer/Passcode)
    key_name: Optional[str] = None
    ttlock_username: Optional[str] = None
    chip_id: Optional[int] = None                 # aufgelöst, falls Kartennummer matcht
    mitglied_id: Optional[int] = None             # aufgelöst über Chip
    # Inhaber ohne Mitgliedsdatensatz – wie `mitglied_id` eine Momentaufnahme beim
    # Einfügen. Bewusst nicht über den heutigen `schluessel_chip.user_id` hergeleitet:
    # ein weitergegebener Chip schriebe sonst alte Öffnungen dem neuen Inhaber zu.
    user_id: Optional[int] = None
    lock_date: Optional[str] = None               # Ereigniszeit am Schloss
    server_date: Optional[int] = None             # serverDate (ms) – Cursor-Basis
    raw: Optional[dict] = None
    created_at: Optional[str] = None
    # per JOIN befüllt (Anzeige)
    schloss_name: Optional[str] = None
    chip_bezeichnung: Optional[str] = None
    mitglied_vorname: Optional[str] = None
    mitglied_nachname: Optional[str] = None
    user_username: Optional[str] = None           # zu user_id (Anzeige)


@dataclass
class TuerSchlossStatusLog:
    """Append-only Konnektivitäts-Log je Schloss (#82): ein Eintrag je online↔offline-
    Wechsel. `online` ist tri-state (TRUE/FALSE/NULL=unbekannt); `geaendert_am` = seit
    wann dieser Status gilt."""
    id: Optional[int] = None
    schloss_id: int = 0
    online: Optional[bool] = None
    geaendert_am: Optional[str] = None
    created_at: Optional[str] = None
