// Saison-Deko (#223) früh starten: Die Vorschau `?saison=…` muss gelesen werden,
// bevor der Router (z. B. über den Login-Umweg) die Query verwirft.
import { startSaison } from 'src/composables/useSaison'

export default () => {
  startSaison()
}
