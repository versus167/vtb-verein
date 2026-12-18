<template>
  <!-- Saison-Deko (#223): reine Zierde — durchklickbar, für Screenreader unsichtbar.
       Bei „reduzierter Bewegung" gar nicht erst da (nie stehende Flocken). -->
  <canvas
    v-if="partikelErlaubt"
    ref="leinwand"
    class="saison-himmel"
    :class="{ 'saison-himmel--sichtbar': sichtbar }"
    aria-hidden="true"
  />
</template>

<script setup>
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { SaisonPartikel } from 'src/utils/saisonPartikel'
import { partikelErlaubt, partikelPause } from 'src/composables/useSaison'

const props = defineProps({
  art: { type: String, default: 'schnee' }, // 'schnee' | 'funken'
  feuerwerk: { type: Boolean, default: false },
  grund: { type: String, default: 'dunkel' }, // 'dunkel' | 'hell' | 'gelb'
  dichte: { type: Number, default: 1 },
})

const leinwand = ref(null)
const sichtbar = ref(false)
let engine = null
let stopTimer = 0

// Ausblenden über die CSS-Transition, erst danach die Engine anhalten — dann
// friert beim Öffnen eines Menüs kein Bild mit stehenden Flocken ein.
const AUSBLENDEN_MS = 500

function anlegen() {
  if (engine || !leinwand.value) return
  engine = new SaisonPartikel(leinwand.value, {
    art: props.art,
    feuerwerk: props.feuerwerk,
    grund: props.grund,
    dichte: props.dichte,
  })
  aktualisieren()
}

function abbauen() {
  clearTimeout(stopTimer)
  engine?.zerstoeren()
  engine = null
  sichtbar.value = false
}

function aktualisieren() {
  if (!engine) return
  clearTimeout(stopTimer)
  if (partikelPause.value) {
    sichtbar.value = false
    stopTimer = setTimeout(() => engine?.stop(), AUSBLENDEN_MS)
  } else {
    engine.start()
    // Erst im nächsten Frame einblenden, damit die Transition auch beim
    // allerersten Start greift (sanftes Einschneien statt Aufploppen).
    requestAnimationFrame(() => {
      if (engine && !partikelPause.value) sichtbar.value = true
    })
  }
}

watch(
  partikelErlaubt,
  async (erlaubt) => {
    if (!erlaubt) return abbauen()
    await nextTick()
    anlegen()
  },
  { immediate: true },
)

watch(partikelPause, aktualisieren)

watch(
  () => [props.art, props.feuerwerk, props.grund, props.dichte],
  ([art, feuerwerk, grund, dichte]) => engine?.setzeOptionen({ art, feuerwerk, grund, dichte }),
)

onBeforeUnmount(abbauen)
</script>

<style scoped>
.saison-himmel {
  display: block;
  pointer-events: none;
  opacity: 0;
  transition: opacity 0.5s ease;
}
.saison-himmel--sichtbar {
  opacity: 1;
}
</style>
