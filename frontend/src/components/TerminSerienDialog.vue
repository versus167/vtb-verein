<template>
  <!-- Serien einer Mannschaft: Liste + Bearbeiten + Löschen (nur Verwalter sinnvoll) -->
  <q-dialog v-model="open" :maximized="$q.screen.lt.md" @show="show">
    <q-card :class="$q.screen.lt.md ? 'column no-wrap' : ''"
      :style="$q.screen.lt.md ? '' : 'min-width: 460px; max-width: 92vw'">
      <q-card-section class="row items-center q-pb-none"
        :class="$q.screen.lt.md ? 'col-auto' : ''">
        <div class="text-h6">Terminserien</div>
        <q-space />
        <q-btn flat round dense icon="close" v-close-popup />
      </q-card-section>

      <q-card-section style="min-height: 100px" class="relative-position"
        :class="$q.screen.lt.md ? 'col scroll' : ''">
        <q-inner-loading :showing="loading" />
        <div v-if="!loading && serien.length === 0" class="text-grey text-center q-py-md">
          Keine Serien. Lege eine an über „Neuer Termin" → „Wiederholen".
        </div>

        <q-list separator>
          <template v-for="s in serien" :key="s.id">
            <q-item class="q-px-none">
              <q-item-section avatar>
                <q-icon name="repeat" color="primary" />
              </q-item-section>
              <q-item-section>
                <q-item-label>
                  {{ wochentag(s.start_datum) }} {{ s.beginn_zeit }}<template v-if="s.ende_zeit">–{{ s.ende_zeit }}</template>
                  · {{ s.typ === 'training' ? 'Training' : 'Sonstiges' }}
                </q-item-label>
                <q-item-label caption>
                  {{ taktLabel(s.intervall_wochen) }} ·
                  <span v-if="s.ort">{{ s.ort }} · </span>
                  {{ s.ende_datum ? `bis ${datumLabel(s.ende_datum)}` : 'offenes Ende' }}
                </q-item-label>
              </q-item-section>
              <q-item-section v-if="darfVerwalten" side>
                <div class="row no-wrap q-gutter-xs">
                  <q-btn flat dense round icon="edit" size="sm"
                    @click="editId = editId === s.id ? null : s.id; initEdit(s, heute)" />
                  <q-btn flat dense round icon="delete" color="negative" size="sm"
                    @click="confirmDelete(s)" />
                </div>
              </q-item-section>
            </q-item>

            <!-- Inline-Bearbeitung. Wochentag/Takt oder ein späterer Stichtag teilen
                 die Serie im Backend (alte endet, neue setzt fort). -->
            <div v-if="editId === s.id" class="q-pa-sm q-mb-sm bg-grey-2 rounded-borders">
              <div class="q-gutter-sm">
                <q-input v-model="edit.gueltigAb" label="Änderungen gelten ab" outlined dense
                  type="date" :min="heute" />
                <div class="row q-gutter-sm">
                  <q-select v-model="edit.wochentag" :options="WOCHENTAGE" emit-value map-options
                    label="Wochentag" outlined dense class="col" />
                  <q-btn-toggle v-model="edit.intervallWochen" unelevated toggle-color="primary"
                    class="col-auto self-center"
                    :options="[{ label: 'Wöchentlich', value: 1 }, { label: '14-täglich', value: 2 }]" />
                </div>
                <div class="text-caption text-grey-8">{{ editHinweis(s) }}</div>
                <q-select v-model="edit.typ" :options="typOptionen" option-value="value"
                  option-label="label" emit-value map-options label="Typ" outlined dense />
                <div class="row q-gutter-sm">
                  <q-input v-model="edit.beginnZeit" label="Beginn *" outlined dense type="time" class="col" />
                  <q-input v-model="edit.endeZeit" label="Ende" outlined dense type="time" class="col" />
                  <q-input v-model="edit.endeDatum" label="Serienende" outlined dense type="date" class="col" clearable />
                </div>
                <q-input v-model="edit.ort" label="Ort" outlined dense />
                <!-- Pflichtfeld seit v80 (#95); die Instanzen erben die Spielstätte -->
                <q-select v-model="edit.spielstaetteId" :options="spielstaetten"
                  option-value="id" option-label="name" emit-value map-options
                  label="Spielstätte *" outlined dense
                  use-input input-debounce="0" fill-input hide-selected
                  @filter="filterSpielstaetten" @update:model-value="ortUebernehmen">
                  <!-- Die Tippsuche gibt es seit v2026.08.03, fiel aber nicht auf: Der gewählte
                       Name steht im Feld wie bei einem reinen Dropdown. Lupe + Hinweis zeigen,
                       dass man einfach lostippen kann. -->
                  <template #prepend><q-icon name="search" size="xs" /></template>
                  <template #before-options>
                    <q-item dense><q-item-section class="text-caption text-grey">
                      Tippen zum Suchen – nach Name oder Adresse
                    </q-item-section></q-item>
                  </template>
                  <template #option="{ itemProps, opt }">
                    <q-item v-bind="itemProps">
                      <q-item-section>
                        <q-item-label>{{ opt.name }}</q-item-label>
                        <q-item-label v-if="adresse(opt)" caption>{{ adresse(opt) }}</q-item-label>
                      </q-item-section>
                    </q-item>
                  </template>
                  <template #no-option>
                    <q-item><q-item-section class="text-grey">Keine Spielstätte gefunden</q-item-section></q-item>
                  </template>
                </q-select>
                <div class="row q-gutter-sm">
                  <q-input v-model="edit.treffpunkt" label="Treffpunkt" outlined dense class="col-7 col-grow" />
                  <q-input v-model="edit.treffpunktZeit" label="Treffpunkt-Zeit" outlined dense type="time" class="col" />
                </div>
                <q-input v-model="edit.beschreibung" label="Beschreibung" outlined dense autogrow />
                <div v-if="editError" class="text-negative text-caption">{{ editError }}</div>
                <div class="row justify-end q-gutter-sm">
                  <q-btn flat dense label="Abbrechen" @click="editId = null" />
                  <q-btn unelevated dense color="primary" label="Speichern"
                    :loading="saving" @click="saveEdit(s)" />
                </div>
              </div>
            </div>
          </template>
        </q-list>
      </q-card-section>
    </q-card>
  </q-dialog>
</template>

<script setup>
import { ref, computed } from 'vue'
import { useQuasar } from 'quasar'
import { api } from 'src/boot/axios'
import { wochentag, datumLabel, taktLabel, useSpielstaettenAuswahl, heuteIso,
         wochentagIndex, WOCHENTAGE, ersterSerientermin } from 'src/composables/useTermine'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  mannschaftId: { type: [Number, String], required: true },
  // Vom einzelnen Termin aus geöffnet: diese Serie gleich aufklappen, Änderungen
  // ab `abDatum` (dem Datum des Termins) vorschlagen.
  serieId: { type: Number, default: null },
  abDatum: { type: String, default: null },
})
const emit = defineEmits(['update:modelValue', 'geaendert'])

const $q = useQuasar()
const open = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

const typOptionen = [
  { label: 'Training', value: 'training' },
  { label: 'Sonstiges', value: 'sonstiges' },
]

const serien = ref([])
const darfVerwalten = ref(false)
const loading = ref(false)
const saving = ref(false)
const editId = ref(null)
const edit = ref({})
const editError = ref('')
const heute = ref(heuteIso())

// Auswahlliste inkl. „Kein Vereinsgelände"; „Nicht erfasst" liefert die API nicht
// mit. `spielstaetten` ist die gefilterte Sicht (Tippsuche), nicht die Rohliste.
const { optionen: spielstaetten, laden: loadSpielstaetten,
        filtern: filterSpielstaetten, adresse,
        uebernommenerOrt } = useSpielstaettenAuswahl()

// Adresse der gewählten Spielstätte übernehmen; von Hand Ergänztes bleibt stehen
// (wie im Termin-Dialog).
function ortUebernehmen(id) {
  edit.value.ort = uebernommenerOrt(id, edit.value.ort)
}

async function load() {
  loading.value = true
  editId.value = null
  heute.value = heuteIso()
  loadSpielstaetten()
  try {
    const { data } = await api.get(`/api/termine/mannschaften/${props.mannschaftId}/serien`)
    serien.value = data.serien
    darfVerwalten.value = data.darf_verwalten
  } catch {
    $q.notify({ type: 'negative', message: 'Serien konnten nicht geladen werden' })
    serien.value = []
  } finally {
    loading.value = false
  }
}

// Beim Öffnen vom Termin aus die Serie gleich aufklappen. Nur beim ersten Laden –
// nach dem Speichern lädt der Dialog neu und soll dann zugeklappt bleiben.
async function show() {
  await load()
  if (!props.serieId) return
  const s = serien.value.find((x) => x.id === props.serieId)
  if (!s) {
    $q.notify({ type: 'warning', message: 'Diese Serie gibt es nicht mehr.' })
    return
  }
  editId.value = s.id
  initEdit(s, props.abDatum && props.abDatum > heute.value ? props.abDatum : heute.value)
}

function initEdit(s, ab) {
  editError.value = ''
  edit.value = { typ: s.typ, beginnZeit: s.beginn_zeit, endeZeit: s.ende_zeit ?? '',
                 ort: s.ort ?? '', spielstaetteId: s.spielstaette_id ?? null,
                 treffpunkt: s.treffpunkt ?? '',
                 treffpunktZeit: s.treffpunkt_zeit ?? '', beschreibung: s.beschreibung ?? '',
                 endeDatum: s.ende_datum ?? '', gueltigAb: ab,
                 wochentag: wochentagIndex(s.start_datum), intervallWochen: s.intervall_wochen }
}

function rasterGeaendert(s) {
  return edit.value.wochentag !== wochentagIndex(s.start_datum) ||
    edit.value.intervallWochen !== s.intervall_wochen
}

// Was passiert beim Speichern? Steht direkt unter Stichtag/Wochentag/Takt, weil
// es von genau diesen drei Feldern abhängt.
function editHinweis(s) {
  const e = edit.value
  const ab = e.gueltigAb || heute.value
  if (rasterGeaendert(s)) {
    const erster = ersterSerientermin(s, ab, e.wochentag, e.intervallWochen)
    return `Ab ${datumLabel(ab)} entfallen die bisherigen Termine; die Serie läuft ` +
      `${taktLabel(e.intervallWochen)} weiter, erster Termin ${datumLabel(erster)}. ` +
      'Einzeln geänderte Termine bleiben als Einzeltermine stehen.'
  }
  if (ab > heute.value) {
    return `Termine ab ${datumLabel(ersterSerientermin(s, ab, e.wochentag, e.intervallWochen))} ` +
      'bekommen die neuen Werte, frühere bleiben, wie sie sind. Einzeln geänderte ' +
      'und abgesagte Termine bleiben unberührt.'
  }
  return 'Änderungen gelten für alle zukünftigen Termine, außer einzeln geänderten ' +
    'und abgesagten.'
}

async function saveEdit(s) {
  const e = edit.value
  if (!e.beginnZeit) {
    editError.value = 'Beginn ist erforderlich.'
    return
  }
  if (!e.spielstaetteId) {
    editError.value = 'Bitte eine Spielstätte wählen (oder „Kein Vereinsgelände").'
    return
  }
  if (e.gueltigAb && e.gueltigAb < heute.value) {
    editError.value = 'Änderungen wirken frühestens ab heute.'
    return
  }
  saving.value = true
  editError.value = ''
  try {
    const { data } = await api.put(`/api/termine/serien/${s.id}`, {
      typ: e.typ,
      beginn_zeit: e.beginnZeit,
      ende_zeit: e.endeZeit || null,
      ort: e.ort || null,
      spielstaette_id: e.spielstaetteId,
      treffpunkt: e.treffpunkt || null,
      treffpunkt_zeit: e.treffpunktZeit || null,
      beschreibung: e.beschreibung || null,
      ende_datum: e.endeDatum || null,
      expected_version: s.version,
      gueltig_ab: e.gueltigAb || null,
      wochentag: e.wochentag,
      intervall_wochen: e.intervallWochen,
    })
    editId.value = null
    await load()
    emit('geaendert')
    let message = 'Serie aktualisiert'
    if (data.geteilt) {
      message = `Serie ab ${datumLabel(data.start_datum)} geändert`
      if (data.beibehalten === 1) message += ' – 1 einzeln geänderter Termin bleibt als Einzeltermin stehen'
      else if (data.beibehalten > 1) message += ` – ${data.beibehalten} einzeln geänderte Termine bleiben als Einzeltermine stehen`
    }
    $q.notify({ type: 'positive', message })
  } catch (err) {
    editError.value = err.response?.data?.detail || 'Fehler beim Speichern'
  } finally {
    saving.value = false
  }
}

function confirmDelete(s) {
  $q.dialog({
    title: 'Serie löschen',
    message: `Serie „${wochentag(s.start_datum)} ${s.beginn_zeit}, ` +
      `${taktLabel(s.intervall_wochen)}" wirklich löschen? ` +
      'Alle zukünftigen Termine der Serie werden entfernt, vergangene bleiben.',
    cancel: true, persistent: true,
  }).onOk(async () => {
    try {
      await api.delete(`/api/termine/serien/${s.id}`)
      await load()
      emit('geaendert')
    } catch (e) {
      $q.notify({ type: 'negative', message: e.response?.data?.detail || 'Fehler' })
    }
  })
}
</script>
