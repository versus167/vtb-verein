#!/usr/bin/env python3
"""
Teamkasse: Meldung von Fremdbuchungen – für den Sidecar `clubdeckel-meldung`.

Bucht jemand auf ein Teamkassen-Konto, das nicht seins ist (Wart am Tresen,
Zahlung, An-/Verkauf, Sammlung, Storno), merkt die App das vor. Dieser Lauf
schickt dem Kontoinhaber eine Sammelmeldung, sobald auf seinem Konto
CLUBDECKEL_MELDUNG_RUHE_MINUTES (Vorgabe 30) lang nichts Neues dazukam – so wird
aus einem Abend am Tresen eine Nachricht statt einer je Strich.

Jeder Lauf ist billig und idempotent (abgehakt wird in der DB), deshalb einfach
bei jedem Tick: Nichts fällig heißt still enden.

Die DB kommt aus VTB_DATABASE_URL (Env/.env).

Beispiele:
  ./venv/bin/python tools/clubdeckel_meldung_lauf.py --trocken
  ./venv/bin/python tools/clubdeckel_meldung_lauf.py --ruhe-minuten 0
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'vtb_verein'))

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT, '.env'))
except Exception:
    pass

from app.db.datastore import VereinsDB
from app.services import clubdeckel_meldung_service as meldung


def _ruhe_minuten() -> int:
    """Unsinnige Werte fallen auf die Vorgabe zurück, damit ein Tippfehler in der
    `.env` nicht jeden Strich einzeln verschickt."""
    try:
        minuten = int(os.environ.get('CLUBDECKEL_MELDUNG_RUHE_MINUTES',
                                     str(meldung.RUHE_MINUTEN)))
    except ValueError:
        return meldung.RUHE_MINUTEN
    return minuten if minuten >= 0 else meldung.RUHE_MINUTEN


def main() -> int:
    ap = argparse.ArgumentParser(description="Teamkasse: Fremdbuchungen melden")
    ap.add_argument('--database-url', default=os.environ.get('VTB_DATABASE_URL'))
    ap.add_argument('--ruhe-minuten', type=int, default=None,
                    help=f'Ruhepause je Konto (Vorgabe aus Env, sonst '
                         f'{meldung.RUHE_MINUTEN})')
    ap.add_argument('--trocken', action='store_true',
                    help='nur anzeigen, was rausginge – nichts verschicken, nichts abhaken')
    ap.add_argument('--quiet', action='store_true', help='nur Fehler ausgeben')
    args = ap.parse_args()

    if not args.database_url:
        print("FEHLER: VTB_DATABASE_URL fehlt (Env/.env oder --database-url).", file=sys.stderr)
        return 2

    def log(msg):
        if not args.quiet:
            print(msg)

    ruhe = args.ruhe_minuten if args.ruhe_minuten is not None else _ruhe_minuten()
    db = VereinsDB(args.database_url)
    try:
        stat = meldung.run_meldungslauf(db, ruhe, trocken=args.trocken, log=log)
    except Exception as e:                      # noqa: BLE001 – Lauf soll sprechen, nicht crashen
        print(f"FEHLER: {e}", file=sys.stderr)
        return 1
    finally:
        db.close()
    # Nichts fällig: still bleiben, sonst stünde alle paar Minuten eine Zeile im Log.
    if stat['konten']:
        log(f"✓ {stat['konten']} Konto/Konten: {stat['gesendet']} gemeldet, "
            f"{stat['aufgehoben']} aufgehoben, {stat['ohne_empfaenger']} ohne Empfänger, "
            f"{stat['fehlgeschlagen']} fehlgeschlagen.")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
