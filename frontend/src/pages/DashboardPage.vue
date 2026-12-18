<template>
  <q-page padding>
    <!-- Saison-Deko (#223): Schnee bzw. Goldfunken im oberen Bildschirmdrittel -->
    <SaisonHimmel
      v-if="saisonInfo"
      class="vtb-saison-seiten-himmel"
      :art="saisonInfo.partikel"
      :feuerwerk="saisonInfo.feuerwerk"
      :grund="saisonGrund"
    />
    <div class="text-h6 q-mb-lg dashboard-gruss">Willkommen, {{ auth.user?.display_name || auth.user?.username }}!</div>

    <!-- Nächste Termine (die nächsten Termine der eigenen Teams als Cards) -->
    <div v-if="naechsteTermine.length" class="q-mb-lg">
      <div class="row items-center q-mb-sm">
        <div class="text-subtitle1 text-weight-bold">Nächste Termine</div>
        <q-space />
        <q-btn flat dense no-caps color="primary" label="Alle anzeigen"
          @click="router.push({ name: 'termine' })" />
      </div>
      <div class="row q-col-gutter-md">
        <div v-for="t in naechsteTermine" :key="t.id" class="col-12 col-md-6">
          <TerminCard :termin="t" kompakt :darf-verwalten="darfTerminVerwalten(t)"
            @reload="ladeNaechsteTermine" @oeffnen="router.push({ name: 'termine' })"
            @bearbeiten="openEdit" @absagen="setStatus($event, 'absagen')"
            @reaktivieren="setStatus($event, 'reaktivieren')" @loeschen="confirmDelete" />
        </div>
      </div>
    </div>

    <!-- Termin bearbeiten (Verwalter, direkt vom Dashboard) -->
    <TerminFormDialog v-model="editOpen" :termin="editTermin" @saved="ladeNaechsteTermine" />

    <div class="row q-col-gutter-md">
      <div v-if="auth.hasPermission('personen.read')" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="personen" icon="people" title="Personen" caption="Personen verwalten" />
      </div>

      <div
        v-if="auth.hasPermission('personen.freischalten') || auth.hasPermission('personen.permissions')"
        class="col-6 col-sm-4 col-md-3"
      >
        <SettingsTile to="zugaenge" icon="how_to_reg" title="Zugänge" caption="Mitglieder freischalten" />
      </div>

      <div v-if="hatMannschaftenZugriff || auth.hasPermission('mannschaften.read')" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="mannschaften" icon="sports_soccer" title="Mannschaften" caption="Teams & Kader verwalten" />
      </div>

      <div v-if="hatTermineZugriff || auth.hasPermission('termine.verwalten')" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="termine" icon="event" title="Termine" caption="Training & Spiele"
          :badge="aufgaben.anzahl('termine')" />
      </div>

      <div v-if="zeigePlatzbelegung" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="platzbelegung" icon="grass" title="Platzbelegung" caption="Wer wann auf welchem Platz" />
      </div>

      <div v-if="hatKassenZugriff || auth.hasPermission('kassen.verwalten')" class="col-6 col-sm-4 col-md-3">
        <SettingsTile :to="kassenZiel" icon="account_balance_wallet" title="Kassenbuch" caption="Buchungen & Berichte" />
      </div>

      <div v-if="auth.hasPermission('schliessanlage.read')" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="schliessanlage" icon="lock" title="Schließanlage" caption="Zutritt & Schlösser" />
      </div>

      <div v-if="hatTresorZugriff || auth.hasPermission('tresor.verwalten')" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="tresor" icon="vpn_key" title="Passwörter/Kontakte" caption="Vereins-Tresor" />
      </div>
      <div v-if="hatTeamkasseZugriff" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="teamkasse" icon="sports_bar" title="Teamkasse" caption="Mannschafts-Strichliste" />
      </div>

      <div class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="tickets" icon="confirmation_number" title="Tickets" caption="Anfragen & Aufgaben"
          :badge="aufgaben.anzahl('tickets')" />
      </div>

      <div v-if="hatUebungsleiterZugriff" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="uebungsleiter" icon="sports" title="Übungsleiter" caption="Stunden & Vergütung"
          :badge="aufgaben.anzahl('uebungsleiter')" />
      </div>

      <div v-if="hatRechnungenZugriff" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="rechnungen" icon="receipt_long" title="Rechnungen" caption="Einreichen & freigeben"
          :badge="aufgaben.anzahl('rechnungen')" />
      </div>

      <div v-if="auth.hasPermission('berichte.read')" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="berichte" icon="insights" title="Berichte" caption="Statistik & Kennzahlen" />
      </div>

      <div v-if="auth.hasPermission('abteilungen.read')" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="abteilungen" icon="account_tree" title="Abteilungen" caption="Abteilungen verwalten" />
      </div>

      <div v-if="zeigeEinstellungen" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="einstellungen" icon="tune" title="Einstellungen" caption="Funktionen, Abteilungen, Rechte" />
      </div>

      <div v-if="zeigeSonstiges" class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="sonstiges" icon="more_horiz" title="Sonstiges" caption="Import, Bereinigen, Fibu, Protokoll"
          :badge="aufgaben.anzahl('sonstiges')" />
      </div>

      <!-- Für jeden sichtbar, aber bewusst als letzte Kachel: Wer die App täglich
           nutzt, soll seine Fachbereiche oben behalten. -->
      <div class="col-6 col-sm-4 col-md-3">
        <SettingsTile to="hilfe" icon="help_outline" title="Erste Schritte" caption="Kurzanleitung zur App" />
      </div>
    </div>
  </q-page>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { useQuasar } from 'quasar'
import { useRouter } from 'vue-router'
import { useAuthStore } from 'src/stores/auth'
import { useAufgabenStore } from 'src/stores/aufgaben'
import { api } from 'src/boot/axios'
import SettingsTile from 'src/components/SettingsTile.vue'
import TerminCard from 'components/TerminCard.vue'
import TerminFormDialog from 'components/TerminFormDialog.vue'
import SaisonHimmel from 'src/components/SaisonHimmel.vue'
import { saisonInfo } from 'src/composables/useSaison'
import { aktivesTheme } from 'src/composables/useTheme'
import { useTerminAktionen } from 'src/composables/useTermine'

// Untergrund für die Partikelfarbe: auf Weiß (Theme „Hell") schneit es
// eisblau, auf dem VTB-Gelb funkelt es weiß statt golden.
const saisonGrund = computed(
  () => ({ hell: 'hell', vtb: 'gelb', dunkel: 'dunkel' })[aktivesTheme.value] || 'dunkel',
)

const auth = useAuthStore()
const router = useRouter()
const $q = useQuasar()
// Geladen wird zentral im MainLayout (auch bei jedem Refresh) – hier nur gelesen.
const aufgaben = useAufgabenStore()

const hatKassenZugriff = ref(false)
const hatTresorZugriff = ref(false)
const hatTermineZugriff = ref(false)
const hatMannschaftenZugriff = ref(false)
const hatTeamkasseZugriff = ref(false)
const geladeneTermine = ref([])

// Am Desktop stehen die Cards zu zweit nebeneinander (col-md-6) – vier füllen
// also genau zwei Zeilen. Am Handy steht jede allein, drei sind dort die Grenze,
// ab der die Kacheln darunter aus dem Blick rutschen (#159). Als computed, damit
// ein Dreh des Geräts nicht nachladen muss.
const naechsteTermine = computed(() =>
  geladeneTermine.value.slice(0, $q.screen.lt.md ? 3 : 4),
)

const kassenZiel = computed(() =>
  auth.hasPermission('kassen.verwalten') ? 'kassenverwaltung' : 'kassenbuch',
)

const hatUebungsleiterZugriff = computed(() =>
  auth.hasPermission('ulstunden.erfassen') ||
  auth.hasPermission('ulstunden.erfassen_fremd') ||
  auth.hasPermission('ulstunden.bestaetigen') ||
  auth.hasPermission('ulstunden.verwalten'),
)

// Rein permission-gesteuert – keine ACL-Probe nötig (vgl. MainLayout).
const hatRechnungenZugriff = computed(() =>
  auth.hasPermission('rechnungen.einreichen') ||
  auth.hasPermission('rechnungen.freigeben') ||
  auth.hasPermission('rechnungen.verwalten'),
)

// Rein permission-gesteuert – keine ACL-Probe nötig. Die beiden Verwalten-Rechte
// schließen das Leserecht ein (backend/api/spielstaetten.py::_require_belegung),
// deshalb stehen sie hier ebenso wie im Nav-Punkt.
const zeigePlatzbelegung = computed(() =>
  auth.hasPermission('spielstaetten.belegung') ||
  auth.hasPermission('spielstaetten.verwalten') ||
  auth.hasPermission('termine.verwalten'),
)

const zeigeEinstellungen = computed(() =>
  auth.user?.role === 'admin' ||
  auth.hasPermission('funktionen.verwalten') ||
  auth.hasPermission('abteilungen.read') ||
  auth.hasPermission('personen.permissions'),
)
const zeigeSonstiges = computed(() =>
  auth.user?.role === 'admin' ||
  auth.hasPermission('system.config') ||
  auth.hasPermission('spielstaetten.verwalten') ||
  auth.hasPermission('fibu.export') ||
  auth.hasPermission('system.protokoll'),
)

onMounted(async () => {
  try {
    const { data } = await api.get('/api/kassen/')
    hatKassenZugriff.value = data.length > 0
  } catch { /* ignorieren */ }
  try {
    const { data } = await api.get('/api/tresor')
    hatTresorZugriff.value = data.length > 0
  } catch { /* ignorieren */ }
  try {
    const { data } = await api.get('/api/termine/mannschaften')
    hatTermineZugriff.value = data.length > 0
  } catch { /* ignorieren */ }
  try {
    // Kader-ÜL/Betreuer ohne globales mannschaften.read sehen den Bereich scoped (#121)
    const { data } = await api.get('/api/mannschaften')
    hatMannschaftenZugriff.value = data.length > 0
  } catch { /* ignorieren */ }
  try {
    const { data } = await api.get('/api/clubdeckel/teams')
    hatTeamkasseZugriff.value = data.length > 0
  } catch { /* ignorieren */ }
  await ladeNaechsteTermine()
})

async function ladeNaechsteTermine() {
  try {
    const von = new Date().toISOString().slice(0, 10)
    const { data } = await api.get('/api/termine/meine', { params: { von } })
    geladeneTermine.value = data.slice(0, 4)
  } catch { /* ignorieren */ }
}

// Verwalter editieren direkt vom Dashboard (zugriff kommt je Termin aus /meine)
function darfTerminVerwalten(t) {
  return auth.hasPermission('termine.verwalten') || t.zugriff === 'verwalten'
}

const editOpen = ref(false)
const editTermin = ref(null)
function openEdit(t) {
  editTermin.value = t
  editOpen.value = true
}
const { setStatus, confirmDelete } = useTerminAktionen(ladeNaechsteTermine)
</script>
