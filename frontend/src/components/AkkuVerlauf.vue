<template>
  <div class="akku-verlauf">
    <div class="row items-center no-wrap">
      <div class="text-subtitle2">Akku-Verlauf</div>
      <q-space />
      <q-btn v-if="punkte.length" flat dense no-caps size="sm" :icon="tabelle ? 'show_chart' : 'table_rows'"
        :label="tabelle ? 'Kurve' : 'Werte'" @click="tabelle = !tabelle" />
    </div>
    <div class="akku-verlauf__unter">{{ untertitel }}</div>

    <div v-if="laden" class="row justify-center q-py-md"><q-spinner size="24px" /></div>
    <div v-else-if="!punkte.length" class="akku-verlauf__leer">
      Noch keine Messwerte – der Verlauf füllt sich mit jedem Sync, bei dem das Schloss
      einen neuen Akkustand meldet.
    </div>

    <!-- Wertetabelle: dieselben Punkte ohne Kurve (Barrierefreiheit, genaue Zahlen) -->
    <div v-else-if="tabelle" class="akku-verlauf__tabelle">
      <q-markup-table flat dense>
        <thead><tr><th class="text-left">Gemessen</th><th class="text-right">Akku</th></tr></thead>
        <tbody>
          <tr v-for="(p, i) in [...punkte].reverse()" :key="i">
            <td class="text-left">{{ fmtDatumZeit(p.t) }}</td>
            <td class="text-right">{{ p.prozent }} %</td>
          </tr>
        </tbody>
      </q-markup-table>
    </div>

    <div v-else class="akku-verlauf__flaeche" @pointerleave="hover = null">
      <q-resize-observer @resize="(g) => (breite = g.width)" />
      <svg v-if="breite" :width="breite" :height="HOEHE" role="img" :aria-label="ariaText"
        @pointermove="zeigen" @pointerdown="zeigen">
        <!-- Raster 0 / 50 / 100 % -->
        <g v-for="w in [0, 50, 100]" :key="w">
          <line class="akku-verlauf__raster" :x1="RAND.l" :x2="breite - RAND.r" :y1="y(w)" :y2="y(w)" />
          <text class="akku-verlauf__achse" :x="RAND.l - 6" :y="y(w) + 3" text-anchor="end">{{ w }} %</text>
        </g>
        <!-- Ab hier legt die Akku-Überwachung ein Ticket an -->
        <template v-if="schwelle">
          <line class="akku-verlauf__schwelle" :x1="RAND.l" :x2="breite - RAND.r"
            :y1="y(schwelle)" :y2="y(schwelle)" />
          <!-- Label links: dort steht die Kurve meist hoch, rechts läuft sie auf die Linie zu -->
          <text class="akku-verlauf__schwelle-text" :x="RAND.l + 4" :y="y(schwelle) - 4"
            text-anchor="start">Ticket ab {{ schwelle }} %</text>
        </template>
        <!-- Seit der letzten Messung nichts Neues: Wert bis heute gestrichelt fortschreiben -->
        <line v-if="xEnde > xLetzter + 1" class="akku-verlauf__fort"
          :x1="xLetzter" :x2="xEnde" :y1="y(letzter.prozent)" :y2="y(letzter.prozent)" />
        <path class="akku-verlauf__linie" :d="pfad" />
        <circle class="akku-verlauf__punkt" :cx="xLetzter" :cy="y(letzter.prozent)" r="4" />
        <!-- Hover: Fadenkreuz + Marker am geltenden Messpunkt -->
        <template v-if="hover">
          <line class="akku-verlauf__kreuz" :x1="hover.x" :x2="hover.x" :y1="RAND.o" :y2="HOEHE - RAND.u" />
          <circle class="akku-verlauf__punkt" :cx="hover.x" :cy="y(hover.p.prozent)" r="4" />
        </template>
        <text class="akku-verlauf__achse" :x="RAND.l" :y="HOEHE - 4" text-anchor="start">{{ fmtDatum(tStart) }}</text>
        <text class="akku-verlauf__achse" :x="breite - RAND.r" :y="HOEHE - 4" text-anchor="end">heute</text>
      </svg>
      <div v-if="hover" class="akku-verlauf__tipp" :style="tippStil">
        <b>{{ hover.p.prozent }} %</b> · {{ fmtDatumZeit(hover.p.t) }}
      </div>
    </div>
  </div>
</template>

<script setup>
// Akkustand eines Schlosses über die Zeit (bis zu einem Jahr, Quelle: Schloss-History).
// Stufenlinie, weil ein Messwert gilt, bis das Schloss den nächsten meldet – eine
// schräge Verbindung würde Zwischenwerte vortäuschen, die nie gemessen wurden.
import { ref, computed, watch } from 'vue'
import { api } from 'src/boot/axios'

const props = defineProps({
  schlossId: { type: Number, required: true },
})

const HOEHE = 150
const RAND = { l: 40, r: 8, o: 10, u: 20 }

const laden = ref(false)
const roh = ref([])
const schwelle = ref(null)
const tage = ref(365)
const breite = ref(0)
const hover = ref(null)
const tabelle = ref(false)

async function holen() {
  laden.value = true
  roh.value = []
  hover.value = null
  try {
    const { data } = await api.get(`/api/schliessanlage/schloesser/${props.schlossId}/akku-verlauf`)
    roh.value = data.punkte || []
    schwelle.value = data.schwelle
    tage.value = data.tage
  } catch {
    roh.value = []           // Kurve ist Beiwerk – der Dialog soll daran nicht scheitern
  } finally { laden.value = false }
}
watch(() => props.schlossId, holen, { immediate: true })

const punkte = computed(() => roh.value
  .map(p => ({ prozent: p.prozent, t: Date.parse(p.gemessen_at || p.erfasst_at) }))
  .filter(p => Number.isFinite(p.t))
  .sort((a, b) => a.t - b.t))
const letzter = computed(() => punkte.value[punkte.value.length - 1])

const tStart = computed(() => {
  const t0 = punkte.value[0]?.t ?? Date.now()
  return punkte.value.length > 1 ? t0 : t0 - 86400000     // ein Punkt: einen Tag Luft
})
const tEnde = computed(() => Math.max(Date.now(), letzter.value?.t ?? 0))

const x = (t) => RAND.l + (t - tStart.value) / Math.max(1, tEnde.value - tStart.value)
  * (breite.value - RAND.l - RAND.r)
const y = (p) => RAND.o + (100 - Math.min(100, Math.max(0, p))) / 100 * (HOEHE - RAND.o - RAND.u)

const xLetzter = computed(() => (letzter.value ? x(letzter.value.t) : 0))
const xEnde = computed(() => breite.value - RAND.r)

const pfad = computed(() => punkte.value.map((p, i) =>
  i === 0 ? `M${x(p.t)},${y(p.prozent)}` : `H${x(p.t)}V${y(p.prozent)}`).join(''))

// Geltender Messpunkt unter dem Zeiger = jüngster Punkt, der nicht nach ihm liegt.
function zeigen(ev) {
  const r = ev.currentTarget.getBoundingClientRect()
  const px = ev.clientX - r.left
  if (px < RAND.l || px > breite.value - RAND.r || !punkte.value.length) { hover.value = null; return }
  const t = tStart.value + (px - RAND.l) / (breite.value - RAND.l - RAND.r) * (tEnde.value - tStart.value)
  let p = punkte.value[0]
  for (const q of punkte.value) { if (q.t <= t) p = q; else break }
  hover.value = { p, x: px }
}
const tippStil = computed(() => {
  if (!hover.value) return {}
  const links = hover.value.x > breite.value / 2
  return links
    ? { right: `${breite.value - hover.value.x + 8}px`, top: '4px' }
    : { left: `${hover.value.x + 8}px`, top: '4px' }
})

const fmtDatum = (t) => new Date(t).toLocaleDateString('de-DE', { day: '2-digit', month: '2-digit', year: '2-digit' })
const fmtDatumZeit = (t) => new Date(t).toLocaleString('de-DE',
  { day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit' })

// Batteriewechsel = deutlicher Sprung nach oben. Entladung läuft in kleinen Schritten,
// ein Messrauschen von +1–3 Punkten soll nicht als Wechsel durchgehen.
const WECHSEL_SPRUNG = 20
const letzterWechsel = computed(() => {
  for (let i = punkte.value.length - 1; i > 0; i--) {
    if (punkte.value[i].prozent - punkte.value[i - 1].prozent >= WECHSEL_SPRUNG) return punkte.value[i]
  }
  return null
})

const untertitel = computed(() => {
  const n = punkte.value.length
  const teile = [tage.value >= 365 ? 'letzte 12 Monate' : `letzte ${tage.value} Tage`]
  if (n) teile.push(n === 1 ? '1 Messung' : `${n} Messungen`)
  if (letzterWechsel.value) teile.push(`Batterien zuletzt gewechselt am ${fmtDatum(letzterWechsel.value.t)}`)
  return teile.join(' · ')
})
const ariaText = computed(() => (letzter.value
  ? `Akku-Verlauf: ${punkte.value.length} Messungen, zuletzt ${letzter.value.prozent} % am ${fmtDatum(letzter.value.t)}`
  : 'Akku-Verlauf ohne Messwerte'))
</script>

<style lang="scss" scoped>
.akku-verlauf__unter {
  font-size: 12px;
  color: rgba(0, 0, 0, 0.55);
}
.akku-verlauf__leer {
  font-size: 13px;
  color: rgba(0, 0, 0, 0.55);
  padding: 12px 0;
}
.akku-verlauf__flaeche {
  position: relative;
  margin-top: 6px;
  touch-action: pan-y;
}
.akku-verlauf__tabelle {
  margin-top: 6px;
  max-height: 220px;
  overflow-y: auto;
}
svg { display: block; }
.akku-verlauf__raster { stroke: rgba(0, 0, 0, 0.08); stroke-width: 1; }
.akku-verlauf__achse { font-size: 10px; fill: rgba(0, 0, 0, 0.55); }
.akku-verlauf__schwelle { stroke: #c10015; stroke-width: 1; stroke-dasharray: 4 3; opacity: 0.7; }
.akku-verlauf__schwelle-text { font-size: 10px; fill: #a30017; }
.akku-verlauf__linie { fill: none; stroke: $flaeche; stroke-width: 2; stroke-linejoin: round; }
.akku-verlauf__fort { stroke: $flaeche; stroke-width: 2; stroke-dasharray: 2 4; opacity: 0.5; }
.akku-verlauf__punkt { fill: $flaeche; stroke: #fff; stroke-width: 2; }
.akku-verlauf__kreuz { stroke: rgba(0, 0, 0, 0.3); stroke-width: 1; }
.akku-verlauf__tipp {
  position: absolute;
  pointer-events: none;
  white-space: nowrap;
  font-size: 12px;
  padding: 3px 8px;
  border-radius: 6px;
  background: rgba(0, 0, 0, 0.8);
  color: #fff;
}
</style>

<style lang="scss">
/* Dunkel: Navy-Dialog → helles Blau für die Linie, gedimmte Raster (wie die Auswertung). */
body.body--dark .akku-verlauf {
  .akku-verlauf__unter, .akku-verlauf__leer { color: #9fb0cc; }
  .akku-verlauf__raster { stroke: rgba(255, 255, 255, 0.08); }
  .akku-verlauf__achse { fill: #8093b5; }
  .akku-verlauf__schwelle { stroke: #ef9a9a; }
  .akku-verlauf__schwelle-text { fill: #ef9a9a; }
  .akku-verlauf__linie, .akku-verlauf__fort { stroke: $vtb-blau-hell; }
  .akku-verlauf__punkt { fill: $vtb-blau-hell; stroke: $vtb-navy-flaeche; }
  .akku-verlauf__kreuz { stroke: rgba(255, 255, 255, 0.35); }
}
/* VTB: Dialoge sind Wappenblau – Linie in Vereinsgelb, Blau auf Blau wäre unsichtbar. */
body.vtb-theme--vtb .akku-verlauf {
  .akku-verlauf__unter, .akku-verlauf__leer { color: rgba(255, 255, 255, 0.65); }
  .akku-verlauf__raster { stroke: rgba(255, 255, 255, 0.12); }
  .akku-verlauf__achse { fill: rgba(255, 255, 255, 0.6); }
  .akku-verlauf__schwelle { stroke: #ffb4b4; }
  .akku-verlauf__schwelle-text { fill: #ffb4b4; }
  .akku-verlauf__linie, .akku-verlauf__fort { stroke: $akzent; }
  .akku-verlauf__punkt { fill: $akzent; stroke: $flaeche; }
  .akku-verlauf__kreuz { stroke: rgba(255, 255, 255, 0.4); }
}
</style>
