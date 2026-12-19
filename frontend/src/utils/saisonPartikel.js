// Partikel-Engine der Saison-Deko (#223): Schnee, Goldfunken, kleines Feuerwerk.
//
// Bewusst ohne Bibliothek: ein <canvas>, ~30 Bilder/s, vorgerenderte weiche
// Punkte (drawImage statt shadowBlur — das ist auf schwachen Handys der
// Unterschied zwischen ruhig und ruckelig). Die Engine kennt kein Vue; die
// Komponente SaisonHimmel.vue startet/stoppt sie und hängt sie ans DOM.
//
// Flocken fallen nur durch und bleiben nirgends liegen — keine „Schneehauben"
// auf Knöpfen, die wie Pixelfehler aussehen.

const BILDABSTAND_MS = 1000 / 30

// Farben je Untergrund. Auf weißem Grund wären weiße Flocken unsichtbar, dort
// schneit es hell eisblau; auf dem VTB-Gelb gehen goldene Funken unter, dort
// funkeln sie weiß mit etwas Bernstein.
const FARBEN = {
  dunkel: { schnee: ['#ffffff'], funken: ['#ffcc3d', '#ffe39a', '#fff6dc'] },
  hell: { schnee: ['#8dbbe6', '#a3c9ec'], funken: ['#f2b705', '#e0a100', '#ffcc3d'] },
  gelb: { schnee: ['#ffffff'], funken: ['#ffffff', '#fff8d6', '#c98a00'] },
}

const zufall = (von, bis) => von + Math.random() * (bis - von)
const wahl = (liste) => liste[Math.floor(Math.random() * liste.length)]

// Weicher runder Punkt als Sprite: voller Kern, sanft auslaufender Rand.
const spriteCache = new Map()
function punktSprite(farbe) {
  let sprite = spriteCache.get(farbe)
  if (sprite) return sprite
  const g = 32
  sprite = document.createElement('canvas')
  sprite.width = sprite.height = g
  const ctx = sprite.getContext('2d')
  const verlauf = ctx.createRadialGradient(g / 2, g / 2, 0, g / 2, g / 2, g / 2)
  // Rand in derselben Farbe auslaufen lassen (nicht nach transparentem Weiß),
  // sonst bekommen die eisblauen Flocken einen hellen Saum.
  const [r, gr, bl] = [1, 3, 5].map((i) => parseInt(farbe.slice(i, i + 2), 16))
  verlauf.addColorStop(0, farbe)
  verlauf.addColorStop(0.4, farbe)
  verlauf.addColorStop(1, `rgba(${r},${gr},${bl},0)`)
  ctx.fillStyle = verlauf
  ctx.fillRect(0, 0, g, g)
  spriteCache.set(farbe, sprite)
  return sprite
}

export class SaisonPartikel {
  /**
   * @param {HTMLCanvasElement} canvas
   * @param {{ art?: 'schnee'|'funken', feuerwerk?: boolean, grund?: 'dunkel'|'hell'|'gelb', dichte?: number }} optionen
   */
  constructor(canvas, optionen = {}) {
    this.canvas = canvas
    this.ctx = canvas.getContext('2d')
    this.optionen = { art: 'schnee', feuerwerk: false, grund: 'dunkel', dichte: 1, ...optionen }
    this.breite = 0
    this.hoehe = 0
    this.teilchen = []
    this.funkenflug = [] // Raketen + Feuerwerksfunken
    this.zeit = 0
    this.naechstesFeuerwerk = zufall(1.5, 3)
    this.laeuft = false
    this.letzterFrame = 0
    this.letzterTick = 0
    this.raf = 0
    this._schleife = this._schleife.bind(this)

    this.beobachter = new ResizeObserver(() => this.groesseAnpassen())
    this.beobachter.observe(canvas)
    this.groesseAnpassen()
  }

  setzeOptionen(optionen) {
    const artNeu = optionen.art && optionen.art !== this.optionen.art
    const grundNeu = optionen.grund && optionen.grund !== this.optionen.grund
    this.optionen = { ...this.optionen, ...optionen }
    if (artNeu) {
      this.teilchen = []
      this.funkenflug = []
    } else if (grundNeu) {
      // Theme gewechselt: Flocken behalten ihre Bahn, nur die Farbe passt sich an.
      const farben = (FARBEN[this.optionen.grund] || FARBEN.dunkel)[this.optionen.art]
      for (const t of this.teilchen) t.farbe = wahl(farben)
    }
    this._auffuellen(artNeu)
  }

  groesseAnpassen() {
    const rect = this.canvas.getBoundingClientRect()
    const dpr = Math.min(window.devicePixelRatio || 1, 2)
    const b = Math.round(rect.width)
    const h = Math.round(rect.height)
    if (!b || !h) return
    if (this.breite && this.hoehe) {
      // Vorhandene Teilchen mitskalieren, statt neu zu würfeln — sonst
      // „springt" der Schnee bei jeder Größenänderung.
      const fx = b / this.breite
      const fy = h / this.hoehe
      for (const t of this.teilchen) {
        t.x *= fx
        t.y *= fy
      }
    }
    this.breite = b
    this.hoehe = h
    this.canvas.width = Math.round(b * dpr)
    this.canvas.height = Math.round(h * dpr)
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    this._auffuellen(this.teilchen.length === 0)
    if (!this.laeuft) this._zeichnen()
  }

  start() {
    if (this.laeuft) return
    this.laeuft = true
    this.letzterTick = 0
    this.raf = requestAnimationFrame(this._schleife)
  }

  stop() {
    this.laeuft = false
    cancelAnimationFrame(this.raf)
  }

  zerstoeren() {
    this.stop()
    this.beobachter.disconnect()
    this.teilchen = []
    this.funkenflug = []
  }

  // ── intern ────────────────────────────────────────────────────────────────

  // Anzahl nach Fläche: in der 50px-Kopfleiste eine Handvoll, im oberen
  // Seitendrittel etwas mehr — beides bewusst dezent.
  _sollAnzahl() {
    const flaeche = this.breite * this.hoehe
    const schnee = this.optionen.art === 'schnee'
    const proTeilchen = schnee ? 4200 : 9000
    const max = schnee ? 140 : 70
    const n = Math.round((flaeche / proTeilchen) * this.optionen.dichte)
    // Kleine Untergrenze: Kopfleiste und das schmale Wappenfeld im Menü sollen
    // gleich dicht verschneit sein — eine feste Mindestzahl würde das kleine
    // Feld überproportional füllen.
    return Math.max(schnee ? 4 : 3, Math.min(max, n))
  }

  _auffuellen(verteilt) {
    if (!this.breite) return
    const soll = this._sollAnzahl()
    if (this.teilchen.length > soll) this.teilchen.length = soll
    while (this.teilchen.length < soll) this.teilchen.push(this._neuesTeilchen(verteilt))
  }

  // verteilt = beim Start über die ganze Höhe streuen, sonst oben einsetzen.
  _neuesTeilchen(verteilt) {
    const farben = FARBEN[this.optionen.grund] || FARBEN.dunkel
    if (this.optionen.art === 'schnee') {
      const d = zufall(1, 2.5) // Durchmesser in CSS-px
      const tiefe = (d - 1) / 1.5 // 0 = klein/fern, 1 = groß/nah
      return {
        x: zufall(0, this.breite),
        y: verteilt ? zufall(0, this.hoehe) : zufall(-12, -2),
        d,
        vy: 10 + tiefe * 16 + zufall(0, 6), // px/s — langsam
        schaukelWeite: zufall(4, 12),
        schaukelTempo: zufall(0.5, 1.2),
        phase: zufall(0, Math.PI * 2),
        alpha: 0.55 + tiefe * 0.4,
        farbe: wahl(farben.schnee),
      }
    }
    const d = zufall(1, 2.4)
    return {
      x: zufall(0, this.breite),
      y: verteilt ? zufall(0, this.hoehe) : zufall(-10, -2),
      d,
      vy: zufall(6, 16),
      schaukelWeite: zufall(2, 6),
      schaukelTempo: zufall(0.4, 0.9),
      phase: zufall(0, Math.PI * 2),
      funkelTempo: zufall(2, 5),
      funkelPhase: zufall(0, Math.PI * 2),
      alpha: 1,
      farbe: wahl(farben.funken),
    }
  }

  _schleife(jetzt) {
    if (!this.laeuft) return
    this.raf = requestAnimationFrame(this._schleife)
    // Auf ~30 Bilder/s drosseln — für langsam fallenden Schnee reicht das
    // völlig und halbiert die Last auf 60/120-Hz-Displays.
    if (this.letzterFrame && jetzt - this.letzterFrame < BILDABSTAND_MS - 2) return
    this.letzterFrame = jetzt
    // Nach einer Pause nicht den ganzen Rückstand auf einmal nachholen.
    const dt = this.letzterTick ? Math.min((jetzt - this.letzterTick) / 1000, 0.1) : 1 / 30
    this.letzterTick = jetzt
    this._bewegen(dt)
    this._zeichnen()
  }

  _bewegen(dt) {
    this.zeit += dt
    const b = this.breite
    const h = this.hoehe
    // Ganz leichter, langsam wechselnder Wind — die Flocken fallen nicht stur
    // senkrecht, ohne dass es nach Sturm aussieht.
    const wind = Math.sin(this.zeit * 0.07) * 4 + 2

    for (let i = 0; i < this.teilchen.length; i++) {
      const t = this.teilchen[i]
      t.y += t.vy * dt
      t.x += wind * dt * (0.5 + t.d / 2.5)
      if (t.y - t.d > h) {
        this.teilchen[i] = this._neuesTeilchen(false)
        continue
      }
      if (t.x < -20) t.x += b + 40
      else if (t.x > b + 20) t.x -= b + 40
    }

    if (this.optionen.feuerwerk) this._feuerwerkBewegen(dt)
    else if (this.funkenflug.length) this.funkenflug = []
  }

  // ── Feuerwerk ─────────────────────────────────────────────────────────────
  //
  // Ab und zu (alle 4–9 s) steigt eine kleine Rakete auf und zerplatzt in
  // einem Kranz aus Goldfunken. In der flachen Kopfleiste ohne Rakete, nur
  // ein kleiner Kranz.

  _feuerwerkBewegen(dt) {
    this.naechstesFeuerwerk -= dt
    if (this.naechstesFeuerwerk <= 0) {
      this.naechstesFeuerwerk = zufall(4, 9)
      this._feuerwerkStarten()
    }

    const ueberlebende = []
    for (const f of this.funkenflug) {
      f.alter += dt
      if (f.rakete) {
        f.y += f.vy * dt
        f.x += f.vx * dt
        f.vy += 40 * dt // bremst langsam ab
        if (f.y <= f.zielY || f.vy >= -15) {
          this._zerplatzen(f.x, f.y, f.radius)
          continue
        }
      } else if (f.blitz) {
        if (f.alter >= f.leben) continue
      } else {
        const bremse = Math.pow(0.12, dt)
        f.vx *= bremse
        f.vy = f.vy * bremse + f.schwere * dt
        f.px = f.x
        f.py = f.y
        f.x += f.vx * dt
        f.y += f.vy * dt
        if (f.alter >= f.leben) continue
      }
      ueberlebende.push(f)
    }
    this.funkenflug = ueberlebende
  }

  _feuerwerkStarten() {
    const b = this.breite
    const h = this.hoehe
    const flach = h < 120
    const radius = flach ? Math.max(10, h * 0.32) : Math.min(70, Math.max(30, h * 0.22))
    const x = zufall(b * 0.12, b * 0.88)
    const zielY = flach ? zufall(h * 0.3, h * 0.6) : zufall(h * 0.15, h * 0.45)
    if (flach) {
      this._zerplatzen(x, zielY, radius)
      return
    }
    const startY = h * 0.95
    const dauer = zufall(0.7, 1)
    this.funkenflug.push({
      rakete: true,
      x,
      y: startY,
      vx: zufall(-12, 12),
      vy: -(startY - zielY) / dauer - 20,
      zielY,
      radius,
      alter: 0,
    })
  }

  _zerplatzen(x, y, radius) {
    const farben = (FARBEN[this.optionen.grund] || FARBEN.dunkel).funken
    const anzahl = radius < 20 ? 16 : 30
    const grundfarbe = wahl(farben)
    // Blitz in der Mitte
    this.funkenflug.push({ blitz: true, x, y, radius, alter: 0, leben: 0.25, farbe: grundfarbe })
    for (let i = 0; i < anzahl; i++) {
      const winkel = (i / anzahl) * Math.PI * 2 + zufall(-0.12, 0.12)
      const tempo = radius * zufall(2.1, 2.6)
      this.funkenflug.push({
        x,
        y,
        px: x,
        py: y,
        vx: Math.cos(winkel) * tempo,
        vy: Math.sin(winkel) * tempo,
        schwere: radius * 0.9,
        alter: 0,
        leben: zufall(0.9, 1.4),
        d: radius < 20 ? 1.2 : 1.6,
        farbe: Math.random() < 0.75 ? grundfarbe : wahl(farben),
      })
    }
  }

  // ── Zeichnen ──────────────────────────────────────────────────────────────

  _zeichnen() {
    const ctx = this.ctx
    ctx.clearRect(0, 0, this.breite, this.hoehe)
    const funken = this.optionen.art === 'funken'

    for (const t of this.teilchen) {
      const x = t.x + Math.sin(this.zeit * t.schaukelTempo + t.phase) * t.schaukelWeite
      let alpha = t.alpha
      if (funken) {
        // Funkeln: Helligkeit pulsiert; auf dem Höhepunkt kurz ein Kreuzchen.
        const f = 0.5 + 0.5 * Math.sin(this.zeit * t.funkelTempo + t.funkelPhase)
        alpha = 0.25 + 0.75 * f
        if (f > 0.93 && t.d > 1.8) this._kreuzchen(x, t.y, t.d * 2.6, t.farbe, (f - 0.93) / 0.07)
      }
      // Sprite mit weichem Rand: doppelter Durchmesser, damit der volle Kern
      // ungefähr dem gewünschten Durchmesser entspricht.
      const s = t.d * 2.2
      ctx.globalAlpha = alpha
      ctx.drawImage(punktSprite(t.farbe), x - s / 2, t.y - s / 2, s, s)
    }

    for (const f of this.funkenflug) {
      if (f.rakete) {
        ctx.globalAlpha = 0.9
        const s = 4
        ctx.drawImage(punktSprite('#fff6dc'), f.x - s / 2, f.y - s / 2, s, s)
        // kurzer Schweif
        ctx.globalAlpha = 0.35
        ctx.strokeStyle = '#ffcc3d'
        ctx.lineWidth = 1
        ctx.beginPath()
        ctx.moveTo(f.x, f.y)
        ctx.lineTo(f.x - f.vx * 0.06, f.y - f.vy * 0.06)
        ctx.stroke()
      } else if (f.blitz) {
        const anteil = Math.min(f.alter / f.leben, 1)
        const s = f.radius * (0.4 + anteil * 0.8)
        ctx.globalAlpha = 0.45 * (1 - anteil)
        ctx.drawImage(punktSprite(f.farbe), f.x - s / 2, f.y - s / 2, s, s)
      } else {
        const rest = 1 - f.alter / f.leben
        ctx.globalAlpha = Math.max(0, rest * rest)
        ctx.strokeStyle = f.farbe
        ctx.lineWidth = f.d * 0.8
        ctx.beginPath()
        ctx.moveTo(f.px - (f.x - f.px) * 2, f.py - (f.y - f.py) * 2)
        ctx.lineTo(f.x, f.y)
        ctx.stroke()
        const s = f.d * 2.2
        ctx.drawImage(punktSprite(f.farbe), f.x - s / 2, f.y - s / 2, s, s)
      }
    }
    ctx.globalAlpha = 1
  }

  _kreuzchen(x, y, laenge, farbe, staerke) {
    const ctx = this.ctx
    ctx.globalAlpha = 0.7 * staerke
    ctx.fillStyle = farbe
    ctx.fillRect(x - laenge / 2, y - 0.35, laenge, 0.7)
    ctx.fillRect(x - 0.35, y - laenge / 2, 0.7, laenge)
  }
}
