"""Datenmodell für Terminserien (#95, Schema v70).

Eine Serie ist die wiederkehrende Vorlage je Mannschaft (nur training/sonstiges,
keine Spiel-Serien), aus der konkrete `termine`-Instanzen rollierend
materialisiert werden. `start_datum` ist der Anker und definiert Wochentag UND
Phase; `intervall_wochen` den Takt (1 = wöchentlich, 2 = 14-täglich, Schema
v121). Beide sind an der Serie fix — ein Wechsel teilt sie (alte endet, neue
beginnt, s. TerminSerieRepository.teilen); `ende_datum` optional
(offenes Ende). `materialisiert_bis` ist das Wasserzeichen
des Generators und wird nie rückwärts bewegt, damit gelöschte/abgesagte
Instanzen nie neu erzeugt werden.
"""
from dataclasses import dataclass
from typing import Optional


@dataclass
class TerminSerie:
    id: int
    mannschaft_id: int
    typ: str                          # 'training' | 'sonstiges'
    beginn_zeit: str                  # 'HH:MM' (lokale Wandzeit)
    ende_zeit: Optional[str]          # dito, optional
    ort: Optional[str]
    spielstaette_id: int              # Pflicht ab v80; Instanzen erben sie
    treffpunkt: Optional[str]
    treffpunkt_zeit: Optional[str]    # 'HH:MM'
    beschreibung: Optional[str]
    start_datum: str                  # 'YYYY-MM-DD' (Anker = Wochentag + Phase)
    intervall_wochen: int             # 1 = wöchentlich, 2 = 14-täglich
    ende_datum: Optional[str]         # 'YYYY-MM-DD', None = offenes Ende
    materialisiert_bis: str           # 'YYYY-MM-DD' (Wasserzeichen)
    version: int
    created_at: str
    created_by: str
    updated_at: str
    updated_by: str
    deleted_at: Optional[str] = None
    deleted_by: Optional[str] = None
