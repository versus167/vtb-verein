'''
TicketService - Business-Logik für das Ticket-System

Phase 4.1 - Ticket-System Repository & Service
Phase 4.2 - berechtigung_repo hinzugefügt
fix     - list_by_assigned → list_by_zugewiesen
        - list_by_reporter → list_by_gemeldet
        - closed_at → geschlossen_am
'''

import io
from datetime import datetime
from typing import TYPE_CHECKING, Optional
from app.models.ticket import (
    Ticket, TicketKommentar, TicketAnhang, TicketBereich, TicketKategorie,
    TicketStatus, TicketTeilnehmer
)
from app.db.ticket_repository import TicketRepository
from app.db.ticket_kommentar_repository import TicketKommentarRepository
from app.db.ticket_anhang_repository import TicketAnhangRepository
from app.db.ticket_bereich_repository import TicketBereichRepository
from app.db.ticket_kategorie_repository import TicketKategorieRepository
from app.db.ticket_teilnehmer_repository import TicketTeilnehmerRepository
from app.db.ticket_bereich_berechtigung_repository import TicketBereichBerechtigungRepository
from app.db.ticket_zugriff_log_repository import TicketZugriffLogRepository
from app.db.user_repository import UserRepository

if TYPE_CHECKING:
    from app.services.anhang_service import AnhangService
    from app.services.push_service import PushService


class TicketNichtGefundenError(Exception):
    pass


class UngueltigerStatusWechselError(Exception):
    pass


# Erlaubte Statusübergänge
#
# Aus einem abgeschlossenen Ticket führt genau ein Weg zurück: 'offen' (#136).
# Ein Fehlgriff auf „Erledigt" soll keine Sackgasse sein – wer schließen darf,
# darf auch wieder öffnen. Bewusst nur nach 'offen' statt zurück in den vorigen
# Status: welcher das war, steht im Verlauf; ein Ticket, das gerade wieder
# aufgemacht wurde, ist offen und nicht „schon eingeplant".
STATUS_UEBERGAENGE: dict[str, list[str]] = {
    TicketStatus.OFFEN:       [TicketStatus.IN_PRUEFUNG, TicketStatus.ERLEDIGT, TicketStatus.ABGELEHNT],
    TicketStatus.IN_PRUEFUNG: [TicketStatus.EINGEPLANT, TicketStatus.RUECKFRAGE, TicketStatus.ERLEDIGT, TicketStatus.ABGELEHNT],
    TicketStatus.EINGEPLANT:  [TicketStatus.IN_PRUEFUNG, TicketStatus.ERLEDIGT],
    TicketStatus.RUECKFRAGE:  [TicketStatus.IN_PRUEFUNG, TicketStatus.ABGELEHNT],
    TicketStatus.ERLEDIGT:    [TicketStatus.OFFEN],
    TicketStatus.ABGELEHNT:   [TicketStatus.OFFEN],
}


class TicketService:

    def __init__(
        self,
        ticket_repo: TicketRepository,
        kommentar_repo: TicketKommentarRepository,
        anhang_repo: TicketAnhangRepository,
        bereich_repo: TicketBereichRepository,
        kategorie_repo: TicketKategorieRepository,
        teilnehmer_repo: TicketTeilnehmerRepository,
        berechtigung_repo: TicketBereichBerechtigungRepository,
        user_repo: UserRepository,
        anhang_service: "AnhangService | None" = None,
        push_service: "PushService | None" = None,
        zugriff_log_repo: "TicketZugriffLogRepository | None" = None,
    ):
        self._ticket_repo = ticket_repo
        self._kommentar_repo = kommentar_repo
        self._anhang_repo = anhang_repo
        self._bereich_repo = bereich_repo
        self._kategorie_repo = kategorie_repo
        self._teilnehmer_repo = teilnehmer_repo
        self._berechtigung_repo = berechtigung_repo
        self._user_repo = user_repo
        self._anhang_service = anhang_service
        self._push_service = push_service
        self._zugriff_log_repo = zugriff_log_repo

    # -----------------------------------
    # Benachrichtigungen (intern)
    # -----------------------------------

    def _notify(self, user_ids: list[int], exclude_user_id: Optional[int], title: str,
                message: str, url: str = '/') -> None:
        """Lädt User-Objekte (im Request-Thread) und stößt den Versand nicht-blockierend an;
        überspringt den auslösenden User. Der eigentliche SMTP-/Matrix-Versand läuft im
        Hintergrund, damit ein hängender Mailserver den Request nicht ausbremst. `url` ist
        das Deep-Link-Ziel des Push-Klicks (#117: direkt ins betroffene Ticket)."""
        from app.services.notification_service import NotificationService
        seen: set[int] = set()
        for uid in user_ids:
            if uid is None or uid in seen or uid == exclude_user_id:
                continue
            seen.add(uid)
            user = self._user_repo.get_by_id(uid)
            if user and user.active:
                NotificationService.send_notification_async(
                    user, title, message, push_service=self._push_service, url=url)

    @staticmethod
    def _ticket_url(ticket_id: int) -> str:
        """Deep-Link auf ein einzelnes Ticket (öffnet den Detail-Dialog, #117)."""
        return f"/tickets?ticket={ticket_id}"

    def _bereich_user_ids(self, bereich_id: Optional[int]) -> list[int]:
        """User-IDs mit bearbeiten- oder schliessen-Recht im Bereich."""
        if not bereich_id:
            return []
        return self._berechtigung_repo.list_user_ids_bearbeiten_oder_schliessen(bereich_id)

    def _ticket_empfaenger(self, ticket: Ticket) -> list[int]:
        """Ersteller + Zugewiesener + Teilnehmer + Kommentatoren + Bereich-User
        (bearbeiten/schliessen)."""
        ids = []
        if ticket.gemeldet_von:
            ids.append(ticket.gemeldet_von)
        if ticket.zugewiesen_an:
            ids.append(ticket.zugewiesen_an)
        for t in self._teilnehmer_repo.list_by_ticket(ticket.id):
            ids.append(t.user_id)
        ids += self._kommentator_ids(ticket)
        ids += self._bereich_user_ids(ticket.bereich_id)
        return ids

    def _kommentator_ids(self, ticket: Ticket) -> list[int]:
        """Wer mitkommentiert hat, bleibt auf dem Laufenden (#206).

        Abgeleitet aus den Kommentaren statt als eigene Teilnahme gespeichert –
        so zählen auch Kommentare von vor der Einführung, ohne Nachtrag. Bei einem
        internen Ticket (#178) nur, wer es weiterhin lesen darf: Wer seither sein
        Bereichsrecht verloren hat, liest sonst über die Meldungen weiter mit.
        """
        ids = self._kommentar_repo.list_autor_ids(ticket.id)
        if not ticket.intern:
            return ids
        return [uid for uid in ids if self._darf_internes_ticket_lesen(ticket, uid)]

    def _darf_internes_ticket_lesen(self, ticket: Ticket, user_id: int) -> bool:
        """Leserecht an einem internen Ticket – Gegenstück zu ``_can_read`` im
        API-Router (backend/api/tickets.py), dort mit geladenem User-Objekt."""
        if user_id in (ticket.gemeldet_von, ticket.zugewiesen_an):
            return True
        if ticket.bereich_id and self._berechtigung_repo.user_hat_bereichsrecht(
                ticket.bereich_id, user_id):
            return True
        user = self._user_repo.get_by_id(user_id)
        return bool(user and user.role == 'admin')

    def _actor_id(self, username: str) -> Optional[int]:
        """Konvertiert Username-String in User-ID für Ausschluss-Logik."""
        user = self._user_repo.get_by_username(username)
        return user.id if user else None

    # -----------------------------------
    # Tickets
    # -----------------------------------

    def get_ticket(self, id: int) -> Ticket:
        ticket = self._ticket_repo.get(id)
        if not ticket:
            raise TicketNichtGefundenError(f"Ticket #{id} nicht gefunden.")
        return ticket

    def list_tickets(
        self,
        status: Optional[str] = None,
        assigned_to: Optional[int] = None,
        reporter: Optional[int] = None,
    ) -> list[Ticket]:
        if status:
            tickets = self._ticket_repo.list_by_status(status)
        elif assigned_to:
            tickets = self._ticket_repo.list_by_zugewiesen(assigned_to)
        elif reporter:
            tickets = self._ticket_repo.list_by_gemeldet(reporter)
        else:
            tickets = self._ticket_repo.list_all()
        return tickets

    def ids_ungelesen(self, user) -> set[int]:
        """Welche offenen Tickets hat dieser Benutzer noch nicht geöffnet? (#179)

        „Seine" Tickets sind die ihm zugewiesenen und die aus Bereichen, in denen er
        bearbeiten oder schließen darf – derselbe Kreis, aus dem sich auch die
        Aufgabenzahl speist. Ein reiner Leser bekommt keine Ungelesen-Markierung:
        Er ist für nichts zuständig, ihn würde sie nur behelligen.
        """
        bereiche = [b["bereich_id"]
                    for b in self._berechtigung_repo.list_berechtigungen_fuer_user(user.id)
                    if b.get("darf_bearbeiten") or b.get("darf_schliessen")]
        return self._ticket_repo.ids_ungelesen_fuer(user.id, bereiche)

    def ids_kommentiert(self, user_id: int) -> set[int]:
        """Tickets, an denen dieser Benutzer mitkommentiert hat – sie zählen im
        Listenfilter „Nur meine" mit (#206)."""
        return self._kommentar_repo.ticket_ids_mit_kommentar_von(user_id)

    def list_unbeachtet(self) -> list[Ticket]:
        """Offene Tickets, die noch KEIN Verantwortlicher geöffnet hat (#179).

        Grundlage der Erinnerungen: Sichten von Melder oder Unbeteiligten zählen
        nicht – erst wenn jemand aus dem zuständigen Kreis hineingesehen hat, gilt
        das Ticket als angekommen.
        """
        return self._ticket_repo.list_unbeachtet()

    def list_stillstehend(self) -> list[Ticket]:
        """Offene Tickets, die jemand gesehen hat und an denen seither nichts
        geschieht (#179-Nachgang) – mit `stillstand_seit` je Ticket.

        Das Gegenstück zu :meth:`list_unbeachtet`: nicht „hat überhaupt jemand
        hingesehen?", sondern „ist seit dem Hinsehen etwas passiert?".
        """
        return self._ticket_repo.list_stillstehend()

    def zustaendige_empfaenger(self, ticket: Ticket) -> list[int]:
        """Wen eine Erinnerung zum liegen gebliebenen Ticket angeht (#179-Nachgang).

        Vorrang-Regel wie bei :meth:`anzahl_zustaendig`: Ist jemand zugewiesen, ist
        er es – dann bekommen nicht alle Bereichs-Bearbeiter eine Mahnung über eine
        Aufgabe, die sie nicht übernommen haben. Ohne Zuweisung liegt das Ticket
        beim ganzen Kreis, und der wird als Ganzes erinnert.

        Bewusst ANDERS als bei der Unbeachtet-Erinnerung: Solange niemand hingesehen
        hat, ist auch nichts verteilt – dort geht die Mahnung an alle.
        """
        if ticket.zugewiesen_an:
            return [ticket.zugewiesen_an]
        return list(dict.fromkeys(self._bereich_user_ids(ticket.bereich_id)))

    def list_tickets_with_counts(self, nur_geloeschte: bool = False) -> list[Ticket]:
        return self._ticket_repo.list_all_with_counts(nur_geloeschte=nur_geloeschte)

    def create_ticket(self, ticket: Ticket, created_by: str, notify: bool = True) -> Ticket:
        created = self._ticket_repo.create(ticket, created_by)
        if notify:
            bereich_ids = self._bereich_user_ids(created.bereich_id)
            empfaenger = list({*bereich_ids, *([ created.zugewiesen_an] if created.zugewiesen_an else [])})
            self._notify(empfaenger, self._actor_id(created_by),
                         f"🎫 Neues Ticket #{created.id}",
                         f"{created.titel or ''}\n\nErstellt von: {created_by}",
                         url=self._ticket_url(created.id))
        return created

    def update_ticket(self, ticket: Ticket, updated_by: str, notify_as_new: bool = False) -> bool:
        old = self._ticket_repo.get(ticket.id)
        result = self._ticket_repo.update(ticket, updated_by)
        if result and notify_as_new:
            bereich_ids = self._bereich_user_ids(ticket.bereich_id)
            empfaenger = list({*bereich_ids, *([ ticket.zugewiesen_an] if ticket.zugewiesen_an else [])})
            self._notify(empfaenger, self._actor_id(updated_by),
                         f"🎫 Neues Ticket #{ticket.id}",
                         f"{ticket.titel or ''}\n\nErstellt von: {updated_by}",
                         url=self._ticket_url(ticket.id))
        if result and old and old.zugewiesen_an != ticket.zugewiesen_an and ticket.zugewiesen_an:
            self._notify([ticket.zugewiesen_an], self._actor_id(updated_by),
                         f"🎫 Ticket #{ticket.id} zugewiesen",
                         f"Dir wurde Ticket \"{ticket.titel}\" zugewiesen.\n\nZugewiesen von: {updated_by}",
                         url=self._ticket_url(ticket.id))
        return result

    def change_status(self, ticket: Ticket, new_status: str, changed_by: str, version: int) -> bool:
        """Statuswechsel mit Übergangsprüfung. Setzt den Abschluss-Stempel
        (geschlossen_am/geschlossen_von) beim Abschließen und räumt ihn beim
        Wiederöffnen wieder weg – ein wieder geöffnetes Ticket ist nicht
        geschlossen, auch nicht „zuletzt geschlossen am".

        Erwartet das bereits geladene Ticket (der Aufrufer hat es ohnehin für die
        Rechteprüfung geladen) – spart einen zusätzlichen DB-Roundtrip."""
        alter_status = ticket.status
        erlaubt = STATUS_UEBERGAENGE.get(alter_status, [])
        if new_status not in erlaubt:
            raise UngueltigerStatusWechselError(
                f"Statuswechsel von '{alter_status}' nach '{new_status}' nicht erlaubt."
            )
        actor_id = self._actor_id(changed_by)
        ticket.status = new_status
        ticket.version = version
        wird_geschlossen = new_status in TicketStatus.ABGESCHLOSSEN
        wird_geoeffnet = alter_status in TicketStatus.ABGESCHLOSSEN and not wird_geschlossen
        if wird_geschlossen:
            ticket.geschlossen_am = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            ticket.geschlossen_von = actor_id
        elif wird_geoeffnet:
            ticket.geschlossen_am = None
            ticket.geschlossen_von = None
        result = self._ticket_repo.update(ticket, changed_by)
        if result:
            label = TicketStatus.LABELS.get(new_status, new_status)
            titel = (f"🎫 Ticket #{ticket.id} wieder geöffnet" if wird_geoeffnet
                     else f"🎫 Ticket #{ticket.id} → {label}")
            text = (f"\"{ticket.titel}\" wurde wieder geöffnet." if wird_geoeffnet
                    else f"Status von \"{ticket.titel}\" wurde auf \"{label}\" geändert.")
            self._notify(self._ticket_empfaenger(ticket), actor_id,
                         titel,
                         f"{text}\n\nGeändert von: {changed_by}",
                         url=self._ticket_url(ticket.id))
        return result

    def mark_ticket_deleted(self, ticket_id: int, deleted_by: str) -> bool:
        """Verbergen: Ticket samt Kommentaren, Anhängen und Teilnehmern.

        Bis v116 blieben die Kinder absichtlich stehen, damit `restore_ticket` das
        Ticket vollständig zurückbringt. Die Absicht war richtig, der Weg nicht:
        Ein aktives Kind hält das verborgene Ticket über Tor 4 des Prune dauerhaft
        im Papierkorb (#190). Beides zugleich löst die `loesch_ref` im Repository —
        gemeinsamer Batch beim Verbergen, exakt dieser Batch beim Wiederherstellen.
        """
        return self._ticket_repo.mark_deleted(ticket_id, deleted_by)

    def restore_ticket(self, ticket_id: int, restored_by: str) -> bool:
        return self._ticket_repo.restore(ticket_id, restored_by)

    def get_ticket_history(self, ticket_id: int) -> list[dict]:
        return self._ticket_repo.get_history(ticket_id)

    # -----------------------------------
    # Gesehen-Tracking / Verantwortliche
    # -----------------------------------

    def _verantwortliche_ids(self, ticket: Ticket) -> set[int]:
        """Verantwortlichen-Kreis eines Tickets: Bereichs-Bearbeiter/Schließer +
        (falls gesetzt) der konkret Zugewiesene."""
        ids = set(self._bereich_user_ids(ticket.bereich_id))
        if ticket.zugewiesen_an:
            ids.add(ticket.zugewiesen_an)
        return ids

    def anzahl_zustaendig(self, user) -> int:
        """Offene Tickets, für die dieser Benutzer zuständig ist (#133).

        Zuständig heißt: konkret zugewiesen – und solange niemand zugewiesen
        ist, Bearbeiter/Schließer im Bereich. Das ist bewusst eine Vorrang-
        Regel und nicht die Vereinigung aus `_verantwortliche_ids` (die dient
        der Gesehen-Ansicht): ein zugewiesenes Ticket soll nicht weiter in der
        Aufgabenzahl aller Bereichs-Bearbeiter stehen.

        Ein Admin darf zwar überall, bekommt aber keine Bereichs-Berechtigung
        (die wird nur an Nicht-Admins vergeben) und zählt darum nur seine
        direkten Zuweisungen – die Rolle ist kein Arbeitskonto.
        """
        bereiche = [b["bereich_id"]
                    for b in self._berechtigung_repo.list_berechtigungen_fuer_user(user.id)
                    if b.get("darf_bearbeiten") or b.get("darf_schliessen")]
        return self._ticket_repo.count_zustaendig(user.id, bereiche)

    def log_gesehen(self, ticket_id: int, user_id: int, username: str) -> bool:
        """Protokolliert, dass ``user_id`` das Ticket gesehen hat (throttled im Repo)."""
        if self._zugriff_log_repo is None:
            return False
        return self._zugriff_log_repo.log(
            ticket_id=ticket_id, user_id=user_id, username=username)

    def get_gesehen(self, ticket: Ticket) -> dict:
        """Wer hat das Ticket wann gesehen. Markiert Verantwortliche und listet
        jene Verantwortlichen, die es noch nicht gesehen haben."""
        seen_rows = self._zugriff_log_repo.list_seen(ticket.id) if self._zugriff_log_repo else []
        verantwortlich = self._verantwortliche_ids(ticket)
        gesehen_ids = {r['user_id'] for r in seen_rows if r['user_id'] is not None}

        gesehen = [{
            'user_id': r['user_id'],
            'username': r['username'],
            'zuletzt_gesehen_am': r['zuletzt_gesehen_am'],
            'erstmals_gesehen_am': r['erstmals_gesehen_am'],
            'anzahl': r['anzahl'],
            'verantwortlich': r['user_id'] in verantwortlich,
        } for r in seen_rows]

        ungesehen = []
        for uid in verantwortlich - gesehen_ids:
            u = self._user_repo.get_by_id(uid)
            if u and u.active:
                ungesehen.append({'user_id': uid, 'username': u.username})
        ungesehen.sort(key=lambda x: (x['username'] or '').lower())

        return {'gesehen': gesehen, 'verantwortlich_ungesehen': ungesehen}

    def get_moegliche_verantwortliche(self, ticket: Ticket) -> list[dict]:
        """Wählbare Verantwortliche für die Zuweisung: Bereichs-Bearbeiter/Schließer,
        plus der aktuell Zugewiesene (falls er kein Bereichsrecht (mehr) hat)."""
        result: dict[int, str] = {}
        if ticket.bereich_id:
            for b in self._berechtigung_repo.list_berechtigungen_fuer_bereich(ticket.bereich_id):
                if b.get('darf_bearbeiten') or b.get('darf_schliessen'):
                    result[b['user_id']] = b.get('username')
        if ticket.zugewiesen_an and ticket.zugewiesen_an not in result:
            u = self._user_repo.get_by_id(ticket.zugewiesen_an)
            if u:
                result[ticket.zugewiesen_an] = u.username
        return [
            {'user_id': uid, 'username': name}
            for uid, name in sorted(result.items(), key=lambda x: (x[1] or '').lower())
        ]

    # -----------------------------------
    # Kommentare
    # -----------------------------------

    def add_kommentar(self, kommentar: TicketKommentar, created_by: str) -> TicketKommentar:
        created = self._kommentar_repo.create(kommentar, created_by)
        ticket = self._ticket_repo.get(kommentar.ticket_id)
        if ticket:
            if kommentar.sichtbarkeit == 'intern':
                # Interner Kommentar: nur Zugewiesener + Teilnehmer
                empfaenger = [ticket.zugewiesen_an] if ticket.zugewiesen_an else []
                empfaenger += [t.user_id for t in self._teilnehmer_repo.list_by_ticket(ticket.id)]
            else:
                empfaenger = self._ticket_empfaenger(ticket)
            self._notify(empfaenger, self._actor_id(created_by),
                         f"🎫 Neuer Kommentar zu Ticket #{ticket.id}",
                         f"\"{ticket.titel}\"\n\nVon: {created_by}\n\n{kommentar.inhalt[:200]}",
                         url=self._ticket_url(ticket.id))
        return created

    def update_kommentar(self, kommentar: TicketKommentar, updated_by: str) -> bool:
        return self._kommentar_repo.update(kommentar, updated_by)

    def mark_kommentar_deleted(self, id: int, deleted_by: str) -> bool:
        return self._kommentar_repo.mark_deleted(id, deleted_by)

    def get_kommentare(self, ticket_id: int, include_internal: bool = False) -> list[TicketKommentar]:
        return self._kommentar_repo.list_by_ticket(ticket_id, include_internal)

    def get_kommentar_history(self, kommentar_id: int) -> list[dict]:
        return self._kommentar_repo.get_history(kommentar_id)

    # -----------------------------------
    # Anhänge
    # -----------------------------------

    def add_anhang(
        self,
        ticket_id: int,
        kommentar_id: int | None,
        original_name: str,
        mime_type: str,
        inhalt: bytes | io.BytesIO,
        hochgeladen_von: int,
        notify: bool = True,
    ) -> TicketAnhang:
        """
        Legt Anhang an (DB-Record + Datei auf Disk).

        Ablauf:
          1. Validierung (MIME-Typ, Größe)
          2. DB-Record anlegen → stored_name ergibt sich aus der Auto-Increment-ID
          3. Datei unter stored_name schreiben
          Falls Schritt 3 fehlschlägt: DB-Record soft-löschen + IOError weiterwerfen.
          4. Benachrichtigung an denselben Kreis wie beim öffentlichen Kommentar –
             ein nachgereichtes Foto ist ein Beitrag zum Ticket und soll nicht
             stumm liegenbleiben. `notify=False` für Anhänge am noch
             ungespeicherten Entwurf.
        """
        from app.services.anhang_service import AnhangService
        if self._anhang_service is None:
            raise RuntimeError("AnhangService nicht konfiguriert.")

        data = inhalt.read() if isinstance(inhalt, io.BytesIO) else inhalt
        dateigroesse = len(data)

        self._anhang_service.validiere(mime_type, dateigroesse)

        anhang = TicketAnhang(
            ticket_id=ticket_id,
            kommentar_id=kommentar_id,
            original_name=original_name,
            mime_type=mime_type,
            dateigroesse=dateigroesse,
            hochgeladen_von=hochgeladen_von,
        )
        db_anhang = self._anhang_repo.create(anhang)

        try:
            self._anhang_service.schreibe(db_anhang.stored_name, data)
        except Exception as exc:
            self._anhang_repo.mark_deleted(db_anhang.id, deleted_by='SYSTEM_FEHLER')
            raise IOError(f"Datei konnte nicht gespeichert werden: {exc}") from exc

        # Erst nach dem erfolgreichen Schreiben melden – sonst kündigt die
        # Nachricht eine Datei an, die es nicht auf die Platte geschafft hat.
        if notify:
            ticket = self._ticket_repo.get(ticket_id)
            if ticket:
                hochlader = self._user_repo.get_by_id(hochgeladen_von)
                von = hochlader.username if hochlader else f"#{hochgeladen_von}"
                self._notify(self._ticket_empfaenger(ticket), hochgeladen_von,
                             f"🎫 Neuer Anhang zu Ticket #{ticket.id}",
                             f"\"{ticket.titel}\"\n\nVon: {von}\n\n{original_name}",
                             url=self._ticket_url(ticket.id))

        return db_anhang

    def mark_anhang_deleted(self, id: int, deleted_by: str, *, ticket_id: int) -> bool:
        """False, wenn der Anhang fehlt, schon gelöscht ist oder an einem anderen Ticket hängt."""
        return self._anhang_repo.mark_deleted(id, deleted_by, ticket_id=ticket_id)

    def get_anhaenge(self, ticket_id: int) -> list[TicketAnhang]:
        return self._anhang_repo.list_by_ticket(ticket_id)

    def get_anhang(self, id: int) -> Optional[TicketAnhang]:
        """Einzelner Anhang inkl. gelöschter – der Aufrufer entscheidet, was zählt.

        Wird für den Datei-Download gebraucht: Der Router prüft damit, ob der
        Anhang zum angefragten Ticket gehört, bevor er die Datei ausliefert.
        """
        return self._anhang_repo.get(id)

    def get_anhaenge_by_comment(self, comment_id: int) -> list[TicketAnhang]:
        return self._anhang_repo.list_by_comment(comment_id)

    # -----------------------------------
    # Teilnehmer
    # -----------------------------------

    def get_teilnehmer(self, ticket_id: int) -> list[TicketTeilnehmer]:
        return self._teilnehmer_repo.list_by_ticket(ticket_id)

    def add_teilnehmer(self, ticket_id: int, member_id: int, added_by: int, by: str) -> bool:
        return self._teilnehmer_repo.add(ticket_id, member_id, added_by, by)

    def remove_teilnehmer(self, ticket_id: int, member_id: int, by: str) -> bool:
        return self._teilnehmer_repo.remove(ticket_id, member_id, by)

    # -----------------------------------
    # Bereiche & Kategorien
    # -----------------------------------

    def get_bereiche(self) -> list[TicketBereich]:
        return self._bereich_repo.list_all()

    def get_bereich(self, id: int) -> Optional[TicketBereich]:
        return self._bereich_repo.get(id)

    def create_bereich(self, bereich: TicketBereich, created_by: str) -> TicketBereich:
        return self._bereich_repo.create(bereich, created_by)

    def update_bereich(self, bereich: TicketBereich, updated_by: str) -> bool:
        return self._bereich_repo.update(bereich, updated_by)

    def mark_bereich_deleted(self, id: int, deleted_by: str) -> bool:
        return self._bereich_repo.mark_deleted(id, deleted_by)

    def get_kategorien(self) -> list[TicketKategorie]:
        return self._kategorie_repo.list_all()

    def create_kategorie(self, kategorie: TicketKategorie, created_by: str) -> TicketKategorie:
        return self._kategorie_repo.create(kategorie, created_by)

    def update_kategorie(self, kategorie: TicketKategorie, updated_by: str) -> bool:
        return self._kategorie_repo.update(kategorie, updated_by)

    def mark_kategorie_deleted(self, id: int, deleted_by: str) -> bool:
        return self._kategorie_repo.mark_deleted(id, deleted_by)

    # -----------------------------------
    # Bereichsberechtigungen
    # -----------------------------------

    def get_berechtigungen_fuer_bereich(self, bereich_id: int) -> list[dict]:
        return self._berechtigung_repo.list_by_bereich(bereich_id)

    def get_berechtigungen_fuer_user(self, user_id: int) -> list[dict]:
        return self._berechtigung_repo.list_by_user(user_id)
