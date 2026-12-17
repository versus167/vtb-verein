<template>
  <q-page class="q-pa-md">
    <div class="row items-center q-mb-md">
      <div class="text-h5">Mannschaften</div>
      <q-space />
      <q-btn v-if="auth.hasPermission('mannschaften.write')" color="primary" unelevated
        icon="add" label="Neue Mannschaft" :round="$q.screen.lt.sm" @click="openCreate" />
    </div>

    <!-- Filter -->
    <div class="row q-col-gutter-sm q-mb-md items-center">
      <div class="col-12 col-sm-5">
        <q-select v-model="filterAbteilung" :options="abteilungFilterOptions" emit-value map-options
          dense outlined clearable label="Abteilung filtern" />
      </div>
      <div class="col-12 col-sm-5">
        <q-input v-model="search" dense outlined clearable placeholder="Team suchen…">
          <template #prepend><q-icon name="search" /></template>
        </q-input>
      </div>
      <div class="col text-caption text-grey-7">
        {{ gefilterte.length }} Team(s) · {{ kaderGesamt }} im Kader
      </div>
    </div>

    <q-inner-loading :showing="loading" />
    <div v-if="!loading && gefilterte.length === 0" class="text-grey text-center q-py-xl">
      Keine Mannschaften gefunden.
    </div>

    <!-- Gruppiert nach Abteilung, Teams als aufklappbare Liste -->
    <div v-for="g in gruppen" :key="g.abteilung" class="q-mb-md">
      <div class="row items-center q-mb-xs">
        <q-icon name="account_tree" color="purple" size="20px" class="q-mr-xs" />
        <div class="text-subtitle1 text-weight-medium">{{ g.abteilung }}</div>
        <q-chip dense size="sm" color="primary" text-color="white" class="q-ml-sm">{{ g.teams.length }}</q-chip>
      </div>
      <q-list bordered separator class="rounded-borders">
        <q-expansion-item v-for="m in g.teams" :key="m.id" icon="groups" @show="loadKader(m)">
          <template #header>
            <q-item-section>
              <q-item-label>{{ m.name }}</q-item-label>
              <q-item-label caption v-if="m.saison || m.beschreibung">
                <span v-if="m.saison">Saison {{ m.saison }}</span>
                <span v-if="m.beschreibung"> · {{ m.beschreibung }}</span>
              </q-item-label>
            </q-item-section>
            <q-item-section side>
              <div class="row items-center q-gutter-xs no-wrap">
                <q-chip dense size="sm" color="cyan-8" text-color="white" icon="groups">{{ m.mitglieder_count }}</q-chip>
                <q-btn v-if="m.darf_bearbeiten" flat dense round icon="edit"
                  color="primary" size="sm" @click.stop="openEdit(m)"><q-tooltip>Bearbeiten</q-tooltip></q-btn>
                <q-btn v-if="m.darf_loeschen" flat dense round icon="delete"
                  color="negative" size="sm" @click.stop="confirmDelete(m)"><q-tooltip>Löschen</q-tooltip></q-btn>
              </div>
            </q-item-section>
          </template>

          <q-card>
            <q-card-section class="q-pt-sm">
              <q-inner-loading :showing="kaderLoadingId === m.id" />
              <q-btn v-if="m.darf_kader_verwalten" flat icon="group_add"
                label="Mitglieder hinzufügen" color="primary" size="sm" class="q-mb-sm" @click="openPicker(m)" />
              <div v-if="kaderLoadingId !== m.id && (kaderByTeam[m.id]?.length ?? 0) === 0"
                class="text-grey text-center q-py-sm">Noch keine Mitglieder im Kader.</div>
              <q-list dense separator>
                <template v-for="z in (kaderByTeam[m.id] ?? [])" :key="z.id">
                  <q-item>
                    <q-item-section>
                      <q-item-label>
                        {{ z.mitglied_nachname }}, {{ z.mitglied_vorname }}
                        <span v-if="z.spitzname" class="text-grey-7">„{{ z.spitzname }}"</span>
                      </q-item-label>
                      <q-item-label caption>
                        <q-chip dense size="xs" :color="rolleColor(z.rolle)" text-color="white">{{ rolleLabel(z.rolle) }}</q-chip>
                        <span class="q-ml-xs">{{ z.von }} – {{ z.bis ?? 'heute' }}</span>
                      </q-item-label>
                    </q-item-section>
                    <q-item-section side v-if="m.darf_kader_verwalten">
                      <div class="row q-gutter-xs">
                        <q-btn flat dense round icon="edit" color="primary" size="sm" @click="openEditKader(m, z)" />
                        <q-btn flat dense round icon="delete" color="negative" size="sm" @click="removeKader(m, z)" />
                      </div>
                    </q-item-section>
                  </q-item>
                  <!-- Inline-Bearbeitung von Rolle/Zeitraum direkt unter dem Spieler -->
                  <div v-if="editingKaderId === z.id && kaderFormTeamId === m.id"
                    class="q-px-md q-pb-sm q-gutter-sm">
                    <q-select v-model="kaderForm.rolle" :options="rolleOptionen" option-value="value" option-label="label"
                      emit-value map-options label="Rolle *" outlined dense />
                    <q-input v-model="kaderForm.spitzname" label="Spitzname" outlined dense
                      maxlength="40" counter clearable
                      hint="Nur in dieser Mannschaft — Teamkasse, Kader und Zusagen zeigen ihn statt des Namens" />
                    <div class="row q-gutter-sm">
                      <q-input v-model="kaderForm.von" label="Von *" outlined dense type="date" class="col" />
                      <q-input v-model="kaderForm.bis" label="Bis" outlined dense type="date" class="col" />
                    </div>
                    <div class="row q-gutter-sm">
                      <q-btn flat label="Abbrechen" @click="kaderFormTeamId = null" />
                      <q-btn unelevated label="Speichern"
                        color="primary" :loading="kaderSaving" @click="saveKader(m)" />
                    </div>
                  </div>
                </template>
              </q-list>
            </q-card-section>
          </q-card>
        </q-expansion-item>
      </q-list>
    </div>

    <!-- Mannschaft anlegen/bearbeiten -->
    <q-dialog v-model="formOpen" persistent :position="$q.screen.lt.sm ? 'bottom' : 'standard'">
      <q-card :style="$q.screen.lt.sm ? 'width:100%;border-radius:16px 16px 0 0' : 'min-width:420px'">
        <q-card-section class="text-h6">{{ form.id ? 'Mannschaft bearbeiten' : 'Neue Mannschaft' }}</q-card-section>
        <q-card-section class="q-gutter-sm q-pt-none">
          <q-select v-model="form.abteilung_id" :options="schreibAbteilungen" option-value="id" option-label="name"
            emit-value map-options label="Abteilung *" outlined dense />
          <q-input v-model="form.name" label="Name *" outlined dense />
          <q-input v-model="form.saison" label="Saison (z.B. 2026/27)" outlined dense />
          <q-input v-model="form.beschreibung" label="Beschreibung" outlined dense type="textarea" autogrow />

          <!-- DFBnet-Zuordnung (#95): Grundlage des Spielplan-Imports. Der Name
               allein reicht nicht – „VTB Chemnitz 2" gibt es bei Herren wie bei
               den E-Junioren, erst mit der Mannschaftsart wird es eindeutig. -->
          <q-expansion-item dense-toggle icon="sports_soccer" label="DFBnet-Zuordnung"
            :caption="form.dfbnet_name || 'nicht zugeordnet'" class="q-mt-sm">
            <div class="q-gutter-sm q-pt-sm">
              <q-input v-model="form.dfbnet_name" label="Teamname im DFBnet" outlined dense
                :hint="dfbnetHint" />
              <q-input v-model="form.dfbnet_mannschaftsart" label="Mannschaftsart" outlined dense
                hint="z. B. Herren, A-Junioren, Herren Ü35" />
              <q-select v-model="form.dfbnet_aliasse" label="Weitere Namen (Spielgemeinschaften)"
                outlined dense multiple use-input use-chips new-value-mode="add-unique"
                hide-dropdown-icon :options="[]"
                hint="Namen, unter denen das Team sonst noch antritt – Eingabe mit Enter" />
            </div>
          </q-expansion-item>
          <div v-if="formError" class="text-negative text-caption">{{ formError }}</div>
        </q-card-section>
        <q-card-actions align="right">
          <q-btn flat label="Abbrechen" v-close-popup />
          <q-btn unelevated color="primary" :label="form.id ? 'Speichern' : 'Anlegen'"
            :loading="saving" @click="save" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <!-- Mitglieder zum Kader hinzufügen (Picker) -->
    <q-dialog v-model="pickerOpen" :maximized="$q.screen.lt.md">
      <q-card style="width: 800px; max-width: 95vw">
        <q-card-section class="row items-center q-pb-none">
          <div class="text-h6">Mitglieder hinzufügen</div>
          <div v-if="pickerTeam" class="text-caption text-grey q-ml-sm">
            {{ pickerTeam.name }} · {{ pickerTeam.abteilung_name }}
          </div>
          <q-space />
          <q-btn icon="close" flat round dense v-close-popup />
        </q-card-section>

        <q-card-section class="row q-col-gutter-sm items-center q-pb-none">
          <div class="col-12 col-sm-4">
            <q-select v-model="pickerRolle" :options="rolleOptionen" option-value="value" option-label="label"
              emit-value map-options label="Rolle (für alle)" outlined dense />
          </div>
          <div class="col-6 col-sm-4">
            <q-input v-model="pickerVon" label="Von (für alle) *" outlined dense type="date" />
          </div>
          <div class="col-6 col-sm-4">
            <q-toggle v-model="nurOhneTeam" label="Nur ohne Mannschaft" dense />
          </div>
        </q-card-section>

        <q-card-section>
          <q-table
            :rows="pickerRows" :columns="kandidatenColumns" row-key="id"
            selection="multiple" v-model:selected="pickerSelected"
            :filter="pickerFilter" :loading="pickerLoading"
            dense flat :rows-per-page-options="[0]" :pagination="{ rowsPerPage: 0 }"
            virtual-scroll style="max-height: 55vh">
            <template #top-left>
              <div class="text-caption text-grey-7">{{ pickerSelected.length }} ausgewählt · {{ pickerRows.length }} Kandidaten</div>
            </template>
            <template #top-right>
              <q-input v-model="pickerFilter" dense outlined clearable placeholder="Name suchen…">
                <template #prepend><q-icon name="search" /></template>
              </q-input>
            </template>
            <template #body-cell-teams="props">
              <q-td :props="props">
                <q-chip v-for="t in props.row.teams" :key="t" dense size="xs" color="cyan-8" text-color="white">{{ t }}</q-chip>
                <span v-if="!props.row.teams.length" class="text-grey-5">–</span>
              </q-td>
            </template>
          </q-table>
        </q-card-section>

        <q-card-actions align="right">
          <q-btn flat label="Abbrechen" v-close-popup />
          <q-btn unelevated color="primary" :label="`${pickerSelected.length} hinzufügen`"
            :disable="pickerSelected.length === 0" :loading="pickerSaving" @click="savePicker" />
        </q-card-actions>
      </q-card>
    </q-dialog>

  </q-page>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { usePageRefresh } from 'src/composables/useRefresh'
import { vereinName } from 'src/composables/useAppInfo'
import { useQuasar } from 'quasar'
import { api } from 'src/boot/axios'
import { useAuthStore } from 'src/stores/auth'

const $q = useQuasar()
const auth = useAuthStore()

const mannschaften = ref([])
// Abteilungen, in denen Teams angelegt/bearbeitet werden dürfen (Formular-Auswahl).
const schreibAbteilungen = ref([])

// ── Filter & Gruppierung ───────────────────────────────────
const filterAbteilung = ref(null)
const search = ref('')

// Beispiel im Hinweis mit dem eigenen Vereinsnamen — „Exakt wie im Spielplan"
// versteht man erst am Beispiel, und ein fremder Verein hilft dabei nicht.
const dfbnetHint = computed(() => vereinName.value
  ? `Exakt wie im Spielplan, z. B. „${vereinName.value} 2“`
  : 'Exakt wie im Spielplan geschrieben')

// Aus den sichtbaren Teams abgeleitet: So bietet der Filter keine Abteilung an,
// zu der es hier nichts zu sehen gibt – und braucht kein abteilungen.read (#124).
const abteilungFilterOptions = computed(() => {
  const namen = new Map()
  for (const m of mannschaften.value) {
    if (m.abteilung_id != null) namen.set(m.abteilung_id, m.abteilung_name)
  }
  return [...namen].map(([value, label]) => ({ value, label }))
    .sort((a, b) => (a.label ?? '').localeCompare(b.label ?? ''))
})

const gefilterte = computed(() => {
  let list = mannschaften.value
  if (filterAbteilung.value) list = list.filter(m => m.abteilung_id === filterAbteilung.value)
  if (search.value) {
    const q = search.value.toLowerCase()
    list = list.filter(m => (m.name ?? '').toLowerCase().includes(q))
  }
  return list
})

const kaderGesamt = computed(() =>
  gefilterte.value.reduce((s, m) => s + (m.mitglieder_count || 0), 0))

const gruppen = computed(() => {
  const byAbt = {}
  for (const m of gefilterte.value) {
    const key = m.abteilung_name || '(ohne Abteilung)'
    ;(byAbt[key] ??= []).push(m)
  }
  return Object.keys(byAbt).sort().map(abteilung => ({ abteilung, teams: byAbt[abteilung] }))
})
const loading = ref(false)

const rolleOptionen = [
  { label: 'Spieler', value: 'spieler' },
  { label: 'Übungsleiter', value: 'uebungsleiter' },
  { label: 'Betreuer', value: 'betreuer' },
]
function rolleLabel(r) { return rolleOptionen.find(o => o.value === r)?.label ?? r }
function rolleColor(r) {
  return { spieler: 'blue', uebungsleiter: 'indigo', betreuer: 'teal' }[r] ?? 'grey'
}

async function load() {
  loading.value = true
  try {
    const [msRes, abRes] = await Promise.allSettled([
      api.get('/api/mannschaften'),
      auth.hasPermission('mannschaften.write')
        ? api.get('/api/mannschaften/abteilungen') : Promise.resolve({ data: [] }),
    ])
    if (msRes.status === 'fulfilled') {
      mannschaften.value = msRes.value.data
    } else {
      $q.notify({ type: 'negative', message: 'Fehler beim Laden' })
    }
    // Nur fürs Formular – ein Fehler hier darf die Teamliste nicht leeren (#124).
    schreibAbteilungen.value = abRes.status === 'fulfilled' ? abRes.value.data : []
  } finally {
    loading.value = false
  }
}
usePageRefresh(load)
onMounted(load)

// ── Mannschaft anlegen/bearbeiten ──────────────────────────
const formOpen = ref(false)
const saving = ref(false)
const formError = ref('')
const form = ref({ id: null, abteilung_id: null, name: '', saison: '', beschreibung: '',
                   dfbnet_name: '', dfbnet_mannschaftsart: '', dfbnet_aliasse: [], version: null })

function openCreate() {
  // Wer nur eine Abteilung pflegt, muss sie nicht erst auswählen.
  const nurEine = schreibAbteilungen.value.length === 1 ? schreibAbteilungen.value[0].id : null
  form.value = { id: null, abteilung_id: nurEine, name: '', saison: '', beschreibung: '',
                 dfbnet_name: '', dfbnet_mannschaftsart: '', dfbnet_aliasse: [], version: null }
  formError.value = ''
  formOpen.value = true
}
function openEdit(m) {
  form.value = { id: m.id, abteilung_id: m.abteilung_id, name: m.name, saison: m.saison ?? '',
                 beschreibung: m.beschreibung ?? '',
                 dfbnet_name: m.dfbnet_name ?? '',
                 dfbnet_mannschaftsart: m.dfbnet_mannschaftsart ?? '',
                 dfbnet_aliasse: [...(m.dfbnet_aliasse ?? [])], version: m.version }
  formError.value = ''
  formOpen.value = true
}
async function save() {
  if (!form.value.abteilung_id || !form.value.name.trim()) {
    formError.value = 'Abteilung und Name sind erforderlich.'
    return
  }
  saving.value = true
  formError.value = ''
  try {
    const payload = {
      abteilung_id: form.value.abteilung_id, name: form.value.name.trim(),
      saison: form.value.saison || null, beschreibung: form.value.beschreibung || null,
      dfbnet_name: form.value.dfbnet_name || null,
      dfbnet_mannschaftsart: form.value.dfbnet_mannschaftsart || null,
      dfbnet_aliasse: form.value.dfbnet_aliasse ?? [],
    }
    if (form.value.id) {
      await api.put(`/api/mannschaften/${form.value.id}`, { ...payload, expected_version: form.value.version })
    } else {
      await api.post('/api/mannschaften', payload)
    }
    formOpen.value = false
    await load()
    $q.notify({ type: 'positive', message: 'Gespeichert' })
  } catch (e) {
    formError.value = e.response?.data?.detail || 'Fehler beim Speichern'
  } finally {
    saving.value = false
  }
}
function confirmDelete(m) {
  $q.dialog({
    title: 'Mannschaft löschen',
    message: `„${m.name}" wirklich löschen?`,
    cancel: true, persistent: true,
  }).onOk(async () => {
    try {
      await api.delete(`/api/mannschaften/${m.id}`)
      await load()
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler' })
    }
  })
}

// ── Kader (inline je Team) ─────────────────────────────────
const kaderByTeam = ref({})         // teamId -> kader[]
const kaderLoadingId = ref(null)
const kaderFormTeamId = ref(null)
const kaderSaving = ref(false)
const editingKaderId = ref(null)
const editingKaderVersion = ref(null)
const editingKaderSpitzname = ref(null)   // Ausgangswert, um unnötige PUTs zu sparen
const kaderForm = ref({ mitglied_id: null, rolle: 'spieler', von: '', bis: '', spitzname: '' })

// Picker zum Sammel-Hinzufügen von Mitgliedern
const pickerOpen = ref(false)
const pickerTeam = ref(null)
const pickerLoading = ref(false)
const kandidaten = ref([])
const pickerSelected = ref([])
const pickerRolle = ref('spieler')
const pickerVon = ref(new Date().toISOString().slice(0, 10))
const pickerFilter = ref('')
const pickerSaving = ref(false)
const nurOhneTeam = ref(false)

const kandidatenColumns = [
  { name: 'name', label: 'Name', align: 'left', field: r => `${r.nachname}, ${r.vorname}`, sortable: true },
  { name: 'alter', label: 'Alter', align: 'right', field: 'alter', sortable: true },
  { name: 'jahrgang', label: 'Jahrgang', align: 'right', field: 'jahrgang', sortable: true },
  { name: 'teams', label: 'Mannschaften', align: 'left', field: r => (r.teams || []).join(', '), sortable: false },
]
const pickerRows = computed(() =>
  nurOhneTeam.value ? kandidaten.value.filter(c => !c.teams.length) : kandidaten.value)

async function openPicker(team) {
  pickerTeam.value = team
  pickerSelected.value = []
  pickerFilter.value = ''
  nurOhneTeam.value = false
  pickerRolle.value = 'spieler'
  pickerVon.value = new Date().toISOString().slice(0, 10)
  pickerOpen.value = true
  pickerLoading.value = true
  try {
    const { data } = await api.get(`/api/mannschaften/${team.id}/kandidaten`)
    kandidaten.value = data
  } finally {
    pickerLoading.value = false
  }
}
async function savePicker() {
  if (!pickerSelected.value.length) return
  if (!pickerVon.value) { $q.notify({ type: 'negative', message: 'Bitte ein „Von"-Datum angeben.' }); return }
  pickerSaving.value = true
  try {
    const { data } = await api.post(`/api/mannschaften/${pickerTeam.value.id}/mitglieder/bulk`, {
      mitglied_ids: pickerSelected.value.map(r => r.id),
      rolle: pickerRolle.value, von: pickerVon.value,
    })
    $q.notify({ type: 'positive', message: `${data.added} hinzugefügt${data.skipped ? `, ${data.skipped} übersprungen` : ''}.` })
    pickerOpen.value = false
    await loadKader(pickerTeam.value)
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler' })
  } finally {
    pickerSaving.value = false
  }
}

async function loadKader(team) {
  kaderFormTeamId.value = null
  kaderLoadingId.value = team.id
  try {
    const { data } = await api.get(`/api/mannschaften/${team.id}/mitglieder`)
    kaderByTeam.value = { ...kaderByTeam.value, [team.id]: data }
    team.mitglieder_count = data.length
  } finally {
    kaderLoadingId.value = null
  }
}
function openEditKader(team, z) {
  editingKaderId.value = z.id
  editingKaderVersion.value = z.version
  editingKaderSpitzname.value = z.spitzname ?? ''
  kaderForm.value = {
    mitglied_id: z.mitglied_id, rolle: z.rolle, von: z.von ?? '', bis: z.bis ?? '',
    spitzname: z.spitzname ?? '',
  }
  kaderFormTeamId.value = team.id
}
async function saveKader(team) {
  if (!editingKaderId.value && !kaderForm.value.mitglied_id) {
    $q.notify({ type: 'negative', message: 'Bitte ein Mitglied auswählen.' }); return
  }
  if (!kaderForm.value.von) {
    $q.notify({ type: 'negative', message: 'Bitte ein „Von"-Datum angeben.' }); return
  }
  kaderSaving.value = true
  try {
    if (editingKaderId.value) {
      await api.put(`/api/mannschaften/${team.id}/mitglieder/${editingKaderId.value}`, {
        rolle: kaderForm.value.rolle, von: kaderForm.value.von || null,
        bis: kaderForm.value.bis || null, expected_version: editingKaderVersion.value,
      })
      // Eigener Endpunkt: Der Spitzname gehört dem Mitglied in dieser Mannschaft,
      // nicht dieser einen Zuordnung — wer Spieler UND Betreuer ist, hat zwei
      // Zeilen und einen Spitznamen. Nur schicken, wenn er sich geändert hat.
      const spitzname = (kaderForm.value.spitzname ?? '').trim()
      if (spitzname !== editingKaderSpitzname.value) {
        await api.put(`/api/mannschaften/${team.id}/spitznamen/${kaderForm.value.mitglied_id}`,
          { spitzname })
      }
    } else {
      await api.post(`/api/mannschaften/${team.id}/mitglieder`, {
        mitglied_id: kaderForm.value.mitglied_id, rolle: kaderForm.value.rolle,
        von: kaderForm.value.von || null, bis: kaderForm.value.bis || null,
      })
    }
    kaderFormTeamId.value = null
    await loadKader(team)
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler' })
  } finally {
    kaderSaving.value = false
  }
}
async function removeKader(team, z) {
  try {
    await api.delete(`/api/mannschaften/${team.id}/mitglieder/${z.id}`)
    const arr = (kaderByTeam.value[team.id] ?? []).filter(x => x.id !== z.id)
    kaderByTeam.value = { ...kaderByTeam.value, [team.id]: arr }
    team.mitglieder_count = arr.length
  } catch (e) {
    $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler' })
  }
}
</script>
