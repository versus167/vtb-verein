<template>
  <q-dialog v-model="open" persistent :position="$q.screen.lt.sm ? 'bottom' : 'standard'">
    <q-card :style="$q.screen.lt.sm ? 'width:100%;border-radius:16px 16px 0 0' : 'min-width:440px'">
      <q-card-section class="text-h6">{{ form.id ? 'Termin bearbeiten' : 'Neuer Termin' }}</q-card-section>
      <!-- Serieninstanz: Der Hinweis steht VOR den Feldern, weil er die Entscheidung
           betrifft, ob man hier oder an der Serie ändern sollte. -->
      <q-card-section v-if="ausSerie" class="q-pt-none">
        <q-banner dense class="bg-blue-1 text-blue-10 rounded-borders">
          <template #avatar><q-icon name="repeat" /></template>
          Dieser Termin gehört zu einer Serie. Änderungen hier gelten nur für ihn —
          spätere Änderungen an der Serie greifen bei ihm dann nicht mehr.
          <template #action>
            <q-btn flat dense no-caps color="primary" icon="edit_calendar"
              label="Ab hier die Serie bearbeiten" @click="serieBearbeiten" />
          </template>
        </q-banner>
      </q-card-section>
      <q-card-section class="q-gutter-sm q-pt-none">
        <q-select v-model="form.typ" :options="typOptionen" option-value="value" option-label="label"
          emit-value map-options label="Typ *" outlined dense />
        <div class="row q-gutter-sm">
          <q-input v-model="form.datum" label="Datum *" outlined dense type="date" class="col" />
          <q-input v-model="form.zeit" label="Beginn *" outlined dense type="time" class="col" />
          <q-input v-model="form.endeZeit" label="Ende" outlined dense type="time" class="col" />
        </div>
        <q-input v-model="form.ort" label="Ort" outlined dense />
        <!-- Pflichtfeld seit v80: ohne Spielstätte zeigt der Belegungsplan den
             Platz als frei, obwohl dort trainiert wird (#95). -->
        <q-select v-model="form.spielstaetteId" :options="spielstaetten"
          option-value="id" option-label="name" emit-value map-options
          label="Spielstätte *" outlined dense :loading="ladeSpielstaetten"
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
          <q-input v-model="form.treffpunkt" label="Treffpunkt" outlined dense class="col-7 col-grow" />
          <q-input v-model="form.treffpunktZeit" label="Treffpunkt-Zeit" outlined dense type="time" class="col" />
        </div>
        <template v-if="form.typ === 'spiel'">
          <q-input v-model="form.gegner" label="Gegner" outlined dense />
          <q-btn-toggle v-model="form.heimAuswaerts" spread unelevated toggle-color="primary"
            :options="[{ label: 'Heim', value: 'heim' }, { label: 'Auswärts', value: 'auswaerts' }]" />
        </template>
        <q-input v-model="form.beschreibung" label="Beschreibung" outlined dense type="textarea" autogrow />
        <!-- Serien nur beim Anlegen und nicht für Spiele -->
        <template v-if="!form.id && form.typ !== 'spiel'">
          <q-toggle v-model="form.wiederholen" label="Wiederholen" dense />
          <template v-if="form.wiederholen">
            <q-btn-toggle v-model="form.intervallWochen" spread unelevated toggle-color="primary"
              :options="[{ label: 'Wöchentlich', value: 1 }, { label: '14-täglich', value: 2 }]" />
            <q-input v-model="form.serieEnde" label="Wiederholen bis (optional)"
              outlined dense type="date" clearable />
            <div class="text-caption text-grey-7">
              Termine werden rollierend 8 Wochen im Voraus erzeugt; Wochentag
              <template v-if="form.intervallWochen === 2">und Startwoche ergeben</template>
              <template v-else>ergibt</template>
              sich aus dem Datum oben.
            </div>
          </template>
        </template>
        <q-toggle v-model="form.benachrichtigen" label="Team benachrichtigen" dense />
        <div v-if="form.benachrichtigen" class="text-caption text-grey-7">
          Der aktive Kader erhält nach dem Speichern eine Nachricht
          (bevorzugter Kanal, sonst E-Mail).
        </div>
        <div v-if="formError" class="text-negative text-caption">{{ formError }}</div>
      </q-card-section>
      <q-card-actions align="right">
        <q-btn flat label="Abbrechen" v-close-popup />
        <q-btn unelevated color="primary" :label="form.id ? 'Speichern' : 'Anlegen'"
          :loading="saving" @click="save" />
      </q-card-actions>
    </q-card>
  </q-dialog>

  <!-- Neben (nicht in) dem Termin-Dialog: der schließt sich beim Wechsel, und mit
       ihm würde sein Inhalt ausgehängt. -->
  <TerminSerienDialog v-if="serieKontext" v-model="serieOffen"
    :mannschaft-id="serieKontext.mannschaftId" :serie-id="serieKontext.serieId"
    :ab-datum="serieKontext.abDatum" @geaendert="emit('saved')" />
</template>

<script setup>
import { ref, computed, watch } from 'vue'
import { useQuasar } from 'quasar'
import { api } from 'src/boot/axios'
import { uhrzeit, useSpielstaettenAuswahl, speicherMeldung } from 'src/composables/useTermine'
import TerminSerienDialog from 'components/TerminSerienDialog.vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  // Bearbeiten: bestehender Termin; null = Anlegen (dann ist mannschaftId nötig)
  termin: { type: Object, default: null },
  mannschaftId: { type: [Number, String], default: null },
})
const emit = defineEmits(['update:modelValue', 'saved'])

// Instanz einer Terminserie: Ein Einzel-Update löst sie aus der Serie (das
// Serien-Update fasst nur Instanzen an, die den Serienwerten noch exakt
// entsprechen — siehe termin_serie_repository.py). Das sollte man wissen, bevor
// man hier statt an der Serie ändert.
const ausSerie = computed(() => !!props.termin?.serie_id)

// „Ab hier die Serie bearbeiten": Termin-Dialog zu, Serien-Dialog mit dieser Serie
// aufgeklappt und dem Datum des Termins als Stichtag auf. Der Kontext wird beim
// Klick festgehalten, weil `termin` danach vom Elternteil wechseln kann.
const serieOffen = ref(false)
const serieKontext = ref(null)

function serieBearbeiten() {
  const t = props.termin
  serieKontext.value = { mannschaftId: t.mannschaft_id, serieId: t.serie_id,
                         abDatum: t.beginn.slice(0, 10) }
  open.value = false
  serieOffen.value = true
}

const $q = useQuasar()
const open = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

const typOptionen = [
  { label: 'Training', value: 'training' },
  { label: 'Spiel', value: 'spiel' },
  { label: 'Sonstiges', value: 'sonstiges' },
]

const saving = ref(false)
const formError = ref('')
const form = ref({})

// Auswahlliste inkl. der Vorgabe „Kein Vereinsgelände"; „Nicht erfasst"
// blendet die API aus – der Altbestand soll beim Speichern ersetzt werden.
// `spielstaetten` ist die gefilterte Sicht (Tippsuche), nicht die Rohliste.
const { optionen: spielstaetten, laedt: ladeSpielstaetten,
        laden: loadSpielstaetten, filtern: filterSpielstaetten,
        adresse, uebernommenerOrt } = useSpielstaettenAuswahl()

// Adresse der gewählten Spielstätte in das Ort-Feld übernehmen — auch beim
// Wechsel an einem bestehenden Termin. Von Hand Ergänztes bleibt stehen
// (Regel in useSpielstaettenAuswahl).
function ortUebernehmen(id) {
  form.value.ort = uebernommenerOrt(id, form.value.ort)
}

function leeresFormular() {
  return { id: null, version: null, typ: 'training',
           datum: new Date().toISOString().slice(0, 10), zeit: '', endeZeit: '',
           ort: '', spielstaetteId: null,
           treffpunkt: '', treffpunktZeit: '', gegner: '', heimAuswaerts: 'heim',
           beschreibung: '', wiederholen: false, intervallWochen: 1, serieEnde: '',
           benachrichtigen: false }
}

watch(open, (offen) => {
  if (!offen) return
  loadSpielstaetten()
  const t = props.termin
  form.value = t
    ? { id: t.id, version: t.version, typ: t.typ,
        datum: t.beginn.slice(0, 10), zeit: uhrzeit(t.beginn), endeZeit: uhrzeit(t.ende ?? ''),
        ort: t.ort ?? '', spielstaetteId: t.spielstaette_id ?? null,
        treffpunkt: t.treffpunkt ?? '', treffpunktZeit: t.treffpunkt_zeit ?? '',
        gegner: t.gegner ?? '', heimAuswaerts: t.heim_auswaerts ?? 'heim',
        beschreibung: t.beschreibung ?? '', benachrichtigen: false }
    : leeresFormular()
  formError.value = ''
})

async function save() {
  const f = form.value
  if (!f.datum || !f.zeit) {
    formError.value = 'Datum und Beginn sind erforderlich.'
    return
  }
  if (!f.spielstaetteId) {
    formError.value = 'Bitte eine Spielstätte wählen (oder „Kein Vereinsgelände").'
    return
  }
  saving.value = true
  formError.value = ''
  try {
    if (!f.id && f.wiederholen && f.typ !== 'spiel') {
      // Serie statt Einzeltermin
      const { data } = await api.post(`/api/termine/mannschaften/${props.mannschaftId}/serien`, {
        typ: f.typ,
        beginn_zeit: f.zeit,
        ende_zeit: f.endeZeit || null,
        ort: f.ort || null,
        spielstaette_id: f.spielstaetteId,
        treffpunkt: f.treffpunkt || null,
        treffpunkt_zeit: f.treffpunktZeit || null,
        beschreibung: f.beschreibung || null,
        start_datum: f.datum,
        intervall_wochen: f.intervallWochen,
        ende_datum: f.serieEnde || null,
        benachrichtigen: f.benachrichtigen,
      })
      open.value = false
      emit('saved')
      $q.notify(speicherMeldung(data, 'Serie angelegt'))
      return
    }
    const payload = {
      typ: f.typ,
      beginn: `${f.datum}T${f.zeit}`,
      ende: f.endeZeit ? `${f.datum}T${f.endeZeit}` : null,
      ort: f.ort || null,
      spielstaette_id: f.spielstaetteId,
      treffpunkt: f.treffpunkt || null,
      treffpunkt_zeit: f.treffpunktZeit || null,
      gegner: f.typ === 'spiel' ? (f.gegner || null) : null,
      heim_auswaerts: f.typ === 'spiel' ? f.heimAuswaerts : null,
      beschreibung: f.beschreibung || null,
      benachrichtigen: f.benachrichtigen,
    }
    const { data } = f.id
      ? await api.put(`/api/termine/${f.id}`, { ...payload, expected_version: f.version })
      : await api.post(`/api/termine/mannschaften/${props.mannschaftId}`, payload)
    open.value = false
    emit('saved')
    $q.notify(speicherMeldung(data, 'Gespeichert'))
  } catch (e) {
    formError.value = e.response?.data?.detail || 'Fehler beim Speichern'
  } finally {
    saving.value = false
  }
}
</script>
