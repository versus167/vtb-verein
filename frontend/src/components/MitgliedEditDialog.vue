<template>
  <q-dialog
    :model-value="modelValue"
    @update:model-value="onDialogToggle"
    persistent
    :position="$q.screen.lt.sm ? 'bottom' : 'standard'"
  >
    <q-card :style="$q.screen.lt.sm ? 'width:100%;border-radius:16px 16px 0 0' : 'min-width:680px;max-width:900px'">
      <q-card-section class="row items-center q-pb-none">
        <div class="text-h6 col">
          <template v-if="isNewLocal">{{ istGast ? 'Gastspieler erfassen' : 'Als Vereinsmitglied erfassen' }}</template>
          <template v-else-if="istGast">Gastspieler</template>
          <template v-else>{{ form.mitgliedsnummer != null ? 'Mitglied ' + form.mitgliedsnummer : 'Mitglied' }}</template>
          <span v-if="mitgliedName" class="text-weight-regular">{{ ' – ' + mitgliedName }}</span>
        </div>
        <q-btn flat dense round icon="close" @click="requestClose" />
      </q-card-section>

      <q-tabs v-model="tab" dense align="left" class="q-px-md text-primary">
        <q-tab name="stammdaten" label="Stammdaten" icon="person" />
        <q-tab v-if="!isNewLocal" name="abteilungen" label="Abteilungen" icon="group" />
        <q-tab v-if="!isNewLocal" name="funktionen" label="Funktionen" icon="badge" />
        <q-tab v-if="!isNewLocal && personMode" name="kontakte" label="Kontakte" icon="contact_phone" />
        <q-tab v-if="!isNewLocal && personMode && canSeeTeams" name="mannschaften" label="Mannschaften" icon="groups" />
        <q-tab v-if="!isNewLocal && canSeeFinanzen" name="finanzen" label="Beiträge &amp; Gebühren" icon="euro" />
      </q-tabs>
      <q-separator />

      <div style="position:relative; min-height:120px">
        <q-inner-loading :showing="loading" />

        <q-tab-panels v-model="tab" animated style="max-height:68vh; overflow-y:auto">
          <!-- ── Stammdaten ───────────────────────────────────── -->
          <q-tab-panel name="stammdaten" class="q-gutter-sm">
            <q-btn-toggle v-model="form.art" :options="artOptions" :disable="!canWrite"
              unelevated rounded dense no-caps toggle-color="primary" />
            <div v-if="istGast" class="text-caption text-grey-7">
              <q-icon name="info" size="xs" /> Gastspieler (Gastspielgenehmigung) sind keine
              Vereinsmitglieder: keine Mitgliedsnummer, keine Beiträge, zählen nicht in der
              Statistik – können aber Abteilungen/Mannschaften zugeordnet werden.
            </div>
            <div class="row q-gutter-sm">
              <q-input v-model="form.vorname" label="Vorname *" outlined dense class="col" :readonly="!canWrite" />
              <q-input v-model="form.nachname" label="Nachname *" outlined dense class="col" :readonly="!canWrite" />
            </div>
            <div class="row q-gutter-sm">
              <q-input v-if="!personMode && !istGast" v-model="form.mitgliedsnummer" label="Mitgliedsnr." outlined dense type="number" class="col" :readonly="!canWrite" />
              <q-input v-model="form.geburtsdatum" :label="istGast ? 'Geburtsdatum' : 'Geburtsdatum *'" outlined dense type="date" class="col" :readonly="!canWrite">
                <!-- Alter direkt am Feld (#182); aktualisiert sich beim Tippen mit -->
                <template v-if="alterImFormular !== null" #append>
                  <span class="text-caption text-grey-7">{{ alterImFormular }} J.</span>
                </template>
              </q-input>
              <q-select
                v-model="form.geschlecht" label="Geschlecht" outlined dense class="col"
                :options="geschlechtOptions" emit-value map-options clearable
                :readonly="!canWrite"
              />
            </div>
            <!-- E-Mail nur im Mitglieder-Kontext direkt; im Personen-Kontext werden
                 E-Mail wie Telefon über den Kontakte-Tab gepflegt -->
            <q-input v-if="!personMode" v-model="form.email" label="E-Mail" outlined dense type="email"
              :rules="[mailRule]" :readonly="!canWrite" />
            <!-- Auch Gastspieler haben Ein-/Austritt: Zeitraum der Gastspielgenehmigung -->
            <div class="row q-gutter-sm">
              <q-input v-model="form.eintrittsdatum" label="Eintrittsdatum *" outlined dense type="date" class="col" :readonly="!canWrite" />
              <q-input v-model="form.austrittsdatum" label="Austrittsdatum" outlined dense type="date" class="col" :readonly="!canWrite" />
            </div>
            <!-- Frühere Mitgliedszeiten (#221): abgeschlossen, reine Ablage -->
            <div v-if="vorzeiten.length" class="text-caption text-grey-8">
              <q-icon name="history" size="xs" />
              {{ vorzeiten.length > 1 ? 'Frühere Mitgliedszeiten' : 'Frühere Mitgliedszeit' }}:
              <span v-for="(v, i) in vorzeiten" :key="v.id">
                {{ i ? ' · ' : '' }}{{ datumLang(v.eintrittsdatum) || '?' }} – {{ datumLang(v.austrittsdatum) }}
                <q-btn v-if="canDelete" flat dense round size="xs" icon="close" color="negative"
                  @click="deleteVorzeit(v)">
                  <q-tooltip>Vorzeit entfernen</q-tooltip>
                </q-btn>
              </span>
            </div>
            <div v-if="kannWiedereintritt" class="row items-center q-gutter-sm">
              <q-btn flat dense no-caps color="primary" icon="login" label="Wiedereintritt erfassen"
                :disable="stammDirty" @click="openWiedereintritt" />
              <span v-if="stammDirty" class="text-caption text-grey-7">Erst die Stammdaten speichern.</span>
            </div>
            <q-banner v-if="austrittGeleert" dense rounded class="vtb-warnung">
              <template #avatar><q-icon name="warning" /></template>
              <div class="text-weight-medium">Wieder eingetreten?</div>
              <div class="text-caption">
                Dann nicht das Austrittsdatum leeren, sondern „Wiedereintritt erfassen“ nutzen.
                Sonst gilt die Mitgliedschaft rückwirkend als durchgehend: Der Beitragslauf
                rechnet die Monate dazwischen nach, und alte Zuordnungen laufen weiter. Nur
                eine zurückgenommene Kündigung leert man so.
              </div>
              <template #action>
                <q-btn flat dense no-caps label="Austrittsdatum zurücksetzen"
                  @click="form.austrittsdatum = pristineForm.austrittsdatum" />
              </template>
            </q-banner>
            <q-banner v-if="austrittZeitraeume.length" dense rounded class="vtb-warnung">
              <template #avatar><q-icon name="warning" /></template>
              <div class="text-weight-medium">
                Bereits abgerechnet: {{ austrittZeitraeume.join(', ') }}
              </div>
              <div class="text-caption">
                Das Austrittsdatum ändert diese Zeiträume nachträglich. Die Sollstellungen
                müssen <b>gelöscht</b> und der Lauf wiederholt werden – er rechnet dann bis
                einschließlich Austrittsmonat neu. Nicht stornieren: Storno heißt „diesmal
                nicht abrechnen“, auch die Monate vor dem Austritt fielen dann weg.
              </div>
            </q-banner>
            <q-expansion-item label="Adresse" dense icon="home">
              <div class="q-gutter-sm q-pt-sm">
                <q-input v-model="form.strasse" label="Straße" outlined dense :readonly="!canWrite" />
                <div class="row q-gutter-sm">
                  <q-input v-model="form.plz" label="PLZ" outlined dense style="width:110px" :readonly="!canWrite" />
                  <q-input v-model="form.ort" label="Ort" outlined dense class="col" :readonly="!canWrite" />
                </div>
                <q-input v-model="form.land" label="Land" outlined dense :readonly="!canWrite" />
              </div>
            </q-expansion-item>
            <q-expansion-item v-if="!istGast && bankdatenSichtbar" label="Zahlung / SEPA" dense icon="payments">
              <div class="q-gutter-sm q-pt-sm">
                <q-input v-model="form.iban" label="IBAN" outlined dense :readonly="!canWrite" :rules="[ibanRule]" />
                <q-input v-model="form.bic" label="BIC" outlined dense :readonly="!canWrite" />
                <q-input v-model="form.kontoinhaber" label="Kontoinhaber" outlined dense :readonly="!canWrite" />
                <!-- SEPA-Zustimmung = zahlungsart 'lastschrift' (steuert Feld 36 im
                     Fibu-Export) – gleiche Semantik wie der Haken im Profil-Bank-Panel -->
                <q-checkbox
                  v-model="einzugErlaubt"
                  :disable="!canWrite"
                  label="Fällige Beiträge und Gebühren dürfen von dieser Bankverbindung eingezogen werden (SEPA-Lastschrift)"
                />
              </div>
            </q-expansion-item>
            <q-expansion-item v-if="!istGast" label="Übungsleiter" dense icon="sports">
              <div class="q-gutter-sm q-pt-sm">
                <q-input v-model="form.qualifikation" label="Übungsleiterqualifikation"
                  outlined dense :readonly="!canWrite"
                  hint="z. B. Sport in der Prävention" />
                <q-input v-model="form.trainerlizenz_nr" label="Trainerlizenz-Nr."
                  outlined dense :readonly="!canWrite"
                  hint="erscheint auf dem Stundennachweis-Beleg" />
                <q-input v-model="form.trainerlizenz_gueltig_von" label="Lizenz gültig von"
                  outlined dense type="date" :readonly="!canWrite"
                  hint="Nr., gültig-von und gültig-bis nur gemeinsam ausfüllen" />
                <q-input v-model="form.trainerlizenz_gueltig_bis" label="Lizenz gültig bis"
                  outlined dense type="date" :readonly="!canWrite"
                  hint="steuert mit/ohne Lizenz (Fenster von–bis) in der Abrechnung" />
              </div>
            </q-expansion-item>
            <div v-if="stammError" class="text-negative text-caption">{{ stammError }}</div>
            <div v-if="canWrite" class="row justify-end">
              <q-btn :label="isNewLocal ? 'Erfassen' : 'Stammdaten speichern'" color="primary" unelevated
                :loading="savingStamm" @click="saveStammdaten" />
            </div>
          </q-tab-panel>

          <!-- ── Abteilungen ──────────────────────────────────── -->
          <q-tab-panel name="abteilungen" class="q-pa-none">
            <q-card-section class="row items-center q-pb-sm">
              <div class="text-subtitle2 col">Abteilungs-Zuordnungen</div>
              <q-btn v-if="canWrite" label="Hinzufügen" icon="add" color="primary"
                unelevated size="sm" @click="openZuordnungForm(null)" />
            </q-card-section>
            <q-separator />
            <q-card-section>
              <div v-if="zuordnungen.length === 0" class="text-grey text-center q-py-md">
                Keine Abteilungszuordnungen vorhanden
              </div>
              <q-list separator>
                <q-item v-for="z in zuordnungen" :key="z.id"
                  :style="istBeendet(z) ? 'opacity: .6' : ''">
                  <q-item-section>
                    <q-item-label>
                      {{ z.abteilung_name }}
                      <q-badge v-if="istBeendet(z)" class="q-ml-sm" color="grey-7" text-color="white">beendet</q-badge>
                      <q-badge v-else-if="istKuenftig(z)" class="q-ml-xs" color="deep-orange-7" text-color="white">künftig</q-badge>
                    </q-item-label>
                    <q-item-label caption>
                      <span v-if="z.von">ab {{ z.von }}</span>
                      <span v-if="z.von && z.bis"> · </span>
                      <span v-if="z.bis">bis {{ z.bis }}</span>
                      <span v-if="!z.von && !z.bis">Kein Zeitraum angegeben</span>
                    </q-item-label>
                  </q-item-section>
                  <q-item-section side>
                    <div class="q-gutter-xs">
                      <q-btn v-if="canWrite" flat dense round icon="edit" color="primary" size="sm" @click="openZuordnungForm(z)" />
                      <q-btn v-if="canDelete" flat dense round icon="delete" color="negative" size="sm" @click="deleteZuordnung(z)" />
                    </div>
                  </q-item-section>
                </q-item>
              </q-list>
            </q-card-section>
          </q-tab-panel>

          <!-- ── Funktionen ───────────────────────────────────── -->
          <q-tab-panel name="funktionen" class="q-pa-none">
            <q-card-section class="row items-center q-pb-sm">
              <div class="text-subtitle2 col">Funktionen</div>
              <q-btn v-if="canWrite" label="Hinzufügen" icon="add" color="primary"
                unelevated size="sm" @click="openFunktionForm(null)" />
            </q-card-section>
            <q-separator />
            <q-card-section>
              <div v-if="funktionen.length === 0" class="text-grey text-center q-py-md">
                Keine Funktionen zugeordnet
              </div>
              <q-list separator>
                <q-item v-for="f in funktionen" :key="f.id"
                  :style="istBeendet(f) ? 'opacity: .6' : ''">
                  <q-item-section>
                    <q-item-label>
                      {{ funktionLabel(f.funktion) }}
                      <q-badge class="q-ml-sm" color="teal">{{ f.abteilung_name ?? 'Verein' }}</q-badge>
                      <q-badge v-if="istBeendet(f)" class="q-ml-xs" color="grey-7" text-color="white">beendet</q-badge>
                      <q-badge v-else-if="istKuenftig(f)" class="q-ml-xs" color="deep-orange-7" text-color="white">künftig</q-badge>
                    </q-item-label>
                    <q-item-label caption>
                      <span v-if="f.von">ab {{ f.von }}</span>
                      <span v-if="f.von && f.bis"> · </span>
                      <span v-if="f.bis">bis {{ f.bis }}</span>
                      <span v-if="!f.von && !f.bis">Kein Zeitraum angegeben</span>
                    </q-item-label>
                  </q-item-section>
                  <q-item-section side>
                    <div class="q-gutter-xs">
                      <q-btn v-if="canWrite" flat dense round icon="edit" color="primary" size="sm" @click="openFunktionForm(f)" />
                      <q-btn v-if="canDelete" flat dense round icon="delete" color="negative" size="sm" @click="deleteFunktion(f)" />
                    </div>
                  </q-item-section>
                </q-item>
              </q-list>
            </q-card-section>
          </q-tab-panel>

          <!-- ── Kontakte ─────────────────────────────────────── -->
          <q-tab-panel v-if="personMode" name="kontakte" class="q-pa-none">
            <q-card-section class="row items-center q-pb-sm">
              <div class="text-subtitle2 col">Kontaktdaten</div>
              <q-btn v-if="canWrite" label="Hinzufügen" icon="add" color="primary"
                unelevated size="sm" @click="openKontaktForm(null)" />
            </q-card-section>
            <q-separator />
            <q-card-section>
              <div v-if="kontakte.length === 0" class="text-grey text-center q-py-md">
                Keine Kontaktdaten erfasst
              </div>
              <q-list separator>
                <q-item v-for="k in kontakte" :key="k.id">
                  <q-item-section avatar><q-icon :name="kontaktIcon(k.typ)" color="cyan-8" /></q-item-section>
                  <q-item-section>
                    <q-item-label>
                      {{ k.wert }}
                      <q-badge v-if="k.ist_primaer" class="q-ml-sm" color="cyan-8" text-color="white">primär</q-badge>
                    </q-item-label>
                    <q-item-label caption>
                      {{ typLabel(k.typ) }}<span v-if="k.label"> · {{ k.label }}</span>
                    </q-item-label>
                  </q-item-section>
                  <q-item-section side>
                    <div class="q-gutter-xs">
                      <q-btn v-if="canWrite && !k.ist_primaer" flat dense round icon="star" color="amber-8" size="sm" @click="setPrimaer(k)">
                        <q-tooltip>Als primär setzen</q-tooltip>
                      </q-btn>
                      <q-btn v-if="canWrite" flat dense round icon="edit" color="primary" size="sm" @click="openKontaktForm(k)" />
                      <q-btn v-if="canDelete" flat dense round icon="delete" color="negative" size="sm" @click="deleteKontakt(k)" />
                    </div>
                  </q-item-section>
                </q-item>
              </q-list>
            </q-card-section>
          </q-tab-panel>

          <!-- ── Mannschaften ─────────────────────────────────── -->
          <q-tab-panel v-if="personMode && canSeeTeams" name="mannschaften" class="q-pa-none">
            <q-card-section class="row items-center q-pb-sm">
              <div class="text-subtitle2 col">Mannschaften</div>
              <q-btn v-if="canWrite" label="Hinzufügen" icon="add" color="primary"
                unelevated size="sm" @click="openTeamForm(null)" />
            </q-card-section>
            <q-separator />
            <q-card-section>
              <div v-if="mitgliedTeams.length === 0" class="text-grey text-center q-py-md">
                In keiner Mannschaft
              </div>
              <q-list separator>
                <q-item v-for="t in mitgliedTeams" :key="t.id">
                  <q-item-section avatar><q-icon name="groups" color="cyan-8" /></q-item-section>
                  <q-item-section>
                    <q-item-label>{{ t.mannschaft_name }}</q-item-label>
                    <q-item-label caption>
                      <q-badge class="q-mr-xs" :color="teamRolleColor(t.rolle)" text-color="white">{{ teamRolleLabel(t.rolle) }}</q-badge>
                      <span v-if="t.abteilung_name" class="q-mr-xs">{{ t.abteilung_name }}</span>
                      <span>{{ t.von }} – {{ t.bis ?? 'heute' }}</span>
                    </q-item-label>
                  </q-item-section>
                  <q-item-section side>
                    <div class="q-gutter-xs">
                      <q-btn v-if="canWrite && darfKader(t)" flat dense round icon="edit" color="primary" size="sm" @click="openTeamForm(t)" />
                      <q-btn v-if="canDelete && darfKader(t)" flat dense round icon="delete" color="negative" size="sm" @click="removeTeam(t)" />
                    </div>
                  </q-item-section>
                </q-item>
              </q-list>
            </q-card-section>
          </q-tab-panel>

          <!-- Beiträge & Gebühren – Anzeige + Storno/Löschen + Papierkorb (Tickets #51/#52) -->
          <q-tab-panel v-if="canSeeFinanzen" name="finanzen" class="q-pa-none">
            <q-card-section>
              <div class="text-subtitle2 q-mb-xs">Beitrags-Sollstellungen</div>
              <div v-if="mitgliedSollstellungen.length === 0 && vorschauPositionen.length === 0"
                class="text-grey q-py-sm">Keine Sollstellungen.</div>
              <q-list v-else separator dense>
                <q-item v-for="s in mitgliedSollstellungen" :key="'s'+s.id">
                  <q-item-section>
                    <q-item-label>
                      {{ s.beitragsregel_name }} · {{ s.zeitraum }}
                      <q-badge v-if="s.zahler_typ === 'abteilung'" color="teal" text-color="white" class="q-ml-xs">Abteilung trägt</q-badge>
                    </q-item-label>
                    <q-item-label caption>{{ Number(s.betrag_soll).toFixed(2) }} €<span v-if="s.faelligkeitsdatum"> · fällig {{ s.faelligkeitsdatum }}</span></q-item-label>
                  </q-item-section>
                  <q-item-section side>
                    <div class="row items-center no-wrap q-gutter-xs">
                      <q-badge :color="fibuStatus(s).color" text-color="white">{{ fibuStatus(s).label }}</q-badge>
                      <q-btn v-if="kannBeitragAbrechnen && s.status === 'offen'" flat dense round icon="block"
                        color="negative" size="sm" @click="stornoSollstellung(s)">
                        <q-tooltip>Stornieren (bleibt bestehen, wird nicht neu abgerechnet)</q-tooltip>
                      </q-btn>
                      <q-btn v-if="kannBeitragAbrechnen" flat dense round icon="delete"
                        color="negative" size="sm" @click="deleteSollstellung(s)">
                        <q-tooltip>In den Papierkorb (wird bei der nächsten Abrechnung neu erzeugt)</q-tooltip>
                      </q-btn>
                    </div>
                  </q-item-section>
                </q-item>
                <!-- Beitragsvorschau aktuelles Quartal: projiziert, noch nicht abgerechnet (Ticket #53) -->
                <q-item v-for="(p, i) in vorschauPositionen" :key="'v'+i" class="bg-blue-grey-1">
                  <q-item-section>
                    <q-item-label class="text-grey-8">
                      {{ p.beitragsregel_name }} · {{ p.zeitraum }}
                      <q-badge v-if="p.zahler_typ === 'abteilung'" color="teal" text-color="white" class="q-ml-xs">Abteilung trägt</q-badge>
                    </q-item-label>
                    <q-item-label caption>
                      {{ Number(p.betrag).toFixed(2) }} €<span v-if="p.faelligkeitsdatum"> · fällig {{ p.faelligkeitsdatum }}</span><span v-if="p.anzahl_monate && p.monate_im_zeitraum && p.anzahl_monate < p.monate_im_zeitraum"> · anteilig {{ p.anzahl_monate }}/{{ p.monate_im_zeitraum }} Mon.</span>
                    </q-item-label>
                  </q-item-section>
                  <q-item-section side>
                    <q-badge color="blue-grey" text-color="white">
                      <q-icon name="visibility" size="xs" class="q-mr-xs" />Vorschau
                    </q-badge>
                  </q-item-section>
                </q-item>
              </q-list>
              <div v-if="vorschauPositionen.length" class="text-caption text-grey-6 q-mt-xs">
                „Vorschau" = Projektion fürs aktuelle Quartal, noch nicht abgerechnet.
              </div>

              <q-separator class="q-my-md" />

              <div class="row items-center q-mb-xs">
                <div class="text-subtitle2 col">Gebühren-Forderungen</div>
                <q-btn v-if="canWriteGebuehren" label="Anlegen" icon="add" color="primary"
                  unelevated dense size="sm" @click="openForderungForm()" />
              </div>
              <div v-if="mitgliedForderungen.length === 0" class="text-grey q-py-sm">Keine Forderungen.</div>
              <q-list v-else separator dense>
                <q-item v-for="f in mitgliedForderungen" :key="'f'+f.id">
                  <q-item-section>
                    <q-item-label>
                      {{ f.gebuehr_name }}
                      <q-badge v-if="f.zahler_typ === 'abteilung'" color="teal" text-color="white" class="q-ml-xs">Abteilung trägt</q-badge>
                    </q-item-label>
                    <q-item-label caption>{{ Number(f.betrag_soll).toFixed(2) }} € · {{ f.datum }}</q-item-label>
                  </q-item-section>
                  <q-item-section side>
                    <div class="row items-center no-wrap q-gutter-xs">
                      <q-badge :color="fibuStatus(f).color" text-color="white">{{ fibuStatus(f).label }}</q-badge>
                      <q-btn v-if="kannGebuehrAbrechnen && f.status === 'offen'" flat dense round icon="block"
                        color="negative" size="sm" @click="stornoForderung(f)">
                        <q-tooltip>Stornieren</q-tooltip>
                      </q-btn>
                      <q-btn v-if="kannGebuehrAbrechnen" flat dense round icon="delete"
                        color="negative" size="sm" @click="deleteForderung(f)">
                        <q-tooltip>In den Papierkorb</q-tooltip>
                      </q-btn>
                    </div>
                  </q-item-section>
                </q-item>
              </q-list>

              <!-- Papierkorb: gelöschte Sollstellungen/Forderungen wiederherstellen -->
              <template v-if="kannBeitragAbrechnen || kannGebuehrAbrechnen">
                <q-separator class="q-my-md" />
                <q-btn flat dense no-caps size="sm" color="grey-8"
                  :icon="papierkorbOffen ? 'expand_less' : 'expand_more'"
                  :label="`Papierkorb${papierkorbAnzahl ? ' (' + papierkorbAnzahl + ')' : ''}`"
                  @click="togglePapierkorb" />
                <div v-if="papierkorbOffen" class="q-mt-sm">
                  <div v-if="papierkorbAnzahl === 0" class="text-grey q-py-sm">Papierkorb ist leer.</div>
                  <q-list v-else separator dense>
                    <q-item v-for="s in papierkorbSollstellungen" :key="'ps'+s.id">
                      <q-item-section avatar><q-icon name="euro" color="grey" /></q-item-section>
                      <q-item-section>
                        <q-item-label class="text-grey-8">{{ s.beitragsregel_name }} · {{ s.zeitraum }}</q-item-label>
                        <q-item-label caption>Beitrag · {{ Number(s.betrag_soll).toFixed(2) }} €</q-item-label>
                      </q-item-section>
                      <q-item-section side>
                        <q-btn flat dense size="sm" icon="restore" color="primary" label="Wiederherstellen"
                          no-caps @click="restoreSollstellung(s)" />
                      </q-item-section>
                    </q-item>
                    <q-item v-for="f in papierkorbForderungen" :key="'pf'+f.id">
                      <q-item-section avatar><q-icon name="receipt_long" color="grey" /></q-item-section>
                      <q-item-section>
                        <q-item-label class="text-grey-8">{{ f.gebuehr_name }}</q-item-label>
                        <q-item-label caption>Gebühr · {{ Number(f.betrag_soll).toFixed(2) }} € · {{ f.datum }}</q-item-label>
                      </q-item-section>
                      <q-item-section side>
                        <q-btn flat dense size="sm" icon="restore" color="primary" label="Wiederherstellen"
                          no-caps @click="restoreForderung(f)" />
                      </q-item-section>
                    </q-item>
                  </q-list>
                </div>
              </template>
            </q-card-section>
          </q-tab-panel>
        </q-tab-panels>
      </div>

      <q-separator />
      <q-card-actions align="right">
        <q-btn flat label="Schließen" @click="requestClose" />
      </q-card-actions>
    </q-card>

    <!-- Nachfrage beim Schließen mit ungespeicherten Stammdaten -->
    <q-dialog v-model="closeConfirmOpen">
      <q-card style="min-width: 360px">
        <q-card-section class="row items-center no-wrap">
          <q-avatar icon="warning" color="warning" text-color="white" />
          <span class="q-ml-sm text-subtitle1">Ungespeicherte Änderungen</span>
        </q-card-section>
        <q-card-section class="q-pt-none">
          Die Stammdaten wurden geändert. Möchtest du die Änderungen speichern?
        </q-card-section>
        <q-separator />
        <q-card-actions align="right">
          <q-btn flat label="Abbrechen" v-close-popup />
          <q-btn flat label="Verwerfen" color="negative" @click="discardAndClose" />
          <q-btn unelevated label="Speichern" color="primary" :loading="savingStamm" @click="saveAndClose" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- Abteilungs-Zuordnung anlegen / bearbeiten -->
    <q-dialog v-model="zuordnungFormOpen" persistent>
      <q-card style="min-width: 400px">
        <q-card-section class="text-h6">
          {{ editingZuordnungId ? 'Zuordnung bearbeiten' : 'Neue Zuordnung' }}
        </q-card-section>
        <q-separator />
        <q-card-section class="q-gutter-sm">
          <q-select
            v-if="!editingZuordnungId"
            v-model="zuordnungForm.abteilung_id" label="Abteilung *" outlined dense
            :options="abteilungOptions" option-value="id" option-label="name"
            emit-value map-options :rules="[(v) => !!v || 'Pflichtfeld']"
          />
          <!-- Kein Status mehr: Die Zuordnung sagt nur, von wann bis wann jemand
               dazugehört. Ob er aktiv mitmacht, ist die Funktion „Passiv". -->
          <div class="row q-gutter-sm">
            <q-input v-model="zuordnungForm.von" label="Von" outlined dense type="date" class="col" clearable
              :min="form.eintrittsdatum || undefined" :max="form.austrittsdatum || undefined" />
            <q-input v-model="zuordnungForm.bis" label="Bis" outlined dense type="date" class="col" clearable />
          </div>
        </q-card-section>
        <q-separator />
        <q-card-actions align="right">
          <q-btn flat label="Abbrechen" v-close-popup />
          <q-btn label="Speichern" color="primary" unelevated :loading="zuordnungSaving" @click="saveZuordnung" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- Funktion anlegen / bearbeiten -->
    <q-dialog v-model="funktionFormOpen" persistent>
      <q-card style="min-width: 400px">
        <q-card-section class="text-h6">
          {{ editingFunktionId ? 'Funktion bearbeiten' : 'Neue Funktion' }}
        </q-card-section>
        <q-separator />
        <q-card-section class="q-gutter-sm">
          <q-select
            v-model="funktionForm.funktion" label="Funktion *" outlined dense
            :options="funktionOptionen" emit-value map-options
            :rules="[(v) => !!v || 'Pflichtfeld']"
          />
          <q-select
            v-model="funktionForm.abteilung_id" label="Abteilung" outlined dense
            :options="abteilungOptions" option-value="id" option-label="name"
            emit-value map-options clearable
          />

          <!-- „Bis Juli ÜL Tischtennis, ab August ÜL Volleyball" – auch hier darf
               die Vergangenheit nicht mitwandern. -->
          <div v-if="funktionWechselFrage" class="q-pa-sm rounded-borders"
               style="border: 1px solid rgba(128, 128, 128, .35)">
            <div class="text-caption text-weight-medium q-mb-xs">Was hat sich geändert?</div>
            <q-option-group v-model="funktionModus" :options="wechselOptionen" dense />
            <template v-if="funktionModus === 'wechsel'">
              <q-select v-model="funktionAb" label="Gilt ab *" outlined dense class="q-mt-sm"
                :options="funktionAbOptionen" emit-value map-options
                hint="Nur Monatserste – ein Schnitt mitten im Monat zählt ihn doppelt" />
              <div v-if="funktionAb" class="text-caption text-grey q-mt-xs">
                Die bisherige Zeile endet am {{ datumLang(vortag(funktionAb)) }}.
              </div>
              <q-banner v-if="abrechnungZeitraeume.length" dense rounded class="vtb-warnung q-mt-sm">
                <template #avatar><q-icon name="warning" /></template>
                <div class="text-weight-medium">
                  Bereits abgerechnet: {{ abrechnungZeitraeume.join(', ') }}
                </div>
                <div class="text-caption">
                  Die Sollstellung muss <b>gelöscht</b> und der Lauf wiederholt werden.
                  Nicht stornieren – Storno heißt „diesmal nicht abrechnen“, die
                  korrigierte Forderung entstünde dann nie.
                </div>
              </q-banner>
            </template>
          </div>

          <div class="row q-gutter-sm">
            <q-input v-model="funktionForm.von" label="Von *" outlined dense type="date" class="col" clearable
              :min="form.eintrittsdatum || undefined" :max="form.austrittsdatum || undefined" />
            <q-input v-model="funktionForm.bis" label="Bis" outlined dense type="date" class="col" clearable />
          </div>
        </q-card-section>
        <q-separator />
        <q-card-actions align="right">
          <q-btn flat label="Abbrechen" v-close-popup />
          <q-btn label="Speichern" color="primary" unelevated :loading="funktionSaving" @click="saveFunktion" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- Kontakt anlegen / bearbeiten -->
    <q-dialog v-model="kontaktFormOpen" persistent>
      <q-card style="min-width: 400px">
        <q-card-section class="text-h6">
          {{ editingKontaktId ? 'Kontakt bearbeiten' : 'Neuer Kontakt' }}
        </q-card-section>
        <q-separator />
        <q-card-section class="q-gutter-sm">
          <q-select v-model="kontaktForm.typ" label="Typ *" outlined dense
            :options="kontaktTypOptionen" emit-value map-options />
          <q-input v-model="kontaktForm.wert" label="Wert *" outlined dense
            :type="kontaktForm.typ === 'email' ? 'email' : 'text'"
            :rules="kontaktForm.typ === 'email' ? [mailRulePflicht] : []" />
          <q-input v-model="kontaktForm.label" label="Bezeichnung (optional, z. B. privat)" outlined dense />
          <q-toggle v-model="kontaktForm.ist_primaer" label="Primärer Kontakt dieses Typs" color="cyan-8" />
        </q-card-section>
        <q-separator />
        <q-card-actions align="right">
          <q-btn flat label="Abbrechen" v-close-popup />
          <q-btn label="Speichern" color="primary" unelevated :loading="kontaktSaving" @click="saveKontakt" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- Mannschaft anlegen / bearbeiten -->
    <q-dialog v-model="teamFormOpen" persistent>
      <q-card style="min-width: 400px">
        <q-card-section class="text-h6">
          {{ editingTeamId ? 'Mannschaft bearbeiten' : 'Zu Mannschaft hinzufügen' }}
        </q-card-section>
        <q-separator />
        <q-card-section class="q-gutter-sm">
          <q-select v-if="!editingTeamId" v-model="teamForm.mannschaft_id" :options="alleMannschaften"
            option-value="id" :option-label="t => `${t.name} (${t.abteilung_name})`" emit-value map-options
            use-input input-debounce="0" @filter="filterTeams" label="Mannschaft *" outlined dense>
            <template #option="scope">
              <q-item v-bind="scope.itemProps">
                <q-item-section>
                  <q-item-label>{{ scope.opt.name }} ({{ scope.opt.abteilung_name }})</q-item-label>
                  <q-item-label v-if="!mitgliedAbteilungIds.has(scope.opt.abteilung_id)"
                    caption class="text-orange-9">nicht in einer Abteilung des Mitglieds</q-item-label>
                </q-item-section>
              </q-item>
            </template>
          </q-select>
          <div v-if="!editingTeamId && gewaehltesTeamFremd" class="text-caption text-orange-9">
            <q-icon name="warning" size="xs" /> Das Mitglied gehört nicht zur Abteilung dieses Teams.
          </div>
          <q-select v-model="teamForm.rolle" :options="teamRolleOptionen" option-value="value" option-label="label"
            emit-value map-options label="Rolle *" outlined dense />
          <div class="row q-gutter-sm">
            <q-input v-model="teamForm.von" label="Von *" outlined dense type="date" class="col" clearable
              :min="form.eintrittsdatum || undefined" :max="form.austrittsdatum || undefined" />
            <q-input v-model="teamForm.bis" label="Bis" outlined dense type="date" class="col" clearable />
          </div>
        </q-card-section>
        <q-separator />
        <q-card-actions align="right">
          <q-btn flat label="Abbrechen" v-close-popup />
          <q-btn label="Speichern" color="primary" unelevated :loading="teamSaving" @click="saveTeam" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- Gebühren-Forderung für dieses Mitglied anlegen (Ticket #50) -->
    <q-dialog v-model="forderungFormOpen" persistent>
      <q-card style="min-width: 400px">
        <q-card-section class="text-h6">Gebühr anlegen</q-card-section>
        <q-separator />
        <q-card-section class="q-gutter-sm">
          <q-input v-model="forderungForm.datum" label="Datum *" outlined dense type="date" />
          <q-select v-model="forderungForm.gebuehr_id" :options="passendeGebuehren" option-value="id"
            :option-label="g => `${g.name} (${Number(g.betrag).toFixed(2)} €)`" emit-value map-options
            label="Gebühr *" outlined dense
            :hint="passendeGebuehren.length === 0 ? 'Keine passende Gebühr (Verein/Abteilung/Gültigkeit)' : ''" />
        </q-card-section>
        <q-separator />
        <q-card-actions align="right">
          <q-btn flat label="Abbrechen" v-close-popup />
          <q-btn label="Anlegen" color="primary" unelevated :loading="forderungSaving" @click="saveForderung" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- Wiedereintritt (#221) -->
    <q-dialog v-model="wiedereintrittOpen" persistent>
      <q-card style="width:100%;max-width:520px">
        <q-card-section class="text-h6">Wiedereintritt erfassen</q-card-section>
        <q-card-section class="q-pt-none q-gutter-sm">
          <div class="text-body2">
            Bisherige Mitgliedszeit:
            <b>{{ datumLang(pristineForm.eintrittsdatum) || '?' }} – {{ datumLang(pristineForm.austrittsdatum) }}</b>
          </div>
          <q-input v-model="wiedereintrittDatum" type="date" label="Neues Eintrittsdatum *"
            outlined dense :min="tagNach(pristineForm.austrittsdatum)" />
          <div v-if="wiedereintrittAbteilungen.length">
            <div class="text-body2">Wieder in diese Abteilungen (ab dem neuen Eintritt):</div>
            <q-checkbox v-for="a in wiedereintrittAbteilungen" :key="a.abteilung_id"
              v-model="wiedereintrittAuswahl" :val="a.abteilung_id" :disable="!a.darf"
              dense class="q-mr-md q-mt-xs">
              {{ a.name }}
              <span v-if="a.passiv" class="text-grey-7">(zuletzt passiv)</span>
              <span v-if="!a.darf" class="text-grey-7">(nicht dein Bereich)</span>
            </q-checkbox>
          </div>
          <ul class="text-caption q-pl-md q-my-none">
            <li>Die bisherige Zeit wird als frühere Mitgliedszeit abgelegt.</li>
            <li>Noch offene Abteilungen, Funktionen und Mannschaften enden zum alten Austritt.</li>
            <li>
              Die Mitgliedsnummer bleibt. Angehakte Abteilungen bekommen eine neue Zuordnung,
              Funktionen und Mannschaften danach bei Bedarf neu zuordnen.
            </li>
            <li v-if="wiedereintrittAbteilungen.some(a => a.passiv)">
              „Passiv“ wird nicht übernommen – danach bei Bedarf wieder eintragen.
            </li>
            <li>Ehrungen zählen ab dem neuen Eintritt.</li>
            <li v-if="pristineForm.zahlungsart === 'lastschrift'">
              SEPA: Liegt der letzte Einzug mehr als 36 Monate zurück, ist das alte Mandat
              verfallen. Dann wird ein neues mit neuer Referenz und dem neuen Eintritt als
              Mandatsdatum angelegt. Es muss unterschrieben vorliegen.
            </li>
          </ul>
          <div v-if="wiedereintrittError" class="text-negative text-caption">{{ wiedereintrittError }}</div>
        </q-card-section>
        <q-separator />
        <q-card-actions align="right">
          <q-btn flat label="Abbrechen" v-close-popup />
          <q-btn label="Wiedereintritt erfassen" color="primary" unelevated
            :loading="wiedereintrittSaving" @click="saveWiedereintritt" />
        </q-card-actions>
      </q-card>
    </q-dialog>
  </q-dialog>
</template>

<script setup>
import { ref, computed, watch } from 'vue'
import { useQuasar } from 'quasar'
import { api } from 'src/boot/axios'
import { mailRule, mailRulePflicht, pruefeMailadresse } from 'src/utils/email'
import { useAuthStore } from 'src/stores/auth'
import { ibanRule, normalizeIban, isValidIban } from 'src/utils/iban'
import { proposeAufnahmegebuehr } from 'src/utils/aufnahmegebuehr'
import { alterAus } from 'src/utils/datetime'
import { datumLang, heuteIso, istBeendet, istKuenftig, istLaufend, monatsErster, monatsErsteAuswahl, vortag } from 'src/utils/zeitraum'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  mitgliedId: { type: [Number, String], default: null },
  mitgliedName: { type: String, default: '' },
  // Personen-Kontext: User-ID (für Stammdaten-Speichern über /api/personen),
  // Neu-Anlage eines Mitgliedsatzes und die Zusatz-Tabs Kontakte/Mannschaften.
  userId: { type: [Number, String], default: null },
  isNew: { type: Boolean, default: false },
  initialTab: { type: String, default: 'stammdaten' },
  personMode: { type: Boolean, default: false },
})
const emit = defineEmits(['update:modelValue', 'saved'])

const $q = useQuasar()
const auth = useAuthStore()

// Alter zum eingetragenen Geburtsdatum (#182) – null, solange das Feld leer,
// unvollständig oder in der Zukunft ist.
const alterImFormular = computed(() => alterAus(form.value.geburtsdatum))

const canWrite = computed(() => auth.hasPermission('personen.write'))
const canDelete = computed(() => auth.hasPermission('personen.delete'))
// Ohne Bankdaten-Recht liefert das Backend leere Felder; sie als „nicht hinterlegt"
// anzuzeigen wäre falsch, deshalb entfällt der Abschnitt ganz.
const bankdatenSichtbar = computed(() => form.value.bankdaten_sichtbar !== false)
const canSeeTeams = computed(() => auth.hasPermission('mannschaften.read'))
const canSeeFinanzen = computed(() => auth.hasPermission('beitraege.read') || auth.hasPermission('gebuehren.read'))

const tab = ref('stammdaten')
const loading = ref(false)
// Sammelt, ob in dieser Sitzung etwas geändert wurde – nur dann lohnt sich beim
// Schließen ein 'saved' (damit der Aufrufer die Vorschau/Liste einmalig neu berechnet).
const dirty = ref(false)
// Lokale Kopie von props.isNew, damit wir nach dem ersten Speichern
// die Zusatz-Tabs (Abteilungen, Funktionen, Kontakte, Mannschaften) aktivieren können.
const isNewLocal = ref(props.isNew)
// Lokale mitglied_id für Neuanlagen: nach dem ersten Speichern haben wir eine ID,
// die wir für Abteilungen/Funktionen/Kontakte/Mannschaften benötigen.
const localMitgliedId = ref(props.mitgliedId)

// Hilfsfunktion: gibt die effektive mitglied_id zurück (lokal oder aus Props)
function getMitgliedId() {
  return localMitgliedId.value ?? props.mitgliedId
}

// ── Stammdaten ───────────────────────────────────────────────
// Personenart: Gastspieler (Gastspielgenehmigung) sind keine Vereinsmitglieder –
// ohne Mitgliedsnummer/Eintritt/Zahlung, ausgeklammert aus Beiträgen & Statistik.
const artOptions = [
  { label: 'Vereinsmitglied', value: 'mitglied' },
  { label: 'Gastspieler', value: 'gastspieler' },
]
// Nur noch beitragsrelevant/nicht – Rollen sind Funktionen (Schema v104).
const geschlechtOptions = [
  { label: 'männlich', value: 'm' },
  { label: 'weiblich', value: 'w' },
  { label: 'divers', value: 'd' },
]

// SEPA-Zustimmung als Haken über dem zahlungsart-Feld: 'lastschrift' steuert den
// Einzug im Fibu-Export (Feld 36); Standard für Neuanlagen = Lastschrift.
const einzugErlaubt = computed({
  get: () => form.value.zahlungsart === 'lastschrift',
  set: (v) => { form.value.zahlungsart = v ? 'lastschrift' : 'sonstiges' },
})

const emptyForm = () => ({
  vorname: '', nachname: '', mitgliedsnummer: null, geburtsdatum: null, geschlecht: null,
  email: null, telefon: null, strasse: null, plz: null, ort: null, land: null,
  // status wird nicht mehr angeboten (#173): Ob jemand dabei ist, sagt das
  // Austrittsdatum; aktiv/passiv pflegt der VTB nicht. Der geladene Wert wandert
  // beim Speichern unverändert zurück, damit er niemandem verloren geht.
  eintrittsdatum: null, austrittsdatum: null, status: 'aktiv', art: 'mitglied',
  zahlungsart: 'lastschrift',
  iban: null, bic: null, kontoinhaber: null, abgerechnet_bis: null,
  trainerlizenz_nr: null, qualifikation: null,
  trainerlizenz_gueltig_von: null, trainerlizenz_gueltig_bis: null,
})
const form = ref(emptyForm())
// Snapshot des zuletzt geladenen/gespeicherten Stands – Basis für die
// Erkennung ungespeicherter Stammdaten-Änderungen beim Schließen.
const pristineForm = ref(emptyForm())
const savingStamm = ref(false)
const stammError = ref('')
const istGast = computed(() => form.value.art === 'gastspieler')
// Steuert den Nachfrage-Dialog beim Schließen mit ungespeicherten Stammdaten.
const closeConfirmOpen = ref(false)

function snapshotForm() {
  pristineForm.value = JSON.parse(JSON.stringify(form.value))
}
// true, sobald sich ein Stammdaten-Feld gegenüber dem Snapshot unterscheidet.
const stammDirty = computed(() => JSON.stringify(form.value) !== JSON.stringify(pristineForm.value))

// ── Abteilungen ──────────────────────────────────────────────
const zuordnungen = ref([])
const abteilungOptions = ref([])
const zuordnungFormOpen = ref(false)
const zuordnungSaving = ref(false)
const editingZuordnungId = ref(null)
const editingZuordnungVersion = ref(null)
const zuordnungForm = ref({ abteilung_id: null, von: null, bis: null })

// Korrektur oder Wechsel: Zwei Änderungen sehen im Formular gleich aus und meinen
// das Gegenteil. „War von Anfang an ÜL Volleyball" gehört in die bestehende Zeile;
// „ist ab August ÜL Volleyball" braucht einen Schnitt, sonst wandert die ganze
// Vergangenheit mit — und der Beitragslauf rechnet rückwirkend falsch.
const wechselOptionen = [
  { label: 'Wechsel – gilt ab einem Stichtag, davor bleibt es beim Bisherigen', value: 'wechsel' },
  { label: 'Korrektur – der Eintrag war von Anfang an falsch', value: 'korrektur' },
]
// Bereits abgerechnete Zeiträume, die ein rückwirkender Stichtag nachträglich
// verändert. Bewusst ohne Beträge (s. Endpunkt): Wer Personen pflegt, muss
// deshalb keine Beitragsdaten sehen.
const abrechnungZeitraeume = ref([])

async function ladeAbrechnungsWarnung(ab) {
  abrechnungZeitraeume.value = []
  if (!ab || !getMitgliedId()) return
  try {
    const { data } = await api.get(`/api/mitglieder/${getMitgliedId()}/abrechnung-betroffen`,
      { params: { ab } })
    abrechnungZeitraeume.value = data.zeitraeume ?? []
  } catch {
    // Die Warnung ist Beiwerk – wenn sie nicht kommt, darf das den Wechsel nicht aufhalten.
  }
}

// Dasselbe für ein nachgetragenes oder geändertes Austrittsdatum: Der Austrittsmonat
// zählt voll, betroffen ist also alles ab dem Folgemonat – gerechnet vom früheren
// der beiden Daten, denn auch ein späteres oder gelöschtes Austrittsdatum ändert
// den Zeitraum, der bisher nach dem alten Austritt gekappt war.
const austrittZeitraeume = ref([])
let austrittAnfrage = 0

async function ladeAustrittsWarnung(neu, alt) {
  const anfrage = ++austrittAnfrage
  austrittZeitraeume.value = []
  if (!getMitgliedId() || (neu || null) === (alt || null)) return
  const basis = [neu, alt].filter(Boolean).sort()[0]
  const [j, m] = basis.slice(0, 10).split('-').map(Number)
  try {
    const { data } = await api.get(`/api/mitglieder/${getMitgliedId()}/abrechnung-betroffen`,
      { params: { ab: monatsErster(new Date(j, m, 1)) } })
    if (anfrage === austrittAnfrage) austrittZeitraeume.value = data.zeitraeume ?? []
  } catch {
    // Wie oben: Beiwerk, darf das Speichern nicht aufhalten.
  }
}

watch(() => [form.value.austrittsdatum, pristineForm.value.austrittsdatum],
  ([neu, alt]) => ladeAustrittsWarnung(neu, alt))

// ── Wiedereintritt / frühere Mitgliedszeiten (#221) ──────────
// Ein Mitglied führt nur EINE laufende Zeit. Wer wieder eintritt, bekommt eine
// neue; die alte wandert serverseitig in die Vorzeiten, offene Zuordnungen enden
// zum alten Austritt (sonst liefen sie und der Beitrag durch die Lücke weiter).
const vorzeiten = ref([])
const wiedereintrittOpen = ref(false)
const wiedereintrittDatum = ref(null)
const wiedereintrittSaving = ref(false)
const wiedereintrittError = ref('')
// Vorschlag: Abteilungen am Austrittstag – angehakt, soweit man dort zuordnen darf.
const wiedereintrittAbteilungen = ref([])
const wiedereintrittAuswahl = ref([])

// Angeboten wird er nur auf dem gespeicherten Stand: Erst ein gesichertes
// Austrittsdatum macht aus jemandem einen Ausgetretenen.
const kannWiedereintritt = computed(() =>
  !isNewLocal.value && canWrite.value && !!pristineForm.value.austrittsdatum)

// Ein bereits vergangener Austritt wird im Formular geleert – fast immer ein
// Wiedereintritt im falschen Gewand. Ein künftiger Austritt (Kündigung zum
// Jahresende) darf dagegen still zurückgenommen werden.
const austrittGeleert = computed(() => {
  const alt = pristineForm.value.austrittsdatum
  return !isNewLocal.value && !!alt && !form.value.austrittsdatum
    && alt.slice(0, 10) < heuteIso()
})

/** Der Tag nach einem ISO-Datum (YYYY-MM-DD), '' bei leerem Wert. */
function tagNach(iso) {
  if (!iso) return ''
  const [j, m, t] = iso.slice(0, 10).split('-').map(Number)
  const d = new Date(j, m - 1, t + 1)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

async function loadVorzeiten() {
  const id = getMitgliedId()
  vorzeiten.value = []
  if (id == null) return
  try {
    const { data } = await api.get(`/api/mitglieder/${id}/vorzeiten`)
    vorzeiten.value = data
  } catch {
    // Reine Zusatzanzeige – darf die Stammdaten nicht blockieren.
  }
}

async function openWiedereintritt() {
  const fruehester = tagNach(pristineForm.value.austrittsdatum)
  const vorschlag = monatsErster()
  wiedereintrittDatum.value = vorschlag >= fruehester ? vorschlag : fruehester
  wiedereintrittError.value = ''
  wiedereintrittAbteilungen.value = []
  wiedereintrittAuswahl.value = []
  wiedereintrittOpen.value = true
  try {
    const { data } = await api.get(`/api/mitglieder/${getMitgliedId()}/wiedereintritt/abteilungen`)
    wiedereintrittAbteilungen.value = data
    wiedereintrittAuswahl.value = data.filter(a => a.darf).map(a => a.abteilung_id)
  } catch {
    // Nur ein Vorschlag – ohne ihn geht der Wiedereintritt trotzdem.
  }
}

async function saveWiedereintritt() {
  wiedereintrittError.value = ''
  if (!wiedereintrittDatum.value) {
    wiedereintrittError.value = 'Bitte das neue Eintrittsdatum angeben.'
    return
  }
  wiedereintrittSaving.value = true
  try {
    const { data } = await api.post(`/api/mitglieder/${getMitgliedId()}/wiedereintritt`, {
      eintrittsdatum: wiedereintrittDatum.value,
      expected_version: pristineForm.value.version,
      abteilung_ids: wiedereintrittAuswahl.value,
    })
    wiedereintrittOpen.value = false
    dirty.value = true
    const anzahl = Object.values(data.beendet ?? {}).reduce((a, b) => a + b, 0)
    const wieder = data.zugeordnet?.length ?? 0
    const teile = []
    if (anzahl) teile.push(`${anzahl} offene Zuordnung${anzahl > 1 ? 'en' : ''} zum alten Austritt beendet`)
    if (wieder) teile.push(`${wieder} Abteilung${wieder > 1 ? 'en' : ''} ab dem neuen Eintritt wieder zugeordnet`)
    $q.notify({
      type: 'positive',
      message: 'Wiedereintritt erfasst',
      caption: (teile.length ? teile.join(', ') + '. ' : '')
        + 'Funktionen und Mannschaften bei Bedarf neu zuordnen.',
    })
    if (data.mandat?.neu) {
      // Bleibt stehen, bis man es wegklickt: ohne unterschriebenes Mandat kein Einzug.
      $q.notify({
        type: 'warning',
        timeout: 0,
        actions: [{ label: 'OK', color: 'dark' }],
        message: `Neues SEPA-Mandat ${data.mandat.mandatsref} ab ${datumLang(data.mandat.mandatsdatum)}`,
        caption: `Letzter Einzug ${datumLang(data.mandat.letzter_einzug)}, also mehr als 36 Monate her. `
          + 'Das alte Mandat ist verfallen. Das neue bitte unterschreiben lassen. '
          + 'Es geht mit dem nächsten Einzug bzw. Fibu-Export hinaus.',
      })
    }
    await loadAll()
  } catch (e) {
    wiedereintrittError.value = e.response?.data?.detail || 'Fehler beim Speichern'
  } finally {
    wiedereintrittSaving.value = false
  }
}

function deleteVorzeit(v) {
  $q.dialog({
    title: 'Vorzeit entfernen',
    message: `Frühere Mitgliedszeit „${datumLang(v.eintrittsdatum) || '?'} – ${datumLang(v.austrittsdatum)}" entfernen? `
      + 'Ein- und Austrittsdatum des Mitglieds bleiben dabei unverändert.',
    cancel: true, persistent: true,
  }).onOk(async () => {
    try {
      await api.delete(`/api/mitglieder/${getMitgliedId()}/vorzeiten/${v.id}`)
      dirty.value = true
      await loadVorzeiten()
      $q.notify({ type: 'positive', message: 'Vorzeit entfernt' })
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Entfernen' })
    }
  })
}

/** Vorschlag: der Erste des laufenden Monats, sonst der früheste zulässige. */
function vorgeschlagenerStichtag(optionen) {
  const dieserMonat = monatsErster()
  return optionen.some(o => o.value === dieserMonat) ? dieserMonat : (optionen[0]?.value ?? null)
}

// ── Funktionen ───────────────────────────────────────────────
const funktionen = ref([])
const funktionOptionen = ref([])
const funktionFormOpen = ref(false)
const funktionSaving = ref(false)
const editingFunktionId = ref(null)
const editingFunktionVersion = ref(null)
const funktionForm = ref({ funktion: null, abteilung_id: null, von: null, bis: null })
const editingFunktionOriginal = ref(null)
const funktionModus = ref('wechsel')
const funktionAb = ref(null)

function funktionLabel(f) {
  if (!f) return ''
  return funktionOptionen.value.find(o => o.value === f)?.label ?? f
}

// ── Kontakte (nur Personen-Kontext) ──────────────────────────
const kontakte = ref([])
const kontaktFormOpen = ref(false)
const kontaktSaving = ref(false)
const editingKontaktId = ref(null)
const editingKontaktVersion = ref(null)
const kontaktForm = ref({ typ: 'email', wert: '', label: '', ist_primaer: false })
const kontaktTypOptionen = [
  { label: 'E-Mail', value: 'email' },
  { label: 'Telefon', value: 'telefon' },
  { label: 'Mobil', value: 'mobil' },
  { label: 'Fax', value: 'fax' },
]
function typLabel(t) { return kontaktTypOptionen.find(o => o.value === t)?.label ?? t }
function kontaktIcon(t) { return { email: 'mail', telefon: 'call', mobil: 'smartphone', fax: 'fax' }[t] ?? 'contact_phone' }

// ── Mannschaften (nur Personen-Kontext) ──────────────────────
const mitgliedTeams = ref([])
const alleMannschaften = ref([])
const alleMannschaftenAll = ref([])
// Sichtbare Teams ohne Pflegerecht. Bewusst die Negativliste: Zuordnungen zu
// inzwischen gelöschten Teams stehen in keiner Liste und bleiben bearbeitbar.
const fremdeTeamIds = ref(new Set())
const darfKader = (t) => !fremdeTeamIds.value.has(t.mannschaft_id)
const teamFormOpen = ref(false)
const teamSaving = ref(false)
const editingTeamId = ref(null)
const editingTeamMannschaft = ref(null)
const editingTeamVersion = ref(null)
const teamForm = ref({ mannschaft_id: null, rolle: 'spieler', von: null, bis: null })
const teamRolleOptionen = [
  { label: 'Spieler', value: 'spieler' },
  { label: 'Übungsleiter', value: 'uebungsleiter' },
  { label: 'Betreuer', value: 'betreuer' },
]
function teamRolleLabel(r) { return teamRolleOptionen.find(o => o.value === r)?.label ?? r }
function teamRolleColor(r) {
  return { spieler: 'blue', uebungsleiter: 'indigo', betreuer: 'teal' }[r] ?? 'grey'
}
function filterTeams(val, update) {
  const needle = val.toLowerCase()
  update(() => {
    alleMannschaften.value = !needle
      ? alleMannschaftenAll.value
      : alleMannschaftenAll.value.filter(t => `${t.name} ${t.abteilung_name}`.toLowerCase().includes(needle))
  })
}

// ── Laden ────────────────────────────────────────────────────
watch(() => props.modelValue, (open) => {
  if (!open) return
  tab.value = props.initialTab || 'stammdaten'
  dirty.value = false
  stammError.value = ''
  closeConfirmOpen.value = false
  isNewLocal.value = props.isNew
  localMitgliedId.value = props.mitgliedId
  if (props.isNew) {
    // Neu-Anlage: nur Stammdaten, noch keine mitglied_id → nichts zu laden.
    form.value = emptyForm()
    vorzeiten.value = []
    snapshotForm()
  } else if (getMitgliedId() != null) {
    loadAll()
  }
})

async function loadAll() {
  loading.value = true
  stammError.value = ''
  try {
    const reqs = [
      api.get(`/api/mitglieder/${getMitgliedId()}`),
      api.get('/api/abteilungen/'),
      api.get(`/api/mitglieder/${getMitgliedId()}/funktionen`),
      api.get('/api/funktionen'),
      api.get(`/api/mitglieder/${getMitgliedId()}/abteilungen`),
    ]
    if (props.personMode) {
      reqs.push(api.get(`/api/mitglieder/${getMitgliedId()}/kontakte`))
    }
    const res = await Promise.all(reqs)
    const [{ data: m }, { data: ab }, { data: fns }, { data: katalog }, { data: z }] = res
    form.value = { ...emptyForm(), ...m }
    // Zahlungsart auf den SEPA-Haken normalisieren: ein expliziter Nicht-Lastschrift-Wert
    // (Altwert 'ueberweisung' o.Ä.) wird zu 'sonstiges'; alles übrige (auch leer) ist
    // 'lastschrift' (Standard).
    form.value.zahlungsart = m.zahlungsart && m.zahlungsart !== 'lastschrift' ? 'sonstiges' : 'lastschrift'
    snapshotForm()
    abteilungOptions.value = ab
    funktionen.value = fns
    funktionOptionen.value = katalog.map(f => ({ label: f.name, value: f.key }))
    zuordnungen.value = z
    if (props.personMode) {
      kontakte.value = res[5].data
    }
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Laden' })
  } finally {
    loading.value = false
  }
  // Mannschaften separat & fehlertolerant laden: fehlt mannschaften.read,
  // darf der 403 nicht die übrigen Stammdaten blockieren (Ticket #30).
  if (props.personMode && canSeeTeams.value) {
    loadTeams()
  }
  if (canSeeFinanzen.value) {
    loadFinanzen()
  }
  loadVorzeiten()
}

// Beiträge/Gebühren der Person (read-only) – fehlertolerant nachladen.
const mitgliedSollstellungen = ref([])
const mitgliedForderungen = ref([])
// Beitragsvorschau aktuelles Quartal (Ticket #53): projizierte Positionen, für die
// noch keine Sollstellung existiert – als "Vorschau" zusätzlich zur realen Liste.
const mitgliedVorschau = ref([])
const vorschauPositionen = computed(() =>
  mitgliedVorschau.value.filter((p) => !p.bereits_vorhanden))
// Storno/Löschen/Wiederherstellen sind finanzwirksam → an das jeweilige Abrechnen-Recht gebunden.
const kannBeitragAbrechnen = computed(() => auth.hasPermission('beitraege.abrechnen'))
const kannGebuehrAbrechnen = computed(() => auth.hasPermission('gebuehren.abrechnen'))
// Papierkorb (Ticket #52): gelöschte Sollstellungen/Forderungen dieses Mitglieds.
const papierkorbOffen = ref(false)
const papierkorbSollstellungen = ref([])
const papierkorbForderungen = ref([])
const papierkorbAnzahl = computed(() => papierkorbSollstellungen.value.length + papierkorbForderungen.value.length)
// Die VTB-App kennt zur Sollstellung nur: erzeugt (offen) und ob sie an die Fibu
// übergeben wurde – kein „bezahlt". Zahlung/Ausgleich passiert in der Fibu.
function fibuStatus(item) {
  if (item.status === 'storniert') {
    return item.exportiert_in_export_id
      ? { label: 'storniert (Gegenbuchung an Fibu)', color: 'grey' }
      : { label: 'storniert', color: 'grey' }
  }
  if (item.exportiert_in_export_id) return { label: 'an Fibu übergeben', color: 'indigo' }
  return { label: 'erstellt', color: 'orange' }
}

async function loadFinanzen() {
  const id = getMitgliedId()
  if (id == null) return
  papierkorbOffen.value = false
  papierkorbSollstellungen.value = []
  papierkorbForderungen.value = []
  try {
    if (auth.hasPermission('beitraege.read')) {
      const { data } = await api.get(`/api/beitraege/sollstellungen/mitglied/${id}`)
      mitgliedSollstellungen.value = data
      try {
        const { data: vs } = await api.get(`/api/beitraege/vorschau/mitglied/${id}`)
        mitgliedVorschau.value = vs
      } catch { mitgliedVorschau.value = [] }
    }
    if (auth.hasPermission('gebuehren.read')) {
      const { data } = await api.get(`/api/gebuehren/forderungen/mitglied/${id}`)
      mitgliedForderungen.value = data
    }
  } catch { /* still: read-only Zusatzsicht, blockiert die Stammdaten nicht */ }
}

// ── Storno / Löschen / Papierkorb (Tickets #51/#52) ──────────
async function loadPapierkorb() {
  const id = getMitgliedId()
  if (id == null) return
  try {
    if (kannBeitragAbrechnen.value) {
      const { data } = await api.get(`/api/beitraege/sollstellungen/papierkorb/mitglied/${id}`)
      papierkorbSollstellungen.value = data
    }
    if (kannGebuehrAbrechnen.value) {
      const { data } = await api.get(`/api/gebuehren/forderungen/papierkorb/mitglied/${id}`)
      papierkorbForderungen.value = data
    }
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Laden des Papierkorbs' })
  }
}

async function togglePapierkorb() {
  papierkorbOffen.value = !papierkorbOffen.value
  if (papierkorbOffen.value) await loadPapierkorb()
}

function stornoSollstellung(s) {
  $q.dialog({
    title: 'Sollstellung stornieren',
    message: `Sollstellung „${s.beitragsregel_name} · ${s.zeitraum}" stornieren? Sie bleibt bestehen und wird bei einer erneuten Abrechnung nicht neu erzeugt.`,
    cancel: true, persistent: true,
  }).onOk(async () => {
    try {
      await api.patch(`/api/beitraege/sollstellungen/${s.id}`)
      dirty.value = true
      await loadFinanzen()
      $q.notify({ type: 'positive', message: 'Sollstellung storniert' })
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Stornieren' })
    }
  })
}

function deleteSollstellung(s) {
  $q.dialog({
    title: 'Sollstellung löschen',
    message: `Sollstellung „${s.beitragsregel_name} · ${s.zeitraum}" in den Papierkorb verschieben? Anders als beim Storno wird sie bei der nächsten Abrechnung wieder neu angelegt.`,
    cancel: true, persistent: true, ok: { label: 'Löschen', color: 'negative' },
  }).onOk(async () => {
    try {
      await api.delete(`/api/beitraege/sollstellungen/${s.id}`)
      dirty.value = true
      await loadFinanzen()
      $q.notify({ type: 'positive', message: 'In den Papierkorb verschoben' })
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Löschen' })
    }
  })
}

async function restoreSollstellung(s) {
  try {
    await api.post(`/api/beitraege/sollstellungen/${s.id}/restore`)
    dirty.value = true
    await loadFinanzen()
    papierkorbOffen.value = true
    await loadPapierkorb()
    $q.notify({ type: 'positive', message: 'Sollstellung wiederhergestellt' })
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Wiederherstellen' })
  }
}

function stornoForderung(f) {
  $q.dialog({
    title: 'Forderung stornieren',
    message: `Forderung „${f.gebuehr_name}" wirklich stornieren?`,
    cancel: true, persistent: true,
  }).onOk(async () => {
    try {
      await api.patch(`/api/gebuehren/forderungen/${f.id}`)
      dirty.value = true
      await loadFinanzen()
      $q.notify({ type: 'positive', message: 'Forderung storniert' })
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Stornieren' })
    }
  })
}

function deleteForderung(f) {
  $q.dialog({
    title: 'Forderung löschen',
    message: `Forderung „${f.gebuehr_name}" in den Papierkorb verschieben?`,
    cancel: true, persistent: true, ok: { label: 'Löschen', color: 'negative' },
  }).onOk(async () => {
    try {
      await api.delete(`/api/gebuehren/forderungen/${f.id}`)
      dirty.value = true
      await loadFinanzen()
      $q.notify({ type: 'positive', message: 'In den Papierkorb verschoben' })
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Löschen' })
    }
  })
}

async function restoreForderung(f) {
  try {
    await api.post(`/api/gebuehren/forderungen/${f.id}/restore`)
    dirty.value = true
    await loadFinanzen()
    papierkorbOffen.value = true
    await loadPapierkorb()
    $q.notify({ type: 'positive', message: 'Forderung wiederhergestellt' })
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Wiederherstellen' })
  }
}

// ── Gebühren-Forderung anlegen (Ticket #50) ──────────────────
// Direkt aus dem Mitglieds-Editor eine Forderung für dieses Mitglied erfassen –
// als Abkürzung zum Menüpunkt „Gebühren → Forderungen" (der bestehen bleibt).
const gebuehrenKatalog = ref([])
const forderungFormOpen = ref(false)
const forderungSaving = ref(false)
const forderungForm = ref({ gebuehr_id: null, datum: '' })
const canWriteGebuehren = computed(() => auth.hasPermission('gebuehren.write'))

// Nur Gebühren, die für dieses Mitglied passen: Verein (ohne Abteilung) oder eine
// Abteilung des Mitglieds, und am Forderungsdatum gültig. Altersbedingungen steuern
// nur den Auto-Vorschlag, nicht die manuelle Auswahl (analog GebuehrenPage).
const passendeGebuehren = computed(() => {
  const datum = forderungForm.value.datum || new Date().toISOString().slice(0, 10)
  const abt = new Set(zuordnungen.value.map(z => z.abteilung_id))
  return gebuehrenKatalog.value.filter(g => {
    if (g.gueltig_ab && g.gueltig_ab > datum) return false
    if (g.gueltig_bis && g.gueltig_bis < datum) return false
    return g.abteilung_id == null || abt.has(g.abteilung_id)
  })
})

// Gewählte Gebühr verwerfen, wenn sie nach Datumswechsel nicht mehr passt.
watch(passendeGebuehren, (list) => {
  if (forderungForm.value.gebuehr_id && !list.some(g => g.id === forderungForm.value.gebuehr_id)) {
    forderungForm.value.gebuehr_id = null
  }
})

async function openForderungForm() {
  forderungForm.value = { gebuehr_id: null, datum: new Date().toISOString().slice(0, 10) }
  try {
    const { data } = await api.get('/api/gebuehren')
    gebuehrenKatalog.value = data
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Laden der Gebühren' })
    return
  }
  forderungFormOpen.value = true
}

async function saveForderung() {
  if (!forderungForm.value.gebuehr_id || !forderungForm.value.datum) {
    $q.notify({ type: 'negative', message: 'Gebühr und Datum sind erforderlich.' })
    return
  }
  forderungSaving.value = true
  try {
    await api.post('/api/gebuehren/forderungen', {
      gebuehr_id: forderungForm.value.gebuehr_id,
      mitglied_id: getMitgliedId(),
      datum: forderungForm.value.datum,
    })
    dirty.value = true
    forderungFormOpen.value = false
    await loadFinanzen()
    $q.notify({ type: 'positive', message: 'Forderung angelegt' })
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Anlegen' })
  } finally {
    forderungSaving.value = false
  }
}

async function loadTeams() {
  try {
    const [{ data: teams }, { data: alle }] = await Promise.all([
      api.get(`/api/mitglieder/${getMitgliedId()}/mannschaften`),
      api.get('/api/mannschaften'),
    ])
    mitgliedTeams.value = teams
    // Auswahl nur mit Teams, deren Kader man pflegen darf (Recht gilt ggf. je Abteilung).
    const pflegbar = alle.filter(m => m.darf_kader_verwalten)
    alleMannschaftenAll.value = pflegbar
    alleMannschaften.value = pflegbar
    fremdeTeamIds.value = new Set(alle.filter(m => !m.darf_kader_verwalten).map(m => m.id))
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Laden der Mannschaften' })
  }
}

async function reloadZuordnungen() {
  const { data } = await api.get(`/api/mitglieder/${getMitgliedId()}/abteilungen`)
  zuordnungen.value = data
}

async function reloadFunktionen() {
  const { data } = await api.get(`/api/mitglieder/${getMitgliedId()}/funktionen`)
  funktionen.value = data
}

async function reloadKontakte() {
  const { data } = await api.get(`/api/mitglieder/${getMitgliedId()}/kontakte`)
  kontakte.value = data
}

async function reloadTeams() {
  const { data } = await api.get(`/api/mitglieder/${getMitgliedId()}/mannschaften`)
  mitgliedTeams.value = data
}

// ── Stammdaten speichern ─────────────────────────────────────
async function saveStammdaten() {
  stammError.value = ''
  // Eintrittsdatum ist auch bei Gastspielern Pflicht (Beginn der Gastspielgenehmigung);
  // nur das Geburtsdatum bleibt für Gastspieler optional.
  if (!form.value.eintrittsdatum) {
    stammError.value = 'Eintrittsdatum ist erforderlich.'
    return false
  }
  if (!istGast.value && !form.value.geburtsdatum) {
    stammError.value = 'Geburtsdatum ist erforderlich.'
    return false
  }
  form.value.iban = normalizeIban(form.value.iban)
  if (form.value.iban && !isValidIban(form.value.iban)) {
    stammError.value = 'Ungültige IBAN – bitte Format und Prüfziffer prüfen.'
    return false
  }
  // Trainerlizenz: Nr., Gültig-von und Gültig-bis nur gemeinsam (alle drei oder keins).
  const lizGesetzt = [form.value.trainerlizenz_nr, form.value.trainerlizenz_gueltig_von,
    form.value.trainerlizenz_gueltig_bis].filter((v) => v != null && v !== '')
  if (lizGesetzt.length > 0 && lizGesetzt.length < 3) {
    stammError.value = 'Trainerlizenz nur vollständig: Lizenz-Nr., Gültig-von und Gültig-bis '
      + 'zusammen ausfüllen (oder alle leer).'
    return false
  }
  if (lizGesetzt.length === 3
      && form.value.trainerlizenz_gueltig_von > form.value.trainerlizenz_gueltig_bis) {
    stammError.value = "Lizenz: 'Gültig von' darf nicht nach 'Gültig bis' liegen."
    return false
  }
  savingStamm.value = true
  try {
    if (props.personMode) {
      // E-Mail/Telefon/Mitgliedsnr. werden im Personen-Kontext nicht hier gepflegt
      // (Kontaktdaten → Kontakte-Tab; ohne telefon-Feld lässt das Backend den
      // primären Telefon-Kontakt unangetastet).
      const payload = {
        vorname: form.value.vorname,
        nachname: form.value.nachname,
        geburtsdatum: form.value.geburtsdatum || null,
        geschlecht: form.value.geschlecht || null,
        strasse: form.value.strasse || null,
        plz: form.value.plz || null,
        ort: form.value.ort || null,
        land: form.value.land || null,
        eintrittsdatum: form.value.eintrittsdatum || null,
        austrittsdatum: form.value.austrittsdatum || null,
        status: form.value.status,
        art: form.value.art || 'mitglied',
        zahlungsart: form.value.zahlungsart || '',
        iban: form.value.iban || null,
        bic: form.value.bic || null,
        kontoinhaber: form.value.kontoinhaber || null,
        abgerechnet_bis: form.value.abgerechnet_bis || null,
        trainerlizenz_nr: form.value.trainerlizenz_nr || null,
        qualifikation: form.value.qualifikation || null,
        trainerlizenz_gueltig_bis: form.value.trainerlizenz_gueltig_bis || null,
        trainerlizenz_gueltig_von: form.value.trainerlizenz_gueltig_von || null,
        expected_version: form.value.version ?? 1,
      }
      let response
      if (isNewLocal.value) {
        response = await api.post(`/api/personen/${props.userId}/mitglied`, payload)
      } else if (props.userId != null) {
        response = await api.put(`/api/personen/${props.userId}/mitglied`, payload)
      } else {
        // Mitglied ohne Login-Account → über mitglied_id
        response = await api.put(`/api/personen/mitglied/${getMitgliedId()}`, payload)
      }
      // Für Neuanlagen: mitglied_id aus der Antwort speichern
      if (isNewLocal.value && response?.data?.mitglied?.id) {
        localMitgliedId.value = response.data.mitglied.id
      }
    } else {
      await api.put(`/api/mitglieder/${getMitgliedId()}`, form.value)
    }
    dirty.value = true
    const wasNew = isNewLocal.value
    $q.notify({ type: 'positive', message: wasNew ? 'Mitglied erfasst' : 'Stammdaten gespeichert' })
    if (wasNew) {
      // Mitglied existiert jetzt – Dialog bleibt offen, damit Zuordnungen/Kontakte
      // direkt erfasst werden können (Ticket #43). Zusatz-Tabs aktivieren und die
      // Kataloge/Listen (Abteilungen, Funktionen, Kontakte, Mannschaften) nachladen,
      // sonst sind die Auswahllisten leer und der Datensatz hätte keine version.
      // loadAll() setzt dabei auch den Snapshot neu.
      isNewLocal.value = false
      await loadAll()
    } else {
      snapshotForm()
    }
    return true
  } catch (e) {
    stammError.value = e.response?.data?.detail || 'Fehler beim Speichern'
    return false
  } finally {
    savingStamm.value = false
  }
}

// Standard-Beginn einer Zuordnung: heute – aber nie vor dem Vereinseintritt.
// Bei zukünftigem Eintrittsdatum wird dieses vorbelegt (Zuordnung kann nicht vor
// der Mitgliedschaft beginnen).
function defaultVon() {
  const heute = new Date().toISOString().slice(0, 10)
  const eintritt = form.value?.eintrittsdatum
  return (eintritt && eintritt > heute) ? eintritt : heute
}

// ── Abteilungs-Zuordnungen ───────────────────────────────────
// Die Frage stellt sich nur an einer LAUFENDEN Zeile und nur, wenn sich das *Was*
// ändert. Bei einer beendeten Zeile gibt es nichts zu schneiden, und eine reine
// Datumsänderung ist immer eine Korrektur. An der Abteilungs-Zuordnung gibt es
// seit v105 kein „Was" mehr — dort ist immer nur ein Datum zu korrigieren.
const funktionWechselFrage = computed(() => {
  const alt = editingFunktionOriginal.value
  if (!editingFunktionId.value || !istLaufend(alt ?? {})) return false
  return funktionForm.value.funktion !== alt?.funktion
    || (funktionForm.value.abteilung_id || null) !== (alt?.abteilung_id || null)
})

const funktionAbOptionen = computed(() => monatsErsteAuswahl({
  von: editingFunktionOriginal.value?.von,
  bis: editingFunktionOriginal.value?.bis,
  eintritt: form.value.eintrittsdatum,
  austritt: form.value.austrittsdatum,
}))

watch([funktionAb, funktionModus, funktionWechselFrage],
  ([ab, modus, frage]) => ladeAbrechnungsWarnung(frage && modus === 'wechsel' ? ab : null))

function openZuordnungForm(z) {
  if (z) {
    editingZuordnungId.value = z.id
    editingZuordnungVersion.value = z.version
    zuordnungForm.value = { abteilung_id: z.abteilung_id, von: z.von, bis: z.bis }
  } else {
    editingZuordnungId.value = null
    editingZuordnungVersion.value = null
    zuordnungForm.value = { abteilung_id: null, von: defaultVon(), bis: null }
  }
  zuordnungFormOpen.value = true
}

async function saveZuordnung() {
  zuordnungSaving.value = true
  const istNeu = !editingZuordnungId.value
  const neueAbteilungId = zuordnungForm.value.abteilung_id
  const von = zuordnungForm.value.von || defaultVon()
  try {
    if (editingZuordnungId.value) {
      await api.put(`/api/mitglieder/${getMitgliedId()}/abteilungen/${editingZuordnungId.value}`, {
        von: zuordnungForm.value.von || null,
        bis: zuordnungForm.value.bis || null,
        expected_version: editingZuordnungVersion.value,
      })
    } else {
      await api.post(`/api/mitglieder/${getMitgliedId()}/abteilungen`, {
        abteilung_id: zuordnungForm.value.abteilung_id,
        von: zuordnungForm.value.von || null,
        bis: zuordnungForm.value.bis || null,
      })
    }
    dirty.value = true
    zuordnungFormOpen.value = false
    await reloadZuordnungen()
    $q.notify({ type: 'positive', message: 'Gespeichert' })
    // Ticket #42: bei NEUER Abteilungs-Zuordnung passende Aufnahmegebühr vorschlagen.
    if (istNeu) {
      await proposeAufnahmegebuehr($q, { mitgliedId: getMitgliedId(), abteilungId: neueAbteilungId, datum: von })
    }
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Speichern' })
  } finally {
    zuordnungSaving.value = false
  }
}

function deleteZuordnung(z) {
  $q.dialog({
    title: 'Zuordnung entfernen',
    message: `Zuordnung zu „${z.abteilung_name}" wirklich entfernen?`,
    cancel: true, persistent: true,
  }).onOk(async () => {
    try {
      await api.delete(`/api/mitglieder/${getMitgliedId()}/abteilungen/${z.id}`)
      dirty.value = true
      await reloadZuordnungen()
      $q.notify({ type: 'positive', message: 'Zuordnung entfernt' })
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Löschen' })
    }
  })
}

// ── Funktionen ───────────────────────────────────────────────
function openFunktionForm(f) {
  if (f) {
    editingFunktionId.value = f.id
    editingFunktionVersion.value = f.version
    funktionForm.value = { funktion: f.funktion, abteilung_id: f.abteilung_id, von: f.von, bis: f.bis }
  } else {
    editingFunktionId.value = null
    editingFunktionVersion.value = null
    funktionForm.value = { funktion: null, abteilung_id: null, von: defaultVon(), bis: null }
  }
  editingFunktionOriginal.value = f ? { ...f } : null
  funktionModus.value = 'wechsel'
  funktionAb.value = vorgeschlagenerStichtag(funktionAbOptionen.value)
  abrechnungZeitraeume.value = []
  funktionFormOpen.value = true
}

async function saveFunktion() {
  if (!funktionForm.value.funktion) {
    $q.notify({ type: 'negative', message: 'Bitte eine Funktion auswählen.' })
    return
  }
  if (!funktionForm.value.von) {
    $q.notify({ type: 'negative', message: 'Bitte ein „Von"-Datum angeben (Zeitraum ist Pflicht).' })
    return
  }
  const istWechsel = funktionWechselFrage.value && funktionModus.value === 'wechsel'
  if (istWechsel && !funktionAb.value) {
    $q.notify({ type: 'negative', message: 'Bitte einen Stichtag für den Wechsel wählen.' })
    return
  }
  funktionSaving.value = true
  try {
    if (istWechsel) {
      await api.post(`/api/mitglieder/${getMitgliedId()}/funktionen/${editingFunktionId.value}/wechsel`, {
        ab: funktionAb.value,
        funktion: funktionForm.value.funktion,
        abteilung_id: funktionForm.value.abteilung_id || null,
        expected_version: editingFunktionVersion.value,
      })
    } else if (editingFunktionId.value) {
      await api.put(`/api/mitglieder/${getMitgliedId()}/funktionen/${editingFunktionId.value}`, {
        funktion: funktionForm.value.funktion,
        abteilung_id: funktionForm.value.abteilung_id || null,
        von: funktionForm.value.von || null,
        bis: funktionForm.value.bis || null,
        expected_version: editingFunktionVersion.value,
      })
    } else {
      await api.post(`/api/mitglieder/${getMitgliedId()}/funktionen`, {
        funktion: funktionForm.value.funktion,
        abteilung_id: funktionForm.value.abteilung_id || null,
        von: funktionForm.value.von || null,
        bis: funktionForm.value.bis || null,
      })
    }
    dirty.value = true
    funktionFormOpen.value = false
    await reloadFunktionen()
    $q.notify({ type: 'positive', message: 'Gespeichert' })
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Speichern' })
  } finally {
    funktionSaving.value = false
  }
}

function deleteFunktion(f) {
  $q.dialog({
    title: 'Funktion entfernen',
    message: `Funktion „${funktionLabel(f.funktion)}" wirklich entfernen?`,
    cancel: true, persistent: true,
  }).onOk(async () => {
    try {
      await api.delete(`/api/mitglieder/${getMitgliedId()}/funktionen/${f.id}`)
      dirty.value = true
      await reloadFunktionen()
      $q.notify({ type: 'positive', message: 'Funktion entfernt' })
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Löschen' })
    }
  })
}

// ── Kontakte ─────────────────────────────────────────────────
function openKontaktForm(k) {
  if (k) {
    editingKontaktId.value = k.id
    editingKontaktVersion.value = k.version
    kontaktForm.value = { typ: k.typ, wert: k.wert, label: k.label ?? '', ist_primaer: k.ist_primaer }
  } else {
    editingKontaktId.value = null
    editingKontaktVersion.value = null
    kontaktForm.value = { typ: 'email', wert: '', label: '', ist_primaer: false }
  }
  kontaktFormOpen.value = true
}

async function saveKontakt() {
  if (!kontaktForm.value.typ || !kontaktForm.value.wert.trim()) {
    $q.notify({ type: 'negative', message: 'Typ und Wert sind erforderlich.' })
    return
  }
  const mailFehler = kontaktForm.value.typ === 'email'
    && pruefeMailadresse(kontaktForm.value.wert.trim())
  if (mailFehler) {
    $q.notify({ type: 'negative', message: mailFehler })
    return
  }
  kontaktSaving.value = true
  try {
    if (editingKontaktId.value) {
      await api.put(`/api/mitglieder/${getMitgliedId()}/kontakte/${editingKontaktId.value}`, {
        typ: kontaktForm.value.typ,
        wert: kontaktForm.value.wert.trim(),
        label: kontaktForm.value.label || null,
        ist_primaer: kontaktForm.value.ist_primaer,
        expected_version: editingKontaktVersion.value,
      })
    } else {
      await api.post(`/api/mitglieder/${getMitgliedId()}/kontakte`, {
        typ: kontaktForm.value.typ,
        wert: kontaktForm.value.wert.trim(),
        label: kontaktForm.value.label || null,
        ist_primaer: kontaktForm.value.ist_primaer,
      })
    }
    dirty.value = true
    kontaktFormOpen.value = false
    await reloadKontakte()
    $q.notify({ type: 'positive', message: 'Gespeichert' })
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Speichern' })
  } finally {
    kontaktSaving.value = false
  }
}

async function setPrimaer(k) {
  try {
    await api.put(`/api/mitglieder/${getMitgliedId()}/kontakte/${k.id}/primaer`)
    dirty.value = true
    await reloadKontakte()
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler' })
  }
}

function deleteKontakt(k) {
  $q.dialog({
    title: 'Kontakt entfernen',
    message: `„${k.wert}" wirklich entfernen?`,
    cancel: true, persistent: true,
  }).onOk(async () => {
    try {
      await api.delete(`/api/mitglieder/${getMitgliedId()}/kontakte/${k.id}`)
      dirty.value = true
      await reloadKontakte()
      $q.notify({ type: 'positive', message: 'Kontakt entfernt' })
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Löschen' })
    }
  })
}

// ── Mannschaften ─────────────────────────────────────────────
function openTeamForm(t) {
  if (t) {
    editingTeamId.value = t.id
    editingTeamMannschaft.value = t.mannschaft_id
    editingTeamVersion.value = t.version
    teamForm.value = { mannschaft_id: t.mannschaft_id, rolle: t.rolle, von: t.von ?? '', bis: t.bis ?? '' }
  } else {
    editingTeamId.value = null
    editingTeamMannschaft.value = null
    editingTeamVersion.value = null
    teamForm.value = { mannschaft_id: null, rolle: 'spieler', von: defaultVon(), bis: '' }
    alleMannschaften.value = alleMannschaftenAll.value
  }
  teamFormOpen.value = true
}

// Abteilungsfremde Teams kenntlich machen (#130-Nachgang): gleiche lockere Regel wie
// der Kandidaten-Picker der Mannschaften-Seite (jede aktive Zuordnung zählt). Bewusst
// nur Hinweis + Rückfrage, keine Sperre – Gremien-Teams (z. B. Vorstand) dürfen
// abteilungsübergreifend besetzt werden.
const mitgliedAbteilungIds = computed(() => new Set(zuordnungen.value.map(z => z.abteilung_id)))
const gewaehltesTeamFremd = computed(() => {
  const t = alleMannschaftenAll.value.find(x => x.id === teamForm.value.mannschaft_id)
  return !!t && !mitgliedAbteilungIds.value.has(t.abteilung_id)
})

function saveTeam() {
  if (!editingTeamId.value && !teamForm.value.mannschaft_id) {
    $q.notify({ type: 'negative', message: 'Bitte eine Mannschaft wählen.' })
    return
  }
  if (!teamForm.value.von) {
    $q.notify({ type: 'negative', message: 'Bitte ein „Von"-Datum angeben.' })
    return
  }
  if (!editingTeamId.value && gewaehltesTeamFremd.value) {
    $q.dialog({
      title: 'Abteilungsfremdes Team',
      message: 'Das Mitglied gehört nicht zur Abteilung dieses Teams. Trotzdem zuordnen?',
      cancel: true, persistent: true,
    }).onOk(() => doSaveTeam())
    return
  }
  return doSaveTeam()
}

async function doSaveTeam() {
  teamSaving.value = true
  try {
    if (editingTeamId.value) {
      await api.put(`/api/mannschaften/${editingTeamMannschaft.value}/mitglieder/${editingTeamId.value}`, {
        rolle: teamForm.value.rolle,
        von: teamForm.value.von || null,
        bis: teamForm.value.bis || null,
        expected_version: editingTeamVersion.value,
      })
    } else {
      await api.post(`/api/mannschaften/${teamForm.value.mannschaft_id}/mitglieder`, {
        mitglied_id: getMitgliedId(),
        rolle: teamForm.value.rolle,
        von: teamForm.value.von || null,
        bis: teamForm.value.bis || null,
      })
    }
    dirty.value = true
    teamFormOpen.value = false
    await reloadTeams()
    $q.notify({ type: 'positive', message: 'Gespeichert' })
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Speichern' })
  } finally {
    teamSaving.value = false
  }
}

function removeTeam(t) {
  $q.dialog({
    title: 'Aus Mannschaft entfernen',
    message: `Aus „${t.mannschaft_name}" wirklich entfernen?`,
    cancel: true, persistent: true,
  }).onOk(async () => {
    try {
      await api.delete(`/api/mannschaften/${t.mannschaft_id}/mitglieder/${t.id}`)
      dirty.value = true
      await reloadTeams()
      $q.notify({ type: 'positive', message: 'Entfernt' })
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler beim Löschen' })
    }
  })
}

// ── Schließen ────────────────────────────────────────────────
function onDialogToggle(val) {
  if (!val) requestClose()
}

// Einstieg für X-Button und „Schließen": bei ungespeicherten Stammdaten-
// Änderungen erst nachfragen, sonst direkt schließen.
function requestClose() {
  if (canWrite.value && stammDirty.value) {
    closeConfirmOpen.value = true
    return
  }
  doClose()
}

function doClose() {
  closeConfirmOpen.value = false
  emit('update:modelValue', false)
  if (dirty.value) {
    emit('saved')
    dirty.value = false
  }
}

async function saveAndClose() {
  const ok = await saveStammdaten()
  if (ok) {
    doClose()
  } else {
    // Speichern fehlgeschlagen → Nachfrage schließen, damit der Fehler im
    // Formular sichtbar wird; der Edit-Dialog bleibt offen.
    closeConfirmOpen.value = false
  }
}

function discardAndClose() {
  doClose()
}
</script>
