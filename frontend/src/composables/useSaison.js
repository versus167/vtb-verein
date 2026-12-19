// Saisonale Deko (#223): Weihnachten, Silvester, Neujahr.
//
//   1.12.–27.12.  weihnachten  tannengrüne Kopfleiste, Mütze am Wappen, Schnee
//   28.12.–31.12. silvester    mitternachtsblaue Leiste, Goldfunken + Feuerwerk
//   1.1.–6.1.     neujahr      normale Leiste, nur Goldfunken
//   ab 7.1.       —            alles aus; am 1.12. kommt es von selbst wieder
//
// Schnee/Funken fallen in der Kopfleiste, im Menü und im oberen Seitenstreifen
// auf allen Seiten — auf der Übersicht voll, auf Arbeitsseiten dezent
// (Saison-Himmel in MainLayout.vue). Abschaltbar pro Gerät (`partikelAus`).
//
// Maßgeblich ist der Kalendertag in Deutschland, nicht die Uhr/Zeitzone des
// Geräts — sonst stünde ein Laptop mit UTC-Uhr an Silvester noch eine Stunde
// in der Weihnachtsdeko.
//
// Vorschau zum Testen: `?saison=weihnachten|silvester|neujahr|aus` (und
// `?saison=auto` zurück zum Kalender). Die Wahl gilt für den Tab (sessionStorage),
// damit sie das Weiterklicken und den Login-Umweg überlebt.
import { computed, ref } from 'vue'

export const SAISONS = {
  weihnachten: { gruss: 'Frohe Weihnachten!', icon: 'ac_unit', partikel: 'schnee', feuerwerk: false },
  silvester: { gruss: 'Guten Rutsch ins neue Jahr!', icon: 'celebration', partikel: 'funken', feuerwerk: true },
  neujahr: { gruss: 'Gesundes neues Jahr!', icon: 'auto_awesome', partikel: 'funken', feuerwerk: false },
}

const VORSCHAU_SCHLUESSEL = 'vtbSaisonVorschau'

const tagFormat = new Intl.DateTimeFormat('de-DE', {
  timeZone: 'Europe/Berlin',
  day: 'numeric',
  month: 'numeric',
})

// Saison an einem Zeitpunkt, nach deutschem Kalendertag. null = keine Deko.
export function saisonAm(zeitpunkt = new Date()) {
  const teile = tagFormat.formatToParts(zeitpunkt)
  const tag = Number(teile.find((t) => t.type === 'day')?.value)
  const monat = Number(teile.find((t) => t.type === 'month')?.value)
  if (monat === 12) return tag <= 27 ? 'weihnachten' : 'silvester'
  if (monat === 1 && tag <= 6) return 'neujahr'
  return null
}

// ── Kalender + Vorschau ─────────────────────────────────────────────────────

const kalender = ref(saisonAm())
// undefined = keine Vorschau, null = „aus", sonst Saisonname
const vorschau = ref(undefined)

function vorschauLesen() {
  let wert = null
  try {
    wert = new URLSearchParams(window.location.search).get('saison')
  } catch {
    /* ohne window.location (SSR/Tests) keine Vorschau */
  }
  if (wert !== null) {
    wert = wert.trim().toLowerCase()
    if (wert === 'auto' || wert === '') sessionStorage.removeItem(VORSCHAU_SCHLUESSEL)
    else if (wert === 'aus' || SAISONS[wert]) sessionStorage.setItem(VORSCHAU_SCHLUESSEL, wert)
  }
  const gespeichert = sessionStorage.getItem(VORSCHAU_SCHLUESSEL)
  if (gespeichert === 'aus') vorschau.value = null
  else if (gespeichert && SAISONS[gespeichert]) vorschau.value = gespeichert
  else vorschau.value = undefined
}

export const saison = computed(() => (vorschau.value !== undefined ? vorschau.value : kalender.value))
export const saisonInfo = computed(() => (saison.value ? SAISONS[saison.value] : null))

// ── Darf gerade etwas fallen? ───────────────────────────────────────────────
//
// Partikel nur, wenn die Seite fertig geladen ist und der Nutzer keine
// „reduzierte Bewegung" eingestellt hat. Bei reduzierter Bewegung zeigen wir
// GAR KEINE Partikel statt stehender — stehende Flocken sehen aus wie Dreck auf
// dem Bildschirm. Leiste, Mütze und Gruß bleiben trotzdem.
//
// Pausiert wird bei verstecktem Tab und solange ein Menü oder Dialog offen ist
// (Quasar hängt beide als `q-portal--menu--N` / `q-portal--dialog--N` an den
// <body>; Tooltips und Notifys zählen bewusst nicht).

const geladen = ref(false)
const reduziert = ref(false)
const versteckt = ref(false)
const overlayOffen = ref(false)

// Eigener Ausschalter pro Gerät (Konto-Menü), wie die Theme-Wahl: Seit die
// Deko auf allen Seiten schneit, soll niemand dafür die Systemeinstellung
// „reduzierte Bewegung" bemühen müssen. Aus sind nur die Partikel — Leiste,
// Mütze und Gruß bleiben.
const PARTIKEL_AUS_SCHLUESSEL = 'vtbSaisonPartikelAus'

function partikelAusLesen() {
  try {
    return localStorage.getItem(PARTIKEL_AUS_SCHLUESSEL) === '1'
  } catch {
    return false
  }
}

export const partikelAus = ref(partikelAusLesen())

export function setPartikelAus(aus) {
  partikelAus.value = !!aus
  try {
    if (aus) localStorage.setItem(PARTIKEL_AUS_SCHLUESSEL, '1')
    else localStorage.removeItem(PARTIKEL_AUS_SCHLUESSEL)
  } catch {
    /* ohne localStorage gilt die Wahl nur bis zum Neuladen */
  }
}

export const partikelErlaubt = computed(() => geladen.value && !reduziert.value && !partikelAus.value)
// Fürs Konto-Menü: dort steht der Schalter dann still auf „aus".
export const bewegungReduziert = computed(() => reduziert.value)
export const partikelPause = computed(() => versteckt.value || overlayOffen.value)

const OVERLAY_SELEKTOR = '[id^="q-portal--menu"], [id^="q-portal--dialog"]'

let gestartet = false

export function startSaison() {
  if (gestartet) return
  gestartet = true

  vorschauLesen()

  // Tageswechsel mitnehmen (wer die App über Mitternacht offen hat).
  setInterval(() => {
    kalender.value = saisonAm()
  }, 5 * 60 * 1000)

  if (document.readyState === 'complete') geladen.value = true
  else window.addEventListener('load', () => (geladen.value = true), { once: true })

  const bewegung = window.matchMedia('(prefers-reduced-motion: reduce)')
  reduziert.value = bewegung.matches
  bewegung.addEventListener('change', (e) => (reduziert.value = e.matches))

  versteckt.value = document.hidden
  document.addEventListener('visibilitychange', () => (versteckt.value = document.hidden))

  const overlayPruefen = () => {
    overlayOffen.value = document.querySelector(OVERLAY_SELEKTOR) !== null
  }
  overlayPruefen()
  new MutationObserver(overlayPruefen).observe(document.body, { childList: true })
}
