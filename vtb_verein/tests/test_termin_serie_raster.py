"""Datumsraster beim Teilen einer Terminserie (termin_serie_repository.py).

Reine Rechenfunktionen, ohne Datenbank: Wo beginnt die Fortsetzung, und wann gilt
das Wasserzeichen der alten Serie für die neue mit?
"""
from app.db.termin_serie_repository import (
    _im_raster, _raster_teilmenge, erstes_datum_ab, erster_wochentag_ab,
)

# 2026-12-01 ist ein Dienstag.
DI = "2026-12-01"


def test_erstes_datum_ab_woechentlich():
    assert erstes_datum_ab(DI, 1, "2026-12-08") == "2026-12-08"      # Stichtag ist Serientag
    assert erstes_datum_ab(DI, 1, "2026-12-09") == "2026-12-15"


def test_erstes_datum_ab_haelt_die_phase_bei_14_taegig():
    assert erstes_datum_ab(DI, 2, "2026-12-08") == "2026-12-15"      # 08. ist Lückenwoche
    assert erstes_datum_ab(DI, 2, "2026-12-15") == "2026-12-15"


def test_erstes_datum_ab_vor_dem_start():
    assert erstes_datum_ab(DI, 2, "2026-11-20") == DI


def test_erster_wochentag_ab():
    assert erster_wochentag_ab("2026-12-09", 2) == "2026-12-09"      # Mi → Mi
    assert erster_wochentag_ab("2026-12-09", 1) == "2026-12-15"      # Mi → nächster Di
    assert erster_wochentag_ab("2026-12-09", 6) == "2026-12-13"      # Mi → So


def test_im_raster():
    assert _im_raster("2026-12-15", DI, 2)
    assert not _im_raster("2026-12-08", DI, 2)
    assert not _im_raster("2026-11-17", DI, 1)                       # vor dem Anker


def test_raster_teilmenge():
    assert _raster_teilmenge("2026-12-15", 1, DI, 1)                 # gleiches Raster
    assert _raster_teilmenge("2026-12-15", 2, DI, 1)                 # wöchentlich → 14-täglich
    assert _raster_teilmenge("2026-12-15", 2, DI, 2)                 # gleiche Phase
    assert not _raster_teilmenge("2026-12-08", 2, DI, 2)             # andere Phase
    assert not _raster_teilmenge("2026-12-15", 1, DI, 2)             # 14-täglich → wöchentlich
    assert not _raster_teilmenge("2026-12-16", 1, DI, 1)             # anderer Wochentag
