<template>
  <q-page class="q-pa-md">
    <q-banner v-if="!status.konfiguriert" class="vtb-warnung q-mb-md" rounded dense>
      <template #avatar><q-icon name="warning" size="26px" /></template>
      Kein TTLock-Konto konfiguriert (TTLOCK_* in der .env). Inventar/Logs können nicht
      synchronisiert werden.
    </q-banner>

    <!-- Soll-Ist-Abgleich: Der Sync holt mehrmals am Tag das Ist herein – hier steht,
         wo es vom Soll abweicht. „sperre_offen" ist der ernste Fall: ein gesperrter
         Chip, der am Schloss noch öffnet; darüber gehen auch Meldungen an die Admins. -->
    <q-banner v-if="abgleich.befunde.length" dense rounded class="q-mb-md"
      :class="abgleich.kritisch ? 'vtb-warnung' : 'schl-extern-hinweis'">
      <template #avatar>
        <q-icon :name="abgleich.kritisch ? 'gpp_bad' : 'rule'" size="26px" />
      </template>
      <div class="row items-center no-wrap q-gutter-sm">
        <div class="col">
          <span v-if="abgleich.kritisch" class="text-weight-medium">
            {{ abgleich.kritisch === 1 ? 'Ein gesperrter Chip öffnet noch'
              : abgleich.kritisch + ' gesperrte Chips öffnen noch' }} –
          </span>
          {{ abgleich.befunde.length === 1 ? 'eine Abweichung' : abgleich.befunde.length + ' Abweichungen' }}
          zwischen unseren Berechtigungen und dem, was an den Schlössern liegt.
          <span v-if="abgleich.stand" class="text-caption">
            (Stand {{ fmtDateTime(abgleich.stand) }})</span>
        </div>
        <q-btn flat dense no-caps size="sm" :icon="abgleichOffen ? 'expand_less' : 'expand_more'"
          :label="abgleichOffen ? 'weniger' : 'ansehen'" @click="abgleichOffen = !abgleichOffen" />
      </div>
      <q-list v-if="abgleichOffen" dense class="q-mt-sm">
        <!-- Klick führt dorthin, wo sich der Befund beheben lässt: zum Chip, sonst
             zum Schloss (eine fremde Karte kennt keinen Chip von uns). -->
        <q-item v-for="(b, i) in abgleich.befunde" :key="i" clickable
          @click="b.chip_id ? openChip(b.chip_id) : openSchloss(b.schloss_id)">
          <q-item-section avatar>
            <q-icon :name="befundIcon(b.art)" size="18px"
              :class="b.kritisch ? 'text-negative' : 'text-grey-7'" />
          </q-item-section>
          <q-item-section>
            {{ b.text }}
            <q-item-label v-if="b.veraltet" caption>
              Stand dieses Schlosses ist älter als der letzte Sync – beim nächsten Lauf
              bestätigt es sich oder es erledigt sich.
            </q-item-label>
          </q-item-section>
        </q-item>
      </q-list>
    </q-banner>

    <div class="row items-center q-mb-sm">
      <div class="text-h5">Schließanlage</div>
      <q-space />
      <span v-if="status.letzter_sync_at && $q.screen.gt.xs" class="text-caption text-grey-7 q-mr-sm">
        letzter Sync: {{ fmtDateTime(status.letzter_sync_at) }}
      </span>
      <!-- Am Handy nur das Icon – Platz ist knapp -->
      <q-btn v-if="status.darf_sync" color="primary" unelevated no-caps round icon="sync"
        v-show="$q.screen.lt.sm" :loading="syncing" @click="doSync">
        <q-tooltip>Jetzt synchronisieren</q-tooltip>
      </q-btn>
      <q-btn v-if="status.darf_sync && $q.screen.gt.xs" color="primary" unelevated no-caps rounded icon="sync"
        label="Synchronisieren" :loading="syncing" @click="doSync" />
      <!-- Fremd-Log (Schloss ohne Cloud-Anschluss) kommt nicht per Sync, sondern per Datei.
           Eigenes Flag: der Bericht zeigt die Nutzung, verlangt also auch das Protokollrecht. -->
      <q-btn v-if="status.darf_import" flat round dense icon="upload_file" color="primary"
        class="q-ml-xs" @click="openImport">
        <q-tooltip>Zutrittslog importieren (externes Schloss)</q-tooltip>
      </q-btn>
    </div>

    <!-- Mini-Statistik über alle Schlösser -->
    <div v-if="schloesser.length" class="row items-center q-gutter-xs q-mb-md">
      <span class="schl-pill"><q-icon name="meeting_room" size="13px" /> {{ schloesser.length }} Schlösser</span>
      <span v-if="anzahlOnline" class="schl-pill schl-pill--ok">
        <span class="schl-dot schl-dot--gruen"></span> {{ anzahlOnline }} online</span>
      <span v-if="anzahlOffline" class="schl-pill schl-pill--warn">
        <span class="schl-dot schl-dot--rot"></span> {{ anzahlOffline }} offline</span>
      <span v-if="anzahlAkkuNiedrig" class="schl-pill schl-pill--achtung">
        <q-icon name="battery_alert" size="13px" /> {{ anzahlAkkuNiedrig }}× Akku niedrig</span>
    </div>

    <!-- Vier Reiter: am Handy Icon über Label (sonst zu breit), dazwischen schmalere
         Segmente als der app.scss-Standard – die Pille scrollt nicht. -->
    <q-tabs v-model="tab" align="left" class="q-mb-md vtb-tabs schl-tabs" no-caps
      :inline-label="$q.screen.gt.xs">
      <q-tab name="schloesser" icon="meeting_room" label="Schlösser" />
      <q-tab name="chips" icon="badge" label="Chips" />
      <q-tab name="gruppen" icon="workspaces" label="Gruppen" />
      <q-tab v-if="status.darf_protokoll" name="log" icon="history" label="Log" />
      <q-tab v-if="status.darf_protokoll" name="auswertung" icon="insights" label="Auswertung" />
      <q-tab v-if="status.darf_einstellungen" name="einstellungen" icon="settings" label="Einstellungen" />
    </q-tabs>

    <!-- ====================== Schlösser ====================== -->
    <div v-if="tab === 'schloesser'">
      <template v-for="g in schlossGruppen" :key="g.standort">
        <!-- Standort als Kategorie-Überschrift -->
        <div class="schl-gruppe row items-center q-gutter-xs q-mt-md q-mb-sm">
          <q-icon name="place" size="16px" />
          <span class="schl-gruppe__titel">{{ g.standort }}</span>
          <span class="schl-gruppe__anzahl">{{ g.schloesser.length }}</span>
        </div>
        <div class="row q-col-gutter-md">
          <div v-for="s in g.schloesser" :key="s.id" class="col-12 col-sm-6 col-lg-4">
            <q-card class="schl-karte cursor-pointer fit" @click="openSchloss(s.id)">
              <q-card-section class="row items-center no-wrap q-gutter-sm">
                <div class="schl-icon" :class="{ 'schl-icon--aus': !s.aktiv }">
                  <q-icon name="meeting_room" size="24px" />
                </div>
                <div class="col" style="min-width: 0">
                  <div class="text-weight-bold ellipsis">{{ s.name }}</div>
                  <div v-if="s.abteilung_name" class="text-caption text-grey ellipsis">{{ s.abteilung_name }}</div>
                  <div class="row items-center q-gutter-xs q-mt-xs no-wrap">
                    <!-- Externes Schloss: keine Cloud, also weder Gateway- noch Akku-Wert -->
                    <span v-if="istExtern(s)" class="schl-pill">
                      <q-icon name="link_off" size="13px" /> extern
                      <q-tooltip>Nicht in der TTLock-Cloud – Log kommt per Import</q-tooltip>
                    </span>
                    <template v-else>
                      <span class="schl-pill" :class="onlinePillClass(s.gateway_online)">
                        <span class="schl-dot" :class="onlineDotClass(s.gateway_online)"></span>
                        {{ onlineKurz(s.gateway_online) }}
                      </span>
                      <span v-if="s.akku_prozent != null" class="schl-pill" :class="akkuPillClass(s.akku_prozent)">
                        <q-icon :name="akkuIcon(s.akku_prozent)" size="13px" /> {{ s.akku_prozent }} %
                      </span>
                    </template>
                  </div>
                  <div v-if="offlineSeit(s)" class="text-caption text-negative q-mt-xs ellipsis">
                    <q-icon name="cloud_off" size="12px" /> {{ offlineSeit(s) }}
                  </div>
                  <div v-else-if="s.letztes_event_at" class="text-caption text-grey q-mt-xs ellipsis">
                    {{ fmtRelativ(s.letztes_event_at) }}<template
                      v-if="recordTypeLabel(s.letztes_event_type)"> · {{ recordTypeLabel(s.letztes_event_type) }}</template><template
                      v-if="s.letztes_event_wer"> – {{ s.letztes_event_wer }}</template>
                  </div>
                  <div v-else class="text-caption text-grey q-mt-xs">noch keine Zutritte</div>
                </div>
                <!-- „Fernöffnen" ist die Hauptaktion (#89): großer gelber Rundbutton, gut tippbar -->
                <div class="column items-center q-gutter-xs">
                  <q-btn v-if="status.darf_oeffnen && !istExtern(s)" unelevated round color="vtb-gelb"
                    text-color="primary"
                    size="md" icon="lock_open" :loading="opening === s.id" @click.stop="doOeffnen(s)">
                    <q-tooltip>Fernöffnen</q-tooltip>
                  </q-btn>
                  <q-btn v-if="status.darf_protokoll" flat round size="md" icon="history"
                    color="grey-7" @click.stop="openSchlossLog(s)">
                    <q-tooltip>Zutrittslog</q-tooltip>
                  </q-btn>
                </div>
              </q-card-section>
            </q-card>
          </div>
        </div>
      </template>
      <div v-if="schloesser.length === 0" class="text-grey text-center q-py-lg">
        Keine Schlösser. {{ status.darf_sync ? 'Synchronisiere, um das Inventar zu laden.' : '' }}
      </div>
    </div>

    <!-- ====================== Chips ====================== -->
    <div v-if="tab === 'chips'">
      <!-- Filter: standardmäßig nur aktive UND zugeordnete Chips, rechtsbündig -->
      <div class="q-mb-md">
        <div class="row items-center justify-end q-gutter-sm">
          <q-btn-toggle v-model="chipZuordnung" :options="chipZuordnungOptionen" unelevated rounded dense no-caps
            toggle-color="primary" class="vtb-segment" />
          <q-btn-toggle v-model="chipFilter" :options="chipFilterOptionen" unelevated rounded dense no-caps
            toggle-color="primary" class="vtb-segment" />
        </div>
        <div v-if="ausgeblendeteChips" class="schl-filter-hinweis text-right q-mt-xs">
          {{ ausgeblendeteChips === 1 ? '1 nicht zugeordneter Chip ausgeblendet'
            : ausgeblendeteChips + ' nicht zugeordnete Chips ausgeblendet' }}
        </div>
      </div>
      <div class="row q-col-gutter-md">
        <div v-for="c in chipsGefiltert" :key="c.id" class="col-12 col-sm-6 col-lg-4">
          <q-card class="schl-karte cursor-pointer fit" @click="openChip(c.id)">
            <q-card-section class="row items-center no-wrap q-gutter-sm">
              <div class="schl-icon" :class="{ 'schl-icon--aus': c.status !== 'aktiv' }">
                <q-icon name="badge" size="24px" />
              </div>
              <div class="col" style="min-width: 0">
                <!-- #163: Oben steht, WER den Chip hat – danach sucht man in der Liste.
                     Der Chip-Name rutscht klein darunter und trägt die Zeile nur dann,
                     wenn der Chip niemandem gehört (sonst wäre die Karte namenlos). -->
                <div class="text-weight-bold ellipsis">
                  <q-icon v-if="chipInhaber(c)" :name="c.user_id ? 'account_circle' : 'person'"
                    size="14px" /> {{ chipInhaber(c) || chipName(c) }}
                </div>
                <div class="text-caption text-grey ellipsis">
                  {{ chipInhaber(c) ? chipName(c) : ('Nr. ' + c.kartennummer) }}
                </div>
                <div class="text-caption text-grey ellipsis q-mt-xs">
                  <span v-if="chipInhaber(c)">Nr. {{ c.kartennummer }}</span>
                  <span v-else-if="c.aufbewahrungsort"><q-icon name="inventory_2" size="12px" /> {{ c.aufbewahrungsort }}</span>
                  <span v-else>nicht zugeordnet</span>
                </div>
              </div>
              <div class="column items-end q-gutter-xs">
                <span class="schl-pill" :class="chipStatusClass(c.status)">{{ c.status }}</span>
                <q-icon name="chevron_right" size="20px" class="text-grey-5" />
              </div>
            </q-card-section>
          </q-card>
        </div>
      </div>
      <div v-if="chipsGefiltert.length === 0" class="text-grey text-center q-py-lg">
        {{ chips.length ? 'Keine Chips für diese Auswahl.' : 'Noch keine Chips erfasst.' }}
      </div>
      <!-- Anlegen bewusst unten: erst die Übersicht, dann die Aktion -->
      <div v-if="status.darf_verwalten" class="row justify-center q-mt-lg">
        <q-btn color="vtb-gelb" text-color="primary" unelevated rounded no-caps
          icon="add" label="Neuer Chip" class="text-weight-bold schl-neu-btn" @click="openChipCreate" />
      </div>
    </div>

    <!-- ====================== Rechtegruppen (#169) ====================== -->
    <div v-if="tab === 'gruppen'">
      <div class="text-caption text-grey-7 q-mb-md">
        Eine Gruppe bündelt Türen. Wer sie trägt, öffnet alles, was drin ist –
        kommt später eine Tür dazu, bekommen sie alle Chips der Gruppe automatisch.
      </div>
      <div class="row q-col-gutter-md">
        <div v-for="g in gruppen" :key="g.id" class="col-12 col-sm-6 col-lg-4">
          <q-card class="schl-karte cursor-pointer fit" @click="openGruppe(g.id)">
            <q-card-section class="row items-center no-wrap q-gutter-sm">
              <div class="schl-icon"><q-icon name="workspaces" size="24px" /></div>
              <div class="col" style="min-width: 0">
                <div class="text-weight-bold ellipsis">{{ g.name }}</div>
                <div v-if="g.beschreibung" class="text-caption text-grey ellipsis">
                  {{ g.beschreibung }}</div>
                <div class="text-caption text-grey ellipsis q-mt-xs">
                  {{ g.anzahl_schloesser }} {{ g.anzahl_schloesser === 1 ? 'Tür' : 'Türen' }}
                  · {{ g.anzahl_chips }} {{ g.anzahl_chips === 1 ? 'Chip' : 'Chips' }}
                </div>
              </div>
              <q-icon name="chevron_right" size="20px" class="text-grey-5" />
            </q-card-section>
          </q-card>
        </div>
      </div>
      <div v-if="!gruppen.length" class="text-grey text-center q-py-lg">
        Noch keine Rechtegruppen angelegt.
      </div>
      <div v-if="status.darf_verwalten" class="row justify-center q-mt-lg">
        <q-btn color="vtb-gelb" text-color="primary" unelevated rounded no-caps
          icon="add" label="Neue Gruppe" class="text-weight-bold schl-neu-btn"
          @click="openGruppeCreate" />
      </div>
    </div>

    <!-- ====================== Gesamt-Log (alle Schlösser) ====================== -->
    <div v-if="tab === 'log'">
      <div class="schl-dsgvo q-mb-sm">
        <q-icon name="privacy_tip" size="14px" /> Personenbezogene Bewegungsdaten –
        nur zweckgebunden einsehen (DSGVO)
      </div>
      <div v-if="gesamtLogLoading" class="row justify-center q-py-lg">
        <q-spinner size="28px" color="primary" />
      </div>
      <q-list v-else separator>
        <q-item v-for="l in gesamtLog" :key="l.id" class="q-px-none">
          <q-item-section avatar>
            <div class="schl-log-icon" :class="l.erfolg ? 'schl-log-icon--ok' : 'schl-log-icon--fehler'">
              <q-icon :name="l.erfolg ? 'check' : 'close'" size="16px" />
            </div>
          </q-item-section>
          <q-item-section>
            <!-- #164: Kopfzeile = Tür und Person, Fußzeile = Zeitpunkt und womit geöffnet wurde -->
            <q-item-label class="text-weight-medium">{{ logZeile([l.schloss_name, logPerson(l)]) }}</q-item-label>
            <q-item-label caption>{{ logZeile([fmtRelativ(l.lock_date), l.methode, logMedium(l)]) }}</q-item-label>
          </q-item-section>
        </q-item>
        <q-item v-if="!gesamtLog.length"><q-item-section class="text-grey">
          noch keine Einträge</q-item-section></q-item>
      </q-list>
    </div>

    <!-- ====================== Auswertung (#161) ====================== -->
    <div v-if="tab === 'auswertung'">
      <div class="row items-center justify-end q-mb-sm">
        <q-btn-toggle v-model="ausZeitraum" :options="zeitraumOptionen" unelevated rounded dense
          no-caps toggle-color="primary" class="vtb-segment" @update:model-value="ladeAuswertung" />
      </div>
      <div class="schl-dsgvo q-mb-md">
        <q-icon name="privacy_tip" size="14px" /> Personenbezogene Bewegungsdaten –
        nur zweckgebunden einsehen (DSGVO)
      </div>

      <div v-if="ausLoading" class="row justify-center q-py-xl">
        <q-spinner size="32px" color="primary" />
      </div>
      <div v-else-if="!auswertung" class="text-grey text-center q-py-lg">
        Auswertung konnte nicht geladen werden.
      </div>
      <div v-else-if="!auswertung.kennzahlen.oeffnungen" class="text-grey text-center q-py-xl">
        <q-icon name="insights" size="42px" class="q-mb-sm block" />
        In diesem Zeitraum wurde keine Tür geöffnet.
      </div>
      <template v-else>
        <!-- Kennzahlen -->
        <div class="row q-col-gutter-sm q-mb-md">
          <div v-for="k in kennzahlKacheln" :key="k.label" class="col-6 col-sm-3">
            <q-card class="schl-karte fit">
              <q-card-section class="q-pa-sm text-center">
                <div class="aus-zahl">{{ k.wert }}</div>
                <div class="schl-stat__label">{{ k.label }}</div>
              </q-card-section>
            </q-card>
          </div>
        </div>
        <div v-if="ausHinweisPills.length" class="row items-center q-gutter-xs q-mb-md">
          <span v-for="p in ausHinweisPills" :key="p.text" class="schl-pill" :class="p.klasse">
            <q-icon :name="p.icon" size="13px" /> {{ p.text }}
          </span>
          <span class="schl-pill">
            <q-icon name="event" size="13px" /> {{ ausZeitraumText }}
          </span>
        </div>

        <!-- Auszeichnungen: die spielerische Bestenliste -->
        <div v-if="auswertung.auszeichnungen.length" class="row q-col-gutter-sm q-mb-md">
          <div v-for="a in auswertung.auszeichnungen" :key="a.schluessel"
            class="col-12 col-sm-6 col-lg-4">
            <q-card class="schl-karte aus-medaille fit">
              <q-card-section class="row items-start no-wrap q-gutter-sm q-pa-sm">
                <div class="schl-icon schl-icon--klein"><q-icon :name="a.icon" size="20px" /></div>
                <div class="col" style="min-width: 0">
                  <div class="aus-medaille__titel">{{ a.titel }}</div>
                  <div class="row items-baseline no-wrap q-gutter-xs">
                    <span class="aus-medaille__wert">{{ a.wert }}</span>
                    <span v-if="a.wer" class="col ellipsis text-weight-medium">{{ a.wer }}</span>
                  </div>
                  <div v-if="a.detail" class="text-caption text-grey ellipsis">{{ a.detail }}</div>
                  <div class="aus-medaille__spruch">{{ a.spruch }}</div>
                </div>
              </q-card-section>
            </q-card>
          </div>
        </div>

        <div class="row q-col-gutter-sm">
          <!-- Verlauf -->
          <div class="col-12">
            <q-card class="schl-karte fit">
              <q-card-section class="q-pb-none">
                <div class="text-subtitle2 text-weight-bold">Verlauf</div>
                <div class="text-caption text-grey">{{ verlaufUntertitel }}</div>
              </q-card-section>
              <q-card-section>
                <div class="aus-chart">
                  <div v-for="(p, i) in auswertung.verlauf.punkte" :key="p.datum" class="aus-saeule">
                    <div class="aus-saeule__spur">
                      <div class="aus-saeule__balken" :class="{ 'aus-saeule__balken--leer': !p.anzahl }"
                        :style="{ height: balkenHoehe(p.anzahl, verlaufMax) }"></div>
                      <q-tooltip anchor="top middle" self="bottom middle">
                        {{ p.label }}: {{ p.anzahl }}</q-tooltip>
                    </div>
                    <div class="aus-saeule__label">{{ verlaufLabel(i) }}</div>
                  </div>
                </div>
              </q-card-section>
            </q-card>
          </div>

          <!-- Rangliste der Türen -->
          <div class="col-12 col-md-6">
            <q-card class="schl-karte fit">
              <q-card-section class="q-pb-none">
                <div class="text-subtitle2 text-weight-bold">Welche Tür wird am meisten benutzt?</div>
              </q-card-section>
              <q-card-section>
                <div v-for="(s, i) in auswertung.schloesser" :key="s.schloss_id" class="aus-rang">
                  <div class="row items-center no-wrap">
                    <span class="aus-rang__platz">{{ i + 1 }}</span>
                    <span class="col ellipsis">{{ s.name }}</span>
                    <span class="text-weight-medium q-ml-sm">{{ s.anzahl }}</span>
                    <span class="aus-rang__anteil">{{ prozent(s.anteil) }}</span>
                  </div>
                  <div class="aus-rang__spur">
                    <div class="aus-rang__balken" :style="{ width: balkenBreite(s.anzahl, schlossMax) }"></div>
                  </div>
                </div>
              </q-card-section>
            </q-card>
          </div>

          <!-- Top-Öffner -->
          <div class="col-12 col-md-6">
            <q-card class="schl-karte fit">
              <q-card-section class="q-pb-none">
                <div class="text-subtitle2 text-weight-bold">Wer schließt am häufigsten auf?</div>
                <div class="text-caption text-grey">Person, sonst die Bezeichnung der Karte</div>
              </q-card-section>
              <q-card-section>
                <div v-if="!auswertung.personen.length" class="text-grey text-caption">
                  Keine Öffnung ließ sich einer Person oder Karte zuordnen.
                </div>
                <div v-for="(p, i) in auswertung.personen" :key="p.wer" class="aus-rang">
                  <div class="row items-center no-wrap">
                    <span class="aus-rang__platz">{{ i + 1 }}</span>
                    <span class="col ellipsis">{{ p.wer }}</span>
                    <span class="text-weight-medium q-ml-sm">{{ p.anzahl }}</span>
                    <span class="aus-rang__anteil">{{ prozent(p.anteil) }}</span>
                  </div>
                  <div class="aus-rang__spur">
                    <div class="aus-rang__balken" :style="{ width: balkenBreite(p.anzahl, personMax) }"></div>
                  </div>
                </div>
              </q-card-section>
            </q-card>
          </div>

          <!-- Tagesverlauf über 24 Stunden -->
          <div class="col-12 col-md-6">
            <q-card class="schl-karte fit">
              <q-card-section class="q-pb-none">
                <div class="text-subtitle2 text-weight-bold">Um welche Uhrzeit?</div>
                <div class="text-caption text-grey">{{ stundenUntertitel }}</div>
              </q-card-section>
              <q-card-section>
                <div class="aus-chart aus-chart--klein">
                  <div v-for="s in auswertung.stunden" :key="s.stunde" class="aus-saeule">
                    <div class="aus-saeule__spur">
                      <div class="aus-saeule__balken" :class="{ 'aus-saeule__balken--leer': !s.anzahl }"
                        :style="{ height: balkenHoehe(s.anzahl, stundenMax) }"></div>
                      <q-tooltip anchor="top middle" self="bottom middle">
                        {{ s.label }}–{{ String((s.stunde + 1) % 24).padStart(2, '0') }} Uhr:
                        {{ s.anzahl }}</q-tooltip>
                    </div>
                    <div class="aus-saeule__label">{{ s.stunde % 6 === 0 ? s.label : '' }}</div>
                  </div>
                </div>
              </q-card-section>
            </q-card>
          </div>

          <!-- Wochentage -->
          <div class="col-12 col-md-6">
            <q-card class="schl-karte fit">
              <q-card-section class="q-pb-none">
                <div class="text-subtitle2 text-weight-bold">An welchem Wochentag?</div>
                <div class="text-caption text-grey">{{ wochentagUntertitel }}</div>
              </q-card-section>
              <q-card-section>
                <div class="aus-chart aus-chart--klein">
                  <div v-for="t in auswertung.wochentage" :key="t.tag" class="aus-saeule">
                    <div class="aus-saeule__spur">
                      <div class="aus-saeule__balken"
                        :class="{ 'aus-saeule__balken--leer': !t.anzahl, 'aus-saeule__balken--akzent': t.tag >= 6 }"
                        :style="{ height: balkenHoehe(t.anzahl, wochentagMax) }"></div>
                      <q-tooltip anchor="top middle" self="bottom middle">
                        {{ t.label }}: {{ t.anzahl }}</q-tooltip>
                    </div>
                    <div class="aus-saeule__label">{{ t.label }}</div>
                  </div>
                </div>
              </q-card-section>
            </q-card>
          </div>

          <!-- Methoden -->
          <div class="col-12">
            <q-card class="schl-karte fit">
              <q-card-section class="q-pb-none">
                <div class="text-subtitle2 text-weight-bold">Womit wird geöffnet?</div>
              </q-card-section>
              <q-card-section class="row items-center q-gutter-xs">
                <span v-for="m in auswertung.methoden" :key="m.label" class="schl-pill">
                  <q-icon :name="methodeIcon(m)" size="13px" />
                  {{ m.label }} · {{ m.anzahl }} ({{ prozent(m.anteil) }})
                </span>
              </q-card-section>
            </q-card>
          </div>
        </div>
      </template>
    </div>

    <!-- ====================== Einstellungen ====================== -->
    <div v-if="tab === 'einstellungen'">
      <q-card flat bordered class="schl-karte" style="max-width:560px">
        <q-card-section class="q-pb-none">
          <div class="text-subtitle2 text-weight-bold">Akku-Überwachung</div>
          <div class="text-caption text-grey-7">
            Fällt der Akku eines Schlosses auf oder unter die Schwelle, legt die App beim
            nächsten Sync selbst ein internes Ticket im gewählten Bereich an – einmal je
            Entladung, nicht bei jedem Lauf. Ohne Bereich passiert nichts.
          </div>
        </q-card-section>
        <q-card-section class="q-gutter-sm">
          <q-select v-model="einst.akku_ticket_bereich_id" :options="bereichOptionen"
            option-value="id" option-label="name" emit-value map-options clearable
            label="Ticket-Bereich" outlined dense
            hint="leer = keine automatischen Tickets" />
          <q-input v-model.number="einst.akku_ticket_schwelle" type="number" min="1" max="100"
            label="Ticket ab Akkustand (%)" outlined dense
            hint="z. B. 20 – gemeldet wird bei 20 % und darunter" />
          <q-select v-model="einst.akku_ticket_prioritaet" :options="prioritaetOptionen"
            emit-value map-options label="Priorität des Tickets" outlined dense />
        </q-card-section>

        <q-separator class="q-my-sm" />

        <q-card-section class="q-pb-none">
          <div class="text-subtitle2 text-weight-bold">Sync-Takt</div>
          <div class="text-caption text-grey-7">
            Wie oft die App bei der Schließanlage nachfragt. Der volle Lauf spiegelt
            Inventar, Chips und Berechtigungen und prüft Soll gegen Ist. Der Log-Lauf
            dazwischen holt nur die Zutritte – und damit die Alarme: Ein enger Log-Takt
            meldet Sabotage und mehrfach falsche Passcodes schneller, ohne die übrigen
            Abfragen häufiger zu machen. Änderungen greifen ohne Neustart.
          </div>
        </q-card-section>
        <q-card-section class="q-gutter-sm">
          <q-input v-model.number="einst.sync_intervall_stunden" type="number" min="1" max="6"
            label="Voller Lauf alle … Stunden" outlined dense
            hint="1 bis 6 – Standard 4" />
          <q-input v-model.number="einst.logs_intervall_minuten" type="number" min="5" max="240"
            label="Nur Zutritte alle … Minuten" outlined dense
            hint="5 bis 240 – Standard 15; feiner als der Container-Tick (5 min) wirkt nicht" />
        </q-card-section>
        <q-card-actions align="right">
          <q-btn unelevated rounded no-caps color="primary" label="Speichern"
            :loading="einstSpeichern" @click="saveEinstellungen" />
        </q-card-actions>
      </q-card>
    </div>

    <!-- ====================== Schloss-Detail ====================== -->
    <q-dialog v-model="schlossDialog" :maximized="$q.screen.lt.sm">
      <q-card class="schl-dialog" style="min-width:min(680px,96vw)">
        <q-card-section class="row items-center no-wrap q-gutter-xs">
          <div class="schl-icon schl-icon--klein">
            <q-icon name="meeting_room" size="20px" />
          </div>
          <div class="col q-ml-sm" style="min-width: 0">
            <div class="text-subtitle1 text-weight-bold ellipsis">{{ schlossDetail.schloss?.name }}</div>
            <div v-if="schlossDetail.schloss?.standort" class="text-caption text-grey ellipsis">
              {{ schlossDetail.schloss?.standort }}
            </div>
          </div>
          <q-btn v-if="schlossDetail.darf_oeffnen" unelevated round color="vtb-gelb" text-color="primary"
            size="sm" icon="lock_open"
            :loading="opening === schlossDetail.schloss?.id" @click="doOeffnen(schlossDetail.schloss)">
            <q-tooltip>Fernöffnen</q-tooltip>
          </q-btn>
          <q-btn v-if="schlossDetail.darf_verriegeln" flat round dense icon="lock" color="grey-8"
            @click="doVerriegeln(schlossDetail.schloss)">
            <q-tooltip>Fernverriegeln</q-tooltip>
          </q-btn>
          <q-btn v-if="schlossDetail.darf_verwalten" flat round dense icon="edit" @click="openSchlossEdit" />
          <q-btn flat round dense icon="close" v-close-popup />
        </q-card-section>
        <q-separator />
        <q-card-section>
          <!-- Status-Streifen: Gateway / Akku / letzter Vorgang. Beim externen Schloss
               gibt es weder Gateway noch Akkustand – dort bleibt der letzte Vorgang. -->
          <div class="row q-col-gutter-sm q-mb-md">
            <template v-if="!istExtern(schlossDetail.schloss)">
              <div class="col-4">
                <div class="schl-stat">
                  <div class="schl-stat__label">Gateway</div>
                  <div class="schl-stat__wert">
                    <span class="schl-dot" :class="onlineDotClass(schlossDetail.schloss?.gateway_online)"></span>
                    {{ onlineKurz(schlossDetail.schloss?.gateway_online) }}
                  </div>
                </div>
              </div>
              <div class="col-4">
                <div class="schl-stat">
                  <div class="schl-stat__label">Akku</div>
                  <div class="schl-stat__wert" :class="{ 'text-negative': akkuLow(schlossDetail.schloss?.akku_prozent) }">
                    <q-icon :name="akkuIcon(schlossDetail.schloss?.akku_prozent ?? 100)" size="15px" />
                    {{ schlossDetail.schloss?.akku_prozent ?? '–' }} %
                  </div>
                  <!-- Die Meldung ist schon geschrieben: direkt dorthin, statt sie im
                       Ticket-Bereich suchen zu lassen. -->
                  <router-link v-if="schlossDetail.schloss?.akku_ticket_id"
                    class="schl-stat__hinweis" :to="`/tickets?ticket=${schlossDetail.schloss.akku_ticket_id}`">
                    Ticket #{{ schlossDetail.schloss.akku_ticket_id }}
                  </router-link>
                </div>
              </div>
            </template>
            <div :class="istExtern(schlossDetail.schloss) ? 'col-12' : 'col-4'">
              <div class="schl-stat">
                <div class="schl-stat__label">Letzter Vorgang</div>
                <div class="schl-stat__wert schl-stat__wert--klein">
                  {{ schlossDetail.schloss?.letztes_event_at ? fmtRelativ(schlossDetail.schloss.letztes_event_at) : '–' }}
                </div>
              </div>
            </div>
          </div>

          <!-- Akku-Entwicklung (bis 12 Monate): sieht man den nächsten Wechsel kommen.
               Externe Schlösser melden keinen Akkustand. -->
          <AkkuVerlauf v-if="schlossDetail.schloss && !istExtern(schlossDetail.schloss)"
            :schloss-id="schlossDetail.schloss.id" class="q-mb-md" />

          <!-- Externes Schloss: alles, was über die Cloud liefe (Anlernen, App-Öffnung,
               Credential-Mirror), gibt es dort nicht – statt leerer Listen ein klarer Satz. -->
          <q-banner v-if="istExtern(schlossDetail.schloss)" dense rounded class="schl-extern-hinweis">
            <template #avatar><q-icon name="link_off" size="20px" /></template>
            Externes Schloss – hängt nicht an der TTLock-Cloud. Chips werden dort direkt an
            der Anlage angelernt; der Zutrittslog kommt per Import
            <span v-if="schlossDetail.schloss?.letztes_event_at">
              (Stand {{ fmtDateTime(schlossDetail.schloss.letztes_event_at) }})</span>.
          </q-banner>

          <template v-if="!istExtern(schlossDetail.schloss)">
          <!-- Befunde dieses Schlosses – auch die ohne Chip (fremde Karte), die unten
               in keiner Zeile auftauchen könnten. -->
          <q-banner v-if="befundeFuerSchloss(schlossDetail.schloss?.id).length" dense rounded
            class="vtb-warnung q-mt-md">
            <template #avatar><q-icon name="rule" /></template>
            <div v-for="(b, i) in befundeFuerSchloss(schlossDetail.schloss?.id)" :key="i">
              {{ b.text }}
              <span v-if="b.veraltet" class="text-caption">
                (Stand dieses Schlosses ist älter als der letzte Sync.)</span>
            </div>
          </q-banner>

          <div class="row items-center q-mt-md">
            <div class="text-subtitle2">Zugeteilte Chips</div>
            <q-space />
            <q-btn v-if="schlossDetail.darf_verwalten" flat dense size="sm" icon="add" color="primary"
              label="Chip anlernen" @click="openBerAnlernenForSchloss" />
          </div>
          <q-list dense bordered separator>
            <q-item v-for="b in schlossDetail.berechtigungen" :key="b.id">
              <q-item-section>
                <q-item-label>{{ b.chip_bezeichnung || ('Chip #' + b.chip_id) }}
                  <span class="text-grey-6">Nr. {{ b.kartennummer }}</span></q-item-label>
                <q-item-label caption>
                  {{ b.mitglied_vorname ? (b.mitglied_vorname + ' ' + (b.mitglied_nachname||'')) : '—' }}
                  <span v-if="b.gueltig_bis">· gültig bis {{ fmtDateTime(b.gueltig_bis) }}</span>
                  <span v-if="b.sync_fehler" class="text-negative">· {{ b.sync_fehler }}</span>
                </q-item-label>
              </q-item-section>
              <q-item-section side>
                <div class="row items-center q-gutter-xs no-wrap">
                  <q-chip dense size="sm" :color="syncColor(berStatus(b))"
                    :text-color="berStatus(b) === 'öffnet noch!' ? 'white' : ''">
                    {{ berStatus(b) }}
                    <q-tooltip v-if="berHinweis(b)">{{ berHinweis(b) }}</q-tooltip>
                  </q-chip>
                  <q-btn v-if="schlossDetail.darf_verwalten" flat dense round size="sm" icon="edit_calendar"
                    @click="openBerEdit(b)"><q-tooltip>Gültigkeit ändern</q-tooltip></q-btn>
                  <q-btn v-if="schlossDetail.darf_verwalten" flat dense round size="sm" icon="link_off"
                    color="negative" @click="revokeBer(b)"><q-tooltip>Entziehen</q-tooltip></q-btn>
                </div>
              </q-item-section>
            </q-item>
            <q-item v-if="!schlossDetail.berechtigungen?.length"><q-item-section class="text-grey">
              keine Chips zugeteilt</q-item-section></q-item>
          </q-list>

          <div class="row items-center q-mt-md">
            <div class="text-subtitle2">Befristete App-Öffnung</div>
            <q-space />
            <q-btn v-if="schlossDetail.darf_verwalten" flat dense size="sm" icon="schedule" color="primary"
              label="Befristet erlauben" @click="openAppGrant" />
          </div>
          <q-list dense bordered separator>
            <q-item v-for="a in schlossDetail.app_berechtigungen" :key="a.id">
              <q-item-section>
                <q-item-label>{{ a.user_username || ('User #' + a.user_id) }}</q-item-label>
                <q-item-label caption>
                  {{ a.gueltig_von ? fmtDateTime(a.gueltig_von) : 'ab sofort' }}
                  – {{ a.gueltig_bis ? fmtDateTime(a.gueltig_bis) : 'unbefristet' }}
                  <span v-if="a.grund">· {{ a.grund }}</span>
                </q-item-label>
              </q-item-section>
              <q-item-section side v-if="schlossDetail.darf_verwalten">
                <q-btn flat dense round size="sm" icon="delete" color="negative"
                  @click="revokeApp(a)" />
              </q-item-section>
            </q-item>
            <q-item v-if="!schlossDetail.app_berechtigungen?.length"><q-item-section class="text-grey">
              keine befristeten App-Berechtigungen</q-item-section></q-item>
          </q-list>

          <div class="row items-center q-mt-md">
            <div class="text-subtitle2">Am Schloss eingerichtet</div>
            <q-space />
            <q-chip dense size="sm" color="grey-3">{{ mirrorCredentials(schlossDetail.credentials).length }}</q-chip>
          </div>
          <div class="text-caption text-grey-6 q-mb-xs">
            Read-only aus der TTLock-Cloud gespiegelt – zeigt Credentials, die nicht über die App
            liefen (IC-Karten siehe oben „Zugeteilte Chips").
          </div>
          <div v-if="!mirrorCredentials(schlossDetail.credentials).length" class="text-grey text-caption q-mb-sm">
            keine Credentials gespiegelt (oder noch kein Sync)
          </div>
          <template v-for="g in credentialGruppen(mirrorCredentials(schlossDetail.credentials))" :key="g.typ">
            <div class="text-caption text-weight-medium text-grey-8 q-mt-sm q-mb-xs">
              <q-icon :name="g.icon" size="16px" class="q-mr-xs" />{{ g.label }} ({{ g.items.length }})
            </div>
            <q-list dense bordered separator>
              <q-item v-for="c in g.items" :key="c.typ + '-' + c.id">
                <q-item-section>
                  <q-item-label>{{ c.name || ('#' + (c.ttlock_credential_id ?? '?')) }}</q-item-label>
                  <q-item-label caption>
                    <span v-if="c.detail">{{ c.detail }} · </span>
                    {{ c.gueltig_bis ? ('gültig bis ' + fmtDateTime(c.gueltig_bis)) : 'unbefristet' }}
                  </q-item-label>
                </q-item-section>
              </q-item>
            </q-list>
          </template>
          </template>
        </q-card-section>
      </q-card>
    </q-dialog>

    <!-- ====================== Zutrittslog (Schloss) ====================== -->
    <q-dialog v-model="logDialog" :maximized="$q.screen.lt.sm">
      <q-card class="column no-wrap schl-dialog" :style="`min-width:min(560px,96vw)${$q.screen.lt.sm ? '' : ';max-height:85vh'}`">
        <q-card-section class="row items-center no-wrap col-auto">
          <div class="schl-icon schl-icon--klein">
            <q-icon name="history" size="20px" />
          </div>
          <div class="col q-ml-sm" style="min-width: 0">
            <div class="text-subtitle1 text-weight-bold">Zutrittslog</div>
            <div v-if="logSchloss" class="text-caption text-grey ellipsis">{{ logSchloss.name }}</div>
          </div>
          <q-btn flat round dense icon="close" v-close-popup />
        </q-card-section>
        <q-separator />
        <q-card-section class="q-pt-sm col scroll">
          <div v-if="logDarfProtokoll" class="schl-dsgvo q-mb-sm">
            <q-icon name="privacy_tip" size="14px" /> Personenbezogene Bewegungsdaten –
            nur zweckgebunden einsehen (DSGVO)
          </div>
          <div v-if="logLoading" class="row justify-center q-py-lg">
            <q-spinner size="28px" color="primary" />
          </div>
          <div v-else-if="!logDarfProtokoll" class="text-grey text-caption q-py-sm">
            Kein Recht für das Zutrittsprotokoll (schliessanlage.protokoll).
          </div>
          <q-list v-else separator>
            <q-item v-for="it in logItems" :key="it.key" class="q-px-none">
              <template v-if="it.typ === 'status'">
                <q-item-section avatar>
                  <div class="schl-log-icon" :class="statusLogClass(it.online)">
                    <q-icon :name="onlineIcon(it.online)" size="16px" />
                  </div>
                </q-item-section>
                <q-item-section>
                  <q-item-label class="text-weight-medium">{{ statusEventLabel(it.online) }}</q-item-label>
                  <q-item-label caption>{{ fmtDateTime(it.geaendert_am) }}</q-item-label>
                </q-item-section>
              </template>
              <template v-else>
                <q-item-section avatar>
                  <div class="schl-log-icon" :class="it.erfolg ? 'schl-log-icon--ok' : 'schl-log-icon--fehler'">
                    <q-icon :name="it.erfolg ? 'check' : 'close'" size="16px" />
                  </div>
                </q-item-section>
                <q-item-section>
                  <!-- Das Schloss steht im Dialogkopf; hier trägt die Person die Zeile
                       und weicht nur dann auf die Methode aus, wenn niemand aufgelöst ist. -->
                  <q-item-label class="text-weight-medium">{{ logPerson(it) || it.methode }}</q-item-label>
                  <q-item-label caption>{{ logZeile([fmtDateTime(it.lock_date),
                    logPerson(it) ? it.methode : '', logMedium(it)]) }}</q-item-label>
                </q-item-section>
              </template>
            </q-item>
            <q-item v-if="!logItems.length"><q-item-section class="text-grey">
              keine Einträge im Zeitraum</q-item-section></q-item>
          </q-list>
        </q-card-section>
      </q-card>
    </q-dialog>

    <!-- ====================== Chip-Detail ====================== -->
    <q-dialog v-model="chipDialog" :maximized="$q.screen.lt.sm">
      <q-card class="column no-wrap schl-dialog" :style="`min-width:min(640px,96vw)${$q.screen.lt.sm ? '' : ';max-height:85vh'}`">
        <q-card-section class="row items-center no-wrap col-auto q-gutter-xs">
          <div class="schl-icon schl-icon--klein">
            <q-icon name="badge" size="20px" />
          </div>
          <div class="col q-ml-sm" style="min-width: 0">
            <!-- Gleiche Reihenfolge wie in der Karte (#163): erst der Inhaber, dann der Chip -->
            <div class="row items-center no-wrap q-gutter-xs">
              <div class="text-subtitle1 text-weight-bold ellipsis">
                {{ chipInhaber(chipDetail.chip) || chipName(chipDetail.chip) }}
              </div>
              <!-- Der Status steht auf der Karte, muss also auch hier stehen: Ohne ihn
                   sah der Dialog eines verlorenen Chips aus wie der eines aktiven. -->
              <span class="schl-pill" :class="chipStatusClass(chipDetail.chip?.status)">
                {{ chipDetail.chip?.status }}</span>
            </div>
            <div class="text-caption text-grey ellipsis">
              <span v-if="chipInhaber(chipDetail.chip)">{{ chipName(chipDetail.chip) }} · </span>
              Nr. {{ chipDetail.chip?.kartennummer }}
              <span v-if="!chipInhaber(chipDetail.chip)">
                · liegt: {{ chipDetail.chip?.aufbewahrungsort || '—' }}</span>
              <span v-if="chipDetail.chip?.externe_kennung">
                · extern: {{ chipDetail.chip.externe_kennung }}</span>
            </div>
          </div>
          <q-btn v-if="status.darf_verwalten" flat round dense icon="edit" @click="openChipEdit" />
          <q-btn v-if="status.darf_verwalten" flat round dense icon="delete" color="negative" @click="deleteChip" />
          <q-btn flat round dense icon="close" v-close-popup />
        </q-card-section>
        <q-separator />
        <q-card-section class="col scroll">

          <!-- Ein gesperrter/verlorener Chip behält seine Türen – sie öffnen nur nicht
               mehr. Ohne diesen Satz liest man die Liste unten als „darf das alles". -->
          <q-banner v-if="chipDetail.chip && chipDetail.chip.status !== 'aktiv'"
            dense class="vtb-warnung" rounded>
            <template #avatar><q-icon name="lock" /></template>
            Der Chip ist als „{{ chipDetail.chip.status }}" markiert und öffnet keine der
            Türen unten: Seine Karten sind an den Schlössern gelöscht. Die Zuteilung bleibt
            bestehen – wird der Chip wieder auf „aktiv" gesetzt, werden die Karten dort
            automatisch neu angelernt, mit der hinterlegten Gültigkeit.
          </q-banner>

          <div class="row items-center q-mt-md">
            <div class="text-subtitle2">Rechtegruppen</div>
            <q-space />
            <!-- Auch ohne Gruppe sinnvoll: Der Knopf gleicht nicht nur ab, WELCHE Türen
                 der Chip hat, sondern schreibt an jeder auch das Soll-Fenster. -->
            <q-btn v-if="status.darf_verwalten" flat dense size="sm"
              icon="sync" color="primary" label="Abgleichen" :loading="gruppeSpeichert"
              @click="chipAbgleichen">
              <q-tooltip>Türen und Karten erneut mit den Schlössern abgleichen – schreibt
                an jeder Tür, was gelten soll (Sperre bzw. hinterlegte Gültigkeit)</q-tooltip>
            </q-btn>
            <q-btn v-if="status.darf_verwalten" flat dense size="sm" icon="add" color="primary"
              label="Gruppe geben" @click="openChipGruppeWahl" />
          </div>
          <!-- Eine Berechtigung ohne Karte am Schloss lässt sich nicht öffnen. Das
               muss man sehen, sonst hält man die Zeile für erledigt. -->
          <q-banner v-if="chipNichtAngekommen.length" dense class="vtb-warnung q-mt-xs" rounded>
            <template #avatar><q-icon name="warning" /></template>
            {{ chipNichtAngekommen.length === 1 ? 'Eine Tür ist' : chipNichtAngekommen.length + ' Türen sind' }}
            nicht am Schloss angekommen
            ({{ chipNichtAngekommen.map(b => b.schloss_name).join(', ') }}) –
            {{ status.darf_verwalten ? 'nach „Abgleichen" wird es erneut versucht.'
              : 'die Verwaltung muss den Abgleich wiederholen.' }}
            <div v-if="chipOhneKartenleser.length" class="q-mt-xs">
              Ausnahme: {{ chipOhneKartenleser.map(b => b.schloss_name).join(', ') }}
              {{ chipOhneKartenleser.length === 1 ? 'kann' : 'können' }} grundsätzlich keine
              Chips – diese Tür gehört nicht in eine Gruppe.
            </div>
          </q-banner>
          <div class="q-gutter-xs q-mt-xs">
            <q-chip v-for="g in chipDetail.gruppen" :key="g.id" dense icon="workspaces"
              color="primary" text-color="white"
              :removable="status.darf_verwalten" @remove="chipGruppeEntfernen(g)">
              {{ g.name }}
            </q-chip>
            <span v-if="!chipDetail.gruppen?.length" class="text-grey text-caption">
              keine Gruppe – die Türen unten sind einzeln erteilt
            </span>
          </div>

          <!-- Was der Abgleich an DIESEM Chip gefunden hat. Der Kasten oben sagt, was
               gelten soll; hier steht, wo das Schloss etwas anderes sagt. -->
          <q-banner v-if="befundeFuerChip(chipDetail.chip?.id).length" dense rounded
            class="vtb-warnung q-mt-md">
            <template #avatar><q-icon name="rule" /></template>
            <div v-for="(b, i) in befundeFuerChip(chipDetail.chip?.id)" :key="i">
              {{ b.text }}
              <span v-if="b.veraltet" class="text-caption">
                (Stand dieses Schlosses ist älter als der letzte Sync – beim nächsten
                Lauf bestätigt sich das oder es erledigt sich.)</span>
            </div>
            <div v-if="status.darf_verwalten" class="q-mt-xs">
              „Abgleichen" oben schreibt an jeder Tür erneut, was gelten soll.
            </div>
          </q-banner>

          <div class="row items-center q-mt-md">
            <!-- Bei gesperrtem Chip wäre „Öffnet" schlicht falsch – die Türen sind ihm
                 weiter zugeteilt, aufmachen tut er keine davon. -->
            <div class="text-subtitle2">
              {{ chipDetail.chip?.status === 'aktiv' ? 'Öffnet diese Schlösser'
                : 'Zugeteilte Schlösser' }}
            </div>
            <q-space />
            <q-btn v-if="status.darf_verwalten" flat dense size="sm" icon="add" color="primary"
              label="An Schloss anlernen" :disable="chipDetail.chip?.status !== 'aktiv'"
              @click="openBerAnlernenForChip">
              <q-tooltip v-if="chipDetail.chip?.status !== 'aktiv'">
                Erst wieder auf „aktiv" setzen – ein gesperrter Chip wird nicht angelernt
              </q-tooltip>
            </q-btn>
          </div>
          <q-list dense bordered separator>
            <q-item v-for="b in chipDetail.berechtigungen" :key="b.id">
              <q-item-section>
                <q-item-label>
                  {{ b.schloss_name }}
                  <q-badge v-if="b.gruppe_name" color="primary" text-color="white"
                    class="q-ml-xs">{{ b.gruppe_name }}</q-badge>
                </q-item-label>
                <q-item-label caption v-if="b.gueltig_bis || b.sync_fehler">
                  <span v-if="b.gueltig_bis">gültig bis {{ fmtDateTime(b.gueltig_bis) }}</span>
                  <span v-if="b.sync_fehler" class="text-negative">· {{ b.sync_fehler }}</span>
                </q-item-label>
              </q-item-section>
              <q-item-section side>
                <div class="row items-center q-gutter-xs no-wrap">
                  <q-chip dense size="sm" :color="syncColor(berStatus(b))"
                    :text-color="berStatus(b) === 'öffnet noch!' ? 'white' : ''">
                    {{ berStatus(b) }}
                    <q-tooltip v-if="berHinweis(b)">{{ berHinweis(b) }}</q-tooltip>
                  </q-chip>
                  <q-btn v-if="status.darf_verwalten" flat dense round size="sm" icon="edit_calendar"
                    @click="openBerEdit(b)"><q-tooltip>Gültigkeit ändern</q-tooltip></q-btn>
                  <!-- Aus einer Gruppe stammende Türen lassen sich hier nicht einzeln
                       entziehen: Der nächste Abgleich erteilte sie sofort wieder. -->
                  <q-btn v-if="status.darf_verwalten && !b.gruppe_id" flat dense round size="sm"
                    icon="link_off" color="negative" @click="revokeBer(b)">
                    <q-tooltip>Entziehen</q-tooltip></q-btn>
                  <q-icon v-else-if="status.darf_verwalten" name="workspaces" size="18px"
                    class="text-grey-5">
                    <q-tooltip>Kommt aus der Gruppe „{{ b.gruppe_name }}" –
                      dort die Tür entfernen oder dem Chip die Gruppe nehmen</q-tooltip>
                  </q-icon>
                </div>
              </q-item-section>
            </q-item>
            <q-item v-if="!chipDetail.berechtigungen?.length"><q-item-section class="text-grey">
              keine Berechtigungen</q-item-section></q-item>
          </q-list>

          <div class="text-subtitle2 q-mt-md q-mb-xs">Benutzt (Nutzungs-Log)</div>
          <div v-if="chipDetail.darf_protokoll" class="schl-dsgvo q-mb-sm">
            <q-icon name="privacy_tip" size="14px" /> Personenbezogene Bewegungsdaten –
            nur zweckgebunden einsehen (DSGVO)
          </div>
          <div v-if="!chipDetail.darf_protokoll" class="text-grey text-caption">
            Kein Recht für das Zutrittsprotokoll (schliessanlage.protokoll).
          </div>
          <q-list v-else separator>
            <q-item v-for="l in chipDetail.logs" :key="l.id" class="q-px-none">
              <q-item-section avatar>
                <div class="schl-log-icon" :class="l.erfolg ? 'schl-log-icon--ok' : 'schl-log-icon--fehler'">
                  <q-icon :name="l.erfolg ? 'check' : 'close'" size="16px" />
                </div>
              </q-item-section>
              <q-item-section>
                <q-item-label class="text-weight-medium">{{ l.schloss_name }}</q-item-label>
                <q-item-label caption>{{ fmtDateTime(l.lock_date) }} · {{ l.methode }}</q-item-label>
              </q-item-section>
            </q-item>
            <q-item v-if="!chipDetail.logs?.length"><q-item-section class="text-grey">
              noch nicht benutzt</q-item-section></q-item>
          </q-list>
        </q-card-section>
      </q-card>
    </q-dialog>

    <!-- ====================== Chip anlegen/bearbeiten ====================== -->
    <q-dialog v-model="chipFormDialog" persistent :position="$q.screen.lt.sm ? 'bottom' : 'standard'">
      <q-card class="schl-dialog" :style="$q.screen.lt.sm ? 'width:100%;border-radius:16px 16px 0 0' : 'min-width:440px'">
        <q-card-section class="row items-center no-wrap">
          <div class="schl-icon schl-icon--klein"><q-icon name="badge" size="20px" /></div>
          <div class="text-subtitle1 text-weight-bold q-ml-sm col">
            {{ chipForm.id ? 'Chip bearbeiten' : 'Neuer Chip' }}
          </div>
          <q-btn flat round dense icon="close" v-close-popup />
        </q-card-section>
        <q-separator class="q-mb-sm" />
        <q-card-section class="q-gutter-sm q-pt-none">
          <q-input v-model="chipForm.kartennummer" label="Kartennummer *" outlined dense
            :readonly="!!chipForm.id" :hint="chipForm.id ? 'Kartennummer ist fix' : ''" />
          <q-input v-model="chipForm.bezeichnung" label="Bezeichnung (z. B. Chip blau 14)" outlined dense />
          <!-- Ohne diese Kennung bleibt der Chip im importierten Tor-Log anonym -->
          <q-input v-model="chipForm.externe_kennung" label="Kennung am externen Schloss" outlined dense
            hint="Kontoname im Tor-Export (Spalte „Unlock Account“), falls abweichend von der Bezeichnung" />
          <!-- Inhaber: Mitglied ODER Benutzerkonto. Nicht jeder mit Chip ist Mitglied
               (Platzwart, Hausmeister, Gastverein); Benutzer MIT Mitgliedsdatensatz
               stehen nur in der Mitglieder-Gruppe, damit dieselbe Person nicht doppelt
               auftaucht. -->
          <q-select v-model="chipForm.inhaber" :options="inhaberOptionen" option-label="label"
            use-input input-debounce="0" @filter="filterInhaber"
            label="Ausgegeben an (optional)" outlined dense clearable
            :hint="inhaberAlle.length ? 'Mitglied oder Benutzer – leer = Pool-Chip mit Standort'
              : 'keine Auswahl geladen'">
            <template #option="{ itemProps, opt }">
              <q-item v-bind="itemProps">
                <q-item-section avatar>
                  <q-icon :name="opt.typ === 'user' ? 'account_circle' : 'person'" size="20px" />
                </q-item-section>
                <q-item-section>
                  <q-item-label>{{ opt.label }}</q-item-label>
                  <q-item-label caption>{{ opt.caption }}</q-item-label>
                </q-item-section>
              </q-item>
            </template>
            <template #no-option>
              <q-item><q-item-section class="text-grey">kein Treffer</q-item-section></q-item>
            </template>
          </q-select>
          <q-input v-model="chipForm.aufbewahrungsort" label="Standardstandort (wenn nicht ausgegeben)"
            outlined dense />
          <!-- Der Status wirkt an den Türen: alles außer „aktiv" setzt die Karten des
               Chips an allen Schlössern, „aktiv" lernt sie dort wieder an.
               Das braucht das Gateway – schlägt es fehl, bleibt der alte Status stehen. -->
          <q-select v-model="chipForm.status" :options="['aktiv','gesperrt','verloren']" label="Status"
            outlined dense
            :hint="chipForm.status === 'aktiv'
              ? 'Karte wird an allen zugeteilten Schlössern angelernt'
              : 'Löscht die Karte an allen Schlössern (über das Gateway)'" />
          <div v-if="chipError" class="text-negative text-caption">{{ chipError }}</div>
        </q-card-section>
        <q-card-actions align="right" class="q-px-md q-pb-md">
          <q-btn flat no-caps label="Abbrechen" v-close-popup />
          <q-btn unelevated rounded no-caps color="primary" :label="chipForm.id ? 'Speichern' : 'Anlegen'"
            :loading="saving" @click="saveChip" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- ====================== Fremd-Log importieren ====================== -->
    <q-dialog v-model="importDialog" persistent :maximized="$q.screen.lt.sm">
      <q-card class="column no-wrap schl-dialog"
        :style="`min-width:min(640px,96vw)${$q.screen.lt.sm ? '' : ';max-height:85vh'}`">
        <q-card-section class="row items-center no-wrap col-auto">
          <div class="schl-icon schl-icon--klein"><q-icon name="upload_file" size="20px" /></div>
          <div class="col q-ml-sm" style="min-width: 0">
            <div class="text-subtitle1 text-weight-bold">Zutrittslog importieren</div>
            <div class="text-caption text-grey">Export eines Schlosses ohne Cloud-Anschluss</div>
          </div>
          <q-btn flat round dense icon="close" v-close-popup />
        </q-card-section>
        <q-separator />
        <q-card-section class="col scroll q-gutter-sm">
          <q-file v-model="importDatei" label="CSV-Datei" outlined dense accept=".csv,text/csv"
            clearable @update:model-value="importVorschau = null">
            <template #prepend><q-icon name="attach_file" /></template>
          </q-file>
          <div class="text-caption text-grey-7">
            Erwartete Spalten: Unlock Account, Unlock Type, Lock Name, Unlock Time.
            Bereits eingelesene Zeilen werden erkannt – derselbe Export darf erneut rein.
          </div>

          <template v-if="importVorschau">
            <q-separator class="q-my-sm" />
            <div class="row q-col-gutter-sm">
              <div class="col-4"><div class="schl-stat">
                <div class="schl-stat__label">Zeilen</div>
                <div class="schl-stat__wert">{{ importVorschau.zeilen }}</div></div></div>
              <div class="col-4"><div class="schl-stat">
                <div class="schl-stat__label">{{ importVorschau.commit ? 'übernommen' : 'neu' }}</div>
                <div class="schl-stat__wert">{{ importVorschau.neu }}</div></div></div>
              <div class="col-4"><div class="schl-stat">
                <div class="schl-stat__label">schon vorhanden</div>
                <div class="schl-stat__wert">{{ importVorschau.doppelt }}</div></div></div>
            </div>

            <div v-for="s in importVorschau.schloesser" :key="s.name" class="q-mt-md">
              <div class="row items-center q-gutter-xs">
                <q-icon name="meeting_room" size="16px" />
                <span class="text-weight-medium">{{ s.name }}</span>
                <q-badge v-if="s.neu_angelegt" color="primary" class="q-ml-xs">
                  {{ importVorschau.commit ? 'angelegt' : 'wird angelegt' }}</q-badge>
              </div>
              <div class="text-caption text-grey q-mb-xs">
                {{ s.zeilen }} Zeilen · {{ fmtDateTime(s.von) }} – {{ fmtDateTime(s.bis) }}
              </div>
              <q-list dense bordered separator>
                <q-item v-for="k in s.konten" :key="k.konto">
                  <q-item-section>
                    <q-item-label>{{ k.konto || '(ohne Konto)' }}</q-item-label>
                    <q-item-label caption>
                      <span v-if="k.inhaber_name">{{ k.inhaber_name }}</span>
                      <span v-else-if="k.chip_id">Chip „{{ k.chip_bezeichnung }}" – niemandem zugeordnet</span>
                      <span v-else class="text-negative">kein Chip mit dieser Kennung</span>
                    </q-item-label>
                  </q-item-section>
                  <q-item-section side>
                    <q-badge :color="k.chip_id ? 'green-3' : 'orange-3'" text-color="black">
                      {{ k.anzahl }}×</q-badge>
                  </q-item-section>
                </q-item>
              </q-list>
            </div>

            <q-banner v-if="importVorschau.zeilen && !importVorschau.schloesser.length"
              dense rounded class="vtb-warnung q-mt-md">
              <template #avatar><q-icon name="report_problem" size="20px" /></template>
              Dieser Export enthält keine Zutritte – nur Zustandsmeldungen des Schlosses
              ({{ importUebersprungenText }}). Bitte in der App des Schlosses erneut
              exportieren, mit allen Eintragstypen oder „Karte entsperren“.
            </q-banner>
            <q-banner v-else-if="importVorschau.uebersprungen" dense rounded class="bg-blue-1 text-blue-10 q-mt-md">
              <template #avatar><q-icon name="filter_alt" size="20px" /></template>
              {{ importVorschau.uebersprungen }} Zeilen sind kein Zutritt und werden
              übersprungen: {{ importUebersprungenText }}.
            </q-banner>
            <q-banner v-if="importVorschau.ohne_zuordnung" dense rounded class="vtb-warnung q-mt-md">
              <template #avatar><q-icon name="help_outline" size="20px" /></template>
              {{ importVorschau.ohne_zuordnung }} Zeilen lassen sich keinem Chip zuordnen.
              Sie werden trotzdem importiert – trage die Kennung beim passenden Chip nach,
              dann werden sie nachträglich zugeordnet.
            </q-banner>
            <q-banner v-if="importVorschau.fehler_gesamt" dense rounded class="vtb-warnung q-mt-sm">
              <template #avatar><q-icon name="report_problem" size="20px" /></template>
              {{ importVorschau.fehler_gesamt }} Zeilen unlesbar:
              {{ importVorschau.fehler.join('; ') }}
            </q-banner>
            <div v-if="importVorschau.commit" class="text-positive q-mt-sm">
              <q-icon name="check_circle" size="18px" /> Import abgeschlossen
              <span v-if="importVorschau.nachgezogen">
                · {{ importVorschau.nachgezogen }} frühere Zeilen nachträglich zugeordnet</span>
            </div>
          </template>
          <div v-if="importError" class="text-negative text-caption">{{ importError }}</div>
        </q-card-section>
        <q-separator />
        <q-card-actions align="right" class="q-px-md q-py-sm col-auto">
          <q-btn flat no-caps label="Schließen" v-close-popup />
          <q-btn v-if="!importVorschau?.commit" unelevated rounded no-caps color="grey-7" label="Vorschau"
            :disable="!importDatei" :loading="importLoading && !importCommitLaeuft" @click="doImport(false)" />
          <q-btn v-if="!importVorschau?.commit" unelevated rounded no-caps color="primary" label="Übernehmen"
            :disable="!importVorschau || !importVorschau.neu"
            :loading="importCommitLaeuft" @click="doImport(true)" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- ====================== Schloss-Stammdaten bearbeiten ====================== -->
    <q-dialog v-model="schlossFormDialog" persistent :position="$q.screen.lt.sm ? 'bottom' : 'standard'">
      <q-card class="schl-dialog" :style="$q.screen.lt.sm ? 'width:100%;border-radius:16px 16px 0 0' : 'min-width:440px'">
        <q-card-section class="row items-center no-wrap">
          <div class="schl-icon schl-icon--klein"><q-icon name="meeting_room" size="20px" /></div>
          <div class="text-subtitle1 text-weight-bold q-ml-sm col">Schloss bearbeiten</div>
          <q-btn flat round dense icon="close" v-close-popup />
        </q-card-section>
        <q-separator class="q-mb-sm" />
        <q-card-section class="q-gutter-sm q-pt-none">
          <q-input v-model="schlossForm.name" label="Name *" outlined dense />
          <q-input v-model="schlossForm.standort" label="Standort" outlined dense />
          <q-select v-model="schlossForm.abteilung_id" :options="abteilungen" option-value="id"
            option-label="name" emit-value map-options clearable label="Abteilung (leer = vereinsweit)"
            outlined dense />
          <q-input v-model="schlossForm.notiz" label="Notiz" outlined dense type="textarea" autogrow />
          <q-toggle v-model="schlossForm.aktiv" label="aktiv" />
          <div v-if="schlossError" class="text-negative text-caption">{{ schlossError }}</div>
        </q-card-section>
        <q-card-actions align="right" class="q-px-md q-pb-md">
          <q-btn flat no-caps label="Abbrechen" v-close-popup />
          <q-btn unelevated rounded no-caps color="primary" label="Speichern" :loading="saving" @click="saveSchloss" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- ====================== Befristete App-Öffnung vergeben ====================== -->
    <q-dialog v-model="appGrantDialog" persistent :position="$q.screen.lt.sm ? 'bottom' : 'standard'">
      <q-card class="schl-dialog" :style="$q.screen.lt.sm ? 'width:100%;border-radius:16px 16px 0 0' : 'min-width:440px'">
        <q-card-section class="row items-center no-wrap">
          <div class="schl-icon schl-icon--klein"><q-icon name="schedule" size="20px" /></div>
          <div class="text-subtitle1 text-weight-bold q-ml-sm col">Befristet öffnen erlauben</div>
          <q-btn flat round dense icon="close" v-close-popup />
        </q-card-section>
        <q-separator class="q-mb-sm" />
        <q-card-section class="q-gutter-sm q-pt-none">
          <div class="text-caption text-grey-7">
            Schloss: {{ schlossDetail.schloss?.name }}
          </div>
          <q-select v-model="appGrantForm.user" :options="userOptions" :option-label="o => o && o.username"
            use-input input-debounce="0" fill-input hide-selected @filter="filterUsers"
            label="Benutzer *" outlined dense clearable
            :hint="users.length ? 'nach Benutzername suchen' : 'keine Benutzer geladen'">
            <template #no-option>
              <q-item><q-item-section class="text-grey">kein Treffer</q-item-section></q-item>
            </template>
          </q-select>
          <q-input v-model="appGrantForm.gueltig_von" type="datetime-local" label="Gültig ab"
            outlined dense stack-label hint="Standard: jetzt – anpassbar" />
          <q-select v-model="appGrantForm.dauer" :options="dauerOptionen" emit-value map-options
            label="Gültig bis" outlined dense />
          <q-input v-if="appGrantForm.dauer === 'custom'" v-model="appGrantForm.gueltig_bis_custom"
            type="datetime-local" label="Konkretes Datum/Uhrzeit" outlined dense stack-label />
          <q-input v-model="appGrantForm.grund" label="Grund (optional)" outlined dense />
          <div v-if="appGrantError" class="text-negative text-caption">{{ appGrantError }}</div>
        </q-card-section>
        <q-card-actions align="right" class="q-px-md q-pb-md">
          <q-btn flat no-caps label="Abbrechen" v-close-popup />
          <q-btn unelevated rounded no-caps color="primary" label="Erlauben" :loading="saving" @click="saveAppGrant" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- ====================== Rechtegruppe (Detail) ====================== -->
    <q-dialog v-model="gruppeDialog" :maximized="$q.screen.lt.sm">
      <q-card class="schl-dialog column no-wrap" :style="$q.screen.lt.sm ? 'width:100%' : 'min-width:520px;max-width:640px'">
        <q-card-section class="row items-center no-wrap">
          <div class="schl-icon schl-icon--klein"><q-icon name="workspaces" size="20px" /></div>
          <div class="col q-ml-sm" style="min-width: 0">
            <div class="text-subtitle1 text-weight-bold ellipsis">{{ gruppeDetail.gruppe?.name }}</div>
            <div class="text-caption text-grey ellipsis">
              {{ gruppeDetail.gruppe?.beschreibung || 'ohne Beschreibung' }}
            </div>
          </div>
          <q-btn v-if="status.darf_verwalten && gruppeDetail.chip_ids?.length" flat round dense
            icon="sync" :loading="gruppeSpeichert" @click="gruppeAbgleichen">
            <q-tooltip>Alle Chips der Gruppe erneut mit den Schlössern abgleichen</q-tooltip></q-btn>
          <q-btn v-if="status.darf_verwalten" flat round dense icon="edit" @click="openGruppeEdit">
            <q-tooltip>Umbenennen</q-tooltip></q-btn>
          <q-btn flat round dense icon="close" v-close-popup />
        </q-card-section>
        <q-separator />
        <q-card-section class="col scroll">
          <div class="text-subtitle2 q-mb-xs">Türen dieser Gruppe</div>
          <q-select v-model="gruppeSchloesser" :options="schloesserWaehlbar" multiple use-chips
            option-value="id" option-label="name" emit-value map-options outlined dense
            :disable="!status.darf_verwalten"
            hint="Fremdanlagen lassen sich nicht per Gruppe anlernen und stehen deshalb nicht zur Wahl" />
          <div v-if="status.darf_verwalten" class="row justify-end q-mt-sm">
            <q-btn color="primary" unelevated no-caps dense label="Türen speichern"
              :loading="gruppeSpeichert" :disable="!gruppeSchloesserGeaendert"
              @click="saveGruppeSchloesser" />
          </div>

          <div class="text-subtitle2 q-mt-lg q-mb-xs">
            Chips mit dieser Gruppe ({{ gruppeDetail.chip_ids?.length || 0 }})
          </div>
          <q-list dense bordered separator>
            <q-item v-for="id in (gruppeDetail.chip_ids || [])" :key="id">
              <q-item-section>
                <q-item-label>{{ chipInhaber(chipById(id)) || chipName(chipById(id)) }}</q-item-label>
                <q-item-label caption>Nr. {{ chipById(id)?.kartennummer }}</q-item-label>
              </q-item-section>
              <q-item-section side v-if="status.darf_verwalten">
                <q-btn flat dense round size="sm" icon="person_remove" color="negative"
                  @click="gruppeChipEntfernen(id)">
                  <q-tooltip>Chip aus der Gruppe nehmen</q-tooltip></q-btn>
              </q-item-section>
            </q-item>
            <q-item v-if="!gruppeDetail.chip_ids?.length"><q-item-section class="text-grey">
              noch kein Chip in dieser Gruppe</q-item-section></q-item>
          </q-list>
          <div v-if="status.darf_verwalten" class="q-mt-sm">
            <q-select v-model="gruppeNeuerChip" :options="chipsWaehlbar" option-value="id"
              :option-label="gruppeChipLabel" emit-value map-options outlined dense clearable
              label="Chip hinzufügen" @update:model-value="gruppeChipHinzufuegen" />
          </div>

          <div v-if="status.darf_verwalten" class="row justify-end q-mt-lg">
            <q-btn flat no-caps dense color="negative" icon="delete" label="Gruppe auflösen"
              @click="gruppeAufloesen" />
          </div>
        </q-card-section>
      </q-card>
    </q-dialog>

    <!-- ====================== Rechtegruppe anlegen/umbenennen ====================== -->
    <q-dialog v-model="gruppeFormDialog" persistent :position="$q.screen.lt.sm ? 'bottom' : 'standard'">
      <q-card class="schl-dialog" :style="$q.screen.lt.sm ? 'width:100%;border-radius:16px 16px 0 0' : 'min-width:420px'">
        <q-card-section class="row items-center no-wrap">
          <div class="schl-icon schl-icon--klein"><q-icon name="workspaces" size="20px" /></div>
          <div class="text-subtitle1 text-weight-bold q-ml-sm col">
            {{ gruppeForm.id ? 'Gruppe umbenennen' : 'Neue Gruppe' }}
          </div>
          <q-btn flat round dense icon="close" v-close-popup />
        </q-card-section>
        <q-card-section class="q-gutter-sm">
          <q-input v-model="gruppeForm.name" label="Name *" outlined dense autofocus
            hint="z. B. „Übungsleiter“" @keyup.enter="saveGruppeForm" />
          <q-input v-model="gruppeForm.beschreibung" label="Beschreibung" outlined dense />
        </q-card-section>
        <q-card-actions align="right">
          <q-btn flat no-caps label="Abbrechen" v-close-popup />
          <q-btn color="primary" unelevated no-caps label="Speichern" :loading="gruppeSpeichert"
            :disable="!gruppeForm.name?.trim()" @click="saveGruppeForm" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- ====================== Gruppe an einen Chip geben ====================== -->
    <q-dialog v-model="chipGruppeDialog" persistent :position="$q.screen.lt.sm ? 'bottom' : 'standard'">
      <q-card class="schl-dialog" :style="$q.screen.lt.sm ? 'width:100%;border-radius:16px 16px 0 0' : 'min-width:420px'">
        <q-card-section class="row items-center no-wrap">
          <div class="schl-icon schl-icon--klein"><q-icon name="workspaces" size="20px" /></div>
          <div class="text-subtitle1 text-weight-bold q-ml-sm col">Gruppe geben</div>
          <q-btn flat round dense icon="close" v-close-popup />
        </q-card-section>
        <q-card-section>
          <q-select v-model="chipGruppeWahl" :options="gruppenWaehlbar" option-value="id"
            option-label="name" emit-value map-options outlined dense autofocus
            label="Rechtegruppe"
            hint="Die Türen der Gruppe werden dem Chip sofort erteilt" />
        </q-card-section>
        <q-card-actions align="right">
          <q-btn flat no-caps label="Abbrechen" v-close-popup />
          <q-btn color="primary" unelevated no-caps label="Geben" :loading="gruppeSpeichert"
            :disable="!chipGruppeWahl" @click="chipGruppeGeben" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- ====================== Chip anlernen (Chip ↔ Schloss) ====================== -->
    <q-dialog v-model="berDialog" persistent :position="$q.screen.lt.sm ? 'bottom' : 'standard'">
      <q-card class="schl-dialog" :style="$q.screen.lt.sm ? 'width:100%;border-radius:16px 16px 0 0' : 'min-width:460px'">
        <q-card-section class="row items-center no-wrap">
          <div class="schl-icon schl-icon--klein"><q-icon name="add_link" size="20px" /></div>
          <div class="text-subtitle1 text-weight-bold q-ml-sm col">Chip anlernen</div>
          <q-btn flat round dense icon="close" v-close-popup />
        </q-card-section>
        <q-separator class="q-mb-sm" />
        <q-card-section class="q-gutter-sm q-pt-none">
          <div class="text-caption text-grey-7" v-if="berForm.mode === 'chip'">
            Schloss: {{ berForm.schloss_name }}
          </div>
          <div class="text-caption text-grey-7" v-else>Chip: {{ berForm.chip_name }}</div>

          <q-select v-if="berForm.mode === 'chip'" v-model="berForm.chip" :options="chipOptions"
            :option-label="chipLabel" use-input input-debounce="0" fill-input hide-selected
            @filter="filterChips" label="Chip *" outlined dense clearable hint="nach Bezeichnung/Nummer suchen">
            <template #no-option><q-item><q-item-section class="text-grey">kein Treffer</q-item-section></q-item></template>
          </q-select>
          <q-select v-else v-model="berForm.schloss" :options="schlossOptions"
            :option-label="o => o && o.name" use-input input-debounce="0" fill-input hide-selected
            @filter="filterSchloesser" label="Schloss *" outlined dense clearable hint="nach Name suchen">
            <template #no-option><q-item><q-item-section class="text-grey">kein Treffer</q-item-section></q-item></template>
          </q-select>

          <q-input v-model="berForm.gueltig_von" type="datetime-local" label="Gültig ab"
            outlined dense stack-label hint="Standard: jetzt" />
          <q-select v-model="berForm.dauer" :options="dauerOptionen" emit-value map-options
            label="Gültig bis" outlined dense />
          <q-input v-if="berForm.dauer === 'custom'" v-model="berForm.gueltig_bis_custom"
            type="datetime-local" label="Konkretes Datum/Uhrzeit" outlined dense stack-label />
          <div class="text-caption text-grey-6">
            Die IC-Karte wird per Gateway am Schloss angelernt – die Kartennummer muss dem
            Schloss bekannt sein (am Schloss gescannt oder per Leser erfasst).
          </div>
          <div v-if="berError" class="text-negative text-caption">{{ berError }}</div>
        </q-card-section>
        <q-card-actions align="right" class="q-px-md q-pb-md">
          <q-btn flat no-caps label="Abbrechen" v-close-popup />
          <q-btn unelevated rounded no-caps color="primary" label="Anlernen" :loading="saving" @click="saveBer" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- ====================== Gültigkeit ändern ====================== -->
    <q-dialog v-model="berEditDialog" persistent :position="$q.screen.lt.sm ? 'bottom' : 'standard'">
      <q-card class="schl-dialog" :style="$q.screen.lt.sm ? 'width:100%;border-radius:16px 16px 0 0' : 'min-width:440px'">
        <q-card-section class="row items-center no-wrap">
          <div class="schl-icon schl-icon--klein"><q-icon name="edit_calendar" size="20px" /></div>
          <div class="text-subtitle1 text-weight-bold q-ml-sm col">Gültigkeit ändern</div>
          <q-btn flat round dense icon="close" v-close-popup />
        </q-card-section>
        <q-separator class="q-mb-sm" />
        <q-card-section class="q-gutter-sm q-pt-none">
          <div class="text-caption text-grey-7">{{ berEditForm.name }}</div>
          <q-input v-model="berEditForm.gueltig_von" type="datetime-local" label="Gültig ab"
            outlined dense stack-label />
          <q-select v-model="berEditForm.dauer" :options="dauerOptionen" emit-value map-options
            label="Gültig bis" outlined dense />
          <q-input v-if="berEditForm.dauer === 'custom'" v-model="berEditForm.gueltig_bis_custom"
            type="datetime-local" label="Konkretes Datum/Uhrzeit" outlined dense stack-label />
          <div v-if="berError" class="text-negative text-caption">{{ berError }}</div>
        </q-card-section>
        <q-card-actions align="right" class="q-px-md q-pb-md">
          <q-btn flat no-caps label="Abbrechen" v-close-popup />
          <q-btn unelevated rounded no-caps color="primary" label="Speichern" :loading="saving" @click="saveBerEdit" />
        </q-card-actions>
      </q-card>
    </q-dialog>
  </q-page>
</template>

<script setup>
import { ref, computed, watch, onMounted } from 'vue'
import { useQuasar } from 'quasar'
import { usePageRefresh } from 'src/composables/useRefresh'
import { api } from 'src/boot/axios'
import AkkuVerlauf from 'src/components/AkkuVerlauf.vue'

defineOptions({ name: 'SchliessanlagePage' })

const $q = useQuasar()

// recordType → Label (gespiegelt aus app/models/schliessanlage.py, Referenzdaten).
const RECORD_TYPES = {
  1: 'App', 2: 'Parklücke berührt', 3: 'Gateway (remote)', 4: 'Passcode',
  5: 'Parksperre hoch', 6: 'Parksperre runter', 7: 'IC-Karte', 8: 'Fingerprint',
  9: 'Armband', 10: 'mech. Schlüssel', 11: 'Bluetooth-Verriegeln', 12: 'Gateway (remote)',
  29: 'Unerwartet entriegelt', 30: 'Türmagnet zu', 31: 'Türmagnet auf', 32: 'Von innen geöffnet',
  33: 'Verriegelt (Fingerprint)', 34: 'Verriegelt (Passcode)', 35: 'Verriegelt (IC-Karte)',
  36: 'Verriegelt (mech. Schlüssel)', 37: 'Fernbedienung', 44: 'Sabotage-Alarm', 45: 'Auto-Lock',
  46: 'Entriegeln (Unlock-Key)', 47: 'Verriegeln (Lock-Key)', 48: 'Mehrf. Falsch-Passcode',
}
// Unbekannte Eventtypen ohne Label ('' -> Klammerzusatz entfällt) statt kryptischem '?17'.
const recordTypeLabel = (t) => (t == null ? '' : (RECORD_TYPES[t] || ''))

// Credential-Typen am Schloss (read-only Mirror) → Anzeige-Reihenfolge + Icon/Label.
// IC-Karten bewusst NICHT hier: die verwalten wir über die App und zeigen sie oben unter
// „Zugeteilte Chips" (dort einem Mitglied zugeordnet). Im Mirror wären sie nur ein doppelter,
// ärmerer Eintrag → werden über CRED_TYP_APP_MANAGED ausgeblendet.
const CRED_TYP_META = {
  fingerprint: { label: 'Fingerprints', icon: 'fingerprint' },
  passcode: { label: 'Passcodes', icon: 'dialpad' },
  ekey: { label: 'App-/eKeys', icon: 'phonelink_ring' },
}
const CRED_TYP_ORDER = ['fingerprint', 'passcode', 'ekey']
const CRED_TYP_APP_MANAGED = ['ic']   // schon unter „Zugeteilte Chips" sichtbar
function mirrorCredentials(credentials) {
  return (credentials || []).filter((c) => !CRED_TYP_APP_MANAGED.includes(c.typ))
}
function credentialGruppen(credentials) {
  const by = {}
  for (const c of credentials || []) (by[c.typ] ||= []).push(c)
  return CRED_TYP_ORDER
    .filter((t) => by[t]?.length)
    .map((t) => ({ typ: t, ...CRED_TYP_META[t], items: by[t] }))
}

const tab = ref('schloesser')
const status = ref({ konfiguriert: false, darf_verwalten: false, darf_protokoll: false, darf_sync: false,
  darf_import: false, darf_einstellungen: false, akku_schwelle: 20, letzter_sync_at: null })
const schloesser = ref([])
const chips = ref([])
const abteilungen = ref([])
const syncing = ref(false)
const saving = ref(false)
const opening = ref(null)

function fmtDateTime(iso) {
  if (!iso) return '–'
  const d = new Date(iso)
  return isNaN(d) ? iso : d.toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' })
}
// Freundliche Relativzeit: „gerade eben" / „vor 12 min" / „heute 14:28" / „gestern 18:05" / sonst Datum
function fmtRelativ(iso) {
  if (!iso) return '–'
  const d = new Date(iso)
  if (isNaN(d)) return iso
  const jetzt = new Date()
  const diffMin = Math.floor((jetzt - d) / 60000)
  if (diffMin >= 0 && diffMin < 1) return 'gerade eben'
  if (diffMin >= 0 && diffMin < 60) return `vor ${diffMin} min`
  const zeit = d.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' })
  if (d.toDateString() === jetzt.toDateString()) return `heute ${zeit}`
  const gestern = new Date(jetzt)
  gestern.setDate(jetzt.getDate() - 1)
  if (d.toDateString() === gestern.toDateString()) return `gestern ${zeit}`
  return fmtDateTime(iso)
}
const onlineIcon = (o) => (o === true ? 'cloud_done' : o === false ? 'cloud_off' : 'cloud_queue')
const onlineColor = (o) => (o === true ? 'positive' : o === false ? 'negative' : 'grey')
const onlineLabel = (o) => (o === true ? 'Gateway online' : o === false ? 'Gateway offline' : 'unbekannt')
const statusEventLabel = (o) => (o === true ? 'Gateway online' : o === false ? 'Gateway offline' : 'Gateway-Status unbekannt')
// „offline seit …" nur, wenn ein Gateway zugeordnet ist (sonst kein sinnvoller Offline-Bezug)
// und der Status derzeit nicht online ist (#82).
const offlineSeit = (s) => {
  if (s.gateway_online === true || s.ttlock_gateway_id == null || !s.gateway_online_seit) return ''
  const wort = s.gateway_online === false ? 'offline' : 'nicht erreichbar'
  return `${wort} seit ${fmtDateTime(s.gateway_online_seit)}`
}
// Externes Schloss (eigene Anlage, gleiche Chips): kein Gateway, kein Akku, kein
// Fernöffnen – sein Log kommt per Import statt per Sync.
const istExtern = (s) => !!s && s.quelle === 'extern'
const akkuIcon = (p) => (p > 80 ? 'battery_full' : p > 40 ? 'battery_5_bar' : p > 20 ? 'battery_3_bar' : 'battery_alert')
// „Niedrig" ist genau der Wert, ab dem auch das Ticket kommt (Reiter Einstellungen) –
// zwei Begriffe davon wären eine Verwirrung zuviel.
const akkuLow = (p) => p != null && p <= (status.value.akku_schwelle ?? 20)
const syncColor = (s) => ({ aktiv: 'green-3', pending: 'grey-3', fehler: 'red-3',
  gesperrt: 'orange-3', 'öffnet noch!': 'red', 'öffnet nicht': 'orange-3',
  'Karte noch da': 'orange-3', 'Fenster weicht ab': 'orange-3' }[s] || 'grey-3')
// Was diese Zeile AN DER TÜR bedeutet – nicht der rohe Sync-Status. Der beantwortet
// nur „ist der Cloud-Write durch?" und stünde sonst auch bei einem verlorenen Chip
// auf „aktiv", obwohl dessen Karte am Schloss längst gelöscht ist.
// Reihenfolge = Dringlichkeit: ein Fehler steht über allem, danach zählt, ob die
// Karte überhaupt am Schloss liegt (keine cardId = nie angekommen oder −1021
// verworfen), dann der Chip-Status.
// Der Abgleich sticht das Soll: Er weiß, was am Schloss steht, die Zeile nur, was
// dort stehen sollte. „gesperrt" ohne Befund heißt deshalb „gesperrt, soweit wir
// wissen" – sagt der Spiegel etwas anderes, gewinnt der Spiegel.
const BEFUND_STATUS = {
  sperre_offen: 'öffnet noch!', sperre_alt: 'Karte noch da', sperre_haengt: 'öffnet nicht',
  karte_fehlt: 'nicht am Schloss', fenster_abweichend: 'Fenster weicht ab',
}
const berStatus = (b) => {
  const befund = befundZurTuer(b)
  if (befund && !befund.veraltet && BEFUND_STATUS[befund.art]) return BEFUND_STATUS[befund.art]
  // Reihenfolge: Bei gesperrtem Chip IST die fehlende Karte der Soll-Zustand – „nicht
  // am Schloss" läse sich dort wie ein Mangel.
  return b.sync_status === 'fehler' ? 'fehler'
    : b.chip_status && b.chip_status !== 'aktiv' ? 'gesperrt'
      : !b.ttlock_card_id ? 'nicht am Schloss'
        : b.sync_status
}
const berHinweis = (b) => {
  const befund = befundZurTuer(b)
  if (befund && !befund.veraltet) return befund.text
  return {
    gesperrt: `Chip ist „${b.chip_status}" – die Karte ist an diesem Schloss gelöscht. `
      + 'Beim Aktivieren wird sie automatisch neu angelernt.',
    'nicht am Schloss': 'Die Karte ist an diesem Schloss nicht (mehr) hinterlegt.',
  }[berStatus(b)] || ''
}
// Kompakte Status-Helfer für Pills/Dots auf den Karten und im Kopfbereich
const onlineKurz = (o) => (o === true ? 'online' : o === false ? 'offline' : 'unbekannt')
const onlineDotClass = (o) => (o === true ? 'schl-dot--gruen' : o === false ? 'schl-dot--rot' : 'schl-dot--grau')
const onlinePillClass = (o) => (o === true ? 'schl-pill--ok' : o === false ? 'schl-pill--warn' : '')
const akkuPillClass = (p) => (akkuLow(p) ? 'schl-pill--warn' : p <= 40 ? 'schl-pill--achtung' : 'schl-pill--ok')
const chipStatusClass = (st) =>
  ({ aktiv: 'schl-pill--ok', gesperrt: 'schl-pill--achtung', verloren: 'schl-pill--warn' }[st] || '')
const anzahlOnline = computed(() => schloesser.value.filter((s) => s.gateway_online === true).length)
const anzahlOffline = computed(() => schloesser.value.filter((s) => s.gateway_online === false).length)
const anzahlAkkuNiedrig = computed(() => schloesser.value.filter((s) => akkuLow(s.akku_prozent)).length)

// Schlösser nach Standort gruppiert (Standort = Kategorie, gepflegt im Bearbeiten-Dialog)
const schlossGruppen = computed(() => {
  const by = {}
  for (const s of schloesser.value) (by[s.standort || 'Ohne Standort'] ||= []).push(s)
  return Object.keys(by)
    .sort((a, b) => a.localeCompare(b, 'de'))
    .map((standort) => ({ standort, schloesser: by[standort] }))
})

// Chip-Status-Filter (Standard: nur aktive)
const chipFilter = ref('aktiv')
const chipFilterOptionen = [
  { label: 'Aktiv', value: 'aktiv' },
  { label: 'Gesperrt', value: 'gesperrt' },
  { label: 'Verloren', value: 'verloren' },
  { label: 'Alle', value: 'alle' },
]
// Zuordnungs-Filter (#160). „Zugeordnet" ist der Standard und meint genau das, was die
// Karte anzeigt: an ein Mitglied oder Benutzerkonto ausgegeben ODER mit Standardstandort
// hinterlegt. Der Rest – frisch erfasste, noch nie ausgegebene Chips – interessiert nur
// bei der Neuausgabe und macht die Liste sonst unlesbar lang.
const chipZuordnung = ref('zugeordnet')
const chipZuordnungOptionen = [
  { label: 'Zugeordnet', value: 'zugeordnet' },
  { label: 'Nicht zugeordnet', value: 'frei' },
  { label: 'Alle', value: 'alle' },
]
const istZugeordnet = (c) => !!(c.mitglied_id || c.user_id || c.aufbewahrungsort)
const passtZumStatus = (c) => chipFilter.value === 'alle' || c.status === chipFilter.value
// Sortiert nach dem, was seit #163 oben auf der Karte steht – eine Liste voller Namen in
// Chip-Namen-Reihenfolge wirkt ungeordnet. Mitglieder nach Nachnamen wie im Adressbuch.
const chipSortKey = (c) => (c.mitglied_id
  ? `${c.mitglied_nachname || ''} ${c.mitglied_vorname || ''}`.trim()
  : chipInhaber(c) || chipName(c))
const chipsGefiltert = computed(() => chips.value.filter(
  (c) => passtZumStatus(c)
    && (chipZuordnung.value === 'alle' || istZugeordnet(c) === (chipZuordnung.value === 'zugeordnet')))
  .sort((a, b) => chipSortKey(a).localeCompare(chipSortKey(b), 'de')))
// Wie viele Chips der Standardfilter gerade schluckt – sonst wirkt die Liste unvollständig.
const ausgeblendeteChips = computed(() => (chipZuordnung.value !== 'zugeordnet' ? 0
  : chips.value.filter((c) => passtZumStatus(c) && !istZugeordnet(c)).length))
// Nach dem Speichern die Filter so nachziehen, dass der Chip sichtbar bleibt – ein frisch
// angelegter, noch nicht zugeordneter Chip wirkte sonst wie verschluckt.
function chipSichtbarMachen(c) {
  if (chipFilter.value !== 'alle' && c.status !== chipFilter.value) chipFilter.value = c.status
  if (chipZuordnung.value !== 'alle'
      && istZugeordnet(c) !== (chipZuordnung.value === 'zugeordnet')) {
    chipZuordnung.value = istZugeordnet(c) ? 'zugeordnet' : 'frei'
  }
}

// Kreis-Farbe für Konnektivitäts-Einträge im Log (online grün, offline rot, unbekannt grau)
const statusLogClass = (o) =>
  o === true ? 'schl-log-icon--ok' : o === false ? 'schl-log-icon--fehler' : ''
const mitgliedName = (x) => `${x.mitglied_vorname || ''} ${x.mitglied_nachname || ''}`.trim() || ('Mitglied #' + x.mitglied_id)
const chipName = (c) => (c?.bezeichnung || ('Chip #' + (c?.id ?? '')))
// Inhaber eines Chips: Mitglied oder Benutzerkonto (wer keinen Mitgliedsdatensatz hat).
// Leer = Pool-Chip, dann zählt der Aufbewahrungsort.
const chipInhaber = (c) => (!c ? ''
  : c.mitglied_id ? mitgliedName(c)
    : c.user_id ? (c.user_username || ('Benutzer #' + c.user_id)) : '')
// Log-Zeilen (#164): Person und Medium sind getrennte Angaben – die Person trägt die
// Kopfzeile, das Medium die Fußzeile. Leere Teile fallen raus, sonst blieben lose „·".
const logZeile = (teile) => teile.filter(Boolean).join(' · ')
// Wer geöffnet hat: aufgelöstes Mitglied, sonst das Benutzerkonto aus der Log-Zeile
// (Öffner ohne Mitgliedsdatensatz). Leer, wenn niemand aufgelöst werden konnte.
const logPerson = (l) => (l.mitglied_vorname
  ? `${l.mitglied_vorname} ${l.mitglied_nachname || ''}`.trim()
  : (l.user_username || ''))
// Womit geöffnet wurde: die Karten-Bezeichnung, damit bei mehreren IC-Karten erkennbar
// bleibt, welche benutzt wurde (#100). Ohne Chip fällt es auf den Cloud-Credential-Namen
// (key_name, z. B. eKey/Fingerprint – aussagekräftiger als das geteilte ttlock_username)
// und zuletzt auf das TTLock-Sammelkonto zurück.
const logMedium = (l) => l.chip_bezeichnung || l.key_name || l.ttlock_username || ''

async function loadStatus() {
  const { data } = await api.get('/api/schliessanlage/status')
  status.value = data
}
async function loadSchloesser() {
  const { data } = await api.get('/api/schliessanlage/schloesser')
  schloesser.value = data
}
async function loadChips() {
  const { data } = await api.get('/api/schliessanlage/chips')
  chips.value = data
}
// Soll-Ist-Abgleich: Was bei uns steht, gegen das, was am Schloss liegt. Rechnet auf
// dem Stand des letzten Syncs (kein Cloud-Aufruf) und braucht das Verwalten-Recht.
const abgleich = ref({ stand: null, befunde: [], kritisch: 0 })
const abgleichOffen = ref(false)
async function loadAbgleich() {
  if (!status.value.darf_verwalten) { abgleich.value = { stand: null, befunde: [], kritisch: 0 }; return }
  try { const { data } = await api.get('/api/schliessanlage/abgleich'); abgleich.value = data }
  catch { abgleich.value = { stand: null, befunde: [], kritisch: 0 } }
}
const befundIcon = (art) => ({
  sperre_offen: 'gpp_bad', sperre_alt: 'delete_sweep', sperre_haengt: 'lock_clock',
  karte_fehlt: 'link_off', karte_fremd: 'help_outline', fenster_abweichend: 'event_busy',
}[art] || 'rule')
// Befunde nachschlagbar machen: an der Tür (Chip+Schloss) und je Schloss. Ohne das
// stünde in der Türliste weiter unser Soll, während die Meldung das Gegenteil sagt.
const befundJeTuer = computed(() => {
  const m = {}
  for (const b of abgleich.value.befunde || []) if (b.chip_id) m[`${b.chip_id}:${b.schloss_id}`] = b
  return m
})
const befundeFuerSchloss = (schlossId) =>
  (abgleich.value.befunde || []).filter((b) => b.schloss_id === schlossId)
const befundeFuerChip = (chipId) =>
  (abgleich.value.befunde || []).filter((b) => b.chip_id === chipId)
const befundZurTuer = (b) => befundJeTuer.value[`${b.chip_id}:${b.schloss_id}`]

async function loadAbteilungen() {
  try { const { data } = await api.get('/api/abteilungen/'); abteilungen.value = data }
  catch { abteilungen.value = [] }
}

// ── Einstellungen (Akku-Überwachung + Sync-Takt) ─────────────────────────────
// Wohin die automatische Akku-Meldung geht und ab wann, und in welchem Takt der
// Hintergrund-Sync läuft. Nur für vereinsweite Verwalter sichtbar
// (status.darf_einstellungen), deshalb lazy beim ersten Öffnen.
const einst = ref({
  akku_ticket_bereich_id: null, akku_ticket_schwelle: 20, akku_ticket_prioritaet: 'normal',
  sync_intervall_stunden: 4, logs_intervall_minuten: 15,
})
const einstSpeichern = ref(false)
const bereichOptionen = ref([])
let einstGeladen = false
const prioritaetOptionen = [
  { value: 'niedrig', label: 'Niedrig' },
  { value: 'normal', label: 'Normal' },
  { value: 'hoch', label: 'Hoch' },
  { value: 'sicherheit', label: 'Sicherheit' },
]
async function loadEinstellungen() {
  if (!status.value.darf_einstellungen) return
  try {
    const [{ data: e }, { data: bereiche }] = await Promise.all([
      api.get('/api/schliessanlage/einstellungen'),
      api.get('/api/tickets/bereiche'),
    ])
    einst.value = {
      akku_ticket_bereich_id: e.akku_ticket_bereich_id,
      akku_ticket_schwelle: e.akku_ticket_schwelle,
      akku_ticket_prioritaet: e.akku_ticket_prioritaet,
      sync_intervall_stunden: e.sync_intervall_stunden,
      logs_intervall_minuten: e.logs_intervall_minuten,
    }
    bereichOptionen.value = bereiche
    einstGeladen = true
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Einstellungen laden fehlgeschlagen' })
  }
}
async function saveEinstellungen() {
  einstSpeichern.value = true
  try {
    await api.put('/api/schliessanlage/einstellungen', {
      akku_ticket_bereich_id: einst.value.akku_ticket_bereich_id ?? null,
      akku_ticket_schwelle: einst.value.akku_ticket_schwelle ?? 20,
      akku_ticket_prioritaet: einst.value.akku_ticket_prioritaet || 'normal',
      sync_intervall_stunden: einst.value.sync_intervall_stunden ?? 4,
      logs_intervall_minuten: einst.value.logs_intervall_minuten ?? 15,
    })
    $q.notify({ type: 'positive', message: 'Einstellungen gespeichert' })
    await loadStatus()          // die Schwelle färbt auch die Akku-Anzeige
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Speichern fehlgeschlagen' })
  } finally { einstSpeichern.value = false }
}
// Gesamt-Log (dritter Reiter): lazy beim ersten Öffnen laden
const gesamtLog = ref([])
const gesamtLogLoading = ref(false)
let gesamtLogGeladen = false
async function loadGesamtLog() {
  gesamtLogLoading.value = true
  try {
    const { data } = await api.get('/api/schliessanlage/logs', { params: { limit: 100 } })
    gesamtLog.value = data
    gesamtLogGeladen = true
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Log laden fehlgeschlagen' })
  } finally { gesamtLogLoading.value = false }
}
watch(tab, (t) => {
  if (t === 'log' && !gesamtLogGeladen) loadGesamtLog()
  if (t === 'auswertung' && !auswertung.value) ladeAuswertung()
  if (t === 'einstellungen' && !einstGeladen) loadEinstellungen()
})

// ── Auswertung (#161): serverseitig aggregiert, lazy beim ersten Öffnen ──
const auswertung = ref(null)
const ausLoading = ref(false)
const ausZeitraum = ref(90)
const zeitraumOptionen = [
  { label: '30 Tage', value: 30 },
  { label: '3 Monate', value: 90 },
  { label: '1 Jahr', value: 365 },
  { label: 'Alles', value: 0 },
]
async function ladeAuswertung() {
  ausLoading.value = true
  try {
    const { data } = await api.get('/api/schliessanlage/auswertung',
      { params: { tage: ausZeitraum.value } })
    auswertung.value = data
  } catch (e) {
    auswertung.value = null
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Auswertung laden fehlgeschlagen' })
  } finally { ausLoading.value = false }
}

const kennzahlKacheln = computed(() => {
  const k = auswertung.value?.kennzahlen
  if (!k) return []
  return [
    { label: 'Öffnungen', wert: k.oeffnungen },
    { label: 'Ø pro Tag', wert: String(k.pro_tag).replace('.', ',') },
    { label: k.schloesser === 1 ? 'Tür benutzt' : 'Türen benutzt', wert: k.schloesser },
    { label: 'Personen / Karten', wert: k.akteure },
  ]
})
// Nebenbefunde, die nur auftauchen, wenn es sie gibt – sonst nur Rauschen.
const ausHinweisPills = computed(() => {
  const k = auswertung.value?.kennzahlen
  if (!k) return []
  const pills = []
  if (k.fehlversuche) {
    pills.push({ icon: 'block', klasse: 'schl-pill--achtung',
      text: `${k.fehlversuche}× abgewiesen` })
  }
  if (k.alarme) {
    pills.push({ icon: 'warning', klasse: 'schl-pill--warn', text: `${k.alarme}× Alarm` })
  }
  if (k.aktive_tage) {
    pills.push({ icon: 'today', klasse: '',
      text: `an ${k.aktive_tage} ${k.aktive_tage === 1 ? 'Tag' : 'Tagen'} genutzt` })
  }
  return pills
})
const ausZeitraumText = computed(() => {
  const z = auswertung.value?.zeitraum
  if (!z?.erster_tag) return ''
  return `${fmtTag(z.erster_tag)} – ${fmtTag(z.letzter_tag)}`
})

const verlaufMax = computed(() =>
  Math.max(1, ...(auswertung.value?.verlauf.punkte || []).map((p) => p.anzahl)))
const stundenMax = computed(() =>
  Math.max(1, ...(auswertung.value?.stunden || []).map((s) => s.anzahl)))
const wochentagMax = computed(() =>
  Math.max(1, ...(auswertung.value?.wochentage || []).map((t) => t.anzahl)))
const schlossMax = computed(() =>
  Math.max(1, ...(auswertung.value?.schloesser || []).map((s) => s.anzahl)))
const personMax = computed(() =>
  Math.max(1, ...(auswertung.value?.personen || []).map((p) => p.anzahl)))

const balkenHoehe = (wert, max) => (wert ? `${Math.max(6, (wert / max) * 100)}%` : '0%')
const balkenBreite = (wert, max) => `${Math.max(3, (wert / max) * 100)}%`
const prozent = (anteil) => `${Math.round((anteil || 0) * 100)} %`
const fmtTag = (iso) => (iso ? iso.slice(8, 10) + '.' + iso.slice(5, 7) + '.' + iso.slice(0, 4) : '')

// Bei vielen Säulen nur jede n-te beschriften, sonst überlappen die Labels am Handy.
const verlaufLabel = (i) => {
  const punkte = auswertung.value?.verlauf.punkte || []
  const schritt = Math.max(1, Math.ceil(punkte.length / 6))
  return i % schritt === 0 ? punkte[i].label : ''
}
const verlaufUntertitel = computed(() => {
  const gran = auswertung.value?.verlauf.granularitaet
  return { tag: 'Öffnungen je Tag', woche: 'Öffnungen je Kalenderwoche',
    monat: 'Öffnungen je Monat' }[gran] || ''
})
// Kleine Einordnung statt nackter Balken: „Stoßzeit 18 Uhr", „ruhigster Tag: Mi".
const stundenUntertitel = computed(() => {
  const stunden = auswertung.value?.stunden || []
  const top = stunden.reduce((a, b) => (b.anzahl > a.anzahl ? b : a), stunden[0] || {})
  if (!top?.anzahl) return ''
  return `Stoßzeit ${top.label}–${String((top.stunde + 1) % 24).padStart(2, '0')} Uhr`
})
const wochentagUntertitel = computed(() => {
  const tage = auswertung.value?.wochentage || []
  if (!tage.length) return ''
  const top = tage.reduce((a, b) => (b.anzahl > a.anzahl ? b : a))
  const flau = tage.reduce((a, b) => (b.anzahl < a.anzahl ? b : a))
  return `am meisten ${top.label}, am wenigsten ${flau.label}`
})
const methodeIcon = (m) => ({
  1: 'smartphone', 3: 'router', 4: 'dialpad', 7: 'badge', 8: 'fingerprint',
  9: 'watch', 10: 'key', 12: 'router', 32: 'door_front', 37: 'settings_remote',
}[m.record_type] || 'lock_open')

async function reloadAll() {
  await Promise.all([loadStatus(), loadSchloesser(), loadChips(), loadGruppen()])
  await loadAbgleich()          // braucht status.darf_verwalten, läuft deshalb danach
  if (gesamtLogGeladen) await loadGesamtLog()
  if (auswertung.value) await ladeAuswertung()
}
usePageRefresh(reloadAll)
onMounted(async () => {
  try { await Promise.all([reloadAll(), loadAbteilungen()]) }
  catch { $q.notify({ type: 'negative', message: 'Fehler beim Laden der Schließanlage' }) }
})

async function doSync() {
  syncing.value = true
  try {
    const { data } = await api.post('/api/schliessanlage/sync')
    let msg = `Sync ok: ${data.schloesser ?? 0} Schlösser, ${data.neu ?? 0} neue Logs`
    if (data.alarme?.length) msg += ` · ⚠️ ${data.alarme.length} Alarm(e)`
    $q.notify({ type: data.alarme?.length ? 'warning' : 'positive', message: msg })
    await reloadAll()
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Sync fehlgeschlagen' })
  } finally { syncing.value = false }
}

// --- Fremd-Log importieren (Schloss ohne Cloud-Anschluss) ---
const importDialog = ref(false)
const importDatei = ref(null)
const importVorschau = ref(null)
// „Sperrstatus 217×, …" – welche Typen der Import als Nicht-Zutritt aussortiert.
const importUebersprungenText = computed(() =>
  (importVorschau.value?.uebersprungen_typen || [])
    .map(t => `${t.typ} ${t.anzahl}×`).join(', '))
const importError = ref('')
const importLoading = ref(false)
const importCommitLaeuft = ref(false)
function openImport() {
  importDatei.value = null; importVorschau.value = null; importError.value = ''
  importDialog.value = true
}
async function doImport(commit) {
  if (!importDatei.value) return
  const form = new FormData()
  form.append('file', importDatei.value)
  form.append('commit', commit ? 'true' : 'false')
  importLoading.value = true; importCommitLaeuft.value = commit; importError.value = ''
  try {
    const { data } = await api.post('/api/schliessanlage/import', form)
    importVorschau.value = data
    if (commit) {
      $q.notify({ type: 'positive', message: data.zusammenfassung })
      await reloadAll()
    }
  } catch (e) {
    importError.value = e.response?.data?.detail || 'Import fehlgeschlagen'
  } finally { importLoading.value = false; importCommitLaeuft.value = false }
}

// Für html:true-Dialoge: Schloss-Namen sicher einbetten
const escHtml = (t) => String(t ?? '').replace(/[&<>"']/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))

function doOeffnen(s) {
  if (!s) return
  $q.dialog({
    title: 'Schloss fernöffnen',
    message: `<div class="row items-center no-wrap q-gutter-md q-mt-xs">
        <i class="material-icons" style="font-size:36px;color:#21ba45">lock_open</i>
        <span>„${escHtml(s.name)}" jetzt per Gateway öffnen?</span>
      </div>`,
    html: true,
    ok: { label: 'Öffnen', color: 'positive', unelevated: true, icon: 'lock_open', noCaps: true },
    cancel: { label: 'Abbrechen', color: 'negative', unelevated: true, icon: 'close', noCaps: true },
  }).onOk(async () => {
    opening.value = s.id
    try {
      await api.post(`/api/schliessanlage/schloesser/${s.id}/oeffnen`)
      $q.notify({ type: 'positive', message: `„${s.name}" geöffnet` })
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Öffnen fehlgeschlagen' })
    } finally { opening.value = null }
  })
}
function doVerriegeln(s) {
  if (!s) return
  $q.dialog({
    title: 'Schloss fernverriegeln',
    message: `<div class="row items-center no-wrap q-gutter-md q-mt-xs">
        <i class="material-icons" style="font-size:36px;color:#023a90">lock</i>
        <span>„${escHtml(s.name)}" jetzt per Gateway verriegeln?</span>
      </div>`,
    html: true,
    ok: { label: 'Verriegeln', color: 'primary', unelevated: true, icon: 'lock', noCaps: true },
    cancel: { label: 'Abbrechen', color: 'negative', unelevated: true, icon: 'close', noCaps: true },
  }).onOk(async () => {
    try {
      await api.post(`/api/schliessanlage/schloesser/${s.id}/verriegeln`)
      $q.notify({ type: 'positive', message: `„${s.name}" verriegelt` })
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Verriegeln fehlgeschlagen' })
    }
  })
}

// --- Schloss-Detail/Edit ---
const schlossDialog = ref(false)
const schlossDetail = ref({})
async function openSchloss(id) {
  try {
    const { data } = await api.get(`/api/schliessanlage/schloesser/${id}`)
    schlossDetail.value = data; schlossDialog.value = true
    await loadAbgleich()          // der Dialog zeigt die Befunde dieses Schlosses
  } catch (e) { $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Detail fehlgeschlagen' }) }
}

// --- Zutrittslog je Schloss (separater Lazy-Dialog auf der Kachel) ---
const logDialog = ref(false)
const logSchloss = ref(null)
const logEntries = ref([])
const statusEvents = ref([])
const logDarfProtokoll = ref(false)
const logLoading = ref(false)
// Öffnungen (Bewegungsdaten) und Konnektivitäts-Events zeitlich verschränkt (#82).
const logItems = computed(() => {
  const zutritt = (logEntries.value || []).map(l => ({ ...l, typ: 'zutritt', key: 'z' + l.id, ts: l.lock_date }))
  const status = (statusEvents.value || []).map(e => ({ ...e, typ: 'status', key: 's' + e.id, ts: e.geaendert_am }))
  return [...zutritt, ...status].sort((a, b) => new Date(b.ts || 0) - new Date(a.ts || 0))
})
async function openSchlossLog(s) {
  logSchloss.value = s
  logEntries.value = []
  statusEvents.value = []
  logDarfProtokoll.value = false
  logLoading.value = true
  logDialog.value = true
  try {
    const { data } = await api.get(`/api/schliessanlage/schloesser/${s.id}/logs`)
    logEntries.value = data.logs || []
    statusEvents.value = data.status_events || []
    logDarfProtokoll.value = !!data.darf_protokoll
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Zutrittslog fehlgeschlagen' })
  } finally { logLoading.value = false }
}

const schlossFormDialog = ref(false)
const schlossForm = ref({})
const schlossError = ref('')
function openSchlossEdit() {
  const s = schlossDetail.value.schloss
  schlossForm.value = { id: s.id, name: s.name, standort: s.standort, abteilung_id: s.abteilung_id,
    notiz: s.notiz, aktiv: s.aktiv, version: s.version }
  schlossError.value = ''; schlossFormDialog.value = true
}
async function saveSchloss() {
  if (!schlossForm.value.name) { schlossError.value = 'Name ist erforderlich.'; return }
  saving.value = true; schlossError.value = ''
  try {
    await api.put(`/api/schliessanlage/schloesser/${schlossForm.value.id}`, {
      name: schlossForm.value.name, standort: schlossForm.value.standort || null,
      abteilung_id: schlossForm.value.abteilung_id || null, notiz: schlossForm.value.notiz || null,
      aktiv: schlossForm.value.aktiv, version: schlossForm.value.version,
    })
    schlossFormDialog.value = false; schlossDialog.value = false
    await Promise.all([loadSchloesser(), loadAbgleich()])
  } catch (e) { schlossError.value = e.response?.data?.detail || 'Speichern fehlgeschlagen' }
  finally { saving.value = false }
}

// --- Befristete App-Öffnung ---
const appGrantDialog = ref(false)
const appGrantForm = ref({})
const appGrantError = ref('')
const users = ref([])
const userOptions = ref([])
const dauerOptionen = [
  { label: '1 Stunde', value: '1h' },
  { label: '2 Stunden', value: '2h' },
  { label: '4 Stunden', value: '4h' },
  { label: '8 Stunden', value: '8h' },
  { label: '1 Tag', value: '1d' },
  { label: '3 Tage', value: '3d' },
  { label: '1 Woche', value: '7d' },
  { label: 'unbefristet', value: 'none' },
  { label: 'konkretes Datum …', value: 'custom' },
]
const DAUER_MS = { '1h': 36e5, '2h': 72e5, '4h': 144e5, '8h': 288e5, '1d': 864e5, '3d': 2592e5, '7d': 6048e5 }

function nowLocalInput() {
  const d = new Date(); d.setSeconds(0, 0)
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}
function toLocalInput(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  return isNaN(d) ? '' : new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}
// datetime-local (lokale Zeit) + Dauer-Preset → {vonIso, bisIso} als UTC-ISO.
function vonBisFromForm(f) {
  const vonIso = f.gueltig_von ? new Date(f.gueltig_von).toISOString() : null
  let bisIso = null
  if (f.dauer === 'custom') {
    bisIso = f.gueltig_bis_custom ? new Date(f.gueltig_bis_custom).toISOString() : null
  } else if (f.dauer !== 'none') {
    const base = f.gueltig_von ? new Date(f.gueltig_von) : new Date()
    bisIso = new Date(base.getTime() + DAUER_MS[f.dauer]).toISOString()
  }
  return { vonIso, bisIso }
}
async function loadUsers() {
  if (users.value.length) return
  try {
    const { data } = await api.get('/api/schliessanlage/users')
    users.value = data; userOptions.value = appUsers.value
  } catch { users.value = []; userOptions.value = [] }
}
// App-Öffnen setzt voraus, dass sich jemand anmelden kann: Konten ohne Zugang
// (Schlüsselträger ohne App-Konto) stehen zwar in der Liste – für den Chip-Picker –,
// gehören hier aber nicht hin, die Berechtigung bliebe wirkungslos.
const appUsers = computed(() => users.value.filter(u => u.active))
function filterUsers(val, update) {
  const n = (val || '').toLowerCase()
  update(() => {
    userOptions.value = n
      ? appUsers.value.filter(u => u.username.toLowerCase().includes(n))
      : appUsers.value
  })
}
async function openAppGrant() {
  await loadUsers()
  appGrantForm.value = { user: null, gueltig_von: nowLocalInput(), dauer: '1d',
    gueltig_bis_custom: '', grund: '' }
  appGrantError.value = ''; appGrantDialog.value = true
}
async function saveAppGrant() {
  const f = appGrantForm.value
  if (!f.user?.id) { appGrantError.value = 'Bitte einen Benutzer auswählen.'; return }
  // Eindeutige Zeiten als UTC-ISO senden (datetime-local ist lokale Zeit ohne TZ).
  const { vonIso, bisIso } = vonBisFromForm(f)
  saving.value = true; appGrantError.value = ''
  try {
    await api.post(`/api/schliessanlage/schloesser/${schlossDetail.value.schloss.id}/app-berechtigungen`, {
      user_id: f.user.id, gueltig_von: vonIso, gueltig_bis: bisIso, grund: f.grund || null,
    })
    appGrantDialog.value = false
    await openSchloss(schlossDetail.value.schloss.id)
  } catch (e) { appGrantError.value = e.response?.data?.detail || 'Vergabe fehlgeschlagen' }
  finally { saving.value = false }
}
function revokeApp(a) {
  $q.dialog({ title: 'Berechtigung entziehen',
    message: `Befristete App-Öffnung für „${a.user_username || ('User #' + a.user_id)}" entziehen?`,
    cancel: true }).onOk(async () => {
    try {
      await api.delete(`/api/schliessanlage/app-berechtigungen/${a.id}`)
      await openSchloss(schlossDetail.value.schloss.id)
    } catch (e) { $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Entzug fehlgeschlagen' }) }
  })
}

// --- Chip anlernen / Berechtigungen (Chip ↔ Schloss) ---
const berDialog = ref(false)
const berForm = ref({})
const berError = ref('')
const chipOptions = ref([])
const schlossOptions = ref([])
const chipLabel = (c) => (c ? `${c.bezeichnung || ('Chip #' + c.id)} (Nr. ${c.kartennummer})` : '')
function filterChips(val, update) {
  const n = (val || '').toLowerCase()
  update(() => { chipOptions.value = n ? chips.value.filter(c => chipLabel(c).toLowerCase().includes(n)) : chips.value })
}
function filterSchloesser(val, update) {
  const n = (val || '').toLowerCase()
  update(() => { schlossOptions.value = n ? schloesser.value.filter(s => (s.name || '').toLowerCase().includes(n)) : schloesser.value })
}
async function openBerAnlernenForSchloss() {
  if (!chips.value.length) await loadChips()
  chipOptions.value = chips.value
  berForm.value = { mode: 'chip', schloss_id: schlossDetail.value.schloss.id,
    schloss_name: schlossDetail.value.schloss.name, chip: null,
    gueltig_von: nowLocalInput(), dauer: 'none', gueltig_bis_custom: '' }
  berError.value = ''; berDialog.value = true
}
function openBerAnlernenForChip() {
  schlossOptions.value = schloesser.value
  const c = chipDetail.value.chip
  berForm.value = { mode: 'schloss', chip_id: c.id,
    chip_name: c.bezeichnung || ('Chip #' + c.id), schloss: null,
    gueltig_von: nowLocalInput(), dauer: 'none', gueltig_bis_custom: '' }
  berError.value = ''; berDialog.value = true
}
async function saveBer() {
  const f = berForm.value
  let chip_id, schloss_id
  if (f.mode === 'chip') {
    if (!f.chip?.id) { berError.value = 'Bitte einen Chip wählen.'; return }
    chip_id = f.chip.id; schloss_id = f.schloss_id
  } else {
    if (!f.schloss?.id) { berError.value = 'Bitte ein Schloss wählen.'; return }
    chip_id = f.chip_id; schloss_id = f.schloss.id
  }
  const { vonIso, bisIso } = vonBisFromForm(f)
  saving.value = true; berError.value = ''
  try {
    await api.post('/api/schliessanlage/berechtigungen',
      { chip_id, schloss_id, gueltig_von: vonIso, gueltig_bis: bisIso })
    berDialog.value = false
    if (f.mode === 'chip') await openSchloss(schloss_id); else await openChip(chip_id)
  } catch (e) { berError.value = e.response?.data?.detail || 'Anlernen fehlgeschlagen' }
  finally { saving.value = false }
}

const berEditDialog = ref(false)
const berEditForm = ref({})
function openBerEdit(b) {
  berEditForm.value = { id: b.id,
    name: `${b.chip_bezeichnung || ('Chip #' + b.chip_id)} @ ${b.schloss_name || ''}`.trim(),
    gueltig_von: b.gueltig_von ? toLocalInput(b.gueltig_von) : nowLocalInput(),
    dauer: b.gueltig_bis ? 'custom' : 'none',
    gueltig_bis_custom: b.gueltig_bis ? toLocalInput(b.gueltig_bis) : '' }
  berError.value = ''; berEditDialog.value = true
}
async function saveBerEdit() {
  const f = berEditForm.value
  const { vonIso, bisIso } = vonBisFromForm(f)
  saving.value = true; berError.value = ''
  try {
    await api.put(`/api/schliessanlage/berechtigungen/${f.id}`,
      { gueltig_von: vonIso, gueltig_bis: bisIso })
    berEditDialog.value = false
    await reloadOffeneDetails()
  } catch (e) { berError.value = e.response?.data?.detail || 'Ändern fehlgeschlagen' }
  finally { saving.value = false }
}
function revokeBer(b) {
  $q.dialog({ title: 'Berechtigung entziehen',
    message: `Chip „${b.chip_bezeichnung || b.kartennummer || ('#' + b.chip_id)}"`
      + ` von Schloss „${b.schloss_name || ''}" entziehen? Die IC-Karte wird vom Schloss entfernt.`,
    cancel: true, ok: { label: 'Entziehen', color: 'negative' } }).onOk(async () => {
    try {
      await api.delete(`/api/schliessanlage/berechtigungen/${b.id}`)
      await reloadOffeneDetails()
    } catch (e) { $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Entzug fehlgeschlagen' }) }
  })
}
// Das gerade offene Detail (Schloss und/oder Chip) neu laden.
async function reloadOffeneDetails() {
  if (schlossDialog.value && schlossDetail.value.schloss) await openSchloss(schlossDetail.value.schloss.id)
  if (chipDialog.value && chipDetail.value.chip) await openChip(chipDetail.value.chip.id)
}

// --- Chip-Detail/Edit ---
const chipDialog = ref(false)
const chipDetail = ref({})
async function openChip(id) {
  try {
    const { data } = await api.get(`/api/schliessanlage/chips/${id}`)
    chipDetail.value = data; chipDialog.value = true
    await loadAbgleich()          // der Dialog zeigt die Befunde dieses Chips
  } catch (e) { $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Detail fehlgeschlagen' }) }
}
// --- Rechtegruppen (#169) ---------------------------------------------------
// Eine Gruppe bündelt Türen; der Server leitet daraus die Einzelberechtigungen ab
// und meldet als `abgleich` zurück, was er an den Schlössern bewirkt hat.
const gruppen = ref([])
const gruppeDialog = ref(false)
const gruppeDetail = ref({})
const gruppeSchloesser = ref([])
const gruppeFormDialog = ref(false)
const gruppeForm = ref({})
const gruppeSpeichert = ref(false)
const gruppeNeuerChip = ref(null)
const chipGruppeDialog = ref(false)
const chipGruppeWahl = ref(null)

const chipById = (id) => chips.value.find((c) => c.id === id)
// Eigenes Label statt des vorhandenen chipLabel: Beim Zuordnen sucht man nach der
// Person, nicht nach dem Chip-Namen.
const gruppeChipLabel = (c) => (c ? `${chipInhaber(c) || chipName(c)} · Nr. ${c.kartennummer}` : '')
// Fremdanlagen hängen nicht an der Cloud – dort lässt sich kein Chip anlernen, also
// gehören sie auch nicht in eine Gruppe (der Server weist sie ebenfalls ab).
const schloesserWaehlbar = computed(() => schloesser.value.filter((s) => s.ttlock_lock_id))
const chipsWaehlbar = computed(() => chips.value.filter(
  (c) => c.status === 'aktiv' && !(gruppeDetail.value.chip_ids || []).includes(c.id)))
const gruppenWaehlbar = computed(() => gruppen.value.filter(
  (g) => !(chipDetail.value.gruppen || []).some((x) => x.id === g.id)))
const gruppeSchloesserGeaendert = computed(() => {
  const vorher = [...(gruppeDetail.value.gruppe?.schloss_ids || [])].sort()
  const jetzt = [...gruppeSchloesser.value].sort()
  return JSON.stringify(vorher) !== JSON.stringify(jetzt)
})

async function loadGruppen() {
  try { const { data } = await api.get('/api/schliessanlage/gruppen'); gruppen.value = data }
  catch { gruppen.value = [] }
}

// Beim Gruppen-Abgleich betrifft ein Fehler einen bestimmten Chip – ohne den Namen
// wüsste man nicht, wessen Tür hängt.
const fehlerZeile = (f) => `${f.chip ? f.chip + ' – ' : ''}${f.schloss}: ${f.meldung}`

// Was der Abgleich an den Türen bewirkt hat. Zwei Sorten Fehler, die man auseinander-
// halten muss: Ein offline Schloss holt der nächste Abgleich nach, ein Schloss ohne
// Kartenleser nie – dort hilft nur, die Tür aus der Gruppe zu nehmen.
function meldeAbgleich(abgleich) {
  if (!abgleich) return
  const fehler = abgleich.fehler || []
  const dauerhaft = fehler.filter((f) => f.dauerhaft)
  const vorlaeufig = fehler.filter((f) => !f.dauerhaft)
  if (dauerhaft.length) {
    $q.notify({
      type: 'negative', timeout: 12000,
      message: `${dauerhaft.length === 1 ? 'Eine Tür kann' : dauerhaft.length + ' Türen können'} `
        + 'keine Chips – erneutes Abgleichen hilft dort nicht',
      caption: dauerhaft.map(fehlerZeile).join(' · '),
    })
  }
  if (vorlaeufig.length) {
    $q.notify({
      type: 'warning', timeout: 8000,
      message: `${vorlaeufig.length} Schloss/Schlösser nicht erreicht – „Abgleichen“ holt es nach`,
      caption: vorlaeufig.map(fehlerZeile).join(' · '),
    })
  }
  if (fehler.length) return
  const teile = []
  if (abgleich.erteilt) teile.push(`${abgleich.erteilt}× erteilt`)
  if (abgleich.entzogen) teile.push(`${abgleich.entzogen}× entzogen`)
  // Getrennt ausweisen: „korrigiert" ging als Schreibvorgang bis ans Schloss,
  // „bestätigt" heißt, dort stand das Soll schon. Beides ist eine Auskunft – der
  // Anwender drückt den Knopf ja, weil er wissen will, ob die Sperre nun greift.
  if (abgleich.gerichtet) teile.push(`${abgleich.gerichtet}× Karte korrigiert`)
  if (abgleich.bestaetigt) teile.push(`${abgleich.bestaetigt}× bestätigt`)
  $q.notify({ type: 'positive', message: teile.join(' · ') || 'Nichts zu ändern' })
}

async function openGruppe(id) {
  try {
    const { data } = await api.get(`/api/schliessanlage/gruppen/${id}`)
    gruppeDetail.value = data
    gruppeSchloesser.value = [...(data.gruppe?.schloss_ids || [])]
    gruppeNeuerChip.value = null
    gruppeDialog.value = true
  } catch (e) { $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Detail fehlgeschlagen' }) }
}

function openGruppeCreate() {
  gruppeForm.value = { id: null, name: '', beschreibung: '' }
  gruppeFormDialog.value = true
}
function openGruppeEdit() {
  const g = gruppeDetail.value.gruppe
  gruppeForm.value = { id: g.id, name: g.name, beschreibung: g.beschreibung, version: g.version }
  gruppeFormDialog.value = true
}

async function saveGruppeForm() {
  const f = gruppeForm.value
  if (!f.name?.trim()) return
  gruppeSpeichert.value = true
  try {
    if (f.id) {
      await api.put(`/api/schliessanlage/gruppen/${f.id}`, {
        name: f.name.trim(), beschreibung: f.beschreibung || null, expected_version: f.version })
    } else {
      const { data } = await api.post('/api/schliessanlage/gruppen', {
        name: f.name.trim(), beschreibung: f.beschreibung || null, schloss_ids: [] })
      gruppeDetail.value = data
      gruppeSchloesser.value = []
      gruppeDialog.value = true
    }
    gruppeFormDialog.value = false
    await loadGruppen()
    if (gruppeDetail.value.gruppe?.id) await openGruppe(gruppeDetail.value.gruppe.id)
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Speichern fehlgeschlagen' })
  } finally { gruppeSpeichert.value = false }
}

async function saveGruppeSchloesser() {
  gruppeSpeichert.value = true
  try {
    const { data } = await api.put(
      `/api/schliessanlage/gruppen/${gruppeDetail.value.gruppe.id}/schloesser`,
      { schloss_ids: gruppeSchloesser.value })
    meldeAbgleich(data.abgleich)
    await Promise.all([loadGruppen(), loadAbgleich(),
                       openGruppe(gruppeDetail.value.gruppe.id)])
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Speichern fehlgeschlagen' })
  } finally { gruppeSpeichert.value = false }
}

async function gruppeAbgleichen() {
  const id = gruppeDetail.value.gruppe.id
  gruppeSpeichert.value = true
  try {
    const { data } = await api.post(`/api/schliessanlage/gruppen/${id}/abgleich`)
    meldeAbgleich(data)
    await Promise.all([loadAbgleich(), openGruppe(id)])
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Abgleich fehlgeschlagen' })
  } finally { gruppeSpeichert.value = false }
}

async function gruppeChipHinzufuegen(chipId) {
  if (!chipId) return
  const id = gruppeDetail.value.gruppe.id
  try {
    const { data } = await api.post(`/api/schliessanlage/gruppen/${id}/chips`, { chip_id: chipId })
    meldeAbgleich(data.abgleich)
    await Promise.all([loadGruppen(), loadChips(), loadAbgleich(), openGruppe(id)])
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Zuordnen fehlgeschlagen' })
  } finally { gruppeNeuerChip.value = null }
}

function gruppeChipEntfernen(chipId) {
  const id = gruppeDetail.value.gruppe.id
  $q.dialog({
    title: 'Chip aus der Gruppe nehmen?',
    message: 'Die Türen dieser Gruppe werden dem Chip entzogen. Einzeln erteilte Türen '
      + 'und Türen aus anderen Gruppen bleiben bestehen.',
    cancel: true, ok: { label: 'Herausnehmen', color: 'negative' },
  }).onOk(async () => {
    try {
      const { data } = await api.delete(`/api/schliessanlage/gruppen/${id}/chips/${chipId}`)
      meldeAbgleich(data.abgleich)
      await Promise.all([loadGruppen(), loadAbgleich(), openGruppe(id)])
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Entfernen fehlgeschlagen' })
    }
  })
}

function gruppeAufloesen() {
  const g = gruppeDetail.value.gruppe
  $q.dialog({
    title: `Gruppe „${g.name}“ auflösen?`,
    message: `Alle ${gruppeDetail.value.chip_ids?.length || 0} Chips verlieren die Türen dieser `
      + 'Gruppe. Einzeln erteilte Türen bleiben bestehen.',
    cancel: true, ok: { label: 'Auflösen', color: 'negative' },
  }).onOk(async () => {
    try {
      const { data } = await api.delete(`/api/schliessanlage/gruppen/${g.id}`)
      meldeAbgleich(data)
      gruppeDialog.value = false
      await Promise.all([loadGruppen(), loadChips(), loadAbgleich()])
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Auflösen fehlgeschlagen' })
    }
  })
}

// Zeilen, die es nie ans Schloss geschafft haben: Sie stehen in der Liste, aber die
// Karte fehlt an der Tür – erkennbar an der fehlenden cardId.
const chipNichtAngekommen = computed(() => (chipDetail.value.berechtigungen || [])
  .filter((b) => !b.ttlock_card_id && b.sync_status === 'fehler'))
// Absage statt Störung: Der Service schreibt die Ursache im Klartext vor die rohe
// Cloud-Meldung, damit sie auch an der gespeicherten Zeile lesbar bleibt.
const chipOhneKartenleser = computed(() => chipNichtAngekommen.value
  .filter((b) => (b.sync_fehler || '').startsWith('Das Schloss unterstützt keine Chip-Karten')))

async function chipAbgleichen() {
  const chipId = chipDetail.value.chip.id
  gruppeSpeichert.value = true
  try {
    const { data } = await api.post(`/api/schliessanlage/chips/${chipId}/gruppen-abgleich`)
    meldeAbgleich(data)
    await openChip(chipId)
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Abgleich fehlgeschlagen' })
  } finally { gruppeSpeichert.value = false }
}

function openChipGruppeWahl() {
  chipGruppeWahl.value = null
  chipGruppeDialog.value = true
}

async function chipGruppeGeben() {
  const chipId = chipDetail.value.chip.id
  gruppeSpeichert.value = true
  try {
    const { data } = await api.post(
      `/api/schliessanlage/gruppen/${chipGruppeWahl.value}/chips`, { chip_id: chipId })
    meldeAbgleich(data.abgleich)
    chipGruppeDialog.value = false
    await Promise.all([loadGruppen(), openChip(chipId)])
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Zuordnen fehlgeschlagen' })
  } finally { gruppeSpeichert.value = false }
}

function chipGruppeEntfernen(gruppe) {
  const chipId = chipDetail.value.chip.id
  $q.dialog({
    title: `Gruppe „${gruppe.name}“ entziehen?`,
    message: 'Die Türen dieser Gruppe werden dem Chip entzogen. Einzeln erteilte Türen '
      + 'und Türen aus anderen Gruppen bleiben bestehen.',
    cancel: true, ok: { label: 'Entziehen', color: 'negative' },
  }).onOk(async () => {
    try {
      const { data } = await api.delete(`/api/schliessanlage/gruppen/${gruppe.id}/chips/${chipId}`)
      meldeAbgleich(data.abgleich)
      await Promise.all([loadGruppen(), openChip(chipId)])
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Entziehen fehlgeschlagen' })
    }
  })
}

const chipFormDialog = ref(false)
const chipForm = ref({})
const chipError = ref('')
const mitglieder = ref([])
const mitgliedLabel = (m) => (m
  ? `${m.nachname || ''}, ${m.vorname || ''}`.trim() + (m.mitgliedsnummer ? ` (Nr. ${m.mitgliedsnummer})` : '')
  : '')
async function loadMitglieder() {
  if (mitglieder.value.length) return
  try {
    const { data } = await api.get('/api/schliessanlage/mitglieder')
    mitglieder.value = data
  } catch { mitglieder.value = [] }
}
// Auswahl „Ausgegeben an": Mitglieder zuerst, danach die Benutzerkonten OHNE
// Mitgliedsdatensatz. Wer beides ist, steht nur oben – der Chip hängt dann am
// Mitglied, weil dort Log-Auflösung und Mitglieder-Ansicht hängen (das Backend
// schreibt eine solche Auswahl ohnehin auf das Mitglied um).
//
// Bewusst inklusive der inaktiven Konten: Ein Schlüsselträger ohne App-Konto
// (Platzwart, Hausmeister, Betreuer eines Gastvereins) wird genau so geführt –
// als Konto ohne Zugang. Für den Schlüssel zählt der Name, nicht die Anmeldung.
const inhaberAlle = computed(() => [
  ...mitglieder.value.map(m => ({ typ: 'mitglied', id: m.id, label: mitgliedLabel(m),
    caption: 'Mitglied' })),
  ...users.value.filter(u => !u.mitglied_id).map(u => ({ typ: 'user', id: u.id,
    label: u.username,
    caption: u.active ? 'Benutzer (kein Mitglied)' : 'Benutzer ohne Zugang' })),
])
const inhaberOptionen = ref([])
function filterInhaber(val, update) {
  const n = (val || '').toLowerCase()
  update(() => {
    inhaberOptionen.value = n
      ? inhaberAlle.value.filter(o => o.label.toLowerCase().includes(n))
      : inhaberAlle.value
  })
}
// Chip → Option, damit der Dialog den aktuellen Inhaber vorbelegt anzeigt.
function inhaberAusChip(c) {
  if (c.mitglied_id) {
    return { typ: 'mitglied', id: c.mitglied_id, label: mitgliedName(c), caption: 'Mitglied' }
  }
  if (c.user_id) {
    return { typ: 'user', id: c.user_id, label: c.user_username || ('Benutzer #' + c.user_id),
      caption: 'Benutzer (kein Mitglied)' }
  }
  return null
}
async function ladeInhaberAuswahl() {
  await Promise.all([loadMitglieder(), loadUsers()])
  inhaberOptionen.value = inhaberAlle.value
}
async function openChipCreate() {
  await ladeInhaberAuswahl()
  chipForm.value = { id: null, kartennummer: '', bezeichnung: '', externe_kennung: '',
    inhaber: null, aufbewahrungsort: '', status: 'aktiv' }
  chipError.value = ''; chipFormDialog.value = true
}
async function openChipEdit() {
  await ladeInhaberAuswahl()
  const c = chipDetail.value.chip
  chipForm.value = { id: c.id, kartennummer: c.kartennummer, bezeichnung: c.bezeichnung,
    externe_kennung: c.externe_kennung, inhaber: inhaberAusChip(c),
    aufbewahrungsort: c.aufbewahrungsort, status: c.status, version: c.version }
  chipError.value = ''; chipFormDialog.value = true
}
async function saveChip() {
  if (!chipForm.value.kartennummer) { chipError.value = 'Kartennummer ist erforderlich.'; return }
  saving.value = true; chipError.value = ''
  const inhaber = chipForm.value.inhaber
  const payload = {
    bezeichnung: chipForm.value.bezeichnung || null,
    externe_kennung: chipForm.value.externe_kennung || null,
    mitglied_id: inhaber?.typ === 'mitglied' ? inhaber.id : null,
    user_id: inhaber?.typ === 'user' ? inhaber.id : null,
    aufbewahrungsort: chipForm.value.aufbewahrungsort || null,
    status: chipForm.value.status || 'aktiv',
  }
  try {
    if (chipForm.value.id) {
      await api.put(`/api/schliessanlage/chips/${chipForm.value.id}`, { ...payload, version: chipForm.value.version })
    } else {
      await api.post('/api/schliessanlage/chips', { ...payload, kartennummer: chipForm.value.kartennummer })
    }
    chipFormDialog.value = false; chipDialog.value = false
    chipSichtbarMachen(payload)
    // Sperren/Entsperren schreibt an jeder Tür – die Befunde von eben sind damit
    // erledigt und müssen weg, nicht erst beim nächsten Sync.
    await Promise.all([loadChips(), loadAbgleich()])
  } catch (e) { chipError.value = e.response?.data?.detail || 'Speichern fehlgeschlagen' }
  finally { saving.value = false }
}
function deleteChip() {
  const c = chipDetail.value.chip
  const anzahl = chipDetail.value.berechtigungen?.length || 0
  $q.dialog({
    title: 'Chip löschen',
    message: `Chip „${c.bezeichnung || c.kartennummer}" löschen?`
      + (anzahl ? ` Die Karte wird zuvor von ${anzahl} Schloss/Schlössern entfernt.` : ''),
    cancel: true,
  })
    .onOk(async () => {
      try {
        await api.delete(`/api/schliessanlage/chips/${c.id}`)
        chipDialog.value = false
        await Promise.all([loadChips(), loadAbgleich()])
      } catch (e) { $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Löschen fehlgeschlagen' }) }
    })
}
</script>

<style lang="scss" scoped>
/* Die 180-px-Segmente aus app.scss sind für drei Reiter gedacht; mit vieren passt
   die Pille erst ab ~840 px. Darunter nur so breit wie nötig, am Handy zusätzlich
   kleinere Labels unter dem Icon (Muster wie Teamkasse). */
@media (max-width: 839px) {
  .schl-tabs :deep(.q-tab) {
    min-width: 0;
    padding: 0 12px;
  }
}
@media (max-width: 599px) {
  .schl-tabs :deep(.q-tab) {
    padding: 0 8px;
  }
  .schl-tabs :deep(.q-tab__label) {
    font-size: 11px;
  }
}

/* Karten im Kachel-Stil: mobil volle Breite, ab sm zweispaltig, ab lg dreispaltig */
.schl-karte {
  border-radius: 14px;
}
.schl-karte:hover {
  box-shadow:
    0 0 0 2px $flaeche,
    0 4px 12px rgba(0, 0, 0, 0.12);
  transition: box-shadow 0.15s ease;
}
.schl-icon {
  width: 44px;
  height: 44px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba($flaeche-rgb, 0.08);
  color: $flaeche;
  flex-shrink: 0;
}
.schl-icon--klein {
  width: 38px;
  height: 38px;
}
.schl-icon--aus {
  background: rgba(0, 0, 0, 0.06);
  color: #9e9e9e;
}
.schl-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 10px;
  font-size: 11px;
  white-space: nowrap;
  background: rgba(0, 0, 0, 0.05);
  color: rgba(0, 0, 0, 0.65);
}
.schl-pill--ok {
  background: rgba(33, 186, 69, 0.13);
  color: #1b7c3d;
}
.schl-pill--achtung {
  background: rgba(242, 192, 55, 0.22);
  color: #8a6d00;
}
.schl-pill--warn {
  background: rgba(193, 0, 21, 0.1);
  color: #b3001b;
}
.schl-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
  background: #9e9e9e;
  flex-shrink: 0;
}
.schl-dot--gruen { background: #21ba45; }
.schl-dot--rot { background: #e53935; }
.schl-dot--grau { background: #9e9e9e; }
.schl-stat {
  border: 1px solid rgba(0, 0, 0, 0.1);
  border-radius: 10px;
  padding: 8px 10px;
  height: 100%;
}
.schl-stat__label {
  font-size: 11px;
  color: rgba(0, 0, 0, 0.5);
}
.schl-stat__wert {
  font-weight: 600;
  font-size: 14px;
  display: flex;
  align-items: center;
  gap: 6px;
}
.schl-stat__wert--klein {
  font-size: 12px;
}
/* Verweis unter einem Statuswert (z. B. auf das offene Akku-Ticket) – bewusst leise:
   die Zahl darüber ist die Aussage, der Link nur der kurze Weg dorthin. */
.schl-stat__hinweis {
  display: inline-block;
  margin-top: 2px;
  font-size: .72rem;
  color: $flaeche;
  text-decoration: none;
}
.schl-stat__hinweis:hover { text-decoration: underline; }
.schl-dialog {
  border-radius: 14px;
}
.schl-gruppe {
  color: rgba(0, 0, 0, 0.55);

  .q-icon {
    color: $flaeche;
  }
}
.schl-gruppe__titel {
  font-size: 12px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.8px;
}
.schl-gruppe__anzahl {
  font-size: 11px;
  font-weight: 600;
  background: rgba($flaeche-rgb, 0.1);
  color: $flaeche;
  border-radius: 10px;
  padding: 0 7px;
}
.schl-log-icon {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(0, 0, 0, 0.06);
  color: rgba(0, 0, 0, 0.5);
}
.schl-log-icon--ok {
  background: rgba(33, 186, 69, 0.14);
  color: #1b7c3d;
}
.schl-log-icon--fehler {
  background: rgba(193, 0, 21, 0.1);
  color: #c10015;
}
.schl-dsgvo {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: rgba(0, 0, 0, 0.55);
  background: rgba(0, 0, 0, 0.04);
  border-radius: 8px;
  padding: 4px 10px;
}
/* Zähler unter den Chip-Filtern – liegt wie die Standort-Überschriften direkt
   auf dem Seitengrund, braucht deshalb je Theme einen eigenen Ton. */
.schl-filter-hinweis {
  font-size: 11px;
  color: rgba(0, 0, 0, 0.55);
}

/* ── Auswertung (#161) ──────────────────────────────────────────────────
   Diagramme aus reinem CSS (keine Chart-Bibliothek): Säulen für Verlauf/
   Uhrzeit/Wochentag, liegende Balken für die Ranglisten. Alles sitzt in
   Karten, deren Grundfarbe je Theme wechselt – die Balkenfarbe zieht in den
   Theme-Blöcken weiter unten mit. */
.aus-zahl {
  font-size: 22px;
  font-weight: 700;
  line-height: 1.1;
  color: $flaeche;
}
.aus-medaille__titel {
  font-size: 11px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.6px;
  color: rgba(0, 0, 0, 0.5);
}
.aus-medaille__wert {
  font-size: 17px;
  font-weight: 700;
  color: $flaeche;
  white-space: nowrap;
}
.aus-medaille__spruch {
  font-size: 11px;
  font-style: italic;
  color: rgba(0, 0, 0, 0.45);
  margin-top: 2px;
}
.aus-chart {
  display: flex;
  align-items: flex-end;
  gap: 3px;
  height: 132px;
}
.aus-chart--klein {
  height: 104px;
}
.aus-saeule {
  display: flex;
  flex-direction: column;
  align-items: center;
  flex: 1;
  min-width: 0;
  height: 100%;
}
/* Die Spur ist die volle Höhe – so trifft der Tooltip auch leere Tage. */
.aus-saeule__spur {
  flex: 1;
  width: 100%;
  display: flex;
  align-items: flex-end;
  justify-content: center;
  border-radius: 4px;
  background: rgba(0, 0, 0, 0.04);
}
.aus-saeule__balken {
  width: 100%;
  border-radius: 4px 4px 0 0;
  background: $flaeche;
  transition: height 0.25s ease;
}
.aus-saeule__balken--akzent {
  background: rgba($flaeche-rgb, 0.45);
}
.aus-saeule__balken--leer {
  background: transparent;
}
.aus-saeule__label {
  font-size: 9px;
  color: rgba(0, 0, 0, 0.5);
  margin-top: 4px;
  white-space: nowrap;
}
.aus-rang {
  margin-bottom: 10px;
  font-size: 13px;
}
.aus-rang__platz {
  width: 18px;
  font-size: 11px;
  font-weight: 700;
  color: rgba(0, 0, 0, 0.4);
  flex-shrink: 0;
}
.aus-rang__anteil {
  width: 44px;
  text-align: right;
  font-size: 11px;
  color: rgba(0, 0, 0, 0.5);
}
.aus-rang__spur {
  height: 8px;
  border-radius: 4px;
  background: rgba(0, 0, 0, 0.05);
  margin-top: 3px;
  overflow: hidden;
}
.aus-rang__balken {
  height: 100%;
  border-radius: 4px;
  background: $flaeche;
  transition: width 0.25s ease;
}
/* Hinweis auf ein externes Schloss: erklärt, warum hier Gateway/Akku/Anlernen
   fehlen. Neutral getönt wie der DSGVO-Hinweis – es ist keine Warnung. */
.schl-extern-hinweis {
  font-size: 12px;
  color: rgba(0, 0, 0, 0.6);
  background: rgba(0, 0, 0, 0.04);
}
.schl-neu-btn {
  min-width: 220px;
}
@media (max-width: 599px) {
  .schl-neu-btn {
    width: 100%;
  }
}
</style>

<style lang="scss">
/* Dark-Mode-Varianten: body-Klasse liegt außerhalb des Komponenten-Scopes */
body.body--dark {
  .schl-icon {
    background: rgba($vtb-blau-hell, 0.16);
    color: $vtb-blau-hell;
  }
  .schl-icon--aus {
    background: rgba(255, 255, 255, 0.08);
    color: #8093b5;
  }
  .schl-pill {
    background: rgba(255, 255, 255, 0.08);
    color: #c6d2e8;
  }
  .schl-pill--ok {
    background: rgba(33, 186, 69, 0.18);
    color: #a5d6a7;
  }
  .schl-pill--achtung {
    background: rgba(242, 192, 55, 0.16);
    color: #ffd54f;
  }
  .schl-pill--warn {
    background: rgba(229, 57, 53, 0.16);
    color: #ef9a9a;
  }
  .schl-stat {
    border-color: $vtb-navy-linie;
  }
  .schl-stat__label {
    color: #9fb0cc;
  }
  .schl-stat__hinweis {
    color: $akzent;
  }
  .schl-karte:hover {
    box-shadow: none;
    border-color: $akzent;
  }
  .schl-gruppe {
    color: #9fb0cc;

    .q-icon {
      color: $vtb-blau-hell;
    }
  }
  .schl-gruppe__anzahl {
    background: rgba($vtb-blau-hell, 0.18);
    color: $vtb-blau-hell;
  }
  .schl-log-icon {
    background: rgba(255, 255, 255, 0.08);
    color: #9fb0cc;
  }
  .schl-log-icon--ok {
    background: rgba(33, 186, 69, 0.18);
    color: #a5d6a7;
  }
  .schl-log-icon--fehler {
    background: rgba(229, 57, 53, 0.16);
    color: #ef9a9a;
  }
  .schl-dsgvo,
  .schl-extern-hinweis {
    background: rgba(255, 255, 255, 0.06);
    color: #9fb0cc;
  }
  .schl-filter-hinweis {
    color: #9fb0cc;
  }
  /* Auswertung: Navy-Karten → helles Blau für die Balken, gedimmte Spuren. */
  .aus-zahl,
  .aus-medaille__wert {
    color: $vtb-blau-hell;
  }
  .aus-medaille__titel {
    color: #9fb0cc;
  }
  .aus-medaille__spruch {
    color: #8093b5;
  }
  .aus-saeule__spur,
  .aus-rang__spur {
    background: rgba(255, 255, 255, 0.07);
  }
  .aus-saeule__balken,
  .aus-rang__balken {
    background: $vtb-blau-hell;
  }
  .aus-saeule__balken--akzent {
    background: rgba($vtb-blau-hell, 0.5);
  }
  .aus-saeule__balken--leer {
    background: transparent;
  }
  .aus-saeule__label,
  .aus-rang__platz,
  .aus-rang__anteil {
    color: #8093b5;
  }
}

/* Theme „VTB": Karten/Dialoge sind Wappenblau (app.scss) — die für weiße
   Karten gedachten Grau-/Tint-Töne dort aufhellen (wie im Dark Mode). Die
   Pills im Seitenkopf liegen dagegen direkt auf dem gelben Grund und behalten
   kräftige dunkle Farben. Das Theme „Hell" braucht nichts davon: die
   scoped-Grundstile oben sind für weiße Karten gemacht. */
body.vtb-theme--vtb {
  /* Elemente, die immer auf blauen Flächen sitzen (Karten & Dialoge) */
  .schl-icon {
    background: rgba(255, 255, 255, 0.12);
    color: $akzent;
  }
  .schl-icon--aus {
    background: rgba(255, 255, 255, 0.08);
    color: #9fb0cc;
  }
  .schl-stat {
    border-color: rgba(255, 255, 255, 0.3);
  }
  .schl-stat__label {
    color: rgba(255, 255, 255, 0.65);
  }
  .schl-stat__hinweis {
    color: $akzent;
  }
  /* Gesamt-Log-Tab liegt direkt auf Gelb: kräftige dunkle Töne wie die Pills.
     Die hellen Varianten gelten weiter unten nur auf blauen Karten/Dialogen. */
  .schl-log-icon {
    background: rgba($flaeche-rgb, 0.1);
    color: $flaeche;
  }
  .schl-log-icon--ok {
    background: rgba(33, 186, 69, 0.22);
    color: #14652f;
  }
  .schl-log-icon--fehler {
    background: rgba(193, 0, 21, 0.14);
    color: #a30017;
  }
  .schl-dsgvo {
    background: rgba($flaeche-rgb, 0.08);
    color: rgba($flaeche-rgb, 0.85);
  }
  .schl-filter-hinweis {
    color: rgba($flaeche-rgb, 0.8);
  }
  /* Auswertung: die Karten sind hier Wappenblau – Balken deshalb in Vereinsgelb,
     Blau auf Blau wäre unsichtbar. */
  .q-card .aus-zahl,
  .q-card .aus-medaille__wert {
    color: $akzent;
  }
  .q-card .aus-medaille__titel {
    color: rgba(255, 255, 255, 0.65);
  }
  .q-card .aus-medaille__spruch {
    color: #c6d2e8;
  }
  .q-card .aus-saeule__spur,
  .q-card .aus-rang__spur {
    background: rgba(255, 255, 255, 0.12);
  }
  .q-card .aus-saeule__balken,
  .q-card .aus-rang__balken {
    background: $akzent;
  }
  .q-card .aus-saeule__balken--akzent {
    background: rgba($akzent-rgb, 0.5);
  }
  .q-card .aus-saeule__balken--leer {
    background: transparent;
  }
  .q-card .aus-saeule__label,
  .q-card .aus-rang__platz,
  .q-card .aus-rang__anteil {
    color: rgba(255, 255, 255, 0.6);
  }
  .q-card .schl-log-icon,
  .q-dialog .schl-log-icon {
    background: rgba(255, 255, 255, 0.1);
    color: #c6d2e8;
  }
  .q-card .schl-log-icon--ok,
  .q-dialog .schl-log-icon--ok {
    background: rgba(33, 186, 69, 0.25);
    color: #a5d6a7;
  }
  .q-card .schl-log-icon--fehler,
  .q-dialog .schl-log-icon--fehler {
    background: rgba(229, 57, 53, 0.25);
    color: #ef9a9a;
  }
  .q-card .schl-dsgvo,
  .q-dialog .schl-dsgvo,
  .q-card .schl-extern-hinweis,
  .q-dialog .schl-extern-hinweis {
    background: rgba(255, 255, 255, 0.08);
    color: #c6d2e8;
  }
  /* Hover-Ring in Gelb — Blau auf Blau wäre unsichtbar */
  .schl-karte:hover {
    box-shadow:
      0 0 0 2px $akzent,
      0 4px 12px rgba(0, 0, 0, 0.25);
  }

  /* Standort-Überschriften liegen auf Gelb → Wappenblau */
  .schl-gruppe {
    color: rgba($flaeche-rgb, 0.8);
  }

  /* Pills im Seitenkopf (auf Gelb): Grundton blau, Statusfarben kräftig.
     Die Varianten stehen NACH dem Grundton, damit sie ihn überstimmen. */
  .schl-pill {
    background: rgba($flaeche-rgb, 0.1);
    color: $flaeche;
  }
  .schl-pill--ok {
    background: rgba(33, 186, 69, 0.18);
    color: #14652f;
  }
  .schl-pill--achtung {
    background: rgba(242, 192, 55, 0.35);
    color: #6d5600;
  }
  .schl-pill--warn {
    background: rgba(193, 0, 21, 0.12);
    color: #a30017;
  }

  /* Pills auf blauen Karten/Dialogen: helle Töne wie im Dark Mode */
  .q-card .schl-pill,
  .q-dialog .schl-pill {
    background: rgba(255, 255, 255, 0.12);
    color: #dbe4f2;
  }
  .q-card .schl-pill--ok,
  .q-dialog .schl-pill--ok {
    background: rgba(33, 186, 69, 0.28);
    color: #a5d6a7;
  }
  .q-card .schl-pill--achtung,
  .q-dialog .schl-pill--achtung {
    background: rgba(242, 192, 55, 0.24);
    color: #ffd54f;
  }
  .q-card .schl-pill--warn,
  .q-dialog .schl-pill--warn {
    background: rgba(229, 57, 53, 0.28);
    color: #ef9a9a;
  }
}

/* Vollbild-Dialoge (Handy) ohne Eckenrundung */
.q-dialog__inner--maximized .schl-dialog {
  border-radius: 0;
}
</style>
