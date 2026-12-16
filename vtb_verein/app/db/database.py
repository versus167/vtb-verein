'''
PostgreSQL database connection and schema management.
Rewritten 2026-05-18: sqlite3 → psycopg3, single consolidated schema (v15).
'''

import logging
import os
import secrets
import bcrypt
from contextlib import contextmanager

logger = logging.getLogger(__name__)

import psycopg
from psycopg.rows import dict_row

from app.db.base_repository import in_sammeltransaktion

SCHEMA_VERSION = 128


# ---------------------------------------------------------------------------
# Audit-Trigger-Funktionen, die zwischen Frischaufbau (_create_trigger_functions)
# und der Migration v45→v46 geteilt werden, damit beide Pfade garantiert die
# gleiche Spaltenmenge schreiben (Fibu-Export-Spalten + Konten-Stammdaten).
# ---------------------------------------------------------------------------

_FN_FIBU_EXPORTE_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_fibu_exporte_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO fibu_exporte_history (
            id, version, exportiert_am, exportiert_von, dateiname, format,
            anzahl_positionen, summe_cent, storno_von_export_id, belegnummer_schema,
            created_at, created_by, deleted_at, deleted_by
        ) VALUES (
            NEW.id, NEW.version, NEW.exportiert_am, NEW.exportiert_von, NEW.dateiname, NEW.format,
            NEW.anzahl_positionen, NEW.summe_cent, NEW.storno_von_export_id, NEW.belegnummer_schema,
            NEW.created_at, NEW.created_by, NEW.deleted_at, NEW.deleted_by
        );
        RETURN NEW;
    END; $$;
"""

# Un-Export nimmt einen Lauf zurück (Soft-Delete des Headers) → UPDATE muss in die History.
_FN_FIBU_EXPORTE_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_fibu_exporte_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO fibu_exporte_history (
                id, version, exportiert_am, exportiert_von, dateiname, format,
                anzahl_positionen, summe_cent, storno_von_export_id, belegnummer_schema,
                created_at, created_by, deleted_at, deleted_by
            ) VALUES (
                NEW.id, NEW.version, NEW.exportiert_am, NEW.exportiert_von, NEW.dateiname, NEW.format,
                NEW.anzahl_positionen, NEW.summe_cent, NEW.storno_von_export_id, NEW.belegnummer_schema,
                NEW.created_at, NEW.created_by, NEW.deleted_at, NEW.deleted_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

# Un-Export/Umbenennen eines Kassenbuch-Exports = versionierter UPDATE → in die History.
# (Der INSERT-Trigger fn_kassenbuch_exporte_audit_insert wird inline in
#  _create_trigger_functions definiert; hier fehlte bislang das UPDATE-Pendant.)
_FN_KASSENBUCH_EXPORTE_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_kassenbuch_exporte_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO kassenbuch_exporte_history (
                id, version, kasse_id, zeitraum_von, zeitraum_bis,
                exportiert_am, exportiert_von, dateiname, format, anzahl_buchungen,
                created_at, created_by, deleted_at, deleted_by
            ) VALUES (
                NEW.id, NEW.version, NEW.kasse_id, NEW.zeitraum_von, NEW.zeitraum_bis,
                NEW.exportiert_am, NEW.exportiert_von, NEW.dateiname, NEW.format, NEW.anzahl_buchungen,
                NEW.created_at, NEW.created_by, NEW.deleted_at, NEW.deleted_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

# Audit-Trigger für kassen / kassen_kategorien / kassenbuch_exporte-INSERT als geteilte
# Konstanten – identischer Funktionsrumpf im Frischaufbau UND in den Migrationen (v62/v64),
# damit fresh- und migrierte DBs byte-identische pg_proc.prosrc haben.
_FN_KASSEN_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_kassen_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO kassen_history (
            id, version, name, beschreibung, anfangsbestand_cent, anfangsbestand_ab, abteilung_id, sachkonto,
            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
        ) VALUES (
            NEW.id, NEW.version, NEW.name, NEW.beschreibung, NEW.anfangsbestand_cent, NEW.anfangsbestand_ab, NEW.abteilung_id, NEW.sachkonto,
            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
        );
        RETURN NEW;
    END; $$;
"""

_FN_KASSEN_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_kassen_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO kassen_history (
                id, version, name, beschreibung, anfangsbestand_cent, anfangsbestand_ab, abteilung_id, sachkonto,
                created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
            ) VALUES (
                NEW.id, NEW.version, NEW.name, NEW.beschreibung, NEW.anfangsbestand_cent, NEW.anfangsbestand_ab, NEW.abteilung_id, NEW.sachkonto,
                NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

_FN_KASSENBUCH_EXPORTE_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_kassenbuch_exporte_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO kassenbuch_exporte_history (
            id, version, kasse_id, zeitraum_von, zeitraum_bis,
            exportiert_am, exportiert_von, dateiname, format, anzahl_buchungen,
            created_at, created_by, deleted_at, deleted_by
        ) VALUES (
            NEW.id, NEW.version, NEW.kasse_id, NEW.zeitraum_von, NEW.zeitraum_bis,
            NEW.exportiert_am, NEW.exportiert_von, NEW.dateiname, NEW.format, NEW.anzahl_buchungen,
            NEW.created_at, NEW.created_by, NEW.deleted_at, NEW.deleted_by
        );
        RETURN NEW;
    END; $$;
"""

_FN_KASSEN_KATEGORIEN_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_kassen_kategorien_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO kassen_kategorien_history (
            id, version, kasse_id, name, loest_zaehlung_aus, gegenkonto, kostentraeger,
            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
        ) VALUES (
            NEW.id, NEW.version, NEW.kasse_id, NEW.name, NEW.loest_zaehlung_aus, NEW.gegenkonto, NEW.kostentraeger,
            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
        );
        RETURN NEW;
    END; $$;
"""

_FN_KASSEN_KATEGORIEN_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_kassen_kategorien_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO kassen_kategorien_history (
                id, version, kasse_id, name, loest_zaehlung_aus, gegenkonto, kostentraeger,
                created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
            ) VALUES (
                NEW.id, NEW.version, NEW.kasse_id, NEW.name, NEW.loest_zaehlung_aus, NEW.gegenkonto, NEW.kostentraeger,
                NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

# --- Audit für die Konfig-Tabellen (v61) ---------------------------------------
# Single-Row-/Config-Tabellen bekommen dasselbe versions-gategetriggerte History-
# Muster wie die Domänentabellen: jede versionsändernde Schreibung landet als
# Snapshot in *_history. fibu_/beitrag_einstellungen sind Single-Row (id=1, nie
# gelöscht → kein deleted_*); prune_einstellungen wird per Soft-Delete geführt.
_FIBU_EINSTELLUNGEN_COLS = (
    "id, version, debitor_konto_basis, default_gegenkonto, default_steuerschluessel, "
    "verein_kostenstelle, default_kostentraeger, ul_aufwand_konto, ul_kreditor_konto_basis, "
    "kassendifferenz_gegenkonto, rechnung_kreditor_konto, "
    "sepa_glaeubiger_id, sepa_glaeubiger_name, sepa_iban, sepa_bic, sepa_vorlauftage, "
    "created_at, created_by, updated_at, updated_by"
)
_FIBU_EINSTELLUNGEN_VALS = ", ".join(
    "NEW." + c.strip() for c in _FIBU_EINSTELLUNGEN_COLS.split(","))

_FN_FIBU_EINSTELLUNGEN_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_fibu_einstellungen_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO fibu_einstellungen_history ({_FIBU_EINSTELLUNGEN_COLS})
        VALUES ({_FIBU_EINSTELLUNGEN_VALS});
        RETURN NEW;
    END; $$;
"""

_FN_FIBU_EINSTELLUNGEN_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_fibu_einstellungen_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO fibu_einstellungen_history ({_FIBU_EINSTELLUNGEN_COLS})
            VALUES ({_FIBU_EINSTELLUNGEN_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_FN_BEITRAG_EINSTELLUNGEN_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_beitrag_einstellungen_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO beitrag_einstellungen_history (
            id, version, quartale_rueckschau,
            created_at, created_by, updated_at, updated_by
        ) VALUES (
            NEW.id, NEW.version, NEW.quartale_rueckschau,
            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by
        );
        RETURN NEW;
    END; $$;
"""

_FN_BEITRAG_EINSTELLUNGEN_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_beitrag_einstellungen_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO beitrag_einstellungen_history (
                id, version, quartale_rueckschau,
                created_at, created_by, updated_at, updated_by
            ) VALUES (
                NEW.id, NEW.version, NEW.quartale_rueckschau,
                NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

_FN_PRUNE_EINSTELLUNGEN_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_prune_einstellungen_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO prune_einstellungen_history (
            entity, version, retention_days, keep_min, history_retention_days,
            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
        ) VALUES (
            NEW.entity, NEW.version, NEW.retention_days, NEW.keep_min, NEW.history_retention_days,
            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
        );
        RETURN NEW;
    END; $$;
"""

_FN_PRUNE_EINSTELLUNGEN_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_prune_einstellungen_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO prune_einstellungen_history (
                entity, version, retention_days, keep_min, history_retention_days,
                created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
            ) VALUES (
                NEW.entity, NEW.version, NEW.retention_days, NEW.keep_min, NEW.history_retention_days,
                NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

_FN_ABTEILUNG_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_abteilung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO abteilung_history (
            id, version, name, kuerzel, beschreibung, kostenstelle,
            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
        ) VALUES (
            NEW.id, NEW.version, NEW.name, NEW.kuerzel, NEW.beschreibung, NEW.kostenstelle,
            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
        );
        RETURN NEW;
    END; $$;
"""

_FN_ABTEILUNG_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_abteilung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO abteilung_history (
                id, version, name, kuerzel, beschreibung, kostenstelle,
                created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
            ) VALUES (
                NEW.id, NEW.version, NEW.name, NEW.kuerzel, NEW.beschreibung, NEW.kostenstelle,
                NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

# Ohne `status`: Die Spalte ist seit v105 weg (aus „passiv" wurde eine Funktion).
# Die History behält ihre Spalte – sie ist der Beleg, was einmal galt.
_FN_MITGLIED_ABTEILUNG_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_mitglied_abteilung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO mitglied_abteilung_history (
            id, version, mitglied_id, abteilung_id, von, bis,
            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
        ) VALUES (
            NEW.id, NEW.version, NEW.mitglied_id, NEW.abteilung_id, NEW.von, NEW.bis,
            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
        );
        RETURN NEW;
    END; $$;
"""

_FN_MITGLIED_ABTEILUNG_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_mitglied_abteilung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO mitglied_abteilung_history (
                id, version, mitglied_id, abteilung_id, von, bis,
                created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
            ) VALUES (
                NEW.id, NEW.version, NEW.mitglied_id, NEW.abteilung_id, NEW.von, NEW.bis,
                NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

# „Passiv" als Funktion (v105). Aus beiden Pfaden gerufen — Frischaufbau und
# Migration —, damit eine neue Instanz denselben Schlüssel kennt wie eine
# gewachsene. Der Schlüssel folgt der Konvention des SPG-Imports.
_SEED_FUNKTION_PASSIV = """
    INSERT INTO funktion (key, name, beschreibung, created_by)
    SELECT 'passiv', 'Passiv',
           'Gehört der Abteilung an, macht aber nicht mit – zahlt keinen Abteilungsbeitrag. '
           'Ohne Abteilung: passiv im ganzen Verein.',
           'SYSTEM'
    WHERE NOT EXISTS (
        SELECT 1 FROM funktion WHERE key = 'passiv' AND deleted_at IS NULL
    )
"""

_FN_BEITRAGSREGEL_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO beitragsregel_history (
            id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
            gueltig_ab, gueltig_bis, bedingung_raw,
            zahler_typ,
            bedingung_funktionen, bedingung_funktion_abteilung_id, bedingung_abteilung_ids,
            ausnahme_funktionen, ausnahme_funktion_abteilung_id, ausnahme_abteilung_ids,
            bedingung_alter_min, bedingung_alter_max, gegenkonto, steuerschluessel,
            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
        ) VALUES (
            NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
            NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw,
            NEW.zahler_typ,
            NEW.bedingung_funktionen, NEW.bedingung_funktion_abteilung_id, NEW.bedingung_abteilung_ids,
            NEW.ausnahme_funktionen, NEW.ausnahme_funktion_abteilung_id, NEW.ausnahme_abteilung_ids,
            NEW.bedingung_alter_min, NEW.bedingung_alter_max, NEW.gegenkonto, NEW.steuerschluessel,
            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
        );
        RETURN NEW;
    END; $$;
"""

_FN_BEITRAGSREGEL_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO beitragsregel_history (
                id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                gueltig_ab, gueltig_bis, bedingung_raw,
                zahler_typ,
                bedingung_funktionen, bedingung_funktion_abteilung_id, bedingung_abteilung_ids,
                ausnahme_funktionen, ausnahme_funktion_abteilung_id, ausnahme_abteilung_ids,
                bedingung_alter_min, bedingung_alter_max, gegenkonto, steuerschluessel,
                created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
            ) VALUES (
                NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw,
                NEW.zahler_typ,
                NEW.bedingung_funktionen, NEW.bedingung_funktion_abteilung_id, NEW.bedingung_abteilung_ids,
                NEW.ausnahme_funktionen, NEW.ausnahme_funktion_abteilung_id, NEW.ausnahme_abteilung_ids,
                NEW.bedingung_alter_min, NEW.bedingung_alter_max, NEW.gegenkonto, NEW.steuerschluessel,
                NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

_FN_MITGLIED_MANNSCHAFT_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_mitglied_mannschaft_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO mitglied_mannschaft_history (
            id, version, mitglied_id, mannschaft_id, rolle, spitzname, von, bis,
            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
        ) VALUES (
            NEW.id, NEW.version, NEW.mitglied_id, NEW.mannschaft_id, NEW.rolle, NEW.spitzname, NEW.von, NEW.bis,
            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
        );
        RETURN NEW;
    END; $$;
"""

_FN_MITGLIED_MANNSCHAFT_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_mitglied_mannschaft_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO mitglied_mannschaft_history (
                id, version, mitglied_id, mannschaft_id, rolle, spitzname, von, bis,
                created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
            ) VALUES (
                NEW.id, NEW.version, NEW.mitglied_id, NEW.mannschaft_id, NEW.rolle, NEW.spitzname, NEW.von, NEW.bis,
                NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

_FN_GEBUEHR_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_gebuehr_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO gebuehr_history (
            id, version, name, abteilung_id, betrag, anlass, gueltig_ab, gueltig_bis,
            zahler_typ, bedingung_alter_min, bedingung_alter_max,
            gegenkonto, steuerschluessel, kostenstelle, kostentraeger,
            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
        ) VALUES (
            NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag, NEW.anlass, NEW.gueltig_ab, NEW.gueltig_bis,
            NEW.zahler_typ, NEW.bedingung_alter_min, NEW.bedingung_alter_max,
            NEW.gegenkonto, NEW.steuerschluessel, NEW.kostenstelle, NEW.kostentraeger,
            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
        );
        RETURN NEW;
    END; $$;
"""

_FN_GEBUEHR_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_gebuehr_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO gebuehr_history (
                id, version, name, abteilung_id, betrag, anlass, gueltig_ab, gueltig_bis,
                zahler_typ, bedingung_alter_min, bedingung_alter_max,
                gegenkonto, steuerschluessel, kostenstelle, kostentraeger,
                created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
            ) VALUES (
                NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag, NEW.anlass, NEW.gueltig_ab, NEW.gueltig_bis,
                NEW.zahler_typ, NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                NEW.gegenkonto, NEW.steuerschluessel, NEW.kostenstelle, NEW.kostentraeger,
                NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

_FN_BEITRAG_SOLLSTELLUNG_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_beitrag_sollstellung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO beitrag_sollstellung_history (
            id, version, mitglied_id, beitragsregel_id, zeitraum, betrag_soll,
            faelligkeitsdatum, status, bezahlt_am, kassenbuchung_id,
            exportiert_in_export_id, storno_exportiert_in_export_id,
            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
        ) VALUES (
            NEW.id, NEW.version, NEW.mitglied_id, NEW.beitragsregel_id, NEW.zeitraum, NEW.betrag_soll,
            NEW.faelligkeitsdatum, NEW.status, NEW.bezahlt_am, NEW.kassenbuchung_id,
            NEW.exportiert_in_export_id, NEW.storno_exportiert_in_export_id,
            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
        );
        RETURN NEW;
    END; $$;
"""

_FN_BEITRAG_SOLLSTELLUNG_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_beitrag_sollstellung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO beitrag_sollstellung_history (
                id, version, mitglied_id, beitragsregel_id, zeitraum, betrag_soll,
                faelligkeitsdatum, status, bezahlt_am, kassenbuchung_id,
                exportiert_in_export_id, storno_exportiert_in_export_id,
                created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
            ) VALUES (
                NEW.id, NEW.version, NEW.mitglied_id, NEW.beitragsregel_id, NEW.zeitraum, NEW.betrag_soll,
                NEW.faelligkeitsdatum, NEW.status, NEW.bezahlt_am, NEW.kassenbuchung_id,
                NEW.exportiert_in_export_id, NEW.storno_exportiert_in_export_id,
                NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

_FN_GEBUEHR_FORDERUNG_AUDIT_INSERT = """
    CREATE OR REPLACE FUNCTION fn_gebuehr_forderung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO gebuehr_forderung_history (
            id, version, mitglied_id, gebuehr_id, datum, betrag_soll, status, bezahlt_am, kassenbuchung_id,
            exportiert_in_export_id, storno_exportiert_in_export_id,
            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
        ) VALUES (
            NEW.id, NEW.version, NEW.mitglied_id, NEW.gebuehr_id, NEW.datum, NEW.betrag_soll, NEW.status, NEW.bezahlt_am, NEW.kassenbuchung_id,
            NEW.exportiert_in_export_id, NEW.storno_exportiert_in_export_id,
            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
        );
        RETURN NEW;
    END; $$;
"""

_FN_GEBUEHR_FORDERUNG_AUDIT_UPDATE = """
    CREATE OR REPLACE FUNCTION fn_gebuehr_forderung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO gebuehr_forderung_history (
                id, version, mitglied_id, gebuehr_id, datum, betrag_soll, status, bezahlt_am, kassenbuchung_id,
                exportiert_in_export_id, storno_exportiert_in_export_id,
                created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
            ) VALUES (
                NEW.id, NEW.version, NEW.mitglied_id, NEW.gebuehr_id, NEW.datum, NEW.betrag_soll, NEW.status, NEW.bezahlt_am, NEW.kassenbuchung_id,
                NEW.exportiert_in_export_id, NEW.storno_exportiert_in_export_id,
                NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
            );
        END IF;
        RETURN NEW;
    END; $$;
"""

# ---------------------------------------------------------------------------
# Mitglied-Audit-Trigger (inkl. Trainerlizenz/Qualifikation ab Schema v54),
# geteilt zwischen Frischaufbau (_create_trigger_functions) und Migration v53→v54.
# ---------------------------------------------------------------------------

_MITGLIED_COLS = (
    "id, version, mitgliedsnummer, vorname, nachname, geburtsdatum, "
    "strasse, plz, ort, land, eintrittsdatum, austrittsdatum, status, art, "
    "zahlungsart, iban, bic, kontoinhaber, abgerechnet_bis, "
    "geschlecht, bemerkungen, sepa_mandatsref, sepa_mandatsdatum, "
    "user_id, trainerlizenz_nr, qualifikation, trainerlizenz_gueltig_bis, "
    "trainerlizenz_gueltig_von, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_MITGLIED_VALS = ", ".join("NEW." + c.strip() for c in _MITGLIED_COLS.split(","))

_FN_MITGLIED_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_mitglied_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO mitglied_history ({_MITGLIED_COLS}) VALUES ({_MITGLIED_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_MITGLIED_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_mitglied_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO mitglied_history ({_MITGLIED_COLS}) VALUES ({_MITGLIED_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

# ---------------------------------------------------------------------------
# Übungsleiter-Stundenerfassung (Schema v53): Audit-Trigger-Funktionen, geteilt
# zwischen Frischaufbau (_create_trigger_functions) und Migration v52→v53.
# ---------------------------------------------------------------------------

_UL_ABRECHNUNG_COLS = (
    "id, version, mitglied_id, abteilung_id, zeitraum_von, zeitraum_bis, status, "
    "lizenz_klassifikation, foerder_klassifikation, verguetungsart, "
    "verguetung_pro_stunde, verguetung_monate, trainerlizenz_nr, qualifikation, "
    "eingereicht_am, eingereicht_von, bestaetigt_am, bestaetigt_von, abgelehnt_grund, "
    "exportiert_in_export_id, storno_exportiert_in_export_id, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_UL_ABRECHNUNG_VALS = ", ".join("NEW." + c.strip() for c in _UL_ABRECHNUNG_COLS.split(","))

_FN_UL_ABRECHNUNG_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_ul_abrechnung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO ul_abrechnung_history ({_UL_ABRECHNUNG_COLS}) VALUES ({_UL_ABRECHNUNG_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_UL_ABRECHNUNG_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_ul_abrechnung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO ul_abrechnung_history ({_UL_ABRECHNUNG_COLS}) VALUES ({_UL_ABRECHNUNG_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_UL_STUNDE_COLS = (
    "id, version, abrechnung_id, datum, stunden, wochentag, angebot, bemerkung, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_UL_STUNDE_VALS = ", ".join("NEW." + c.strip() for c in _UL_STUNDE_COLS.split(","))

_FN_UL_STUNDE_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_ul_stunde_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO ul_stunde_history ({_UL_STUNDE_COLS}) VALUES ({_UL_STUNDE_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_UL_STUNDE_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_ul_stunde_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO ul_stunde_history ({_UL_STUNDE_COLS}) VALUES ({_UL_STUNDE_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_UL_SATZ_COLS = (
    "id, version, mitglied_id, abteilung_id, lizenz_klassifikation, verguetungsart, "
    "satz, gueltig_ab, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_UL_SATZ_VALS = ", ".join("NEW." + c.strip() for c in _UL_SATZ_COLS.split(","))

_FN_UL_SATZ_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_ul_satz_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO ul_satz_history ({_UL_SATZ_COLS}) VALUES ({_UL_SATZ_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_UL_SATZ_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_ul_satz_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO ul_satz_history ({_UL_SATZ_COLS}) VALUES ({_UL_SATZ_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

# DDL der drei ÜL-Tabellen (+ History), geteilt zwischen Frischaufbau und Migration.
_DDL_UL_TABLES = """
    CREATE TABLE IF NOT EXISTS ul_abrechnung (
      id                              SERIAL PRIMARY KEY,
      mitglied_id                     INTEGER NOT NULL REFERENCES mitglied(id),
      abteilung_id                    INTEGER NOT NULL REFERENCES abteilung(id),
      zeitraum_von                    TEXT NOT NULL,
      zeitraum_bis                    TEXT NOT NULL,
      status                          TEXT NOT NULL DEFAULT 'entwurf',
      lizenz_klassifikation           TEXT NOT NULL DEFAULT 'ohne_lizenz',
      foerder_klassifikation          TEXT,
      verguetungsart                  TEXT NOT NULL DEFAULT 'stundensatz',  -- Snapshot beim Einreichen
      verguetung_pro_stunde           REAL,   -- Snapshot; €/h bzw. €/Monat, je nach Art
      verguetung_monate               INTEGER,-- Snapshot; vergütete Monate der Pauschale
      trainerlizenz_nr                TEXT,   -- Snapshot beim Einreichen (Beleg)
      qualifikation                   TEXT,   -- Snapshot beim Einreichen (Beleg)
      eingereicht_am                  TEXT,
      eingereicht_von                 TEXT,
      bestaetigt_am                   TEXT,
      bestaetigt_von                  TEXT,
      abgelehnt_grund                 TEXT,
      exportiert_in_export_id         INTEGER,
      storno_exportiert_in_export_id  INTEGER,
      version                         INTEGER NOT NULL DEFAULT 1,
      created_at                      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by                      TEXT,
      updated_at                      TEXT,
      updated_by                      TEXT,
      deleted_at                      TEXT,
      deleted_by                      TEXT
    );
    CREATE TABLE IF NOT EXISTS ul_abrechnung_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      mitglied_id INTEGER, abteilung_id INTEGER, zeitraum_von TEXT, zeitraum_bis TEXT,
      status TEXT, lizenz_klassifikation TEXT, foerder_klassifikation TEXT,
      verguetungsart TEXT, verguetung_pro_stunde REAL, verguetung_monate INTEGER,
      trainerlizenz_nr TEXT, qualifikation TEXT,
      eingereicht_am TEXT, eingereicht_von TEXT, bestaetigt_am TEXT, bestaetigt_von TEXT,
      abgelehnt_grund TEXT, exportiert_in_export_id INTEGER, storno_exportiert_in_export_id INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS ul_stunde (
      id            SERIAL PRIMARY KEY,
      abrechnung_id INTEGER NOT NULL REFERENCES ul_abrechnung(id),
      datum         TEXT NOT NULL,
      stunden       REAL NOT NULL,
      wochentag     INTEGER,
      angebot       TEXT,
      bemerkung     TEXT,
      version       INTEGER NOT NULL DEFAULT 1,
      created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by    TEXT,
      updated_at    TEXT,
      updated_by    TEXT,
      deleted_at    TEXT,
      deleted_by    TEXT
    );
    CREATE TABLE IF NOT EXISTS ul_stunde_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      abrechnung_id INTEGER, datum TEXT, stunden REAL, wochentag INTEGER,
      angebot TEXT, bemerkung TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS ul_satz (
      id                    SERIAL PRIMARY KEY,
      mitglied_id           INTEGER REFERENCES mitglied(id),
      abteilung_id          INTEGER REFERENCES abteilung(id),
      lizenz_klassifikation TEXT,      -- NULL = gilt für beide Lizenzlagen
      verguetungsart        TEXT NOT NULL DEFAULT 'stundensatz',
      satz                  REAL NOT NULL,   -- €/h bzw. €/Monat, je nach Art
      gueltig_ab            TEXT,
      version               INTEGER NOT NULL DEFAULT 1,
      created_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by            TEXT,
      updated_at            TEXT,
      updated_by            TEXT,
      deleted_at            TEXT,
      deleted_by            TEXT
    );
    CREATE TABLE IF NOT EXISTS ul_satz_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      mitglied_id INTEGER, abteilung_id INTEGER, lizenz_klassifikation TEXT,
      verguetungsart TEXT, satz REAL, gueltig_ab TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

# Indizes der ÜL-Tabellen, geteilt zwischen Frischaufbau und Migration.
_UL_INDEXES = (
    ("idx_ul_abrechnung_mitglied_id",   "ul_abrechnung(mitglied_id)"),
    ("idx_ul_abrechnung_abteilung_id",  "ul_abrechnung(abteilung_id)"),
    ("idx_ul_abrechnung_status",        "ul_abrechnung(status)"),
    ("idx_ul_abrechnung_sperre",        "ul_abrechnung(mitglied_id, abteilung_id, zeitraum_bis)"),
    ("idx_ul_abrechnung_export_id",     "ul_abrechnung(exportiert_in_export_id)"),
    ("idx_ul_abrechnung_deleted_at",    "ul_abrechnung(deleted_at)"),
    ("idx_ul_abrechnung_history_id",    "ul_abrechnung_history(id)"),
    ("idx_ul_stunde_abrechnung_id",     "ul_stunde(abrechnung_id)"),
    ("idx_ul_stunde_deleted_at",        "ul_stunde(deleted_at)"),
    ("idx_ul_stunde_history_id",        "ul_stunde_history(id)"),
    ("idx_ul_satz_lookup",              "ul_satz(lizenz_klassifikation, mitglied_id, abteilung_id)"),
    ("idx_ul_satz_deleted_at",          "ul_satz(deleted_at)"),
    ("idx_ul_satz_history_id",          "ul_satz_history(id)"),
)

# ÜL-Trigger (Tabelle ↔ Funktion), geteilt zwischen Frischaufbau und Migration.
_UL_TRIGGERS = (
    ('trig_ul_abrechnung_audit_insert', 'INSERT', 'ul_abrechnung', 'fn_ul_abrechnung_audit_insert'),
    ('trig_ul_abrechnung_audit_update', 'UPDATE', 'ul_abrechnung', 'fn_ul_abrechnung_audit_update'),
    ('trig_ul_stunde_audit_insert',     'INSERT', 'ul_stunde',     'fn_ul_stunde_audit_insert'),
    ('trig_ul_stunde_audit_update',     'UPDATE', 'ul_stunde',     'fn_ul_stunde_audit_update'),
    ('trig_ul_satz_audit_insert',       'INSERT', 'ul_satz',       'fn_ul_satz_audit_insert'),
    ('trig_ul_satz_audit_update',       'UPDATE', 'ul_satz',       'fn_ul_satz_audit_update'),
)

# Standard-Berechtigungen je Funktion für die ÜL-Stundenerfassung (Seed/Migration).
_UL_FUNKTION_PERMISSIONS = (
    ('uebungsleiter',    'ulstunden.erfassen'),
    ('abteilungsleiter', 'ulstunden.bestaetigen'),
)


# ============================================================================
# Rechnungen einreichen & freigeben, Schema v78
# ----------------------------------------------------------------------------
# DDL/Trigger/Index-Definitionen, geteilt zwischen Frischaufbau (_create_*) und
# Migration v77→v78, damit beide Pfade identische Schemata erzeugen.
#  * rechnung_kategorie – kurze Auswahlliste (Stammdaten) inkl. Aufwandskonto.
#  * rechnung_exporte   – Header eines Export-Laufs (Zip mit Belegen + Übersicht).
#  * rechnung           – Header mit Status-Workflow entwurf → eingereicht →
#                         freigegeben/abgelehnt; Freigabe ist abteilungs-scoped.
#  * rechnung_anhang    – Beleg-Datei; Blatt OHNE version/History (wie kassenbuchung_anhaenge),
#                         die Datei selbst liegt im Upload-Pfad (AnhangService).
# Reihenfolge im DDL: Kategorie + Exporte vor rechnung (FK-Ziele), rechnung vor Anhang.
# ============================================================================
_RECHNUNG_COLS = (
    "id, version, abteilung_id, kategorie_id, ersteller_user_id, beschreibung, status, "
    "betrag_cent, rechnungsdatum, rechnungsnummer, "
    "empfaenger_typ, empfaenger_mitglied_id, empfaenger_name, empfaenger_iban, "
    "eingereicht_am, eingereicht_von, freigegeben_am, freigegeben_von, abgelehnt_grund, "
    "exportiert_in_export_id, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_RECHNUNG_VALS = ", ".join("NEW." + c.strip() for c in _RECHNUNG_COLS.split(","))

_FN_RECHNUNG_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_rechnung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO rechnung_history ({_RECHNUNG_COLS}) VALUES ({_RECHNUNG_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_RECHNUNG_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_rechnung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO rechnung_history ({_RECHNUNG_COLS}) VALUES ({_RECHNUNG_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_RECHNUNG_KATEGORIE_COLS = (
    "id, version, name, beschreibung, sachkonto, kostenstelle, kostentraeger, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_RECHNUNG_KATEGORIE_VALS = ", ".join(
    "NEW." + c.strip() for c in _RECHNUNG_KATEGORIE_COLS.split(","))

_FN_RECHNUNG_KATEGORIE_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_rechnung_kategorie_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO rechnung_kategorie_history ({_RECHNUNG_KATEGORIE_COLS})
        VALUES ({_RECHNUNG_KATEGORIE_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_RECHNUNG_KATEGORIE_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_rechnung_kategorie_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO rechnung_kategorie_history ({_RECHNUNG_KATEGORIE_COLS})
            VALUES ({_RECHNUNG_KATEGORIE_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_RECHNUNG_EXPORTE_COLS = (
    "id, version, exportiert_am, exportiert_von, dateiname, format, "
    "anzahl_rechnungen, summe_cent, created_at, created_by, deleted_at, deleted_by"
)
_RECHNUNG_EXPORTE_VALS = ", ".join(
    "NEW." + c.strip() for c in _RECHNUNG_EXPORTE_COLS.split(","))

_FN_RECHNUNG_EXPORTE_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_rechnung_exporte_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO rechnung_exporte_history ({_RECHNUNG_EXPORTE_COLS})
        VALUES ({_RECHNUNG_EXPORTE_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_RECHNUNG_EXPORTE_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_rechnung_exporte_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO rechnung_exporte_history ({_RECHNUNG_EXPORTE_COLS})
            VALUES ({_RECHNUNG_EXPORTE_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

# --- SEPA-Lastschrift: eigener Einzug (Ticket #114) ----------------------------
# Ein `sepa_lauf` ist eine erzeugte pain.008-Datei; seine `sepa_lauf_position`en halten
# einen SNAPSHOT der Einzugsdaten (IBAN/Mandat/Betrag/Name). Der Snapshot ist Absicht:
# Zahlungsdaten dürfen sich nicht rückwirkend ändern, wenn ein Mitglied später eine
# andere Bankverbindung pflegt – ein Re-Download muss dieselbe Datei liefern.
# Die Quelle bleibt polymorph (quelle_typ/quelle_id auf beitrag_sollstellung bzw.
# gebuehr_forderung) wie im FBASC-Export, deshalb kein FK auf die Quellzeile. Dass ein
# Posten nur EINMAL eingezogen wird, sichert der partielle Unique-Index auf
# (quelle_typ, quelle_id) über die lebenden Positionen: Zurücknehmen soft-deletet Lauf
# UND Positionen, wodurch die Posten wieder einziehbar werden.
_SEPA_LAUF_COLS = (
    "id, version, dateiname, message_id, ausfuehrungsdatum, sequenztyp, "
    "glaeubiger_id, glaeubiger_name, glaeubiger_iban, glaeubiger_bic, "
    "anzahl_positionen, summe_cent, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_SEPA_LAUF_VALS = ", ".join("NEW." + c.strip() for c in _SEPA_LAUF_COLS.split(","))

_SEPA_LAUF_POSITION_COLS = (
    "id, version, sepa_lauf_id, quelle_typ, quelle_id, mitglied_id, betrag_cent, "
    "end_to_end_id, mandatsref, mandatsdatum, iban, bic, kontoinhaber, verwendungszweck, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_SEPA_LAUF_POSITION_VALS = ", ".join(
    "NEW." + c.strip() for c in _SEPA_LAUF_POSITION_COLS.split(","))

_FN_SEPA_LAUF_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_sepa_lauf_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO sepa_lauf_history ({_SEPA_LAUF_COLS}) VALUES ({_SEPA_LAUF_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_SEPA_LAUF_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_sepa_lauf_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO sepa_lauf_history ({_SEPA_LAUF_COLS}) VALUES ({_SEPA_LAUF_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""
_FN_SEPA_LAUF_POSITION_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_sepa_lauf_position_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO sepa_lauf_position_history ({_SEPA_LAUF_POSITION_COLS})
        VALUES ({_SEPA_LAUF_POSITION_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_SEPA_LAUF_POSITION_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_sepa_lauf_position_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO sepa_lauf_position_history ({_SEPA_LAUF_POSITION_COLS})
            VALUES ({_SEPA_LAUF_POSITION_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_DDL_SEPA = """
    CREATE TABLE IF NOT EXISTS sepa_lauf (
      id                SERIAL PRIMARY KEY,
      dateiname         TEXT NOT NULL,
      message_id        TEXT NOT NULL,       -- MsgId der pain.008 (je Lauf eindeutig)
      ausfuehrungsdatum TEXT NOT NULL,       -- ReqdColltnDt (ISO)
      sequenztyp        TEXT NOT NULL DEFAULT 'RCUR',
      glaeubiger_id     TEXT NOT NULL,       -- Snapshot: Gläubiger-ID (CI) des Vereins
      glaeubiger_name   TEXT NOT NULL,
      glaeubiger_iban   TEXT NOT NULL,
      glaeubiger_bic    TEXT,
      anzahl_positionen INTEGER NOT NULL DEFAULT 0,
      summe_cent        INTEGER NOT NULL DEFAULT 0,
      version           INTEGER NOT NULL DEFAULT 1,
      created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by        TEXT,
      updated_at        TEXT,
      updated_by        TEXT,
      deleted_at        TEXT,
      deleted_by        TEXT
    );
    CREATE TABLE IF NOT EXISTS sepa_lauf_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      dateiname TEXT, message_id TEXT, ausfuehrungsdatum TEXT, sequenztyp TEXT,
      glaeubiger_id TEXT, glaeubiger_name TEXT, glaeubiger_iban TEXT, glaeubiger_bic TEXT,
      anzahl_positionen INTEGER, summe_cent INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS sepa_lauf_position (
      id               SERIAL PRIMARY KEY,
      sepa_lauf_id     INTEGER NOT NULL REFERENCES sepa_lauf(id),
      quelle_typ       TEXT NOT NULL,       -- 'beitrag' | 'gebuehr' (polymorph, kein FK)
      quelle_id        INTEGER NOT NULL,
      mitglied_id      INTEGER NOT NULL REFERENCES mitglied(id),
      betrag_cent      INTEGER NOT NULL,
      end_to_end_id    TEXT NOT NULL,
      mandatsref       TEXT NOT NULL,
      mandatsdatum     TEXT NOT NULL,
      iban             TEXT NOT NULL,
      bic              TEXT,
      kontoinhaber     TEXT NOT NULL,       -- Debtor-Name in der Datei (Snapshot)
      verwendungszweck TEXT,
      version          INTEGER NOT NULL DEFAULT 1,
      created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by       TEXT,
      updated_at       TEXT,
      updated_by       TEXT,
      deleted_at       TEXT,
      deleted_by       TEXT
    );
    CREATE TABLE IF NOT EXISTS sepa_lauf_position_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      sepa_lauf_id INTEGER, quelle_typ TEXT, quelle_id INTEGER, mitglied_id INTEGER,
      betrag_cent INTEGER, end_to_end_id TEXT, mandatsref TEXT, mandatsdatum TEXT,
      iban TEXT, bic TEXT, kontoinhaber TEXT, verwendungszweck TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

_SEPA_INDEXES = (
    ("idx_sepa_lauf_deleted_at",           "sepa_lauf(deleted_at)"),
    ("idx_sepa_lauf_history_id",           "sepa_lauf_history(id)"),
    ("idx_sepa_lauf_position_lauf",        "sepa_lauf_position(sepa_lauf_id)"),
    ("idx_sepa_lauf_position_mitglied",    "sepa_lauf_position(mitglied_id)"),
    ("idx_sepa_lauf_position_quelle",      "sepa_lauf_position(quelle_typ, quelle_id)"),
    ("idx_sepa_lauf_position_deleted_at",  "sepa_lauf_position(deleted_at)"),
    ("idx_sepa_lauf_position_history_id",  "sepa_lauf_position_history(id)"),
)

# Ein offener Posten darf nur in EINEM lebenden Lauf stecken (kein Doppel-Einzug).
_SEPA_UNIQUE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_sepa_lauf_position_quelle_aktiv "
    "ON sepa_lauf_position (quelle_typ, quelle_id) WHERE deleted_at IS NULL",
)

_SEPA_TRIGGERS = (
    ('trig_sepa_lauf_audit_insert',          'INSERT', 'sepa_lauf',
     'fn_sepa_lauf_audit_insert'),
    ('trig_sepa_lauf_audit_update',          'UPDATE', 'sepa_lauf',
     'fn_sepa_lauf_audit_update'),
    ('trig_sepa_lauf_position_audit_insert', 'INSERT', 'sepa_lauf_position',
     'fn_sepa_lauf_position_audit_insert'),
    ('trig_sepa_lauf_position_audit_update', 'UPDATE', 'sepa_lauf_position',
     'fn_sepa_lauf_position_audit_update'),
)

_SEPA_FNS = (
    _FN_SEPA_LAUF_AUDIT_INSERT, _FN_SEPA_LAUF_AUDIT_UPDATE,
    _FN_SEPA_LAUF_POSITION_AUDIT_INSERT, _FN_SEPA_LAUF_POSITION_AUDIT_UPDATE,
)


_DDL_RECHNUNGEN = """
    CREATE TABLE IF NOT EXISTS rechnung_kategorie (
      id            SERIAL PRIMARY KEY,
      name          TEXT NOT NULL,
      beschreibung  TEXT,
      sachkonto     TEXT,      -- Aufwandskonto (Andockpunkt für den FBASC-Export)
      kostenstelle  INTEGER,
      kostentraeger INTEGER,
      version       INTEGER NOT NULL DEFAULT 1,
      created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by    TEXT,
      updated_at    TEXT,
      updated_by    TEXT,
      deleted_at    TEXT,
      deleted_by    TEXT
    );
    CREATE TABLE IF NOT EXISTS rechnung_kategorie_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      name TEXT, beschreibung TEXT, sachkonto TEXT, kostenstelle INTEGER, kostentraeger INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS rechnung_exporte (
      id                SERIAL PRIMARY KEY,
      exportiert_am     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      exportiert_von    TEXT NOT NULL,
      dateiname         TEXT NOT NULL,
      format            TEXT NOT NULL DEFAULT 'zip',
      anzahl_rechnungen INTEGER NOT NULL DEFAULT 0,
      summe_cent        INTEGER,
      version           INTEGER NOT NULL DEFAULT 1,
      created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by        TEXT,
      deleted_at        TEXT,
      deleted_by        TEXT
    );
    CREATE TABLE IF NOT EXISTS rechnung_exporte_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      exportiert_am TEXT, exportiert_von TEXT, dateiname TEXT, format TEXT,
      anzahl_rechnungen INTEGER, summe_cent INTEGER,
      created_at TEXT, created_by TEXT, deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS rechnung (
      id                      SERIAL PRIMARY KEY,
      abteilung_id            INTEGER REFERENCES abteilung(id),   -- NULL = Vereinsrechnung
      kategorie_id            INTEGER NOT NULL REFERENCES rechnung_kategorie(id),
      ersteller_user_id       INTEGER NOT NULL REFERENCES users(id),
      beschreibung            TEXT,
      status                  TEXT NOT NULL DEFAULT 'entwurf',
      betrag_cent             INTEGER,    -- optional, von der Geschäftsstelle nachtragbar
      rechnungsdatum          TEXT,       -- optional, ISO
      rechnungsnummer         TEXT,       -- optional, Nummer des Ausstellers
      empfaenger_typ          TEXT,       -- 'mitglied' | 'extern', optional
      empfaenger_mitglied_id  INTEGER REFERENCES mitglied(id),
      empfaenger_name         TEXT,
      empfaenger_iban         TEXT,
      eingereicht_am          TEXT,
      eingereicht_von         TEXT,
      freigegeben_am          TEXT,
      freigegeben_von         TEXT,
      abgelehnt_grund         TEXT,
      exportiert_in_export_id INTEGER REFERENCES rechnung_exporte(id),
      version                 INTEGER NOT NULL DEFAULT 1,
      created_at              TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by              TEXT,
      updated_at              TEXT,
      updated_by              TEXT,
      deleted_at              TEXT,
      deleted_by              TEXT
    );
    CREATE TABLE IF NOT EXISTS rechnung_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      abteilung_id INTEGER, kategorie_id INTEGER, ersteller_user_id INTEGER,
      beschreibung TEXT, status TEXT, betrag_cent INTEGER, rechnungsdatum TEXT,
      rechnungsnummer TEXT, empfaenger_typ TEXT, empfaenger_mitglied_id INTEGER,
      empfaenger_name TEXT, empfaenger_iban TEXT,
      eingereicht_am TEXT, eingereicht_von TEXT, freigegeben_am TEXT, freigegeben_von TEXT,
      abgelehnt_grund TEXT, exportiert_in_export_id INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS rechnung_anhaenge (
      id             SERIAL PRIMARY KEY,
      rechnung_id    INTEGER NOT NULL REFERENCES rechnung(id),
      original_name  TEXT NOT NULL,
      stored_name    TEXT UNIQUE,
      mime_type      TEXT NOT NULL,
      dateigroesse   INTEGER NOT NULL DEFAULT 0,
      hochgeladen_von TEXT,
      hochgeladen_am TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      deleted_at     TEXT,
      deleted_by     TEXT
    );
"""

# Indizes der Rechnungs-Tabellen, geteilt zwischen Frischaufbau und Migration.
_RECHNUNG_INDEXES = (
    ("idx_rechnung_abteilung_id",       "rechnung(abteilung_id)"),
    ("idx_rechnung_kategorie_id",       "rechnung(kategorie_id)"),
    ("idx_rechnung_ersteller",          "rechnung(ersteller_user_id)"),
    ("idx_rechnung_status",             "rechnung(status)"),
    ("idx_rechnung_export_id",          "rechnung(exportiert_in_export_id)"),
    ("idx_rechnung_deleted_at",         "rechnung(deleted_at)"),
    ("idx_rechnung_history_id",         "rechnung_history(id)"),
    ("idx_rechnung_kategorie_deleted_at", "rechnung_kategorie(deleted_at)"),
    ("idx_rechnung_kategorie_history_id", "rechnung_kategorie_history(id)"),
    ("idx_rechnung_exporte_deleted_at", "rechnung_exporte(deleted_at)"),
    ("idx_rechnung_exporte_history_id", "rechnung_exporte_history(id)"),
    ("idx_rechnung_anhaenge_rechnung",  "rechnung_anhaenge(rechnung_id)"),
    ("idx_rechnung_anhaenge_deleted_at", "rechnung_anhaenge(deleted_at)"),
)

# Rechnungs-Trigger (Tabelle ↔ Funktion), geteilt zwischen Frischaufbau und Migration.
# rechnung_anhaenge hat bewusst keine Trigger (Blatt ohne version/History).
_RECHNUNG_TRIGGERS = (
    ('trig_rechnung_audit_insert',           'INSERT', 'rechnung',           'fn_rechnung_audit_insert'),
    ('trig_rechnung_audit_update',           'UPDATE', 'rechnung',           'fn_rechnung_audit_update'),
    ('trig_rechnung_kategorie_audit_insert', 'INSERT', 'rechnung_kategorie', 'fn_rechnung_kategorie_audit_insert'),
    ('trig_rechnung_kategorie_audit_update', 'UPDATE', 'rechnung_kategorie', 'fn_rechnung_kategorie_audit_update'),
    ('trig_rechnung_exporte_audit_insert',   'INSERT', 'rechnung_exporte',   'fn_rechnung_exporte_audit_insert'),
    ('trig_rechnung_exporte_audit_update',   'UPDATE', 'rechnung_exporte',   'fn_rechnung_exporte_audit_update'),
)

_RECHNUNG_FNS = (
    _FN_RECHNUNG_AUDIT_INSERT, _FN_RECHNUNG_AUDIT_UPDATE,
    _FN_RECHNUNG_KATEGORIE_AUDIT_INSERT, _FN_RECHNUNG_KATEGORIE_AUDIT_UPDATE,
    _FN_RECHNUNG_EXPORTE_AUDIT_INSERT, _FN_RECHNUNG_EXPORTE_AUDIT_UPDATE,
)

# Standard-Berechtigungen je Funktion für die Rechnungs-Freigabe (Seed/Migration).
# Wer sonst einreichen darf, bekommt 'rechnungen.einreichen' individuell zugeteilt.
_RECHNUNG_FUNKTION_PERMISSIONS = (
    ('abteilungsleiter', 'rechnungen.einreichen'),
    ('abteilungsleiter', 'rechnungen.freigeben'),
)

# Start-Kategorien („geringe Auswahl"). Sachkonten bleiben leer, bis die
# Kontenrahmen-Werte feststehen – die Geschäftsstelle pflegt sie in der App nach.
_RECHNUNG_KATEGORIEN_SEED = (
    'Sportmaterial',
    'Reisekosten',
    'Verpflegung',
    'Bürobedarf',
    'Reparatur/Wartung',
    'Sonstiges',
)


# ============================================================================
# Zutrittskontrolle / Schließsystem (TT-Lock), Schema v57
# ----------------------------------------------------------------------------
# DDL/Trigger/Index-Definitionen, geteilt zwischen Frischaufbau (_create_*) und
# Migration v56→v57, damit beide Pfade identische Schemata erzeugen.
# Die App ist Orchestrierungsschicht über der TTLock-Cloud (Quelle der Wahrheit):
#  * ttlock_konto      – Single-Row-Laufzeitstatus (Tokens/Sync), kein History/Soft-Delete.
#  * tuer_schloss      – gespiegeltes Schloss-Inventar (+History, Soft-Delete).
#  * schluessel_chip   – physischer Chip ↔ Mitglied/Standort (+History, Soft-Delete).
#  * tuer_berechtigung – Chip an Schloss = eine TTLock-IC-Card (+History, Soft-Delete).
#  * tuer_zutritt_log  – append-only Zutrittslog (kein History-Mirror, dedupe über recordId).
# ============================================================================
_TUER_SCHLOSS_COLS = (
    "id, version, ttlock_lock_id, quelle, name, standort, abteilung_id, ttlock_gateway_id, "
    "gateway_online, lock_mac, akku_prozent, akku_stand_at, aktiv, notiz, "
    "letzter_log_serverdate, letztes_event_at, letztes_event_type, akku_ticket_id, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TUER_SCHLOSS_VALS = ", ".join("NEW." + c.strip() for c in _TUER_SCHLOSS_COLS.split(","))

_FN_TUER_SCHLOSS_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_tuer_schloss_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO tuer_schloss_history ({_TUER_SCHLOSS_COLS}) VALUES ({_TUER_SCHLOSS_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_TUER_SCHLOSS_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_tuer_schloss_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO tuer_schloss_history ({_TUER_SCHLOSS_COLS}) VALUES ({_TUER_SCHLOSS_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_SCHLUESSEL_CHIP_COLS = (
    "id, version, kartennummer, bezeichnung, externe_kennung, mitglied_id, user_id, "
    "aufbewahrungsort, status, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_SCHLUESSEL_CHIP_VALS = ", ".join("NEW." + c.strip() for c in _SCHLUESSEL_CHIP_COLS.split(","))

_FN_SCHLUESSEL_CHIP_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_schluessel_chip_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO schluessel_chip_history ({_SCHLUESSEL_CHIP_COLS}) VALUES ({_SCHLUESSEL_CHIP_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_SCHLUESSEL_CHIP_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_schluessel_chip_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO schluessel_chip_history ({_SCHLUESSEL_CHIP_COLS}) VALUES ({_SCHLUESSEL_CHIP_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_TUER_BERECHTIGUNG_COLS = (
    "id, version, chip_id, schloss_id, ttlock_card_id, gueltig_von, gueltig_bis, "
    "sync_status, sync_fehler, erteilt_von, gruppe_id, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TUER_BERECHTIGUNG_VALS = ", ".join("NEW." + c.strip() for c in _TUER_BERECHTIGUNG_COLS.split(","))

_FN_TUER_BERECHTIGUNG_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_tuer_berechtigung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO tuer_berechtigung_history ({_TUER_BERECHTIGUNG_COLS}) VALUES ({_TUER_BERECHTIGUNG_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_TUER_BERECHTIGUNG_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_tuer_berechtigung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO tuer_berechtigung_history ({_TUER_BERECHTIGUNG_COLS}) VALUES ({_TUER_BERECHTIGUNG_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

# DDL aller Zutritts-Tabellen (+History), geteilt zwischen Frischaufbau und Migration.
_DDL_ZUTRITT_TABLES = """
    CREATE TABLE IF NOT EXISTS ttlock_konto (
      id               SERIAL PRIMARY KEY,
      endpoint         TEXT NOT NULL DEFAULT 'https://euapi.ttlock.com',
      ttlock_uid       BIGINT,
      access_token     TEXT,
      refresh_token    TEXT,
      token_expires_at TEXT,
      letzter_sync_at  TEXT,
      -- Takt-Merker des Sync-Sidecars (#61): wann lief zuletzt ein VOLLER Lauf
      -- (Inventar/IC/Credentials/Logs) und wann zuletzt ein Log-Lauf? Getrennt von
      -- `letzter_sync_at` (= irgendein erfolgreicher Sync, das zeigt die Seite an),
      -- weil daran die Fälligkeit der beiden Takte hängt.
      letzter_voll_sync_at TEXT,
      letzter_log_sync_at  TEXT,
      version          INTEGER NOT NULL DEFAULT 1,
      created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by       TEXT,
      updated_at       TEXT,
      updated_by       TEXT
    );
    CREATE TABLE IF NOT EXISTS tuer_schloss (
      id                     SERIAL PRIMARY KEY,
      ttlock_lock_id         BIGINT NOT NULL,
      name                   TEXT NOT NULL,
      standort               TEXT,
      abteilung_id           INTEGER REFERENCES abteilung(id),
      ttlock_gateway_id      BIGINT,
      gateway_online         BOOLEAN,
      lock_mac               TEXT,
      akku_prozent           INTEGER,
      akku_stand_at          TEXT,
      aktiv                  BOOLEAN NOT NULL DEFAULT TRUE,
      notiz                  TEXT,
      letzter_log_serverdate BIGINT,
      letztes_event_at       TEXT,
      letztes_event_type     INTEGER,
      version                INTEGER NOT NULL DEFAULT 1,
      created_at             TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by             TEXT,
      updated_at             TEXT,
      updated_by             TEXT,
      deleted_at             TEXT,
      deleted_by             TEXT
    );
    CREATE TABLE IF NOT EXISTS tuer_schloss_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      ttlock_lock_id BIGINT, name TEXT, standort TEXT, abteilung_id INTEGER,
      ttlock_gateway_id BIGINT, gateway_online BOOLEAN, lock_mac TEXT,
      akku_prozent INTEGER, akku_stand_at TEXT, aktiv BOOLEAN, notiz TEXT,
      letzter_log_serverdate BIGINT, letztes_event_at TEXT, letztes_event_type INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS schluessel_chip (
      id               SERIAL PRIMARY KEY,
      kartennummer     TEXT NOT NULL,
      bezeichnung      TEXT,
      mitglied_id      INTEGER REFERENCES mitglied(id),
      aufbewahrungsort TEXT,
      status           TEXT NOT NULL DEFAULT 'aktiv',
      version          INTEGER NOT NULL DEFAULT 1,
      created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by       TEXT,
      updated_at       TEXT,
      updated_by       TEXT,
      deleted_at       TEXT,
      deleted_by       TEXT
    );
    CREATE TABLE IF NOT EXISTS schluessel_chip_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      kartennummer TEXT, bezeichnung TEXT, mitglied_id INTEGER, aufbewahrungsort TEXT,
      status TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS tuer_berechtigung (
      id             SERIAL PRIMARY KEY,
      chip_id        INTEGER NOT NULL REFERENCES schluessel_chip(id),
      schloss_id     INTEGER NOT NULL REFERENCES tuer_schloss(id),
      ttlock_card_id BIGINT,
      gueltig_von    TEXT,
      gueltig_bis    TEXT,
      sync_status    TEXT NOT NULL DEFAULT 'pending',
      sync_fehler    TEXT,
      erteilt_von    INTEGER REFERENCES users(id),
      version        INTEGER NOT NULL DEFAULT 1,
      created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by     TEXT,
      updated_at     TEXT,
      updated_by     TEXT,
      deleted_at     TEXT,
      deleted_by     TEXT
    );
    CREATE TABLE IF NOT EXISTS tuer_berechtigung_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      chip_id INTEGER, schloss_id INTEGER, ttlock_card_id BIGINT,
      gueltig_von TEXT, gueltig_bis TEXT, sync_status TEXT, sync_fehler TEXT,
      erteilt_von INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS tuer_zutritt_log (
      id                    SERIAL PRIMARY KEY,
      ttlock_record_id      BIGINT NOT NULL UNIQUE,
      schloss_id            INTEGER NOT NULL REFERENCES tuer_schloss(id),
      record_type           INTEGER,
      record_type_from_lock INTEGER,
      methode               TEXT,
      erfolg                BOOLEAN,
      credential            TEXT,
      key_name              TEXT,
      ttlock_username       TEXT,
      chip_id               INTEGER REFERENCES schluessel_chip(id),
      mitglied_id           INTEGER REFERENCES mitglied(id),
      lock_date             TEXT,
      server_date           BIGINT,
      raw                   JSONB,
      created_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
"""

# Append-only Konnektivitäts-/Status-Log je Schloss (online↔offline-Wechsel, #82):
# hält fest, seit wann der aktuelle Gateway-Status gilt, und macht die Historie im
# Schloss-Protokoll sichtbar. Tri-state (online = TRUE/FALSE/NULL=unbekannt). Kein
# History-Mirror/Soft-Delete (wie tuer_zutritt_log). Tabelle+Index in einer Konstante,
# damit die Index-Erzeugung nicht vor der Tabelle läuft. Geteilt Frischaufbau/Migration.
_DDL_TUER_SCHLOSS_STATUS_LOG = """
    CREATE TABLE IF NOT EXISTS tuer_schloss_status_log (
      id            SERIAL PRIMARY KEY,
      schloss_id    INTEGER NOT NULL REFERENCES tuer_schloss(id),
      online        BOOLEAN,
      geaendert_am  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_at    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE INDEX IF NOT EXISTS idx_tuer_schloss_status_log_schloss_id
      ON tuer_schloss_status_log(schloss_id, geaendert_am);
"""

# Einfache Indizes (CREATE INDEX-Loop), geteilt zwischen Frischaufbau und Migration.
_ZUTRITT_INDEXES = (
    ("idx_tuer_schloss_abteilung_id",     "tuer_schloss(abteilung_id)"),
    ("idx_tuer_schloss_deleted_at",       "tuer_schloss(deleted_at)"),
    ("idx_tuer_schloss_history_id",       "tuer_schloss_history(id)"),
    ("idx_schluessel_chip_mitglied_id",   "schluessel_chip(mitglied_id)"),
    ("idx_schluessel_chip_deleted_at",    "schluessel_chip(deleted_at)"),
    ("idx_schluessel_chip_history_id",    "schluessel_chip_history(id)"),
    ("idx_tuer_berechtigung_chip_id",     "tuer_berechtigung(chip_id)"),
    ("idx_tuer_berechtigung_schloss_id",  "tuer_berechtigung(schloss_id)"),
    ("idx_tuer_berechtigung_deleted_at",  "tuer_berechtigung(deleted_at)"),
    ("idx_tuer_berechtigung_history_id",  "tuer_berechtigung_history(id)"),
    ("idx_tuer_zutritt_log_schloss_id",   "tuer_zutritt_log(schloss_id)"),
    ("idx_tuer_zutritt_log_chip_id",      "tuer_zutritt_log(chip_id)"),
    ("idx_tuer_zutritt_log_mitglied_id",  "tuer_zutritt_log(mitglied_id)"),
    ("idx_tuer_zutritt_log_lock_date",    "tuer_zutritt_log(lock_date)"),
    ("idx_tuer_zutritt_log_server_date",  "tuer_zutritt_log(schloss_id, server_date)"),
)

# E-Mail eindeutig – aber nur dort, wo eine steht: Konten ohne Zugang (Schlüsselträger
# ohne App-Konto) haben email IS NULL, und davon gibt es beliebig viele. Der Index-Rumpf
# steht als Konstante, weil Frischaufbau und Migration v96 dieselbe Definition brauchen.
_UIX_USERS_EMAIL_ACTIVE = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_users_email_active "
    "ON users (email) WHERE deleted_at IS NULL AND email IS NOT NULL"
)

# Partielle Unique-Indizes (Soft-Delete-tauglich), explizit ausgeführt.
_ZUTRITT_UNIQUE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_tuer_schloss_lock_active "
    "ON tuer_schloss (ttlock_lock_id) WHERE deleted_at IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_schluessel_chip_kartennummer_active "
    "ON schluessel_chip (kartennummer) WHERE deleted_at IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_tuer_berechtigung_chip_schloss_active "
    "ON tuer_berechtigung (chip_id, schloss_id) WHERE deleted_at IS NULL",
)

# ----------------------------------------------------------------------------
# Externes Schloss (Schema v90): ein Schloss, das NICHT an der TTLock-Cloud hängt,
# aber mit denselben Chips geöffnet wird (Tor-Einfahrt). Sein Log kommt als CSV-Export
# aus der Fremdanlage statt aus v3/lockRecord/list — deshalb:
#  * tuer_schloss.ttlock_lock_id wird optional (extern = keine lockId) und `quelle`
#    unterscheidet die beiden Welten (nur 'ttlock' geht in Cloud-Syncs/Fernöffnen).
#  * schluessel_chip.externe_kennung = Kontoname desselben Chips in der Fremdanlage
#    ('Unlock Account'), damit deren Log auf Chip → Mitglied auflösbar ist.
#  * tuer_zutritt_log.ttlock_record_id wird optional; extern dedupliziert nicht über
#    die recordId, sondern über Schloss + Zeitpunkt + Konto (s. Unique-Index unten).
# Geteilt zwischen Frischaufbau und Migration v89→v90 (Fresh == Migriert).
_ZUTRITT_EXTERN_SQL = (
    "ALTER TABLE tuer_schloss ALTER COLUMN ttlock_lock_id DROP NOT NULL",
    "ALTER TABLE tuer_schloss ADD COLUMN IF NOT EXISTS quelle TEXT NOT NULL DEFAULT 'ttlock'",
    "ALTER TABLE tuer_schloss_history ADD COLUMN IF NOT EXISTS quelle TEXT",
    "ALTER TABLE schluessel_chip ADD COLUMN IF NOT EXISTS externe_kennung TEXT",
    "ALTER TABLE schluessel_chip_history ADD COLUMN IF NOT EXISTS externe_kennung TEXT",
    "ALTER TABLE tuer_zutritt_log ALTER COLUMN ttlock_record_id DROP NOT NULL",
    "ALTER TABLE tuer_zutritt_log ADD COLUMN IF NOT EXISTS quelle TEXT NOT NULL DEFAULT 'ttlock'",
    "ALTER TABLE tuer_zutritt_log ADD COLUMN IF NOT EXISTS extern_konto TEXT",
)

# Indexe zu den Extern-Spalten – eigene Konstante, weil _ZUTRITT_INDEXES/-UNIQUE auch
# in der alten Migration v56→v57 laufen, wo es diese Spalten noch nicht gibt.
_ZUTRITT_EXTERN_INDEXES = (
    ("idx_tuer_zutritt_log_extern_konto", "tuer_zutritt_log(extern_konto)"),
    ("idx_schluessel_chip_externe_kennung", "schluessel_chip(externe_kennung)"),
)

# ----------------------------------------------------------------------------
# Chip an einen Benutzer statt an ein Mitglied (Schema v91): Nicht jeder, der einen
# Chip bekommt, ist Mitglied — Platzwarte, Hausmeister, Betreuer aus einem anderen
# Verein. Sie haben ein App-Konto, aber keinen Mitgliedsdatensatz, und ihre Chips
# standen bisher zwangsweise als „nicht zugeordnet" in der Liste (seit #160 sogar
# ausgeblendet). `user_id` ist die zweite mögliche Inhaberschaft; genau eine von
# beiden ist gesetzt (Chips ohne Inhaber sind Pool-Chips mit `aufbewahrungsort`).
# Bewusst KEIN DB-CHECK: die Regel gehört in die API (dort mit Fehlermeldung), und
# ein CHECK auf einer bestehenden Tabelle müsste jede Altzeile mitprüfen.
# users wird nicht geprunt (s. prune_service-Kopfkommentar) — der FK braucht also
# keinen ChildRef. Geteilt zwischen Frischaufbau und Migration v90→v91.
_ZUTRITT_CHIP_USER_SQL = (
    "ALTER TABLE schluessel_chip ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES users(id)",
    "ALTER TABLE schluessel_chip_history ADD COLUMN IF NOT EXISTS user_id INTEGER",
)

# Eigene Konstante (nicht in _ZUTRITT_INDEXES), weil die auch in der alten Migration
# v56→v57 läuft, wo es die Spalte noch nicht gibt.
_ZUTRITT_CHIP_USER_INDEXES = (
    ("idx_schluessel_chip_user_id", "schluessel_chip(user_id)"),
)

# ----------------------------------------------------------------------------
# Wer war es? – als Momentaufnahme in der Log-Zeile (Schema v92). `mitglied_id` wird
# seit jeher beim Einfügen aus dem damaligen Chip-Inhaber gestempelt und bleibt
# deshalb auch dann richtig, wenn der Chip später jemand anderem gegeben wird.
# Für Inhaber ohne Mitgliedsdatensatz (v91) fehlte dieses Gegenstück: Wer sie über
# den heutigen `schluessel_chip.user_id` auflöst, schreibt alte Öffnungen dem neuen
# Inhaber zu — in der Selbstauskunft wären das fremde Bewegungsdaten. Also dieselbe
# Mechanik wie beim Mitglied: eigene Spalte, beim Einfügen gesetzt, danach fest.
# tuer_zutritt_log ist append-only (keine History) — kein Audit-Trigger anzupassen,
# und users wird nicht geprunt, also auch kein ChildRef.
# Geteilt zwischen Frischaufbau und Migration v91→v92.
_ZUTRITT_LOG_USER_SQL = (
    "ALTER TABLE tuer_zutritt_log ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES users(id)",
)

_ZUTRITT_LOG_USER_INDEXES = (
    ("idx_tuer_zutritt_log_user_id", "tuer_zutritt_log(user_id)"),
)

# Dedupe für importierte Fremd-Logs: dieselbe Zeile (Schloss, Zeitpunkt, Konto) darf
# beim erneuten Einlesen desselben Exports nicht doppelt landen. COALESCE, weil ein
# Unique-Index NULLs als verschieden ansieht und damit gar nicht deduplizieren würde.
_ZUTRITT_EXTERN_UNIQUE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_tuer_zutritt_log_extern "
    "ON tuer_zutritt_log (schloss_id, lock_date, COALESCE(extern_konto, '')) "
    "WHERE quelle = 'extern'",
)

# Audit-Trigger (Tabelle ↔ Funktion), geteilt zwischen Frischaufbau und Migration.
_ZUTRITT_TRIGGERS = (
    ('trig_tuer_schloss_audit_insert',      'INSERT', 'tuer_schloss',      'fn_tuer_schloss_audit_insert'),
    ('trig_tuer_schloss_audit_update',      'UPDATE', 'tuer_schloss',      'fn_tuer_schloss_audit_update'),
    ('trig_schluessel_chip_audit_insert',   'INSERT', 'schluessel_chip',   'fn_schluessel_chip_audit_insert'),
    ('trig_schluessel_chip_audit_update',   'UPDATE', 'schluessel_chip',   'fn_schluessel_chip_audit_update'),
    ('trig_tuer_berechtigung_audit_insert', 'INSERT', 'tuer_berechtigung', 'fn_tuer_berechtigung_audit_insert'),
    ('trig_tuer_berechtigung_audit_update', 'UPDATE', 'tuer_berechtigung', 'fn_tuer_berechtigung_audit_update'),
)

# ============================================================================
# Akku-Überwachung → Ticket (Schema v110)
# ----------------------------------------------------------------------------
# Der Inventar-Sync bringt mehrmals am Tag den Akkustand jedes Schlosses herein –
# gelesen hat ihn bisher nur, wer zufällig auf die Seite schaute. Unter einer
# einstellbaren Schwelle legt die App jetzt selbst ein internes Ticket an. Zwei Teile:
#
#  * `schliessanlage_einstellungen` – Single-Row-Konfiguration (id=1, gleiches Muster
#    wie fibu_/beitrag_einstellungen): in welchen Ticket-Bereich die Meldung gehört,
#    ab welchem Prozentwert und mit welcher Priorität. Ohne Bereich passiert nichts –
#    das ist der Aus-Schalter.
#  * `tuer_schloss.akku_ticket_id` – Merker, dass für DIESEN Akku-Abstieg schon ein
#    Ticket offen ist. Ohne ihn erzeugte jeder Sync-Lauf ein weiteres. Zurückgesetzt
#    wird er erst, wenn der Akku wieder deutlich über der Schwelle liegt – also nach
#    einem Batteriewechsel; ein Ticket je Entladung, nicht je Lauf.
#
# `akku_ticket_bereich_id` und `akku_ticket_id` sind bewusst OHNE Fremdschlüssel: Beide
# Ziele (`ticket_bereiche`, `tickets`) sind geprunte Entitäten. Ein echter FK zwänge
# dort zu einem ChildRef – und der würde beim Prune eines Bereichs die Einstellungen
# bzw. beim Prune eines Tickets das Schloss mitlöschen. Zeigt ein Verweis ins Leere,
# ist das folgenlos: die Konfiguration meldet sich als „nicht eingerichtet", der
# Merker als „kein offenes Ticket".
# Geteilt zwischen Frischaufbau und Migration v109→v110 (Fresh == Migriert).
_ZUTRITT_AKKU_TICKET_SQL = (
    "ALTER TABLE tuer_schloss ADD COLUMN IF NOT EXISTS akku_ticket_id INTEGER",
    "ALTER TABLE tuer_schloss_history ADD COLUMN IF NOT EXISTS akku_ticket_id INTEGER",
)

def _env_int_begrenzt(name: str, default: int, minimum: int, maximum: int) -> int:
    """Ganzzahl aus der Env, auf [minimum, maximum] begrenzt; Unsinn ergibt `default`.

    Nur für Migrations-Startwerte gedacht — im laufenden Betrieb steht der Wert
    in der DB.
    """
    try:
        wert = int(os.getenv(name, "").strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, wert))


_DDL_SCHLIESSANLAGE_EINSTELLUNGEN = """
    CREATE TABLE IF NOT EXISTS schliessanlage_einstellungen (
      id                     INTEGER PRIMARY KEY DEFAULT 1,
      akku_ticket_bereich_id INTEGER,
      akku_ticket_schwelle   INTEGER NOT NULL DEFAULT 20,
      akku_ticket_prioritaet TEXT NOT NULL DEFAULT 'normal',
      sync_intervall_stunden INTEGER NOT NULL DEFAULT 4,
      logs_intervall_minuten INTEGER NOT NULL DEFAULT 15,
      version                INTEGER NOT NULL DEFAULT 1,
      created_at             TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by             TEXT,
      updated_at             TEXT,
      updated_by             TEXT,
      CHECK (id = 1)
    );
    CREATE TABLE IF NOT EXISTS schliessanlage_einstellungen_history (
      id                     INTEGER NOT NULL,
      version                INTEGER NOT NULL,
      akku_ticket_bereich_id INTEGER,
      akku_ticket_schwelle   INTEGER,
      akku_ticket_prioritaet TEXT,
      sync_intervall_stunden INTEGER,
      logs_intervall_minuten INTEGER,
      created_at             TEXT,
      created_by             TEXT,
      updated_at             TEXT,
      updated_by             TEXT,
      PRIMARY KEY (id, version)
    );
    INSERT INTO schliessanlage_einstellungen (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
"""

_SCHLIESSANLAGE_EINSTELLUNGEN_COLS = (
    "id, version, akku_ticket_bereich_id, akku_ticket_schwelle, akku_ticket_prioritaet, "
    "sync_intervall_stunden, logs_intervall_minuten, "
    "created_at, created_by, updated_at, updated_by"
)
_SCHLIESSANLAGE_EINSTELLUNGEN_VALS = ", ".join(
    "NEW." + c.strip() for c in _SCHLIESSANLAGE_EINSTELLUNGEN_COLS.split(","))

_FN_SCHLIESSANLAGE_EINSTELLUNGEN_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_schliessanlage_einstellungen_audit_insert()
    RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO schliessanlage_einstellungen_history ({_SCHLIESSANLAGE_EINSTELLUNGEN_COLS})
        VALUES ({_SCHLIESSANLAGE_EINSTELLUNGEN_VALS});
        RETURN NEW;
    END; $$;
"""

_FN_SCHLIESSANLAGE_EINSTELLUNGEN_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_schliessanlage_einstellungen_audit_update()
    RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO schliessanlage_einstellungen_history ({_SCHLIESSANLAGE_EINSTELLUNGEN_COLS})
            VALUES ({_SCHLIESSANLAGE_EINSTELLUNGEN_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_SCHLIESSANLAGE_EINSTELLUNGEN_TRIGGERS = (
    ('trig_schliessanlage_einst_audit_insert', 'INSERT', 'schliessanlage_einstellungen',
     'fn_schliessanlage_einstellungen_audit_insert'),
    ('trig_schliessanlage_einst_audit_update', 'UPDATE', 'schliessanlage_einstellungen',
     'fn_schliessanlage_einstellungen_audit_update'),
)

# ============================================================================
# Chip-Rechtegruppen (Schema v93, #169)
# ----------------------------------------------------------------------------
# Eine Gruppe („Übungsleiter") bündelt Schlösser und wird Chips dauerhaft
# zugeordnet. Am Schloss selbst gibt es keine Gruppen – TTLock kennt nur die
# einzelne IC-Karte –, deshalb bleibt `tuer_berechtigung` die Wahrheit über das,
# was tatsächlich an einer Tür hängt. Die Gruppe ist der SOLL-Zustand, aus dem
# der Abgleich (`ZutrittService.chip_gruppen_abgleichen`) die Einzelberechtigungen
# anlegt und entzieht:
#
#   chip_gruppe             – die Gruppe (Name, Beschreibung)
#   chip_gruppe_schloss     – welche Türen gehören dazu       (n:m Gruppe↔Schloss)
#   chip_gruppe_zuordnung   – welche Chips tragen die Gruppe  (n:m Gruppe↔Chip)
#   tuer_berechtigung.gruppe_id – Herkunft einer Berechtigung
#
# `gruppe_id` ist der Grund, warum der Abgleich ohne Buchführung auskommt: Was
# aus einer Gruppe stammt, darf er wieder entziehen; was ein Mensch einzeln
# erteilt hat (NULL), fasst er nie an. Bleibt beim Entziehen eine Karte hängen
# (Schloss offline), steht die Zeile weiter mit gesetzter `gruppe_id` da, ohne
# dass eine Gruppe sie noch fordert – der nächste Abgleich räumt sie auf.
_CHIP_GRUPPE_COLS = (
    "id, version, name, beschreibung, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_CHIP_GRUPPE_VALS = ", ".join("NEW." + c.strip() for c in _CHIP_GRUPPE_COLS.split(","))

_CHIP_GRUPPE_SCHLOSS_COLS = (
    "id, version, gruppe_id, schloss_id, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_CHIP_GRUPPE_SCHLOSS_VALS = ", ".join(
    "NEW." + c.strip() for c in _CHIP_GRUPPE_SCHLOSS_COLS.split(","))

_CHIP_GRUPPE_ZUORDNUNG_COLS = (
    "id, version, gruppe_id, chip_id, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_CHIP_GRUPPE_ZUORDNUNG_VALS = ", ".join(
    "NEW." + c.strip() for c in _CHIP_GRUPPE_ZUORDNUNG_COLS.split(","))


def _audit_fns(tabelle: str, cols: str, vals: str) -> tuple[str, str]:
    """(INSERT-, UPDATE-Audit-Funktion) für eine Tabelle mit `*_history`-Spiegel.

    Die drei Gruppen-Tabellen unterscheiden sich nur in Name und Spaltenliste;
    sie einzeln auszuschreiben brächte drei Gelegenheiten für denselben Tippfehler."""
    return (
        f"""
    CREATE OR REPLACE FUNCTION fn_{tabelle}_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO {tabelle}_history ({cols}) VALUES ({vals});
        RETURN NEW;
    END; $$;
""",
        f"""
    CREATE OR REPLACE FUNCTION fn_{tabelle}_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO {tabelle}_history ({cols}) VALUES ({vals});
        END IF;
        RETURN NEW;
    END; $$;
""",
    )


_FN_CHIP_GRUPPE_AUDIT_INSERT, _FN_CHIP_GRUPPE_AUDIT_UPDATE = _audit_fns(
    "chip_gruppe", _CHIP_GRUPPE_COLS, _CHIP_GRUPPE_VALS)
_FN_CHIP_GRUPPE_SCHLOSS_AUDIT_INSERT, _FN_CHIP_GRUPPE_SCHLOSS_AUDIT_UPDATE = _audit_fns(
    "chip_gruppe_schloss", _CHIP_GRUPPE_SCHLOSS_COLS, _CHIP_GRUPPE_SCHLOSS_VALS)
_FN_CHIP_GRUPPE_ZUORDNUNG_AUDIT_INSERT, _FN_CHIP_GRUPPE_ZUORDNUNG_AUDIT_UPDATE = _audit_fns(
    "chip_gruppe_zuordnung", _CHIP_GRUPPE_ZUORDNUNG_COLS, _CHIP_GRUPPE_ZUORDNUNG_VALS)

_CHIP_GRUPPE_FNS = (
    _FN_CHIP_GRUPPE_AUDIT_INSERT, _FN_CHIP_GRUPPE_AUDIT_UPDATE,
    _FN_CHIP_GRUPPE_SCHLOSS_AUDIT_INSERT, _FN_CHIP_GRUPPE_SCHLOSS_AUDIT_UPDATE,
    _FN_CHIP_GRUPPE_ZUORDNUNG_AUDIT_INSERT, _FN_CHIP_GRUPPE_ZUORDNUNG_AUDIT_UPDATE,
)

_DDL_CHIP_GRUPPE = """
    CREATE TABLE IF NOT EXISTS chip_gruppe (
      id           SERIAL PRIMARY KEY,
      name         TEXT NOT NULL,
      beschreibung TEXT,
      version      INTEGER NOT NULL DEFAULT 1,
      created_at   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by   TEXT,
      updated_at   TIMESTAMPTZ,
      updated_by   TEXT,
      deleted_at   TIMESTAMPTZ,
      deleted_by   TEXT
    );
    CREATE TABLE IF NOT EXISTS chip_gruppe_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      name TEXT, beschreibung TEXT,
      created_at TIMESTAMPTZ, created_by TEXT, updated_at TIMESTAMPTZ, updated_by TEXT,
      deleted_at TIMESTAMPTZ, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS chip_gruppe_schloss (
      id         SERIAL PRIMARY KEY,
      gruppe_id  INTEGER NOT NULL REFERENCES chip_gruppe(id),
      schloss_id INTEGER NOT NULL REFERENCES tuer_schloss(id),
      version    INTEGER NOT NULL DEFAULT 1,
      created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by TEXT,
      updated_at TIMESTAMPTZ,
      updated_by TEXT,
      deleted_at TIMESTAMPTZ,
      deleted_by TEXT
    );
    CREATE TABLE IF NOT EXISTS chip_gruppe_schloss_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      gruppe_id INTEGER, schloss_id INTEGER,
      created_at TIMESTAMPTZ, created_by TEXT, updated_at TIMESTAMPTZ, updated_by TEXT,
      deleted_at TIMESTAMPTZ, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS chip_gruppe_zuordnung (
      id         SERIAL PRIMARY KEY,
      gruppe_id  INTEGER NOT NULL REFERENCES chip_gruppe(id),
      chip_id    INTEGER NOT NULL REFERENCES schluessel_chip(id),
      version    INTEGER NOT NULL DEFAULT 1,
      created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by TEXT,
      updated_at TIMESTAMPTZ,
      updated_by TEXT,
      deleted_at TIMESTAMPTZ,
      deleted_by TEXT
    );
    CREATE TABLE IF NOT EXISTS chip_gruppe_zuordnung_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      gruppe_id INTEGER, chip_id INTEGER,
      created_at TIMESTAMPTZ, created_by TEXT, updated_at TIMESTAMPTZ, updated_by TEXT,
      deleted_at TIMESTAMPTZ, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    ALTER TABLE tuer_berechtigung ADD COLUMN IF NOT EXISTS gruppe_id INTEGER
      REFERENCES chip_gruppe(id);
    ALTER TABLE tuer_berechtigung_history ADD COLUMN IF NOT EXISTS gruppe_id INTEGER;
"""

_CHIP_GRUPPE_TRIGGERS = (
    ('trig_chip_gruppe_audit_insert', 'INSERT', 'chip_gruppe',
     'fn_chip_gruppe_audit_insert'),
    ('trig_chip_gruppe_audit_update', 'UPDATE', 'chip_gruppe',
     'fn_chip_gruppe_audit_update'),
    ('trig_chip_gruppe_schloss_audit_insert', 'INSERT', 'chip_gruppe_schloss',
     'fn_chip_gruppe_schloss_audit_insert'),
    ('trig_chip_gruppe_schloss_audit_update', 'UPDATE', 'chip_gruppe_schloss',
     'fn_chip_gruppe_schloss_audit_update'),
    ('trig_chip_gruppe_zuordnung_audit_insert', 'INSERT', 'chip_gruppe_zuordnung',
     'fn_chip_gruppe_zuordnung_audit_insert'),
    ('trig_chip_gruppe_zuordnung_audit_update', 'UPDATE', 'chip_gruppe_zuordnung',
     'fn_chip_gruppe_zuordnung_audit_update'),
)

_CHIP_GRUPPE_INDEXES = (
    ("idx_chip_gruppe_deleted_at",            "chip_gruppe(deleted_at)"),
    ("idx_chip_gruppe_history_id",            "chip_gruppe_history(id)"),
    ("idx_chip_gruppe_schloss_gruppe_id",     "chip_gruppe_schloss(gruppe_id)"),
    ("idx_chip_gruppe_schloss_schloss_id",    "chip_gruppe_schloss(schloss_id)"),
    ("idx_chip_gruppe_schloss_deleted_at",    "chip_gruppe_schloss(deleted_at)"),
    ("idx_chip_gruppe_schloss_history_id",    "chip_gruppe_schloss_history(id)"),
    ("idx_chip_gruppe_zuordnung_gruppe_id",   "chip_gruppe_zuordnung(gruppe_id)"),
    ("idx_chip_gruppe_zuordnung_chip_id",     "chip_gruppe_zuordnung(chip_id)"),
    ("idx_chip_gruppe_zuordnung_deleted_at",  "chip_gruppe_zuordnung(deleted_at)"),
    ("idx_chip_gruppe_zuordnung_history_id",  "chip_gruppe_zuordnung_history(id)"),
    ("idx_tuer_berechtigung_gruppe_id",       "tuer_berechtigung(gruppe_id)"),
)

_CHIP_GRUPPE_UNIQUE_INDEXES = (
    # Ein Name je lebender Gruppe – „Übungsleiter" zweimal wäre beim Zuordnen nicht
    # unterscheidbar. LOWER(), damit sich die Dubletten nicht per Groß-/Kleinschreibung
    # durchmogeln.
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_chip_gruppe_name_active "
    "ON chip_gruppe (LOWER(name)) WHERE deleted_at IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_chip_gruppe_schloss_active "
    "ON chip_gruppe_schloss (gruppe_id, schloss_id) WHERE deleted_at IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_chip_gruppe_zuordnung_active "
    "ON chip_gruppe_zuordnung (gruppe_id, chip_id) WHERE deleted_at IS NULL",
)

# Spielstätten-Pflege als eigenes Recht (Schema v86) – vorher an system.config
# gekoppelt, das aber zusätzlich Datenbereinigung und Mitglieder-Import öffnet.
_PERM_SPIELSTAETTEN_VERWALTEN = 'spielstaetten.verwalten'
_PERM_SPIELSTAETTEN_BELEGUNG = 'spielstaetten.belegung'
_PERM_SYSTEM_CONFIG = 'system.config'

# Zugang freischalten als eigenes Recht (Schema v88) – vorher nur über
# personen.permissions möglich, das zusätzlich Rechtevergabe und fremde
# Passwörter öffnet und deshalb für den App-Rollout zu groß ist.
_PERM_PERSONEN_FREISCHALTEN = 'personen.freischalten'
_PERM_TERMINE_GAESTE_VEREINSWEIT = 'termine.gaeste_vereinsweit'

# Neue Permission-Keys (Seed Admin + Migration für Bestands-Admins).
_ZUTRITT_PERMISSIONS = (
    'schliessanlage.read',
    'schliessanlage.verwalten',
    'schliessanlage.protokoll',
)

# ----------------------------------------------------------------------------
# Kurzzeitige App-Betätigungs-Berechtigung (Schema v58): einem User befristet das
# Öffnen genau eines Schlosses per App erlauben – ohne Chip. Getrennt von
# tuer_berechtigung (Chip↔Schloss/IC-Card), da es hier keinen Chip gibt.
# ----------------------------------------------------------------------------
_TUER_APP_BERECHTIGUNG_COLS = (
    "id, version, user_id, schloss_id, gueltig_von, gueltig_bis, grund, erteilt_von, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TUER_APP_BERECHTIGUNG_VALS = ", ".join(
    "NEW." + c.strip() for c in _TUER_APP_BERECHTIGUNG_COLS.split(","))

_FN_TUER_APP_BERECHTIGUNG_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_tuer_app_berechtigung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO tuer_app_berechtigung_history ({_TUER_APP_BERECHTIGUNG_COLS}) VALUES ({_TUER_APP_BERECHTIGUNG_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_TUER_APP_BERECHTIGUNG_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_tuer_app_berechtigung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO tuer_app_berechtigung_history ({_TUER_APP_BERECHTIGUNG_COLS}) VALUES ({_TUER_APP_BERECHTIGUNG_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_DDL_TUER_APP_BERECHTIGUNG = """
    CREATE TABLE IF NOT EXISTS tuer_app_berechtigung (
      id          SERIAL PRIMARY KEY,
      user_id     INTEGER NOT NULL REFERENCES users(id),
      schloss_id  INTEGER NOT NULL REFERENCES tuer_schloss(id),
      gueltig_von TEXT,
      gueltig_bis TEXT,
      grund       TEXT,
      erteilt_von INTEGER REFERENCES users(id),
      version     INTEGER NOT NULL DEFAULT 1,
      created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by  TEXT,
      updated_at  TEXT,
      updated_by  TEXT,
      deleted_at  TEXT,
      deleted_by  TEXT
    );
    CREATE TABLE IF NOT EXISTS tuer_app_berechtigung_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      user_id INTEGER, schloss_id INTEGER, gueltig_von TEXT, gueltig_bis TEXT,
      grund TEXT, erteilt_von INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

_TUER_APP_BERECHTIGUNG_INDEXES = (
    ("idx_tuer_app_berechtigung_user_id",    "tuer_app_berechtigung(user_id)"),
    ("idx_tuer_app_berechtigung_schloss_id", "tuer_app_berechtigung(schloss_id)"),
    ("idx_tuer_app_berechtigung_deleted_at", "tuer_app_berechtigung(deleted_at)"),
    ("idx_tuer_app_berechtigung_history_id", "tuer_app_berechtigung_history(id)"),
)

_TUER_APP_BERECHTIGUNG_TRIGGERS = (
    ('trig_tuer_app_berechtigung_audit_insert', 'INSERT', 'tuer_app_berechtigung', 'fn_tuer_app_berechtigung_audit_insert'),
    ('trig_tuer_app_berechtigung_audit_update', 'UPDATE', 'tuer_app_berechtigung', 'fn_tuer_app_berechtigung_audit_update'),
)

# ----------------------------------------------------------------------------
# Read-only Credential-Mirror je Schloss (Schema v59): Fingerprints, Passcodes,
# App-/eKeys und IC-Karten 1:1 aus der TTLock-Cloud spiegeln, damit auch
# Credential-Typen sichtbar werden, die NICHT über unsere App liefen (Fingerprints/
# Funk-Keys = bisheriger blinder Fleck). Reiner Mirror – kein History/Audit/Soft-Delete;
# pro Schloss+Typ wird die Cloud-Liste autoritativ ersetzt. Indizes sind in der DDL
# eingebettet (self-contained), da die Tabelle keine geteilten Index-/Trigger-Tupel nutzt.
# ----------------------------------------------------------------------------
_DDL_TUER_CREDENTIAL = """
    CREATE TABLE IF NOT EXISTS tuer_credential (
      id                   SERIAL PRIMARY KEY,
      schloss_id           INTEGER NOT NULL REFERENCES tuer_schloss(id),
      typ                  TEXT NOT NULL,
      ttlock_credential_id BIGINT,
      name                 TEXT,
      detail               TEXT,
      gueltig_von          TEXT,
      gueltig_bis          TEXT,
      gesehen_am           TEXT,
      raw                  JSONB,
      created_at           TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE INDEX IF NOT EXISTS idx_tuer_credential_schloss_id
      ON tuer_credential(schloss_id);
    CREATE UNIQUE INDEX IF NOT EXISTS uix_tuer_credential_schloss_typ_credid
      ON tuer_credential(schloss_id, typ, ttlock_credential_id);
"""


# ----------------------------------------------------------------------------
# Passwort-Tresor (Schema v66): verschlüsselte Zugangsdaten in benannten Tresoren.
# Freigabe je Tresor an User / Abteilung / Funktion (read|write) über
# tresor_freigabe – der Zugriff wird NICHT über globale Rechte geregelt (analog
# kasse_berechtigungen). Secrets liegen ausschließlich als Fernet-Ciphertext
# (BYTEA) in tresor_eintrag.secret_ciphertext; die Metadaten (Titel/Benutzer/URL)
# sind Klartext für Liste und Suche. tresor_zugriff_log ist ein append-only Audit
# jedes Enthüllens (kein History/Soft-Delete – das Log IST der Datensatz).
# DDL/Trigger/Index-Konstanten geteilt zwischen Frischaufbau und Migration v65→v66.
# ----------------------------------------------------------------------------
_TRESOR_COLS = (
    "id, version, name, beschreibung, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TRESOR_VALS = ", ".join("NEW." + c.strip() for c in _TRESOR_COLS.split(","))

_TRESOR_FREIGABE_COLS = (
    "id, version, tresor_id, principal_typ, principal_id, zugriff, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TRESOR_FREIGABE_VALS = ", ".join("NEW." + c.strip() for c in _TRESOR_FREIGABE_COLS.split(","))

_TRESOR_EINTRAG_COLS = (
    "id, version, tresor_id, titel, benutzername, url, secret_ciphertext, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TRESOR_EINTRAG_VALS = ", ".join("NEW." + c.strip() for c in _TRESOR_EINTRAG_COLS.split(","))

_FN_TRESOR_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_tresor_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO tresor_history ({_TRESOR_COLS}) VALUES ({_TRESOR_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_TRESOR_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_tresor_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO tresor_history ({_TRESOR_COLS}) VALUES ({_TRESOR_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""
_FN_TRESOR_FREIGABE_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_tresor_freigabe_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO tresor_freigabe_history ({_TRESOR_FREIGABE_COLS}) VALUES ({_TRESOR_FREIGABE_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_TRESOR_FREIGABE_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_tresor_freigabe_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO tresor_freigabe_history ({_TRESOR_FREIGABE_COLS}) VALUES ({_TRESOR_FREIGABE_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""
_FN_TRESOR_EINTRAG_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_tresor_eintrag_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO tresor_eintrag_history ({_TRESOR_EINTRAG_COLS}) VALUES ({_TRESOR_EINTRAG_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_TRESOR_EINTRAG_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_tresor_eintrag_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO tresor_eintrag_history ({_TRESOR_EINTRAG_COLS}) VALUES ({_TRESOR_EINTRAG_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_DDL_TRESOR = """
    CREATE TABLE IF NOT EXISTS tresor (
      id          SERIAL PRIMARY KEY,
      name        TEXT NOT NULL,
      beschreibung TEXT,
      version     INTEGER NOT NULL DEFAULT 1,
      created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by  TEXT NOT NULL,
      updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by  TEXT NOT NULL,
      deleted_at  TEXT,
      deleted_by  TEXT
    );
    CREATE TABLE IF NOT EXISTS tresor_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      name TEXT, beschreibung TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS tresor_freigabe (
      id            SERIAL PRIMARY KEY,
      tresor_id     INTEGER NOT NULL REFERENCES tresor(id),
      principal_typ TEXT NOT NULL,
      principal_id  INTEGER NOT NULL,
      zugriff       TEXT NOT NULL DEFAULT 'read',
      version       INTEGER NOT NULL DEFAULT 1,
      created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by    TEXT NOT NULL,
      updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by    TEXT NOT NULL,
      deleted_at    TEXT,
      deleted_by    TEXT,
      CHECK (principal_typ IN ('user', 'abteilung', 'funktion')),
      CHECK (zugriff IN ('read', 'write'))
    );
    CREATE TABLE IF NOT EXISTS tresor_freigabe_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      tresor_id INTEGER, principal_typ TEXT, principal_id INTEGER, zugriff TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS tresor_eintrag (
      id            SERIAL PRIMARY KEY,
      tresor_id     INTEGER NOT NULL REFERENCES tresor(id),
      titel         TEXT NOT NULL,
      benutzername  TEXT,
      url           TEXT,
      secret_ciphertext BYTEA NOT NULL,
      version       INTEGER NOT NULL DEFAULT 1,
      created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by    TEXT NOT NULL,
      updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by    TEXT NOT NULL,
      deleted_at    TEXT,
      deleted_by    TEXT
    );
    CREATE TABLE IF NOT EXISTS tresor_eintrag_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      tresor_id INTEGER, titel TEXT, benutzername TEXT, url TEXT,
      secret_ciphertext BYTEA,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS tresor_zugriff_log (
      id            BIGSERIAL PRIMARY KEY,
      tresor_id     INTEGER,
      eintrag_id    INTEGER,
      eintrag_titel TEXT,
      user_id       INTEGER REFERENCES users(id) ON DELETE SET NULL,
      username      TEXT,
      aktion        TEXT NOT NULL DEFAULT 'reveal',
      ip            TEXT,
      created_at    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
"""

_TRESOR_INDEXES = (
    ("idx_tresor_deleted_at",            "tresor(deleted_at)"),
    ("idx_tresor_history_id",            "tresor_history(id)"),
    ("idx_tresor_freigabe_tresor_id",    "tresor_freigabe(tresor_id)"),
    ("idx_tresor_freigabe_principal",    "tresor_freigabe(principal_typ, principal_id)"),
    ("idx_tresor_freigabe_deleted_at",   "tresor_freigabe(deleted_at)"),
    ("idx_tresor_freigabe_history_id",   "tresor_freigabe_history(id)"),
    ("idx_tresor_eintrag_tresor_id",     "tresor_eintrag(tresor_id)"),
    ("idx_tresor_eintrag_deleted_at",    "tresor_eintrag(deleted_at)"),
    ("idx_tresor_eintrag_history_id",    "tresor_eintrag_history(id)"),
    ("idx_tresor_zugriff_log_eintrag_id", "tresor_zugriff_log(eintrag_id)"),
    ("idx_tresor_zugriff_log_created",   "tresor_zugriff_log(created_at DESC)"),
)

_TRESOR_UNIQUE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_tresor_freigabe_principal_active "
    "ON tresor_freigabe (tresor_id, principal_typ, principal_id) WHERE deleted_at IS NULL",
)

_TRESOR_TRIGGERS = (
    ('trig_tresor_audit_insert',          'INSERT', 'tresor',          'fn_tresor_audit_insert'),
    ('trig_tresor_audit_update',          'UPDATE', 'tresor',          'fn_tresor_audit_update'),
    ('trig_tresor_freigabe_audit_insert', 'INSERT', 'tresor_freigabe', 'fn_tresor_freigabe_audit_insert'),
    ('trig_tresor_freigabe_audit_update', 'UPDATE', 'tresor_freigabe', 'fn_tresor_freigabe_audit_update'),
    ('trig_tresor_eintrag_audit_insert',  'INSERT', 'tresor_eintrag',  'fn_tresor_eintrag_audit_insert'),
    ('trig_tresor_eintrag_audit_update',  'UPDATE', 'tresor_eintrag',  'fn_tresor_eintrag_audit_update'),
)


# ----------------------------------------------------------------------------
# Tresor-Kontakte (Schema v73, #106): wichtige Ansprechpartner (Firma, Telefon)
# je Tresor — Handwerker, Notdienste u. ä. Bewusst UNverschlüsselt: Telefonnummern
# sind keine Secrets und sollen in der App direkt anklickbar sein (tel:-Link).
# Zugriff läuft über die bestehenden tresor_freigaben desselben Tresors.
# DDL/Trigger/Index-Konstanten geteilt zwischen Frischaufbau und Migration v72→v73.
# ----------------------------------------------------------------------------
_TRESOR_KONTAKT_COLS = (
    "id, version, tresor_id, name, ansprechpartner, telefon, email, notiz, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TRESOR_KONTAKT_VALS = ", ".join("NEW." + c.strip() for c in _TRESOR_KONTAKT_COLS.split(","))

_FN_TRESOR_KONTAKT_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_tresor_kontakt_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO tresor_kontakt_history ({_TRESOR_KONTAKT_COLS}) VALUES ({_TRESOR_KONTAKT_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_TRESOR_KONTAKT_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_tresor_kontakt_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO tresor_kontakt_history ({_TRESOR_KONTAKT_COLS}) VALUES ({_TRESOR_KONTAKT_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_DDL_TRESOR_KONTAKT = """
    CREATE TABLE IF NOT EXISTS tresor_kontakt (
      id              SERIAL PRIMARY KEY,
      tresor_id       INTEGER NOT NULL REFERENCES tresor(id),
      name            TEXT NOT NULL,
      ansprechpartner TEXT,
      telefon         TEXT,
      email           TEXT,
      notiz           TEXT,
      version         INTEGER NOT NULL DEFAULT 1,
      created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by      TEXT NOT NULL,
      updated_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by      TEXT NOT NULL,
      deleted_at      TEXT,
      deleted_by      TEXT
    );
    CREATE TABLE IF NOT EXISTS tresor_kontakt_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      tresor_id INTEGER, name TEXT, ansprechpartner TEXT, telefon TEXT,
      email TEXT, notiz TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

_TRESOR_KONTAKT_INDEXES = (
    ("idx_tresor_kontakt_tresor_id",  "tresor_kontakt(tresor_id)"),
    ("idx_tresor_kontakt_deleted_at", "tresor_kontakt(deleted_at)"),
    ("idx_tresor_kontakt_history_id", "tresor_kontakt_history(id)"),
)

_TRESOR_KONTAKT_TRIGGERS = (
    ('trig_tresor_kontakt_audit_insert', 'INSERT', 'tresor_kontakt', 'fn_tresor_kontakt_audit_insert'),
    ('trig_tresor_kontakt_audit_update', 'UPDATE', 'tresor_kontakt', 'fn_tresor_kontakt_audit_update'),
)


# ============================================================================
# Teamkasse / Clubdeckel (Schema v75, Ticket #98)
# ----------------------------------------------------------------------------
# Mannschaftsinterne Getränke-Strichliste, bewusst getrennt von Kassenbuch/FiBu/
# Vereinsbeiträgen (eigenes Ledger, kein Geldfluss über die Vereinskasse). Rechte
# laufen komplett teamintern: Kader-Rolle uebungsleiter/betreuer verwaltet, die
# Wart-ACL (clubdeckel_berechtigung, mitglied-basiert wie der Kader) pflegt den
# Katalog und bucht — kein globaler Permission-Key. Genau ein Deckel je Mannschaft
# (partieller Unique-Index auf aktive Zeilen).
#
# Artikel hängen in GRUPPEN (clubdeckel_gruppe, z. B. „Getränke"/„Essen"); jede
# Gruppe hat einen VERKÄUFER: das Team (verkaeufer_mitglied_id NULL) oder ein
# Mitglied (z. B. verkauft die „Trompete" die Roster selbst).
#
# Buchungsmodell (Saldo je Mitglied = SUM(betrag), Team-Saldo = −Σ Mitglieder):
#   konsum   Mitglied kauft einen Artikel → betrag negativ (Preis-Snapshot).
#            Verkauft ein MITGLIED (Gruppen-Verkäufer), entsteht zusätzlich die
#            Gegenzeile typ 'verkauf' (+betrag) beim Verkäufer, verknüpft über
#            paar_ref — Nullsumme, das Team bleibt außen vor.
#   verkauf  Verkäufer-Gegenzeile eines Mitglieds-Verkaufs (nie allein).
#   kauf     Wart belastet ein Mitglied generisch (Kauf vom Team, ohne Artikel)
#            → betrag negativ; Gegenstück zu 'einkauf'.
#   einkauf  Team kauft vom Mitglied (Kasten Bier geliefert) → betrag positiv.
#   zahlung  Mitglied zahlt an Mitglied (bar/PayPal/…) → Nullsummen-PAAR (+ beim
#            Zahler, − beim Empfänger) mit gemeinsamer paar_ref; deckt Einzahlung
#            beim Wart wie Direktzahlung ab.
#   beitrag  Mannschaftsbeitrag (monatliche Pauschale aus den Stammdaten)
#            → betrag negativ, beitrag_monat 'YYYY-MM'; wird automatisch beim
#            Zugriff nachgebucht (einmal je Mitglied+Monat, auch storniert zählt
#            als erledigt), Befreiungen in clubdeckel_beitrag_befreiung.
# Zahlungsempfänger + Zahlwege (IBAN/WERO/PayPal) sind Stammdaten des Deckels.
#
# termin_id (v98, #167) hängt eine Buchung an das Ereignis, bei dem sie entstand
# (Training/Spiel derselben Mannschaft) — gestempelt wird automatisch der gerade
# laufende Termin, der Wart kann beim Nachbuchen einen anderen wählen. NULL heißt
# „zu keinem Termin", nicht „unbekannt".
#
# clubdeckel_artikel_preis (v100, #167) bindet PREISSTÄNDE an Termine: „ab dem
# Heimspiel am 23.08. kostet das Bier 2,00". Nötig fürs Nachbuchen — sonst würde
# ein nachgetragener Strich für ein altes Spiel mit dem heutigen Preis verbucht.
# termin_id IS NULL ist der Basisstand („von Anfang an"), clubdeckel_artikel.preis
# bleibt der Anzeige-/Startwert. Aufgelöst wird immer über den jüngsten Stand,
# dessen Termin nicht nach dem Ziel-Termin beginnt (s. artikel_preis_repository).

_CLUBDECKEL_COLS = (
    "id, version, mannschaft_id, name, aktiv, beitrag, beitrag_ab, "
    "zahlungsempfaenger_mitglied_id, zahlweg_iban, zahlweg_wero, zahlweg_paypal, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_CLUBDECKEL_VALS = ", ".join("NEW." + c.strip() for c in _CLUBDECKEL_COLS.split(","))

_CLUBDECKEL_BERECHTIGUNG_COLS = (
    "id, version, deckel_id, mitglied_id, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_CLUBDECKEL_BERECHTIGUNG_VALS = ", ".join(
    "NEW." + c.strip() for c in _CLUBDECKEL_BERECHTIGUNG_COLS.split(","))

_CLUBDECKEL_GRUPPE_COLS = (
    "id, version, deckel_id, name, verkaeufer_mitglied_id, aktiv, sortierung, "
    "stamm_id, gilt_ab_termin_id, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_CLUBDECKEL_GRUPPE_VALS = ", ".join(
    "NEW." + c.strip() for c in _CLUBDECKEL_GRUPPE_COLS.split(","))

_CLUBDECKEL_ARTIKEL_COLS = (
    "id, version, deckel_id, gruppe_id, name, preis, aktiv, sortierung, nur_wart, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_CLUBDECKEL_ARTIKEL_VALS = ", ".join(
    "NEW." + c.strip() for c in _CLUBDECKEL_ARTIKEL_COLS.split(","))

_CLUBDECKEL_BEFREIUNG_COLS = (
    "id, version, deckel_id, mitglied_id, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_CLUBDECKEL_BEFREIUNG_VALS = ", ".join(
    "NEW." + c.strip() for c in _CLUBDECKEL_BEFREIUNG_COLS.split(","))

_CLUBDECKEL_BUCHUNG_COLS = (
    "id, version, deckel_id, mitglied_id, artikel_id, typ, menge, betrag, "
    "paar_ref, beitrag_monat, notiz, artikel_name, gegen_name, termin_id, "
    "event_id, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_CLUBDECKEL_BUCHUNG_VALS = ", ".join(
    "NEW." + c.strip() for c in _CLUBDECKEL_BUCHUNG_COLS.split(","))

_FN_CLUBDECKEL_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO clubdeckel_history ({_CLUBDECKEL_COLS}) VALUES ({_CLUBDECKEL_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_CLUBDECKEL_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO clubdeckel_history ({_CLUBDECKEL_COLS}) VALUES ({_CLUBDECKEL_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""
_FN_CLUBDECKEL_BERECHTIGUNG_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_berechtigung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO clubdeckel_berechtigung_history ({_CLUBDECKEL_BERECHTIGUNG_COLS})
        VALUES ({_CLUBDECKEL_BERECHTIGUNG_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_CLUBDECKEL_BERECHTIGUNG_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_berechtigung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO clubdeckel_berechtigung_history ({_CLUBDECKEL_BERECHTIGUNG_COLS})
            VALUES ({_CLUBDECKEL_BERECHTIGUNG_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""
_FN_CLUBDECKEL_GRUPPE_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_gruppe_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO clubdeckel_gruppe_history ({_CLUBDECKEL_GRUPPE_COLS})
        VALUES ({_CLUBDECKEL_GRUPPE_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_CLUBDECKEL_GRUPPE_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_gruppe_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO clubdeckel_gruppe_history ({_CLUBDECKEL_GRUPPE_COLS})
            VALUES ({_CLUBDECKEL_GRUPPE_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""
_FN_CLUBDECKEL_BEFREIUNG_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_befreiung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO clubdeckel_beitrag_befreiung_history ({_CLUBDECKEL_BEFREIUNG_COLS})
        VALUES ({_CLUBDECKEL_BEFREIUNG_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_CLUBDECKEL_BEFREIUNG_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_befreiung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO clubdeckel_beitrag_befreiung_history ({_CLUBDECKEL_BEFREIUNG_COLS})
            VALUES ({_CLUBDECKEL_BEFREIUNG_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""
_FN_CLUBDECKEL_ARTIKEL_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_artikel_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO clubdeckel_artikel_history ({_CLUBDECKEL_ARTIKEL_COLS})
        VALUES ({_CLUBDECKEL_ARTIKEL_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_CLUBDECKEL_ARTIKEL_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_artikel_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO clubdeckel_artikel_history ({_CLUBDECKEL_ARTIKEL_COLS})
            VALUES ({_CLUBDECKEL_ARTIKEL_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""
_CLUBDECKEL_ARTIKEL_PREIS_COLS = (
    "id, version, deckel_id, artikel_id, termin_id, preis, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_CLUBDECKEL_ARTIKEL_PREIS_VALS = ", ".join(
    "NEW." + c.strip() for c in _CLUBDECKEL_ARTIKEL_PREIS_COLS.split(","))

_FN_CLUBDECKEL_ARTIKEL_PREIS_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_artikel_preis_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO clubdeckel_artikel_preis_history ({_CLUBDECKEL_ARTIKEL_PREIS_COLS})
        VALUES ({_CLUBDECKEL_ARTIKEL_PREIS_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_CLUBDECKEL_ARTIKEL_PREIS_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_artikel_preis_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO clubdeckel_artikel_preis_history ({_CLUBDECKEL_ARTIKEL_PREIS_COLS})
            VALUES ({_CLUBDECKEL_ARTIKEL_PREIS_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_FN_CLUBDECKEL_BUCHUNG_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_buchung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO clubdeckel_buchung_history ({_CLUBDECKEL_BUCHUNG_COLS})
        VALUES ({_CLUBDECKEL_BUCHUNG_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_CLUBDECKEL_BUCHUNG_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_buchung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO clubdeckel_buchung_history ({_CLUBDECKEL_BUCHUNG_COLS})
            VALUES ({_CLUBDECKEL_BUCHUNG_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_DDL_CLUBDECKEL = """
    CREATE TABLE IF NOT EXISTS clubdeckel (
      id            SERIAL PRIMARY KEY,
      mannschaft_id INTEGER NOT NULL REFERENCES mannschaft(id),
      name          TEXT NOT NULL,
      aktiv         INTEGER NOT NULL DEFAULT 1,
      beitrag       NUMERIC(10,2),
      beitrag_ab    TEXT,
      zahlungsempfaenger_mitglied_id INTEGER REFERENCES mitglied(id),
      zahlweg_iban  TEXT,
      zahlweg_wero  TEXT,
      zahlweg_paypal TEXT,
      loesch_ref    TEXT,
      version       INTEGER NOT NULL DEFAULT 1,
      created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by    TEXT NOT NULL,
      updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by    TEXT NOT NULL,
      deleted_at    TEXT,
      deleted_by    TEXT
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      mannschaft_id INTEGER, name TEXT, aktiv INTEGER,
      beitrag NUMERIC(10,2), beitrag_ab TEXT,
      zahlungsempfaenger_mitglied_id INTEGER,
      zahlweg_iban TEXT, zahlweg_wero TEXT, zahlweg_paypal TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_berechtigung (
      id          SERIAL PRIMARY KEY,
      deckel_id   INTEGER NOT NULL REFERENCES clubdeckel(id),
      mitglied_id INTEGER NOT NULL REFERENCES mitglied(id),
      loesch_ref  TEXT,
      version     INTEGER NOT NULL DEFAULT 1,
      created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by  TEXT NOT NULL,
      updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by  TEXT NOT NULL,
      deleted_at  TEXT,
      deleted_by  TEXT
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_berechtigung_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      deckel_id INTEGER, mitglied_id INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_gruppe (
      id                     SERIAL PRIMARY KEY,
      deckel_id              INTEGER NOT NULL REFERENCES clubdeckel(id),
      name                   TEXT NOT NULL,
      verkaeufer_mitglied_id INTEGER REFERENCES mitglied(id),
      aktiv                  INTEGER NOT NULL DEFAULT 1,
      sortierung             INTEGER NOT NULL DEFAULT 0,
      -- Generationen (v100, #167): Eine Gruppe ist ein STAND des Sortiments, der
      -- ab einem Spieltag gilt. stamm_id bündelt alle Stände derselben Gruppe
      -- (die erste Generation zeigt auf sich selbst), gilt_ab_termin_id sagt, ab
      -- wann dieser Stand greift (NULL = von Anfang an). FKs separat, s.
      -- _CLUBDECKEL_GRUPPE_STAND_FKS.
      stamm_id               INTEGER,
      gilt_ab_termin_id      INTEGER,
      loesch_ref             TEXT,
      version                INTEGER NOT NULL DEFAULT 1,
      created_at             TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by             TEXT NOT NULL,
      updated_at             TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by             TEXT NOT NULL,
      deleted_at             TEXT,
      deleted_by             TEXT
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_gruppe_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      deckel_id INTEGER, name TEXT, verkaeufer_mitglied_id INTEGER,
      aktiv INTEGER, sortierung INTEGER,
      stamm_id INTEGER, gilt_ab_termin_id INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_artikel (
      id          SERIAL PRIMARY KEY,
      deckel_id   INTEGER NOT NULL REFERENCES clubdeckel(id),
      gruppe_id   INTEGER REFERENCES clubdeckel_gruppe(id),
      name        TEXT NOT NULL,
      preis       NUMERIC(10,2) NOT NULL,
      aktiv       INTEGER NOT NULL DEFAULT 1,
      sortierung  INTEGER NOT NULL DEFAULT 0,
      -- 1 = nicht am Tresen, nur der Wart bucht ihn (#167): Posten wie „Wäsche",
      -- die nach dem Spiel für die Beteiligten eingetragen werden.
      nur_wart    INTEGER NOT NULL DEFAULT 0,
      loesch_ref  TEXT,
      version     INTEGER NOT NULL DEFAULT 1,
      created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by  TEXT NOT NULL,
      updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by  TEXT NOT NULL,
      deleted_at  TEXT,
      deleted_by  TEXT
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_artikel_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      deckel_id INTEGER, gruppe_id INTEGER, name TEXT, preis NUMERIC(10,2),
      aktiv INTEGER, sortierung INTEGER, nur_wart INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_beitrag_befreiung (
      id          SERIAL PRIMARY KEY,
      deckel_id   INTEGER NOT NULL REFERENCES clubdeckel(id),
      mitglied_id INTEGER NOT NULL REFERENCES mitglied(id),
      loesch_ref  TEXT,
      version     INTEGER NOT NULL DEFAULT 1,
      created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by  TEXT NOT NULL,
      updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by  TEXT NOT NULL,
      deleted_at  TEXT,
      deleted_by  TEXT
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_beitrag_befreiung_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      deckel_id INTEGER, mitglied_id INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_buchung (
      id            SERIAL PRIMARY KEY,
      deckel_id     INTEGER NOT NULL REFERENCES clubdeckel(id),
      mitglied_id   INTEGER NOT NULL REFERENCES mitglied(id),
      artikel_id    INTEGER REFERENCES clubdeckel_artikel(id),
      typ           TEXT NOT NULL,
      menge         INTEGER,
      betrag        NUMERIC(10,2) NOT NULL,
      paar_ref      TEXT,
      beitrag_monat TEXT,
      notiz         TEXT,
      artikel_name  TEXT,
      gegen_name    TEXT,
      termin_id     INTEGER,
      loesch_ref    TEXT,
      version       INTEGER NOT NULL DEFAULT 1,
      created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by    TEXT NOT NULL,
      updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by    TEXT NOT NULL,
      deleted_at    TEXT,
      deleted_by    TEXT,
      CHECK (typ IN ('konsum', 'verkauf', 'kauf', 'einkauf', 'zahlung', 'beitrag'))
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_buchung_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      deckel_id INTEGER, mitglied_id INTEGER, artikel_id INTEGER, typ TEXT,
      menge INTEGER, betrag NUMERIC(10,2), paar_ref TEXT, beitrag_monat TEXT,
      notiz TEXT, artikel_name TEXT, gegen_name TEXT, termin_id INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

# Eigene Konstante statt Teil von _DDL_CLUBDECKEL: Die Tabelle kam erst mit v98,
# die historische Migration v74→v75 darf sie also NICHT anlegen. Geteilt zwischen
# Frischaufbau und Migration v98→v99 (Fresh == Migriert).
_DDL_CLUBDECKEL_ARTIKEL_PREIS = """
    CREATE TABLE IF NOT EXISTS clubdeckel_artikel_preis (
      id          SERIAL PRIMARY KEY,
      -- deckel_id ist aus artikel_id ableitbar, steht aber wie bei allen
      -- Geschwistertabellen direkt daran: Der komplette Soft-Delete einer
      -- Teamkasse läuft als ein Batch über genau diese Spalte (loesch_ref).
      -- FK setzt die Migration v98→v99 selbst (Tabelle entfällt mit v99).
      deckel_id   INTEGER NOT NULL,
      artikel_id  INTEGER NOT NULL REFERENCES clubdeckel_artikel(id),
      termin_id   INTEGER,
      preis       NUMERIC(10,2) NOT NULL,
      loesch_ref  TEXT,
      version     INTEGER NOT NULL DEFAULT 1,
      created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by  TEXT NOT NULL,
      updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by  TEXT NOT NULL,
      deleted_at  TEXT,
      deleted_by  TEXT
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_artikel_preis_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      deckel_id INTEGER, artikel_id INTEGER, termin_id INTEGER, preis NUMERIC(10,2),
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

_CLUBDECKEL_INDEXES = (
    ("idx_clubdeckel_mannschaft_id",             "clubdeckel(mannschaft_id)"),
    ("idx_clubdeckel_deleted_at",                "clubdeckel(deleted_at)"),
    ("idx_clubdeckel_history_id",                "clubdeckel_history(id)"),
    ("idx_clubdeckel_berechtigung_deckel_id",    "clubdeckel_berechtigung(deckel_id)"),
    ("idx_clubdeckel_berechtigung_mitglied_id",  "clubdeckel_berechtigung(mitglied_id)"),
    ("idx_clubdeckel_berechtigung_deleted_at",   "clubdeckel_berechtigung(deleted_at)"),
    ("idx_clubdeckel_berechtigung_history_id",   "clubdeckel_berechtigung_history(id)"),
    ("idx_clubdeckel_gruppe_deckel_id",          "clubdeckel_gruppe(deckel_id)"),
    ("idx_clubdeckel_gruppe_verkaeufer",         "clubdeckel_gruppe(verkaeufer_mitglied_id)"),
    ("idx_clubdeckel_gruppe_deleted_at",         "clubdeckel_gruppe(deleted_at)"),
    ("idx_clubdeckel_gruppe_history_id",         "clubdeckel_gruppe_history(id)"),
    ("idx_clubdeckel_gruppe_stamm_id",           "clubdeckel_gruppe(stamm_id)"),
    ("idx_clubdeckel_gruppe_gilt_ab",            "clubdeckel_gruppe(gilt_ab_termin_id)"),
    ("idx_clubdeckel_artikel_deckel_id",         "clubdeckel_artikel(deckel_id)"),
    ("idx_clubdeckel_artikel_gruppe_id",         "clubdeckel_artikel(gruppe_id)"),
    ("idx_clubdeckel_artikel_deleted_at",        "clubdeckel_artikel(deleted_at)"),
    ("idx_clubdeckel_artikel_history_id",        "clubdeckel_artikel_history(id)"),
    ("idx_clubdeckel_befreiung_deckel_id",       "clubdeckel_beitrag_befreiung(deckel_id)"),
    ("idx_clubdeckel_befreiung_mitglied_id",     "clubdeckel_beitrag_befreiung(mitglied_id)"),
    ("idx_clubdeckel_befreiung_deleted_at",      "clubdeckel_beitrag_befreiung(deleted_at)"),
    ("idx_clubdeckel_befreiung_history_id",      "clubdeckel_beitrag_befreiung_history(id)"),
    ("idx_clubdeckel_buchung_deckel_id",         "clubdeckel_buchung(deckel_id)"),
    ("idx_clubdeckel_buchung_mitglied_id",       "clubdeckel_buchung(mitglied_id)"),
    ("idx_clubdeckel_buchung_artikel_id",        "clubdeckel_buchung(artikel_id)"),
    ("idx_clubdeckel_buchung_paar_ref",          "clubdeckel_buchung(paar_ref)"),
    ("idx_clubdeckel_buchung_loesch_ref",        "clubdeckel_buchung(loesch_ref)"),
    ("idx_clubdeckel_buchung_beitrag_monat",     "clubdeckel_buchung(deckel_id, beitrag_monat)"),
    ("idx_clubdeckel_buchung_termin_id",         "clubdeckel_buchung(termin_id)"),
    ("idx_clubdeckel_buchung_deleted_at",        "clubdeckel_buchung(deleted_at)"),
    ("idx_clubdeckel_buchung_history_id",        "clubdeckel_buchung_history(id)"),
)

# FK der Buchung auf den Termin (Schema v98, #167) — bewusst NICHT inline in
# _DDL_CLUBDECKEL: der Frischaufbau legt clubdeckel VOR termine an, ein inline
# REFERENCES würde dort auf eine noch nicht existierende Tabelle zeigen. Gleiches
# Muster wie _TERMIN_SERIE_FK; ausgeführt, sobald beide Tabellen stehen.
_CLUBDECKEL_BUCHUNG_TERMIN_FK = (
    "ALTER TABLE clubdeckel_buchung DROP CONSTRAINT IF EXISTS fk_clubdeckel_buchung_termin",
    "ALTER TABLE clubdeckel_buchung ADD CONSTRAINT fk_clubdeckel_buchung_termin "
    "FOREIGN KEY (termin_id) REFERENCES termine(id)",
)

# Fremdschlüssel der Gruppen-Generationen (v100, #167). STRIKT getrennt von der
# v97-Konstante oben: Jede dieser Konstanten läuft in genau der Migration, die
# ihre Spalten einführt — eine gemeinsame Konstante würde in einer früheren
# Migration über noch nicht existierende Spalten stolpern. Die Schlüssel stehen
# hier statt inline in der DDL, damit Frischaufbau und Migration dieselben
# Constraint-Namen erzeugen.
_CLUBDECKEL_GRUPPE_STAND_FKS = (
    "ALTER TABLE clubdeckel_gruppe DROP CONSTRAINT IF EXISTS fk_clubdeckel_gruppe_stamm",
    "ALTER TABLE clubdeckel_gruppe ADD CONSTRAINT fk_clubdeckel_gruppe_stamm "
    "FOREIGN KEY (stamm_id) REFERENCES clubdeckel_gruppe(id)",
    "ALTER TABLE clubdeckel_gruppe DROP CONSTRAINT IF EXISTS fk_clubdeckel_gruppe_gilt_ab",
    "ALTER TABLE clubdeckel_gruppe ADD CONSTRAINT fk_clubdeckel_gruppe_gilt_ab "
    "FOREIGN KEY (gilt_ab_termin_id) REFERENCES termine(id)",
)

_CLUBDECKEL_UNIQUE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_clubdeckel_mannschaft_active "
    "ON clubdeckel (mannschaft_id) WHERE deleted_at IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_clubdeckel_berechtigung_active "
    "ON clubdeckel_berechtigung (deckel_id, mitglied_id) WHERE deleted_at IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_clubdeckel_befreiung_active "
    "ON clubdeckel_beitrag_befreiung (deckel_id, mitglied_id) WHERE deleted_at IS NULL",
    # Beitrag maximal einmal je Mitglied+Monat (aktive Zeilen; der Nachbucher
    # überspringt zusätzlich auch stornierte Monate — Storno heißt „erlassen").
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_clubdeckel_buchung_beitrag "
    "ON clubdeckel_buchung (deckel_id, mitglied_id, beitrag_monat) "
    "WHERE typ = 'beitrag' AND deleted_at IS NULL",
)

_CLUBDECKEL_TRIGGERS = (
    ('trig_clubdeckel_audit_insert',              'INSERT', 'clubdeckel',              'fn_clubdeckel_audit_insert'),
    ('trig_clubdeckel_audit_update',              'UPDATE', 'clubdeckel',              'fn_clubdeckel_audit_update'),
    ('trig_clubdeckel_berechtigung_audit_insert', 'INSERT', 'clubdeckel_berechtigung', 'fn_clubdeckel_berechtigung_audit_insert'),
    ('trig_clubdeckel_berechtigung_audit_update', 'UPDATE', 'clubdeckel_berechtigung', 'fn_clubdeckel_berechtigung_audit_update'),
    ('trig_clubdeckel_gruppe_audit_insert',       'INSERT', 'clubdeckel_gruppe',       'fn_clubdeckel_gruppe_audit_insert'),
    ('trig_clubdeckel_gruppe_audit_update',       'UPDATE', 'clubdeckel_gruppe',       'fn_clubdeckel_gruppe_audit_update'),
    ('trig_clubdeckel_artikel_audit_insert',      'INSERT', 'clubdeckel_artikel',      'fn_clubdeckel_artikel_audit_insert'),
    ('trig_clubdeckel_artikel_audit_update',      'UPDATE', 'clubdeckel_artikel',      'fn_clubdeckel_artikel_audit_update'),
    ('trig_clubdeckel_befreiung_audit_insert',    'INSERT', 'clubdeckel_beitrag_befreiung', 'fn_clubdeckel_befreiung_audit_insert'),
    ('trig_clubdeckel_befreiung_audit_update',    'UPDATE', 'clubdeckel_beitrag_befreiung', 'fn_clubdeckel_befreiung_audit_update'),
    ('trig_clubdeckel_buchung_audit_insert',      'INSERT', 'clubdeckel_buchung',      'fn_clubdeckel_buchung_audit_insert'),
    ('trig_clubdeckel_buchung_audit_update',      'UPDATE', 'clubdeckel_buchung',      'fn_clubdeckel_buchung_audit_update'),
)

_CLUBDECKEL_FNS = (
    _FN_CLUBDECKEL_AUDIT_INSERT, _FN_CLUBDECKEL_AUDIT_UPDATE,
    _FN_CLUBDECKEL_BERECHTIGUNG_AUDIT_INSERT, _FN_CLUBDECKEL_BERECHTIGUNG_AUDIT_UPDATE,
    _FN_CLUBDECKEL_GRUPPE_AUDIT_INSERT, _FN_CLUBDECKEL_GRUPPE_AUDIT_UPDATE,
    _FN_CLUBDECKEL_ARTIKEL_AUDIT_INSERT, _FN_CLUBDECKEL_ARTIKEL_AUDIT_UPDATE,
    _FN_CLUBDECKEL_BEFREIUNG_AUDIT_INSERT, _FN_CLUBDECKEL_BEFREIUNG_AUDIT_UPDATE,
    _FN_CLUBDECKEL_BUCHUNG_AUDIT_INSERT, _FN_CLUBDECKEL_BUCHUNG_AUDIT_UPDATE,
)


# ----------------------------------------------------------------------------
# Sammlungen/Events der Teamkasse (Schema v114, Ticket #181)
# ----------------------------------------------------------------------------
# Ein Event ist eine EINMALIGE Umlage auf den ganzen Kader („60. Geburtstag
# Klaus: 5 € von allen") — strukturell der Monatsbeitrag ohne Monat. Gebucht
# wird auf den CLUB: je Teilnehmer eine Zeile typ='event' über −betrag, der
# Team-Saldo steigt entsprechend. Wer die Auslage hatte, holt sie sich danach
# über den vorhandenen An-/Verkauf ('einkauf') zurück; es gibt also bewusst
# kein zweites Geldfluss-Muster.
#
# Wer zahlt mit? Der am Buchungstag aktive Kader, MINUS
#   - clubdeckel_event.fuer_mitglied_id — der, für den gesammelt wird (das
#     Geburtstagskind zahlt sein eigenes Geschenk nicht), und
#   - clubdeckel_event_opt_out — der generelle „macht bei Sammlungen nicht
#     mit"-Haken je Mitglied, gepflegt an der Mitgliederliste der Teamkasse.
#     Er hängt am DECKEL, nicht am Event: eine dauerhafte Haltung, keine
#     Einzelfallentscheidung (Muster wie clubdeckel_beitrag_befreiung).
#
# Erneutes Buchen ist idempotent und überspringt nur AKTIVE Zeilen — anders als
# beim Beitrag, wo auch ein Storno den Monat als erledigt gilt. Beim Beitrag
# heißt Storno „erlassen", weil der Sammellauf sonst automatisch nachbuchen
# würde; ein Event bucht dagegen immer ein Mensch, und der will nach einem
# Storno („falscher Betrag") genau das: korrigieren und neu buchen.

_CLUBDECKEL_EVENT_COLS = (
    "id, version, deckel_id, name, betrag, fuer_mitglied_id, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_CLUBDECKEL_EVENT_VALS = ", ".join(
    "NEW." + c.strip() for c in _CLUBDECKEL_EVENT_COLS.split(","))

_CLUBDECKEL_EVENT_OPT_OUT_COLS = (
    "id, version, deckel_id, mitglied_id, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_CLUBDECKEL_EVENT_OPT_OUT_VALS = ", ".join(
    "NEW." + c.strip() for c in _CLUBDECKEL_EVENT_OPT_OUT_COLS.split(","))

_FN_CLUBDECKEL_EVENT_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_event_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO clubdeckel_event_history ({_CLUBDECKEL_EVENT_COLS})
        VALUES ({_CLUBDECKEL_EVENT_VALS});
        RETURN NEW;
    END; $$;
"""

_FN_CLUBDECKEL_EVENT_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_event_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version IS DISTINCT FROM OLD.version THEN
            INSERT INTO clubdeckel_event_history ({_CLUBDECKEL_EVENT_COLS})
            VALUES ({_CLUBDECKEL_EVENT_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_FN_CLUBDECKEL_EVENT_OPT_OUT_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_event_opt_out_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO clubdeckel_event_opt_out_history ({_CLUBDECKEL_EVENT_OPT_OUT_COLS})
        VALUES ({_CLUBDECKEL_EVENT_OPT_OUT_VALS});
        RETURN NEW;
    END; $$;
"""

_FN_CLUBDECKEL_EVENT_OPT_OUT_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_clubdeckel_event_opt_out_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version IS DISTINCT FROM OLD.version THEN
            INSERT INTO clubdeckel_event_opt_out_history ({_CLUBDECKEL_EVENT_OPT_OUT_COLS})
            VALUES ({_CLUBDECKEL_EVENT_OPT_OUT_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

# Eigene Konstante statt Teil von _DDL_CLUBDECKEL: Die Tabellen kamen erst mit
# v114, die historische Migration v74→v75 darf sie also NICHT anlegen. Geteilt
# zwischen Frischaufbau und Migration v113→v114 (Fresh == Migriert).
_DDL_CLUBDECKEL_EVENT = """
    CREATE TABLE IF NOT EXISTS clubdeckel_event (
      id               SERIAL PRIMARY KEY,
      deckel_id        INTEGER NOT NULL REFERENCES clubdeckel(id),
      name             TEXT NOT NULL,
      betrag           NUMERIC(10,2) NOT NULL,
      -- Für wen gesammelt wird; zahlt selbst nicht mit. NULL = niemand
      -- ausgenommen (z. B. „Kasten für den Kühlschrank").
      fuer_mitglied_id INTEGER REFERENCES mitglied(id),
      loesch_ref       TEXT,
      version          INTEGER NOT NULL DEFAULT 1,
      created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by       TEXT NOT NULL,
      updated_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by       TEXT NOT NULL,
      deleted_at       TEXT,
      deleted_by       TEXT
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_event_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      deckel_id INTEGER, name TEXT, betrag NUMERIC(10,2), fuer_mitglied_id INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_event_opt_out (
      id          SERIAL PRIMARY KEY,
      deckel_id   INTEGER NOT NULL REFERENCES clubdeckel(id),
      mitglied_id INTEGER NOT NULL REFERENCES mitglied(id),
      loesch_ref  TEXT,
      version     INTEGER NOT NULL DEFAULT 1,
      created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by  TEXT NOT NULL,
      updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by  TEXT NOT NULL,
      deleted_at  TEXT,
      deleted_by  TEXT
    );
    CREATE TABLE IF NOT EXISTS clubdeckel_event_opt_out_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      deckel_id INTEGER, mitglied_id INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

# event_id an der Buchung + der um 'event' erweiterte typ-CHECK. Wie
# _CLUBDECKEL_BUCHUNG_TERMIN_FK bewusst NICHT inline in _DDL_CLUBDECKEL: dort
# entsteht clubdeckel_buchung VOR clubdeckel_event. Der CHECK trägt denselben
# Namen, den Postgres der Inline-Fassung gibt — sonst sähen frisch und migriert
# verschieden aus.
_CLUBDECKEL_BUCHUNG_EVENT_DDL = (
    "ALTER TABLE clubdeckel_buchung ADD COLUMN IF NOT EXISTS event_id INTEGER",
    "ALTER TABLE clubdeckel_buchung_history ADD COLUMN IF NOT EXISTS event_id INTEGER",
    "ALTER TABLE clubdeckel_buchung DROP CONSTRAINT IF EXISTS fk_clubdeckel_buchung_event",
    "ALTER TABLE clubdeckel_buchung ADD CONSTRAINT fk_clubdeckel_buchung_event "
    "FOREIGN KEY (event_id) REFERENCES clubdeckel_event(id)",
    "ALTER TABLE clubdeckel_buchung DROP CONSTRAINT IF EXISTS clubdeckel_buchung_typ_check",
    "ALTER TABLE clubdeckel_buchung ADD CONSTRAINT clubdeckel_buchung_typ_check "
    "CHECK (typ IN ('konsum', 'verkauf', 'kauf', 'einkauf', 'zahlung', 'beitrag', 'event'))",
)

_CLUBDECKEL_EVENT_INDEXES = (
    ("idx_clubdeckel_event_deckel_id",          "clubdeckel_event(deckel_id)"),
    ("idx_clubdeckel_event_fuer_mitglied",      "clubdeckel_event(fuer_mitglied_id)"),
    ("idx_clubdeckel_event_deleted_at",         "clubdeckel_event(deleted_at)"),
    ("idx_clubdeckel_event_history_id",         "clubdeckel_event_history(id)"),
    ("idx_clubdeckel_event_opt_out_deckel_id",  "clubdeckel_event_opt_out(deckel_id)"),
    ("idx_clubdeckel_event_opt_out_mitglied",   "clubdeckel_event_opt_out(mitglied_id)"),
    ("idx_clubdeckel_event_opt_out_deleted_at", "clubdeckel_event_opt_out(deleted_at)"),
    ("idx_clubdeckel_event_opt_out_history_id", "clubdeckel_event_opt_out_history(id)"),
    ("idx_clubdeckel_buchung_event_id",         "clubdeckel_buchung(event_id)"),
)

_CLUBDECKEL_EVENT_UNIQUE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_clubdeckel_event_opt_out_active "
    "ON clubdeckel_event_opt_out (deckel_id, mitglied_id) WHERE deleted_at IS NULL",
    # Ein Mitglied zahlt je Event höchstens einmal. Nur aktive Zeilen: nach dem
    # Storno darf dasselbe Event erneut gebucht werden (s. Kommentar oben).
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_clubdeckel_buchung_event "
    "ON clubdeckel_buchung (deckel_id, mitglied_id, event_id) "
    "WHERE typ = 'event' AND deleted_at IS NULL",
)

# Saldovortrag im Ledger (Schema v117, #187). Wie _CLUBDECKEL_BUCHUNG_EVENT_DDL
# bewusst NICHT inline in _DDL_CLUBDECKEL, sondern als eigener Schritt hinterher:
# Der typ-CHECK trägt denselben Namen, den Postgres der Inline-Fassung gibt, und
# wird hier ein zweites Mal ersetzt — die Reihenfolge (erst Event, dann Vortrag)
# ist deshalb im Frischaufbau dieselbe wie in den Migrationen.
#
# vortrag_ref markiert alle Zeilen EINES Abschlusslaufs je Mitglied und Deckel —
# die zusammengefassten ebenso wie die Vortragszeile, die aus ihnen entstanden ist.
# Sie ist der Grund, warum eine zusammengefasste Zeile nicht per restore()
# zurückgeholt werden darf: Ihr Betrag steckt bereits im Vortrag, ein
# Wiederherstellen rechnete ihn ein zweites Mal in den Saldo.
#
# Ein TEXT-Batch statt eines Fremdschlüssels auf die Vortragszeile, weil es die
# Vortragszeile nicht immer gibt: Ergibt der Abschluss 0,00 EUR, entsteht keine —
# die zusammengefassten Zeilen brauchen die Markierung aber trotzdem. Wie
# `loesch_ref` eine reine Verwaltungsspalte und deshalb NICHT in der History.
_CLUBDECKEL_BUCHUNG_VORTRAG_DDL = (
    "ALTER TABLE clubdeckel_buchung ADD COLUMN IF NOT EXISTS vortrag_ref TEXT",
    "ALTER TABLE clubdeckel_buchung DROP CONSTRAINT IF EXISTS clubdeckel_buchung_typ_check",
    "ALTER TABLE clubdeckel_buchung ADD CONSTRAINT clubdeckel_buchung_typ_check "
    "CHECK (typ IN ('konsum', 'verkauf', 'kauf', 'einkauf', 'zahlung', 'beitrag', "
    "'event', 'vortrag'))",
)

_CLUBDECKEL_VORTRAG_INDEXES = (
    ("idx_clubdeckel_buchung_vortrag_ref", "clubdeckel_buchung(vortrag_ref)"),
)

_CLUBDECKEL_VORTRAG_UNIQUE_INDEXES = (
    # Rollierend: Es gibt je Mitglied und Deckel dauerhaft HÖCHSTENS EINE aktive
    # Vortragszeile. Ohne diesen Index entstünde pro Abschlusslauf eine weitere und
    # die Menge wüchse wieder unbegrenzt — genau das, was der Vortrag verhindern soll.
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_clubdeckel_buchung_vortrag_active "
    "ON clubdeckel_buchung (deckel_id, mitglied_id) "
    "WHERE typ = 'vortrag' AND deleted_at IS NULL",
)

_CLUBDECKEL_EVENT_TRIGGERS = (
    ('trig_clubdeckel_event_audit_insert',         'INSERT', 'clubdeckel_event',         'fn_clubdeckel_event_audit_insert'),
    ('trig_clubdeckel_event_audit_update',         'UPDATE', 'clubdeckel_event',         'fn_clubdeckel_event_audit_update'),
    ('trig_clubdeckel_event_opt_out_audit_insert', 'INSERT', 'clubdeckel_event_opt_out', 'fn_clubdeckel_event_opt_out_audit_insert'),
    ('trig_clubdeckel_event_opt_out_audit_update', 'UPDATE', 'clubdeckel_event_opt_out', 'fn_clubdeckel_event_opt_out_audit_update'),
)

_CLUBDECKEL_EVENT_FNS = (
    _FN_CLUBDECKEL_EVENT_AUDIT_INSERT, _FN_CLUBDECKEL_EVENT_AUDIT_UPDATE,
    _FN_CLUBDECKEL_EVENT_OPT_OUT_AUDIT_INSERT, _FN_CLUBDECKEL_EVENT_OPT_OUT_AUDIT_UPDATE,
)


# ============================================================================
# Web-Push-Subscriptions (Schema v67, Ticket #96)
# ----------------------------------------------------------------------------
# Pro Gerät/Browser eine Subscription (endpoint + Schlüssel p256dh/auth), die der
# Nutzer über den Service Worker anlegt. Analog zu user_sessions: geräte-gebunden,
# Soft-Revoke über revoked_at/revoked_by (kein Hard-Delete), *_history + Audit-
# Trigger. Wird eine Subscription vom Push-Dienst mit 404/410 abgewiesen, revoken
# wir sie (Standard-Push-Hygiene). Zeitbasiertes Prune analog user_sessions.
# ============================================================================
_DDL_PUSH_SUBSCRIPTIONS = """
    CREATE TABLE IF NOT EXISTS push_subscriptions (
      id            SERIAL PRIMARY KEY,
      user_id       INTEGER NOT NULL REFERENCES users(id),
      endpoint      TEXT UNIQUE NOT NULL,
      p256dh        TEXT NOT NULL,
      auth          TEXT NOT NULL,
      user_agent    TEXT,
      device_label  TEXT,
      last_used_at  TEXT,
      revoked_at    TEXT,
      revoked_by    TEXT,
      version       INTEGER NOT NULL DEFAULT 1,
      created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS push_subscriptions_history (
      id            INTEGER NOT NULL,
      version       INTEGER NOT NULL,
      user_id       INTEGER NOT NULL,
      endpoint      TEXT NOT NULL,
      p256dh        TEXT NOT NULL,
      auth          TEXT NOT NULL,
      user_agent    TEXT,
      device_label  TEXT,
      last_used_at  TEXT,
      revoked_at    TEXT,
      revoked_by    TEXT,
      created_at    TEXT NOT NULL,
      PRIMARY KEY (id, version)
    );
"""

_FN_PUSH_SUBSCRIPTIONS_AUDIT_INSERT = """
CREATE OR REPLACE FUNCTION fn_push_subscriptions_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO push_subscriptions_history (
        id, version, user_id, endpoint, p256dh, auth, user_agent, device_label,
        last_used_at, revoked_at, revoked_by, created_at
    ) VALUES (
        NEW.id, NEW.version, NEW.user_id, NEW.endpoint, NEW.p256dh, NEW.auth, NEW.user_agent, NEW.device_label,
        NEW.last_used_at, NEW.revoked_at, NEW.revoked_by, NEW.created_at
    );
    RETURN NEW;
END; $$;
"""

_FN_PUSH_SUBSCRIPTIONS_AUDIT_UPDATE = """
CREATE OR REPLACE FUNCTION fn_push_subscriptions_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.version != OLD.version THEN
        INSERT INTO push_subscriptions_history (
            id, version, user_id, endpoint, p256dh, auth, user_agent, device_label,
            last_used_at, revoked_at, revoked_by, created_at
        ) VALUES (
            NEW.id, NEW.version, NEW.user_id, NEW.endpoint, NEW.p256dh, NEW.auth, NEW.user_agent, NEW.device_label,
            NEW.last_used_at, NEW.revoked_at, NEW.revoked_by, NEW.created_at
        );
    END IF;
    RETURN NEW;
END; $$;
"""

_PUSH_SUBSCRIPTIONS_TRIGGERS = (
    ('trig_push_subscriptions_audit_insert', 'INSERT', 'push_subscriptions', 'fn_push_subscriptions_audit_insert'),
    ('trig_push_subscriptions_audit_update', 'UPDATE', 'push_subscriptions', 'fn_push_subscriptions_audit_update'),
)

_PUSH_SUBSCRIPTIONS_INDEXES = (
    ("idx_push_subscriptions_user_id",     "push_subscriptions(user_id)"),
    ("idx_push_subscriptions_revoked_at",  "push_subscriptions(revoked_at)"),
    ("idx_push_subscriptions_history_id",  "push_subscriptions_history(id)"),
)


# ============================================================================
# Passkeys / WebAuthn (Schema v126): Anmeldung per Fingerabdruck/Face ID
# ----------------------------------------------------------------------------
# webauthn_credential: je Gerät (bzw. je synchronisiertem Schlüsselbund) ein
# Passkey. Gespeichert wird nur der ÖFFENTLICHE Schlüssel – Biometrie verlässt
# das Handy nie. Gerätebindung wie push_subscriptions: Soft-Revoke über
# revoked_at/revoked_by + version-Bump, *_history per Audit-Trigger, Prune über
# die LOG_REGISTRY (Frist ab revoked_at). sign_count/last_used_at laufen bei
# jeder Anmeldung OHNE version-Bump mit (Aktivitätsnotiz, kein History-Wildwuchs).
#
# webauthn_challenge: Liste der EINGELÖSTEN Challenges (nur SHA-256-Hash). Der
# Server gibt Challenges signiert und mit Ablaufzeit aus, ohne dabei in die DB zu
# schreiben (der Login-Aufruf ist anonym – sonst ließe sich die Tabelle von außen
# füllen). Der Unique-Index auf den Hash macht jede Challenge genau einmal
# einlösbar, auch über mehrere Worker. Append-only, keine History. Beim Login ist
# das Konto vorher unbekannt (Passkey ohne Kennung) – deshalb user_id NULL und
# nicht auth_tokens, wo user_id Pflicht ist.
# DDL/Trigger/Index-Konstanten geteilt zwischen Frischaufbau und Migration v125→v126.
# ============================================================================
_WEBAUTHN_CREDENTIAL_COLS = (
    "id, version, user_id, credential_id, public_key, sign_count, transports, "
    "aaguid, backed_up, geraet_label, user_agent, last_used_at, "
    "revoked_at, revoked_by, created_at"
)
_WEBAUTHN_CREDENTIAL_VALS = ", ".join(
    "NEW." + c.strip() for c in _WEBAUTHN_CREDENTIAL_COLS.split(",")
)

_DDL_WEBAUTHN = """
    CREATE TABLE IF NOT EXISTS webauthn_credential (
      id             SERIAL PRIMARY KEY,
      user_id        INTEGER NOT NULL REFERENCES users(id),
      credential_id  TEXT NOT NULL UNIQUE,
      public_key     BYTEA NOT NULL,
      sign_count     BIGINT NOT NULL DEFAULT 0,
      transports     TEXT,
      aaguid         TEXT,
      backed_up      BOOLEAN NOT NULL DEFAULT FALSE,
      geraet_label   TEXT,
      user_agent     TEXT,
      last_used_at   TIMESTAMPTZ,
      revoked_at     TIMESTAMPTZ,
      revoked_by     TEXT,
      version        INTEGER NOT NULL DEFAULT 1,
      created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS webauthn_credential_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      user_id INTEGER, credential_id TEXT, public_key BYTEA, sign_count BIGINT,
      transports TEXT, aaguid TEXT, backed_up BOOLEAN, geraet_label TEXT,
      user_agent TEXT, last_used_at TIMESTAMPTZ, revoked_at TIMESTAMPTZ,
      revoked_by TEXT, created_at TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE TABLE IF NOT EXISTS webauthn_challenge (
      id              BIGSERIAL PRIMARY KEY,
      challenge_hash  TEXT NOT NULL UNIQUE,
      zweck           TEXT NOT NULL CHECK (zweck IN ('register', 'login')),
      user_id         INTEGER REFERENCES users(id),
      expires_at      TIMESTAMPTZ NOT NULL,
      used_at         TIMESTAMPTZ,
      created_at      TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
"""

_FN_WEBAUTHN_CREDENTIAL_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_webauthn_credential_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO webauthn_credential_history ({_WEBAUTHN_CREDENTIAL_COLS})
        VALUES ({_WEBAUTHN_CREDENTIAL_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_WEBAUTHN_CREDENTIAL_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_webauthn_credential_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO webauthn_credential_history ({_WEBAUTHN_CREDENTIAL_COLS})
            VALUES ({_WEBAUTHN_CREDENTIAL_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_WEBAUTHN_TRIGGERS = (
    ('trig_webauthn_credential_audit_insert', 'INSERT', 'webauthn_credential',
     'fn_webauthn_credential_audit_insert'),
    ('trig_webauthn_credential_audit_update', 'UPDATE', 'webauthn_credential',
     'fn_webauthn_credential_audit_update'),
)

_WEBAUTHN_INDEXES = (
    ("idx_webauthn_credential_user_id",     "webauthn_credential(user_id)"),
    ("idx_webauthn_credential_revoked_at",  "webauthn_credential(revoked_at)"),
    ("idx_webauthn_credential_history_id",  "webauthn_credential_history(id)"),
    ("idx_webauthn_challenge_user_id",      "webauthn_challenge(user_id)"),
    ("idx_webauthn_challenge_expires_at",   "webauthn_challenge(expires_at)"),
)


# ============================================================================
# Teamkasse: Meldung von Fremdbuchungen (Schema v127)
# ----------------------------------------------------------------------------
# Bucht jemand anderes auf ein Teamkassen-Konto (Wart am Tresen, Zahlung,
# An-/Verkauf, Sammlung, Storno/Wiederherstellung), bekommt der Kontoinhaber
# eine Nachricht. Am Tresen fallen solche Buchungen Strich für Strich an, deshalb
# merkt die API sie hier nur vor; der Sidecar `clubdeckel-meldung` verschickt sie
# gebündelt, sobald auf dem Konto eine Weile Ruhe war.
#
# Warteschlange, kein Datensatz mit Lebenszyklus: kein Soft-Delete, keine
# History. `gemeldet_at` markiert erledigte Zeilen, die LOG_REGISTRY räumt sie
# nach Frist ab (prune_service). Empfänger und Details kommen beim Versand aus der
# Buchung selbst, deshalb nur der Verweis auf sie plus Was und Wer.
_DDL_CLUBDECKEL_MELDUNG = """
    CREATE TABLE IF NOT EXISTS clubdeckel_meldung (
      id          BIGSERIAL PRIMARY KEY,
      buchung_id  INTEGER NOT NULL REFERENCES clubdeckel_buchung(id),
      aktion      TEXT NOT NULL
                  CHECK (aktion IN ('gebucht', 'storniert', 'wiederhergestellt')),
      akteur      TEXT NOT NULL,
      created_at  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
      gemeldet_at TIMESTAMPTZ
    );
"""

_CLUBDECKEL_MELDUNG_INDEXES = (
    ("idx_clubdeckel_meldung_buchung_id", "clubdeckel_meldung(buchung_id)"),
    ("idx_clubdeckel_meldung_offen",
     "clubdeckel_meldung(created_at) WHERE gemeldet_at IS NULL"),
)


# ============================================================================
# Frühere Mitgliedszeiten (Schema v128, Ticket #221)
# ----------------------------------------------------------------------------
# Ein Mitglied führt genau EIN laufendes Paar eintrittsdatum/austrittsdatum – daran
# hängen Beitragslauf, Statistik, Ehrungen und die Zuordnungs-Prüfungen. Tritt jemand
# nach einem Austritt erneut ein, wandert das abgeschlossene Paar hierher, und am
# Mitglied beginnt eine neue Zeit. So bleibt das laufende Modell unverändert, und die
# Vorzeit geht nicht in der History unter.
#
# Bewusst nur Ablage: Weder Beitrag noch Statistik noch Ehrungen lesen diese Tabelle
# (Ehrungen zählen ab dem letzten Eintritt – so entschieden). Soft-Delete + History
# wie jede Stammdaten-Tabelle; Prune über PRUNE_REGISTRY und die Austritts-Regel.
_MITGLIED_VORZEIT_COLS = (
    "id, version, mitglied_id, eintrittsdatum, austrittsdatum, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_MITGLIED_VORZEIT_VALS = ", ".join(
    "NEW." + c.strip() for c in _MITGLIED_VORZEIT_COLS.split(","))

_DDL_MITGLIED_VORZEIT = """
    CREATE TABLE IF NOT EXISTS mitglied_vorzeit (
      id              SERIAL PRIMARY KEY,
      mitglied_id     INTEGER NOT NULL REFERENCES mitglied(id),
      eintrittsdatum  TEXT,
      austrittsdatum  TEXT NOT NULL,
      version         INTEGER NOT NULL DEFAULT 1,
      created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by      TEXT,
      updated_at      TEXT,
      updated_by      TEXT,
      deleted_at      TEXT,
      deleted_by      TEXT
    );
    CREATE TABLE IF NOT EXISTS mitglied_vorzeit_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      mitglied_id INTEGER, eintrittsdatum TEXT, austrittsdatum TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

_FN_MITGLIED_VORZEIT_AUDIT_INSERT, _FN_MITGLIED_VORZEIT_AUDIT_UPDATE = _audit_fns(
    "mitglied_vorzeit", _MITGLIED_VORZEIT_COLS, _MITGLIED_VORZEIT_VALS)

_MITGLIED_VORZEIT_TRIGGERS = (
    ('trig_mitglied_vorzeit_audit_insert', 'INSERT', 'mitglied_vorzeit',
     'fn_mitglied_vorzeit_audit_insert'),
    ('trig_mitglied_vorzeit_audit_update', 'UPDATE', 'mitglied_vorzeit',
     'fn_mitglied_vorzeit_audit_update'),
)

_MITGLIED_VORZEIT_INDEXES = (
    ("idx_mitglied_vorzeit_mitglied_id", "mitglied_vorzeit(mitglied_id)"),
    ("idx_mitglied_vorzeit_deleted_at",  "mitglied_vorzeit(deleted_at)"),
    ("idx_mitglied_vorzeit_history_id",  "mitglied_vorzeit_history(id)"),
)


# ============================================================================
# Mannschafts-Termine (Schema v68, Spielbetrieb Etappe 1, #95)
# ----------------------------------------------------------------------------
# Termine (Training/Spiel/Sonstiges) je Mannschaft. Zugriff über die Kader-ACL
# (mitglied_mannschaft): betreuer/uebungsleiter verwalten, alle aktiven
# Kader-Mitglieder lesen; nur das übergreifende Verwalten hängt am globalen
# Recht `termine.verwalten` (analog kassen.verwalten/tresor.verwalten).
# beginn/ende sind lokale Wandzeit als TEXT ('YYYY-MM-DDTHH:MM') — wie alle
# Domänen-Daten; sie gehören bewusst NICHT in _AUDIT_TS_COLUMNS.
# serie_id (Vorgriff Terminserien, noch ohne FK) und extern_ref (DFBnet-
# Spielkennung für den Spielplan-Import, Etappe 3) sind vorbereitet.
# DDL/Trigger/Index-Konstanten geteilt zwischen Frischaufbau und Migration v67→v68.
# ============================================================================
_TERMINE_COLS = (
    "id, version, mannschaft_id, serie_id, typ, beginn, ende, ort, spielstaette_id, "
    "treffpunkt, treffpunkt_zeit, gegner, heim_auswaerts, extern_ref, extern_stand, "
    "status, beschreibung, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TERMINE_VALS = ", ".join("NEW." + c.strip() for c in _TERMINE_COLS.split(","))

_FN_TERMINE_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_termine_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO termine_history ({_TERMINE_COLS}) VALUES ({_TERMINE_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_TERMINE_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_termine_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO termine_history ({_TERMINE_COLS}) VALUES ({_TERMINE_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_DDL_TERMINE = """
    CREATE TABLE IF NOT EXISTS termine (
      id              SERIAL PRIMARY KEY,
      mannschaft_id   INTEGER NOT NULL REFERENCES mannschaft(id),
      serie_id        INTEGER,
      typ             TEXT NOT NULL,
      beginn          TEXT NOT NULL,
      ende            TEXT,
      ort             TEXT,
      treffpunkt      TEXT,
      treffpunkt_zeit TEXT,
      gegner          TEXT,
      heim_auswaerts  TEXT,
      extern_ref      TEXT,
      status          TEXT NOT NULL DEFAULT 'geplant',
      beschreibung    TEXT,
      version         INTEGER NOT NULL DEFAULT 1,
      created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by      TEXT NOT NULL,
      updated_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by      TEXT NOT NULL,
      deleted_at      TEXT,
      deleted_by      TEXT,
      CHECK (typ IN ('training', 'spiel', 'sonstiges')),
      CHECK (status IN ('geplant', 'abgesagt')),
      CHECK (heim_auswaerts IN ('heim', 'auswaerts'))
    );
    CREATE TABLE IF NOT EXISTS termine_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      mannschaft_id INTEGER, serie_id INTEGER, typ TEXT, beginn TEXT, ende TEXT,
      ort TEXT, treffpunkt TEXT, treffpunkt_zeit TEXT, gegner TEXT,
      heim_auswaerts TEXT, extern_ref TEXT, status TEXT, beschreibung TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

_TERMINE_INDEXES = (
    ("idx_termine_mannschaft_id", "termine(mannschaft_id)"),
    ("idx_termine_beginn",        "termine(beginn)"),
    ("idx_termine_deleted_at",    "termine(deleted_at)"),
    ("idx_termine_history_id",    "termine_history(id)"),
)

# Die Spielkennung identifiziert das SPIEL, nicht unseren Kalendereintrag: Treffen
# zwei eigene Mannschaften aufeinander, braucht JEDE einen eigenen Termin, sonst
# kann nur ein Kader zu-/absagen. Eindeutig ist deshalb das Paar aus Mannschaft und
# Spielkennung (Schema v82; vorher global über extern_ref).
# Schnappschuss des zuletzt importierten Stands (Schema v83, Ticket #95).
#
# Ohne ihn ließe sich „das DFBnet hat sich geändert" nicht von „das Team hat den
# Termin angepasst" unterscheiden — die App würde bei jedem Lauf erneut nachfragen,
# obwohl das Team seine Abweichung längst so will. Inhalt: die Vergleichsfelder
# (beginn, ort, heim_auswaerts, gegner) als JSONB, geschrieben nur vom Import.
_TERMINE_EXTERN_STAND_SQL = (
    "ALTER TABLE termine ADD COLUMN IF NOT EXISTS extern_stand JSONB",
    "ALTER TABLE termine_history ADD COLUMN IF NOT EXISTS extern_stand JSONB",
)

_TERMINE_UNIQUE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_termine_extern_ref_mannschaft "
    "ON termine (mannschaft_id, extern_ref) "
    "WHERE deleted_at IS NULL AND extern_ref IS NOT NULL",
)

_TERMINE_TRIGGERS = (
    ('trig_termine_audit_insert', 'INSERT', 'termine', 'fn_termine_audit_insert'),
    ('trig_termine_audit_update', 'UPDATE', 'termine', 'fn_termine_audit_update'),
)


# ============================================================================
# Termin-Zusagen (RSVP, #95 Etappe 2, Schema v68→v69): je Termin eine aktive
# Antwort ('zu'/'vielleicht'/'ab') pro Kader-Mitglied. Zugriff über dieselbe
# Kader-ACL wie die Termine (kein neues globales Recht). Soft-Delete = Antwort
# zurücknehmen; erneutes Setzen re-aktiviert per UPDATE (version-Bump → History).
# Aktive Eindeutigkeit via partiellem Unique-Index (Muster wie ticket_teilnehmer).
# DDL/Trigger/Index-Konstanten geteilt zwischen Frischaufbau und Migration v68→v69.
# ============================================================================
_TERMIN_ZUSAGE_COLS = (
    "id, version, termin_id, mitglied_id, antwort, kommentar, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TERMIN_ZUSAGE_VALS = ", ".join("NEW." + c.strip() for c in _TERMIN_ZUSAGE_COLS.split(","))

_FN_TERMIN_ZUSAGE_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_termin_zusage_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO termin_zusage_history ({_TERMIN_ZUSAGE_COLS}) VALUES ({_TERMIN_ZUSAGE_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_TERMIN_ZUSAGE_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_termin_zusage_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO termin_zusage_history ({_TERMIN_ZUSAGE_COLS}) VALUES ({_TERMIN_ZUSAGE_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_DDL_TERMIN_ZUSAGE = """
    CREATE TABLE IF NOT EXISTS termin_zusage (
      id           SERIAL PRIMARY KEY,
      termin_id    INTEGER NOT NULL REFERENCES termine(id),
      mitglied_id  INTEGER NOT NULL REFERENCES mitglied(id),
      -- NULL = eingeladen, aber noch nicht geantwortet (v102). Die Zeile selbst
      -- macht das Mitglied zum Gast des Termins; die Antwort kommt später.
      antwort      TEXT,
      kommentar    TEXT,
      version      INTEGER NOT NULL DEFAULT 1,
      created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by   TEXT NOT NULL,
      updated_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by   TEXT NOT NULL,
      deleted_at   TEXT,
      deleted_by   TEXT,
      CHECK (antwort IS NULL OR antwort IN ('zu', 'vielleicht', 'ab'))
    );
    CREATE TABLE IF NOT EXISTS termin_zusage_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      termin_id INTEGER, mitglied_id INTEGER, antwort TEXT, kommentar TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

_TERMIN_ZUSAGE_INDEXES = (
    ("idx_termin_zusage_termin_id",   "termin_zusage(termin_id)"),
    ("idx_termin_zusage_mitglied_id", "termin_zusage(mitglied_id)"),
    ("idx_termin_zusage_deleted_at",  "termin_zusage(deleted_at)"),
    ("idx_termin_zusage_history_id",  "termin_zusage_history(id)"),
)

_TERMIN_ZUSAGE_UNIQUE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_termin_zusage_active "
    "ON termin_zusage (termin_id, mitglied_id) WHERE deleted_at IS NULL",
)

_TERMIN_ZUSAGE_TRIGGERS = (
    ('trig_termin_zusage_audit_insert', 'INSERT', 'termin_zusage', 'fn_termin_zusage_audit_insert'),
    ('trig_termin_zusage_audit_update', 'UPDATE', 'termin_zusage', 'fn_termin_zusage_audit_update'),
)


# ============================================================================
# Terminserien (#95, Schema v69→v70): wöchentliche Vorlage je Mannschaft, aus der
# konkrete termine-Instanzen ROLLIEREND materialisiert werden (Horizont im
# Repository). start_datum ist der Anker (definiert den Wochentag), ende_datum
# optional (offenes Ende). materialisiert_bis ist das Wasserzeichen des
# Generators: es wird nie rückwärts bewegt, damit gelöschte/abgesagte Instanzen
# nie neu erzeugt werden (auch prune-sicher). Keine Spiel-Serien (nur
# training/sonstiges); der bisher lose termine.serie_id bekommt hier den FK.
# DDL/Trigger/Index-Konstanten geteilt zwischen Frischaufbau und Migration v69→v70.
# ============================================================================
_TERMIN_SERIE_COLS = (
    "id, version, mannschaft_id, typ, beginn_zeit, ende_zeit, ort, spielstaette_id, "
    "treffpunkt, treffpunkt_zeit, beschreibung, start_datum, intervall_wochen, ende_datum, "
    "materialisiert_bis, created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TERMIN_SERIE_VALS = ", ".join("NEW." + c.strip() for c in _TERMIN_SERIE_COLS.split(","))

_FN_TERMIN_SERIE_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_termin_serie_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO termin_serie_history ({_TERMIN_SERIE_COLS}) VALUES ({_TERMIN_SERIE_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_TERMIN_SERIE_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_termin_serie_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO termin_serie_history ({_TERMIN_SERIE_COLS}) VALUES ({_TERMIN_SERIE_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_DDL_TERMIN_SERIE = """
    CREATE TABLE IF NOT EXISTS termin_serie (
      id                 SERIAL PRIMARY KEY,
      mannschaft_id      INTEGER NOT NULL REFERENCES mannschaft(id),
      typ                TEXT NOT NULL DEFAULT 'training',
      beginn_zeit        TEXT NOT NULL,
      ende_zeit          TEXT,
      ort                TEXT,
      treffpunkt         TEXT,
      treffpunkt_zeit    TEXT,
      beschreibung       TEXT,
      start_datum        TEXT NOT NULL,
      intervall_wochen   INTEGER NOT NULL DEFAULT 1,
      ende_datum         TEXT,
      materialisiert_bis TEXT NOT NULL,
      version            INTEGER NOT NULL DEFAULT 1,
      created_at         TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by         TEXT NOT NULL,
      updated_at         TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by         TEXT NOT NULL,
      deleted_at         TEXT,
      deleted_by         TEXT,
      CHECK (typ IN ('training', 'sonstiges')),
      CHECK (intervall_wochen IN (1, 2))
    );
    CREATE TABLE IF NOT EXISTS termin_serie_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      mannschaft_id INTEGER, typ TEXT, beginn_zeit TEXT, ende_zeit TEXT,
      ort TEXT, treffpunkt TEXT, treffpunkt_zeit TEXT, beschreibung TEXT,
      start_datum TEXT, intervall_wochen INTEGER, ende_datum TEXT,
      materialisiert_bis TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

_TERMIN_SERIE_INDEXES = (
    ("idx_termin_serie_mannschaft_id", "termin_serie(mannschaft_id)"),
    ("idx_termin_serie_deleted_at",    "termin_serie(deleted_at)"),
    ("idx_termin_serie_history_id",    "termin_serie_history(id)"),
    ("idx_termine_serie_id",           "termine(serie_id)"),
)

# FK von termine.serie_id auf die Serie – DROP+ADD, weil Postgres kein
# ADD CONSTRAINT IF NOT EXISTS kennt (idempotent genug für beide Pfade).
_TERMIN_SERIE_FK = (
    "ALTER TABLE termine DROP CONSTRAINT IF EXISTS fk_termine_serie",
    "ALTER TABLE termine ADD CONSTRAINT fk_termine_serie "
    "FOREIGN KEY (serie_id) REFERENCES termin_serie(id)",
)

_TERMIN_SERIE_TRIGGERS = (
    ('trig_termin_serie_audit_insert', 'INSERT', 'termin_serie', 'fn_termin_serie_audit_insert'),
    ('trig_termin_serie_audit_update', 'UPDATE', 'termin_serie', 'fn_termin_serie_audit_update'),
)

# Takt der Serie (Schema v121): 1 = wöchentlich, 2 = 14-täglich. Der Bestand ist
# per Definition wöchentlich, deshalb DEFAULT 1 statt einer Datenmigration. Als
# Zahl und nicht als Text-Enum, weil der Generator genau damit rechnet
# (7 * intervall_wochen); ein weiterer Takt wäre später eine reine CHECK-Änderung.
# Im Frischaufbau steckt die Spalte in _DDL_TERMIN_SERIE (Fresh == Migriert).
_TERMIN_SERIE_INTERVALL_SQL = (
    "ALTER TABLE termin_serie ADD COLUMN IF NOT EXISTS intervall_wochen "
    "INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE termin_serie_history ADD COLUMN IF NOT EXISTS intervall_wochen INTEGER",
    "ALTER TABLE termin_serie DROP CONSTRAINT IF EXISTS termin_serie_intervall_wochen_check",
    "ALTER TABLE termin_serie ADD CONSTRAINT termin_serie_intervall_wochen_check "
    "CHECK (intervall_wochen IN (1, 2))",
)


# ============================================================================
# Spielstätten (Schema v80): Stammdaten der Plätze/Hallen – Grundlage für den
# DFBnet-Spielplan-Import und den späteren Platzbelegungsplan (Ticket #95).
#
# Bewusst NICHT fußballspezifisch: Tennisplatz und Turnhalle gehören genauso
# hinein, auch wenn dort nie ein DFBnet-Spiel stattfindet. `dfbnet_nr` ist
# deshalb optional – ohne sie gibt es nur keinen Import-Abgleich.
#
# `ist_eigen` trennt die eigenen Plätze (zählen in den Belegungsplan) von
# fremden Spielstätten (Auswärtsspiel/-training: sauberer Ort, aber keine
# Belegung). `parallel_moeglich` ist die Kapazität aus dem DFBnet-Feld
# „Max. parallele Spiele": Überschneidungen werden nie blockiert, sondern
# gegen diese Zahl angezeigt.
#
# Zwei `platzhalter`-Zeilen tragen die Fälle, die keine echte Spielstätte sind
# (s. _seed_spielstaette_platzhalter) – sie machen `termine.spielstaette_id`
# überhaupt erst NOT NULL-fähig.
# DDL/Trigger/Index-Konstanten geteilt zwischen Frischaufbau und Migration
# v79→v80.
# ============================================================================
_SPIELSTAETTE_COLS = (
    "id, version, name, dfbnet_nr, strasse, plz, ort, ist_eigen, "
    "parallel_moeglich, platzhalter, untergrund, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_SPIELSTAETTE_VALS = ", ".join("NEW." + c.strip() for c in _SPIELSTAETTE_COLS.split(","))

_FN_SPIELSTAETTE_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_spielstaette_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO spielstaette_history ({_SPIELSTAETTE_COLS}) VALUES ({_SPIELSTAETTE_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_SPIELSTAETTE_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_spielstaette_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO spielstaette_history ({_SPIELSTAETTE_COLS}) VALUES ({_SPIELSTAETTE_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_DDL_SPIELSTAETTE = """
    CREATE TABLE IF NOT EXISTS spielstaette (
      id                SERIAL PRIMARY KEY,
      name              TEXT NOT NULL,
      dfbnet_nr         TEXT,
      strasse           TEXT,
      plz               TEXT,
      ort               TEXT,
      ist_eigen         BOOLEAN NOT NULL DEFAULT FALSE,
      parallel_moeglich INTEGER NOT NULL DEFAULT 1,
      platzhalter       TEXT,
      untergrund        TEXT,
      version           INTEGER NOT NULL DEFAULT 1,
      created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by        TEXT NOT NULL,
      updated_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by        TEXT NOT NULL,
      deleted_at        TEXT,
      deleted_by        TEXT,
      CHECK (platzhalter IS NULL OR platzhalter IN ('auswaerts', 'unbekannt')),
      CHECK (parallel_moeglich >= 1)
    );
    CREATE TABLE IF NOT EXISTS spielstaette_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      name TEXT, dfbnet_nr TEXT, strasse TEXT, plz TEXT, ort TEXT,
      ist_eigen BOOLEAN, parallel_moeglich INTEGER, platzhalter TEXT,
      untergrund TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

_SPIELSTAETTE_INDEXES = (
    ("idx_spielstaette_deleted_at",  "spielstaette(deleted_at)"),
    ("idx_spielstaette_history_id",  "spielstaette_history(id)"),
    ("idx_termine_spielstaette_id",  "termine(spielstaette_id)"),
)

# Je Platzhalter-Art genau eine lebende Zeile; DFBnet-Nummern eindeutig, damit
# der Import zweifelsfrei zuordnen kann.
_SPIELSTAETTE_UNIQUE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_spielstaette_platzhalter "
    "ON spielstaette (platzhalter) WHERE platzhalter IS NOT NULL AND deleted_at IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_spielstaette_dfbnet_nr "
    "ON spielstaette (dfbnet_nr) WHERE dfbnet_nr IS NOT NULL AND deleted_at IS NULL",
)

_SPIELSTAETTE_TRIGGERS = (
    ('trig_spielstaette_audit_insert', 'INSERT', 'spielstaette', 'fn_spielstaette_audit_insert'),
    ('trig_spielstaette_audit_update', 'UPDATE', 'spielstaette', 'fn_spielstaette_audit_update'),
)

# Spielstätte am Termin und an der Serie: Pflichtfeld ab v80.
#
# Bewusst NICHT in _DDL_TERMINE/_DDL_TERMIN_SERIE, denn diese Konstanten laufen
# auch in den alten Migrationen v67→v68 bzw. v69→v70 – dort gibt es die Tabelle
# spielstaette noch gar nicht. Als eigene ALTER-Sequenz aus beiden Pfaden
# gerufen (Muster wie _TERMIN_SERIE_FK), nachdem beide Tabellen stehen und die
# Platzhalter geseedet sind.
#
# Reihenfolge ist Absicht: Spalte anlegen → Altbestand auf den Platzhalter
# 'unbekannt' setzen → SET NOT NULL. Der Altbestand wird NICHT auf 'auswaerts'
# gesetzt: Die meisten Bestandstrainings finden sehr wohl auf dem Platz statt,
# eine falsche Aussage wäre für den Belegungsplan schlechter als ein sichtbares
# „nicht erfasst".
_SPIELSTAETTE_TERMIN_SQL = (
    "ALTER TABLE termine ADD COLUMN IF NOT EXISTS spielstaette_id INTEGER "
    "REFERENCES spielstaette(id)",
    "ALTER TABLE termine_history ADD COLUMN IF NOT EXISTS spielstaette_id INTEGER",
    "ALTER TABLE termin_serie ADD COLUMN IF NOT EXISTS spielstaette_id INTEGER "
    "REFERENCES spielstaette(id)",
    "ALTER TABLE termin_serie_history ADD COLUMN IF NOT EXISTS spielstaette_id INTEGER",
    "UPDATE termine SET spielstaette_id = "
    "(SELECT id FROM spielstaette WHERE platzhalter = 'unbekannt' AND deleted_at IS NULL) "
    "WHERE spielstaette_id IS NULL",
    "UPDATE termin_serie SET spielstaette_id = "
    "(SELECT id FROM spielstaette WHERE platzhalter = 'unbekannt' AND deleted_at IS NULL) "
    "WHERE spielstaette_id IS NULL",
    "ALTER TABLE termine ALTER COLUMN spielstaette_id SET NOT NULL",
    "ALTER TABLE termin_serie ALTER COLUMN spielstaette_id SET NOT NULL",
)

# Die beiden Platzhalter sind Teil des Schema-Vertrags, keine Anwender-Stammdaten:
# ohne sie ließe sich spielstaette_id nicht NOT NULL setzen. 'auswaerts' ist die
# bewusste Antwort „kein Vereinsgelände" (Waldlauf, fremde Halle), 'unbekannt'
# trägt ausschließlich den Altbestand und ist in der Oberfläche nicht wählbar.
_SPIELSTAETTE_PLATZHALTER = (
    ('auswaerts', 'Kein Vereinsgelände'),
    ('unbekannt', 'Nicht erfasst'),
)


# ============================================================================
# DFBnet-Zuordnung der Mannschaft (Schema v81, Ticket #95, Etappe 1)
#
# Ein Spiel aus dem Vereinsspielplan trägt nur Namen, keine IDs. Die Zuordnung
# zur App-Mannschaft läuft deshalb über `dfbnet_name` + `dfbnet_mannschaftsart`
# — der Name allein reicht NICHT: „VTB Chemnitz 2" ist im selben Export sowohl
# die 2. Herren als auch eine E-Junioren-Mannschaft.
#
# Spielgemeinschaften treten unter einem zusammengesetzten Namen an
# („VTB Chemnitz / SG Handwerk Rabenstein II"). Dafür die Alias-Tabelle: exakte
# Zweitnamen statt Teilstring-Vergleich — „VTB Chemnitz" steckt sonst in
# „VTB Chemnitz 2" und zöge jedes Nachwuchsspiel in die Erste.
#
# Beide Felder sind optional: Nicht jede Mannschaft spielt im DFBnet.
# ============================================================================
_MANNSCHAFT_COLS = (
    "id, version, abteilung_id, name, saison, beschreibung, "
    "dfbnet_name, dfbnet_mannschaftsart, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_MANNSCHAFT_VALS = ", ".join("NEW." + c.strip() for c in _MANNSCHAFT_COLS.split(","))

_FN_MANNSCHAFT_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_mannschaft_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO mannschaft_history ({_MANNSCHAFT_COLS}) VALUES ({_MANNSCHAFT_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_MANNSCHAFT_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_mannschaft_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO mannschaft_history ({_MANNSCHAFT_COLS}) VALUES ({_MANNSCHAFT_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

# Spalten an mannschaft/_history – wie bei der Spielstätte als geteilte
# ALTER-Sequenz, weil die Tabelle selbst aus einer viel älteren Migration stammt.
_MANNSCHAFT_DFBNET_SQL = (
    "ALTER TABLE mannschaft ADD COLUMN IF NOT EXISTS dfbnet_name TEXT",
    "ALTER TABLE mannschaft ADD COLUMN IF NOT EXISTS dfbnet_mannschaftsart TEXT",
    "ALTER TABLE mannschaft_history ADD COLUMN IF NOT EXISTS dfbnet_name TEXT",
    "ALTER TABLE mannschaft_history ADD COLUMN IF NOT EXISTS dfbnet_mannschaftsart TEXT",
)

_ALIAS_COLS = (
    "id, version, mannschaft_id, name, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_ALIAS_VALS = ", ".join("NEW." + c.strip() for c in _ALIAS_COLS.split(","))

_FN_ALIAS_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_mannschaft_dfbnet_alias_audit_insert() RETURNS TRIGGER
    LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO mannschaft_dfbnet_alias_history ({_ALIAS_COLS}) VALUES ({_ALIAS_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_ALIAS_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_mannschaft_dfbnet_alias_audit_update() RETURNS TRIGGER
    LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO mannschaft_dfbnet_alias_history ({_ALIAS_COLS}) VALUES ({_ALIAS_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_DDL_MANNSCHAFT_DFBNET_ALIAS = """
    CREATE TABLE IF NOT EXISTS mannschaft_dfbnet_alias (
      id            SERIAL PRIMARY KEY,
      mannschaft_id INTEGER NOT NULL REFERENCES mannschaft(id),
      name          TEXT NOT NULL,
      version       INTEGER NOT NULL DEFAULT 1,
      created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by    TEXT NOT NULL,
      updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by    TEXT NOT NULL,
      deleted_at    TEXT,
      deleted_by    TEXT
    );
    CREATE TABLE IF NOT EXISTS mannschaft_dfbnet_alias_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      mannschaft_id INTEGER, name TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

_MANNSCHAFT_DFBNET_INDEXES = (
    ("idx_mannschaft_dfbnet_alias_mannschaft", "mannschaft_dfbnet_alias(mannschaft_id)"),
    ("idx_mannschaft_dfbnet_alias_deleted_at", "mannschaft_dfbnet_alias(deleted_at)"),
    ("idx_mannschaft_dfbnet_alias_history_id", "mannschaft_dfbnet_alias_history(id)"),
)

# Eine DFBnet-Identität darf nur zu EINER Mannschaft führen, sonst ist der Import
# mehrdeutig. Paar aus Name + Mannschaftsart, Groß-/Kleinschreibung egal.
_MANNSCHAFT_DFBNET_UNIQUE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_mannschaft_dfbnet_identitaet "
    "ON mannschaft (lower(dfbnet_name), lower(COALESCE(dfbnet_mannschaftsart, ''))) "
    "WHERE dfbnet_name IS NOT NULL AND deleted_at IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_mannschaft_dfbnet_alias_name "
    "ON mannschaft_dfbnet_alias (lower(name)) WHERE deleted_at IS NULL",
)

_MANNSCHAFT_DFBNET_TRIGGERS = (
    ('trig_mannschaft_dfbnet_alias_audit_insert', 'INSERT', 'mannschaft_dfbnet_alias',
     'fn_mannschaft_dfbnet_alias_audit_insert'),
    ('trig_mannschaft_dfbnet_alias_audit_update', 'UPDATE', 'mannschaft_dfbnet_alias',
     'fn_mannschaft_dfbnet_alias_audit_update'),
)

# ============================================================================
# Stand des Spielplan-Imports (Schema v94, #171)
# ----------------------------------------------------------------------------
# Einzeiliger Laufzeitstatus (Muster ttlock_konto): Wer den Terminkalender ansieht,
# soll erkennen, von wann der Spielplan ist. `datei_datum` ist das Änderungsdatum
# der eingelesenen CSV — das ist der Stand, den der Anwender meint; der Zeitpunkt
# des Einlesens sagt nur, wann jemand Zeit hatte. Der Server sieht beim Upload kein
# Dateidatum (multipart trägt keins), deshalb reicht es der Browser mit.
#
# Die Live-Zeile trägt den aktuellen Stand; jeder Import bumpt `version` und schreibt
# damit über den Audit-Trigger einen History-Eintrag. So entsteht nebenbei das
# Import-Protokoll — wer wie oft eingelesen hat, ist im Zweifel nachvollziehbar.
# Kein Soft-Delete (die eine Zeile wird nie gelöscht, nur überschrieben), deshalb
# keine PruneEntity; die wachsende History läuft als Protokoll über die LOG_REGISTRY.
_DFBNET_IMPORT_STAND_COLS = (
    "id, version, dateiname, datei_datum, importiert_am, importiert_von, anzahl_spiele, "
    "zeitraum_von, zeitraum_bis, "
    "created_at, created_by, updated_at, updated_by"
)
_DFBNET_IMPORT_STAND_VALS = ", ".join(
    "NEW." + c.strip() for c in _DFBNET_IMPORT_STAND_COLS.split(","))

_DDL_DFBNET_IMPORT_STAND = """
    CREATE TABLE IF NOT EXISTS dfbnet_import_stand (
      id             SERIAL PRIMARY KEY,
      dateiname      TEXT,
      datei_datum    TIMESTAMPTZ,
      importiert_am  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
      importiert_von TEXT,
      anzahl_spiele  INTEGER,
      -- Erster und letzter Spieltag der Datei. Genau das Fenster, in dem der
      -- Import nach fehlenden Spielen sucht (s. ImportBericht.zeitraum) – der
      -- DFBnet-Export liefert höchstens ein Quartal auf einmal.
      zeitraum_von   DATE,
      zeitraum_bis   DATE,
      version        INTEGER NOT NULL DEFAULT 1,
      created_at     TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by     TEXT,
      updated_at     TIMESTAMPTZ,
      updated_by     TEXT
    );
    CREATE TABLE IF NOT EXISTS dfbnet_import_stand_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      dateiname TEXT, datei_datum TIMESTAMPTZ,
      importiert_am TIMESTAMPTZ, importiert_von TEXT, anzahl_spiele INTEGER,
      zeitraum_von DATE, zeitraum_bis DATE,
      created_at TIMESTAMPTZ, created_by TEXT, updated_at TIMESTAMPTZ, updated_by TEXT,
      PRIMARY KEY (id, version)
    );
    CREATE INDEX IF NOT EXISTS idx_dfbnet_import_stand_history_zeit
      ON dfbnet_import_stand_history(importiert_am DESC);
"""

_FN_DFBNET_IMPORT_STAND_AUDIT_INSERT, _FN_DFBNET_IMPORT_STAND_AUDIT_UPDATE = _audit_fns(
    "dfbnet_import_stand", _DFBNET_IMPORT_STAND_COLS, _DFBNET_IMPORT_STAND_VALS)

_DFBNET_IMPORT_STAND_TRIGGERS = (
    ('trig_dfbnet_import_stand_audit_insert', 'INSERT', 'dfbnet_import_stand',
     'fn_dfbnet_import_stand_audit_insert'),
    ('trig_dfbnet_import_stand_audit_update', 'UPDATE', 'dfbnet_import_stand',
     'fn_dfbnet_import_stand_audit_update'),
)


# ============================================================================
# Termin-Abweichungen (Schema v84, Ticket #95, Etappe 4)
#
# Offene Fragen des Spielplan-Imports an den Betreuer: Wo sowohl das DFBnet als
# auch die App seit dem letzten Import etwas geändert haben, entscheidet NICHT
# der Lauf, sondern ein Mensch. Bis dahin steht hier, worum es geht.
#
# Eine Zeile je Feld (beginn/ort/heim_auswaerts/gegner) — nicht je Termin: Die
# Zeit kann übernommen und die Platzverlegung verworfen werden, ohne dass eine
# der beiden Entscheidungen die andere mitzieht. `feld` trägt zusätzlich den
# Pseudo-Wert 'entfallen' für Spiele, die im Export nicht mehr auftauchen.
#
# Status: 'offen' | 'uebernommen' | 'verworfen' | 'hinfaellig'. Der vierte Wert
# ist der ehrliche Ausgang für Fragen, die sich von selbst erledigen (das Team
# hat den Termin inzwischen auf den DFBnet-Stand gezogen) — ihn als 'verworfen'
# zu buchen, würde eine Entscheidung behaupten, die niemand getroffen hat.
# ============================================================================
_TERMIN_ABWEICHUNG_COLS = (
    "id, version, termin_id, quelle, feld, wert_app, wert_extern, spielstaette_id, "
    "erkannt_am, status, entschieden_von, entschieden_am, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TERMIN_ABWEICHUNG_VALS = ", ".join(
    "NEW." + c.strip() for c in _TERMIN_ABWEICHUNG_COLS.split(","))

_FN_TERMIN_ABWEICHUNG_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_termin_abweichung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO termin_abweichung_history ({_TERMIN_ABWEICHUNG_COLS})
        VALUES ({_TERMIN_ABWEICHUNG_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_TERMIN_ABWEICHUNG_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_termin_abweichung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO termin_abweichung_history ({_TERMIN_ABWEICHUNG_COLS})
            VALUES ({_TERMIN_ABWEICHUNG_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_DDL_TERMIN_ABWEICHUNG = """
    CREATE TABLE IF NOT EXISTS termin_abweichung (
      id              SERIAL PRIMARY KEY,
      termin_id       INTEGER NOT NULL REFERENCES termine(id),
      quelle          TEXT NOT NULL DEFAULT 'dfbnet',
      feld            TEXT NOT NULL,
      wert_app        TEXT,
      wert_extern     TEXT,
      -- Nur bei feld='ort': die Spielstätte hinter dem vorgeschlagenen Ort. Ohne
      -- sie ließe „Übernehmen" den Termin mit neuem Ort, aber altem Platz zurück
      -- — der Belegungsplan zeigte die Verlegung dann nicht.
      spielstaette_id INTEGER REFERENCES spielstaette(id),
      erkannt_am      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      status          TEXT NOT NULL DEFAULT 'offen',
      entschieden_von TEXT,
      entschieden_am  TEXT,
      version         INTEGER NOT NULL DEFAULT 1,
      created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by      TEXT NOT NULL,
      updated_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by      TEXT NOT NULL,
      deleted_at      TEXT,
      deleted_by      TEXT,
      CHECK (status IN ('offen', 'uebernommen', 'verworfen', 'hinfaellig'))
    );
    CREATE TABLE IF NOT EXISTS termin_abweichung_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      termin_id INTEGER, quelle TEXT, feld TEXT, wert_app TEXT, wert_extern TEXT,
      spielstaette_id INTEGER,
      erkannt_am TEXT, status TEXT, entschieden_von TEXT, entschieden_am TEXT,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

_TERMIN_ABWEICHUNG_INDEXES = (
    ("idx_termin_abweichung_termin_id",  "termin_abweichung(termin_id)"),
    ("idx_termin_abweichung_status",     "termin_abweichung(status)"),
    ("idx_termin_abweichung_deleted_at", "termin_abweichung(deleted_at)"),
    ("idx_termin_abweichung_history_id", "termin_abweichung_history(id)"),
)

# Je Termin und Feld höchstens EINE offene Frage: Ein wiederholter Import-Lauf
# frischt die bestehende Zeile auf, statt den Betreuer mit Dubletten zuzuschütten.
# Entschiedene Zeilen bleiben bewusst außen vor – sie sind das Protokoll und
# dürfen einer später erneut auftretenden Abweichung nicht im Weg stehen.
_TERMIN_ABWEICHUNG_UNIQUE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_termin_abweichung_offen "
    "ON termin_abweichung (termin_id, feld) "
    "WHERE status = 'offen' AND deleted_at IS NULL",
)

_TERMIN_ABWEICHUNG_TRIGGERS = (
    ('trig_termin_abweichung_audit_insert', 'INSERT', 'termin_abweichung',
     'fn_termin_abweichung_audit_insert'),
    ('trig_termin_abweichung_audit_update', 'UPDATE', 'termin_abweichung',
     'fn_termin_abweichung_audit_update'),
)


# Append-only „gesehen"-Log für Tickets (#130-Nachgang): jede Sicht-Session eines
# Users auf ein Ticket. KEIN Soft-Delete/History/Audit-Trigger – das Log IST der
# Audit-Datensatz (analog access_log / tresor_zugriff_log). Zeitbasierter Prune über
# prune_service (nicht im PRUNE_REGISTRY, weil kein deleted_at). Geteilte Konstante
# für Frischaufbau UND Migration v76->v77 (Fresh == Migriert).
_DDL_TICKET_ZUGRIFF_LOG = """
    CREATE TABLE IF NOT EXISTS ticket_zugriff_log (
      id          BIGSERIAL PRIMARY KEY,
      ticket_id   INTEGER NOT NULL,
      user_id     INTEGER REFERENCES users(id) ON DELETE SET NULL,
      username    TEXT,
      created_at  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
"""

_TICKET_ZUGRIFF_LOG_INDEXES = (
    ("idx_ticket_zugriff_log_ticket",  "ticket_zugriff_log(ticket_id, user_id, created_at DESC)"),
    ("idx_ticket_zugriff_log_created", "ticket_zugriff_log(created_at)"),
)

# Entstanden in v43→v44, im Frischaufbau aber lange vergessen (s. v86→v87):
# geteilte Konstante, damit beide Pfade dieselben Indexe anlegen.
_TICKET_TEILNEHMER_INDEXES = (
    ("idx_ticket_teilnehmer_deleted_at",  "ticket_teilnehmer(deleted_at)"),
    ("idx_ticket_teilnehmer_history_id",  "ticket_teilnehmer_history(id)"),
)


# ============================================================================
# Kalender-Abos (Schema v89, #153): eigener Termin-Feed als ICS
# ----------------------------------------------------------------------------
# Ein Abo je User, adressiert über einen Token IN DER URL — Kalender-Clients
# (iOS, Google, Thunderbird) können weder Cookie noch Magic-Link, der Token IST
# also das Geheimnis. Wie bei auth_tokens liegt deshalb nur der SHA-256-Hash in
# der DB; den Klartext gibt es genau einmal beim Erzeugen.
#
# Bewusst eine eigene Tabelle statt auth_tokens: Dort hängt Ablauf-Semantik dran
# (expires_at, Single-Use). Ein Abo läuft nie ab, ist dafür jederzeit widerrufbar
# und merkt sich, wann es zuletzt abgerufen wurde — daran sieht man im Profil, ob
# der Kalender überhaupt zieht. Ein Zähler auf Fehlversuche fehlt absichtlich: Ein
# falscher Token trifft keine Zeile, an der man ihn hochzählen könnte, und bei
# 256 Bit Entropie ist Raten ohnehin aussichtslos.
#
# letzter_abruf_at/created_at sind technische Zeitstempel (TIMESTAMPTZ), keine
# Wandzeit — anders als die Termine selbst.
# DDL/Trigger/Index-Konstanten geteilt zwischen Frischaufbau und Migration v88→v89.
# ============================================================================
_KALENDER_ABO_COLS = (
    "id, version, user_id, token_hash, letzter_abruf_at, abrufe, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_KALENDER_ABO_VALS = ", ".join("NEW." + c.strip() for c in _KALENDER_ABO_COLS.split(","))

_DDL_KALENDER_ABO = """
    CREATE TABLE IF NOT EXISTS kalender_abo (
      id                SERIAL PRIMARY KEY,
      user_id           INTEGER NOT NULL REFERENCES users(id),
      token_hash        TEXT NOT NULL UNIQUE,
      letzter_abruf_at  TIMESTAMPTZ,
      abrufe            INTEGER NOT NULL DEFAULT 0,
      version           INTEGER NOT NULL DEFAULT 1,
      created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by        TEXT NOT NULL,
      updated_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      updated_by        TEXT NOT NULL,
      deleted_at        TEXT,
      deleted_by        TEXT
    );
    CREATE TABLE IF NOT EXISTS kalender_abo_history (
      id INTEGER NOT NULL, version INTEGER NOT NULL,
      user_id INTEGER, token_hash TEXT, letzter_abruf_at TIMESTAMPTZ, abrufe INTEGER,
      created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
      deleted_at TEXT, deleted_by TEXT,
      PRIMARY KEY (id, version)
    );
"""

_FN_KALENDER_ABO_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_kalender_abo_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO kalender_abo_history ({_KALENDER_ABO_COLS}) VALUES ({_KALENDER_ABO_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_KALENDER_ABO_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_kalender_abo_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO kalender_abo_history ({_KALENDER_ABO_COLS}) VALUES ({_KALENDER_ABO_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_KALENDER_ABO_TRIGGERS = (
    ('trig_kalender_abo_audit_insert', 'INSERT', 'kalender_abo', 'fn_kalender_abo_audit_insert'),
    ('trig_kalender_abo_audit_update', 'UPDATE', 'kalender_abo', 'fn_kalender_abo_audit_update'),
)

_KALENDER_ABO_INDEXES = (
    ("idx_kalender_abo_user_id",     "kalender_abo(user_id)"),
    ("idx_kalender_abo_deleted_at",  "kalender_abo(deleted_at)"),
    ("idx_kalender_abo_history_id",  "kalender_abo_history(id)"),
)

# Höchstens EIN aktives Abo je User: „Link neu erzeugen" widerruft das alte, statt
# ein zweites danebenzulegen — sonst bliebe ein weitergegebener Link gültig, obwohl
# der Nutzer ihn für ersetzt hält. Widerrufene Zeilen bleiben als Protokoll liegen.
_KALENDER_ABO_UNIQUE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uix_kalender_abo_user "
    "ON kalender_abo (user_id) WHERE deleted_at IS NULL",
)

# --- Interne Tickets (Schema v108, Ticket #178) --------------------------------
# Die Audit-Funktionen der Tickets sind seit v108 geteilte Konstanten, weil die
# Spaltenliste jetzt an zwei Stellen gebraucht wird: im Frischaufbau und in der
# Migration, die `intern` nachrüstet. Ohne das würde ein migrierter Bestand die
# neue Spalte zwar in `tickets` führen, aber nie in die History schreiben.
_TICKET_COLS = (
    "id, version, titel, beschreibung, status, prioritaet, intern, "
    "bereich_id, kategorie_id, gemeldet_von, zugewiesen_an, "
    "faellig_am, geschlossen_am, geschlossen_von, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TICKET_VALS = ", ".join("NEW." + c.strip() for c in _TICKET_COLS.split(","))

_FN_TICKETS_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_tickets_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO tickets_history ({_TICKET_COLS}) VALUES ({_TICKET_VALS});
        RETURN NEW;
    END; $$;
"""
_FN_TICKETS_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_tickets_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO tickets_history ({_TICKET_COLS}) VALUES ({_TICKET_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

# Dieselbe Begründung eine Ebene tiefer: Seit v123 tragen die Bereiche zwei Flags
# (`hilfe_hinweis`, `screenshot_hinweis`), und die Spaltenliste wird im Frischaufbau
# wie in der Migration gebraucht. Standen die Funktionen weiter inline im Frischaufbau,
# bekäme ein migrierter Bestand die Spalten in `ticket_bereiche`, aber eine History,
# die sie nie mitschreibt — lautlos, denn fehlende Spalten im INSERT sind kein Fehler.
_TICKET_BEREICH_COLS = (
    "id, version, name, beschreibung, hilfe_hinweis, screenshot_hinweis, "
    "created_at, created_by, updated_at, updated_by, deleted_at, deleted_by"
)
_TICKET_BEREICH_VALS = ", ".join(
    "NEW." + c.strip() for c in _TICKET_BEREICH_COLS.split(","))

_FN_TICKET_BEREICHE_AUDIT_INSERT, _FN_TICKET_BEREICHE_AUDIT_UPDATE = _audit_fns(
    "ticket_bereiche", _TICKET_BEREICH_COLS, _TICKET_BEREICH_VALS)


# Batch-Löschung der Tickets (Schema v116, Ticket #190). Verbergen soft-löscht
# Ticket UND Kinder mit gemeinsamer `loesch_ref`; `restore` reaktiviert exakt
# diesen Batch, sodass vorher einzeln gelöschte Kommentare gelöscht bleiben.
# Ohne die Kaskade blieben die Kinder aktiv und hielten das Ticket über Tor 4 des
# Prune dauerhaft im Papierkorb — es wäre nie endgültig gelöscht worden.
# Wie beim Clubdeckel (v76) bewusst NICHT in den *_history-Tabellen und nicht in
# den Audit-Spaltenlisten: reine Buchhaltungsspalte, die Trigger bleiben gültig.
_TICKET_LOESCH_REF_TABLES = ("tickets", "ticket_kommentare", "ticket_anhaenge",
                             "ticket_teilnehmer")
_TICKET_LOESCH_REF_INDEXES = tuple(
    (f"idx_{t}_loesch_ref", f"{t}(loesch_ref)") for t in _TICKET_LOESCH_REF_TABLES[1:]
)


# ============================================================================
# Ticket-Erinnerungen: Fristen (Schema v111)
# ----------------------------------------------------------------------------
# Seit #179 mahnt der Sidecar-Lauf Tickets an, die noch NIEMAND geöffnet hat.
# Dazu kommt jetzt der zweite, häufigere Fall: gelesen, angefasst – und dann
# liegen geblieben. Beide Fristen standen als Konstanten im Code; ab hier
# stellt sie der Verein selbst ein, denn wie lange „zu lange" ist, weiß nicht
# der Code, sondern wer die Tickets bearbeitet.
#
# Single-Row-Konfiguration (id=1, gleiches Muster wie fibu_/schliessanlage_-
# einstellungen): je Priorität eine Frist, dazu der Wiederholungsabstand und ein
# Aus-Schalter je Erinnerungsart. Frist 0 schaltet eine einzelne Priorität ab –
# der Verein kann also niedrige Tickets in Ruhe lassen und hohe eng führen.
# Dazu (v122) `lauf_stunde`: die volle Stunde, ab der der tägliche Lauf frühestens
# startet (Ortszeit des Containers, s. lauf_takt) – vorher war das die zufällige
# Uhrzeit des ersten Laufs nach dem Update.
_DDL_TICKET_ERINNERUNG_EINSTELLUNGEN = """
    CREATE TABLE IF NOT EXISTS ticket_erinnerung_einstellungen (
      id                           INTEGER PRIMARY KEY DEFAULT 1,
      unbeachtet_aktiv             BOOLEAN NOT NULL DEFAULT TRUE,
      unbeachtet_tage_sicherheit   INTEGER NOT NULL DEFAULT 1,
      unbeachtet_tage_hoch         INTEGER NOT NULL DEFAULT 1,
      unbeachtet_tage_normal       INTEGER NOT NULL DEFAULT 3,
      unbeachtet_tage_niedrig      INTEGER NOT NULL DEFAULT 7,
      unbeachtet_wiederholung_tage INTEGER NOT NULL DEFAULT 7,
      stillstand_aktiv             BOOLEAN NOT NULL DEFAULT TRUE,
      stillstand_tage_sicherheit   INTEGER NOT NULL DEFAULT 3,
      stillstand_tage_hoch         INTEGER NOT NULL DEFAULT 7,
      stillstand_tage_normal       INTEGER NOT NULL DEFAULT 28,
      stillstand_tage_niedrig      INTEGER NOT NULL DEFAULT 28,
      stillstand_wiederholung_tage INTEGER NOT NULL DEFAULT 14,
      lauf_stunde                  INTEGER NOT NULL DEFAULT 7
                                   CHECK (lauf_stunde BETWEEN 0 AND 23),
      version                      INTEGER NOT NULL DEFAULT 1,
      created_at                   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by                   TEXT,
      updated_at                   TEXT,
      updated_by                   TEXT,
      CHECK (id = 1)
    );
    CREATE TABLE IF NOT EXISTS ticket_erinnerung_einstellungen_history (
      id                           INTEGER NOT NULL,
      version                      INTEGER NOT NULL,
      unbeachtet_aktiv             BOOLEAN,
      unbeachtet_tage_sicherheit   INTEGER,
      unbeachtet_tage_hoch         INTEGER,
      unbeachtet_tage_normal       INTEGER,
      unbeachtet_tage_niedrig      INTEGER,
      unbeachtet_wiederholung_tage INTEGER,
      stillstand_aktiv             BOOLEAN,
      stillstand_tage_sicherheit   INTEGER,
      stillstand_tage_hoch         INTEGER,
      stillstand_tage_normal       INTEGER,
      stillstand_tage_niedrig      INTEGER,
      stillstand_wiederholung_tage INTEGER,
      lauf_stunde                  INTEGER,
      created_at                   TEXT,
      created_by                   TEXT,
      updated_at                   TEXT,
      updated_by                   TEXT,
      PRIMARY KEY (id, version)
    );
    INSERT INTO ticket_erinnerung_einstellungen (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
"""

_TICKET_ERINNERUNG_EINSTELLUNGEN_COLS = (
    "id, version, unbeachtet_aktiv, unbeachtet_tage_sicherheit, unbeachtet_tage_hoch, "
    "unbeachtet_tage_normal, unbeachtet_tage_niedrig, unbeachtet_wiederholung_tage, "
    "stillstand_aktiv, stillstand_tage_sicherheit, stillstand_tage_hoch, "
    "stillstand_tage_normal, stillstand_tage_niedrig, stillstand_wiederholung_tage, "
    "lauf_stunde, created_at, created_by, updated_at, updated_by"
)
_TICKET_ERINNERUNG_EINSTELLUNGEN_VALS = ", ".join(
    "NEW." + c.strip() for c in _TICKET_ERINNERUNG_EINSTELLUNGEN_COLS.split(","))

_FN_TICKET_ERINNERUNG_EINSTELLUNGEN_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_ticket_erinnerung_einst_audit_insert()
    RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO ticket_erinnerung_einstellungen_history
            ({_TICKET_ERINNERUNG_EINSTELLUNGEN_COLS})
        VALUES ({_TICKET_ERINNERUNG_EINSTELLUNGEN_VALS});
        RETURN NEW;
    END; $$;
"""

_FN_TICKET_ERINNERUNG_EINSTELLUNGEN_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_ticket_erinnerung_einst_audit_update()
    RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO ticket_erinnerung_einstellungen_history
                ({_TICKET_ERINNERUNG_EINSTELLUNGEN_COLS})
            VALUES ({_TICKET_ERINNERUNG_EINSTELLUNGEN_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_TICKET_ERINNERUNG_EINSTELLUNGEN_TRIGGERS = (
    ('trig_ticket_erinnerung_einst_audit_insert', 'INSERT',
     'ticket_erinnerung_einstellungen', 'fn_ticket_erinnerung_einst_audit_insert'),
    ('trig_ticket_erinnerung_einst_audit_update', 'UPDATE',
     'ticket_erinnerung_einstellungen', 'fn_ticket_erinnerung_einst_audit_update'),
)


# --- Termin-Erinnerungen (#95-Nachgang, Schema v112) -------------------------------
# Vor einem Termin erinnert der Sidecar-Lauf die, von denen noch keine Meldung
# vorliegt (termin_erinnerung_service). WANN das passiert, gehört nicht in den
# Code: Ob drei Tage Vorlauf passen oder eher fünf, weiß der Verein, nicht der
# Entwickler. Darum wie bei den Ticket-Fristen eine Single-Row-Konfiguration
# (id=1, gleiches Muster wie fibu_/schliessanlage_/ticket_erinnerung_-
# einstellungen): zwei Stufen mit je einem Vorlauf in Tagen, dazu ein
# Aus-Schalter. Stufe 0 schaltet die einzelne Stufe ab – wer nur einmal erinnern
# will, setzt die zweite auf 0. Dazu (v113) die Spieltags-Stufe: am Termintag
# selbst erinnert der Lauf nur noch zu SPIELEN und nur vor dem Anpfiff – beim
# Training ist die kurzfristige Meldung meist egal, beim Spiel zählt jeder Kopf.
# Und (v122) `lauf_stunde`: die volle Stunde, ab der der tägliche Lauf frühestens
# startet (Ortszeit des Containers, s. lauf_takt). Gerade die Spieltags-Stufe hängt
# daran – ein Lauf nach dem Anpfiff erreicht das Spiel nicht mehr.
_DDL_TERMIN_ERINNERUNG_EINSTELLUNGEN = """
    CREATE TABLE IF NOT EXISTS termin_erinnerung_einstellungen (
      id                    INTEGER PRIMARY KEY DEFAULT 1,
      aktiv                 BOOLEAN NOT NULL DEFAULT TRUE,
      erste_stufe_tage      INTEGER NOT NULL DEFAULT 3,
      zweite_stufe_tage     INTEGER NOT NULL DEFAULT 1,
      spieltag_aktiv        BOOLEAN NOT NULL DEFAULT TRUE,
      lauf_stunde           INTEGER NOT NULL DEFAULT 7
                            CHECK (lauf_stunde BETWEEN 0 AND 23),
      version               INTEGER NOT NULL DEFAULT 1,
      created_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
      created_by            TEXT,
      updated_at            TEXT,
      updated_by            TEXT,
      CHECK (id = 1)
    );
    CREATE TABLE IF NOT EXISTS termin_erinnerung_einstellungen_history (
      id                    INTEGER NOT NULL,
      version               INTEGER NOT NULL,
      aktiv                 BOOLEAN,
      erste_stufe_tage      INTEGER,
      zweite_stufe_tage     INTEGER,
      spieltag_aktiv        BOOLEAN,
      lauf_stunde           INTEGER,
      created_at            TEXT,
      created_by            TEXT,
      updated_at            TEXT,
      updated_by            TEXT,
      PRIMARY KEY (id, version)
    );
    INSERT INTO termin_erinnerung_einstellungen (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
"""

_TERMIN_ERINNERUNG_EINSTELLUNGEN_COLS = (
    "id, version, aktiv, erste_stufe_tage, zweite_stufe_tage, spieltag_aktiv, "
    "lauf_stunde, created_at, created_by, updated_at, updated_by"
)
_TERMIN_ERINNERUNG_EINSTELLUNGEN_VALS = ", ".join(
    "NEW." + c.strip() for c in _TERMIN_ERINNERUNG_EINSTELLUNGEN_COLS.split(","))

_FN_TERMIN_ERINNERUNG_EINSTELLUNGEN_AUDIT_INSERT = f"""
    CREATE OR REPLACE FUNCTION fn_termin_erinnerung_einst_audit_insert()
    RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        INSERT INTO termin_erinnerung_einstellungen_history
            ({_TERMIN_ERINNERUNG_EINSTELLUNGEN_COLS})
        VALUES ({_TERMIN_ERINNERUNG_EINSTELLUNGEN_VALS});
        RETURN NEW;
    END; $$;
"""

_FN_TERMIN_ERINNERUNG_EINSTELLUNGEN_AUDIT_UPDATE = f"""
    CREATE OR REPLACE FUNCTION fn_termin_erinnerung_einst_audit_update()
    RETURNS TRIGGER LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.version != OLD.version THEN
            INSERT INTO termin_erinnerung_einstellungen_history
                ({_TERMIN_ERINNERUNG_EINSTELLUNGEN_COLS})
            VALUES ({_TERMIN_ERINNERUNG_EINSTELLUNGEN_VALS});
        END IF;
        RETURN NEW;
    END; $$;
"""

_TERMIN_ERINNERUNG_EINSTELLUNGEN_TRIGGERS = (
    ('trig_termin_erinnerung_einst_audit_insert', 'INSERT',
     'termin_erinnerung_einstellungen', 'fn_termin_erinnerung_einst_audit_insert'),
    ('trig_termin_erinnerung_einst_audit_update', 'UPDATE',
     'termin_erinnerung_einstellungen', 'fn_termin_erinnerung_einst_audit_update'),
)


class Database:
    """Manages PostgreSQL connection and schema."""

    def __init__(self, database_url: str):
        self._database_url = database_url
        self.conn = psycopg.connect(database_url, row_factory=dict_row)
        try:
            self._init_schema()
        except Exception:
            # Scheitert der Schema-Aufbau (Migrationsfehler, unbrauchbare Env für
            # den Seed), bekommt der Aufrufer nie ein Objekt und damit auch nie
            # die Gelegenheit, close() zu rufen – die Verbindung bliebe bis zum
            # Prozessende offen. Sie gehört deshalb hier zu, bevor der Fehler
            # weiterläuft.
            self.conn.close()
            raise

    @contextmanager
    def cursor(self):
        """Context manager for cursor with automatic commit/rollback.

        Wie BaseRepository.cursor: Im `sammeltransaktion`-Block schließt der Block ab.
        """
        cur = self.conn.cursor()
        sammel = in_sammeltransaktion(self.conn)
        try:
            yield cur
            if not sammel:
                self.conn.commit()
        except Exception:
            if not sammel:
                self.conn.rollback()
            raise
        finally:
            cur.close()

    def close(self):
        self.conn.close()

    # -----------------------------------
    # Schema-Initialisierung
    # -----------------------------------

    def _init_schema(self):
        with self.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS schema_version (
                    id         INTEGER PRIMARY KEY CHECK (id = 1),
                    version    INTEGER NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute("SELECT version FROM schema_version WHERE id = 1")
            row = cur.fetchone()
        if row is None:
            logger.info("Frische Datenbank – Schema v%d wird erstellt …", SCHEMA_VERSION)
            self._create_schema()
            logger.info("Schema v%d erfolgreich angelegt.", SCHEMA_VERSION)
        elif row['version'] < SCHEMA_VERSION:
            logger.info("Schema-Version in DB: v%d – Code erwartet v%d. Starte Migrationen …",
                        row['version'], SCHEMA_VERSION)
            self._run_migrations(row['version'])
            logger.info("Alle Migrationen abgeschlossen. Schema jetzt v%d.", SCHEMA_VERSION)
        elif row['version'] > SCHEMA_VERSION:
            raise RuntimeError(
                f"Schema-Version {row['version']} ist neuer als der Code (v{SCHEMA_VERSION}). "
                f"Bitte Code aktualisieren."
            )
        else:
            logger.info("Datenbank bereit. Schema v%d.", SCHEMA_VERSION)

    @staticmethod
    def _hat_spalte(cur, tabelle: str, spalte: str) -> bool:
        """Gibt es die Spalte (noch)?

        Migrationen müssen auf einem Schema replaybar bleiben, das längst weiter
        ist: Wer `schema_version` zurückdreht — die Migrationstests tun das —,
        lässt die ganze Kette erneut über eine Datenbank laufen, in der spätere
        Schritte schon gegriffen haben. Eine Migration, deren Spalte inzwischen
        entfernt wurde, hat dann schlicht nichts zu tun.
        """
        cur.execute(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = %s AND column_name = %s", (tabelle, spalte))
        return cur.fetchone() is not None

    def _run_migrations(self, current_version: int) -> None:
        """Führt alle ausstehenden Migrationen sequenziell aus.
        Jede Migration läuft in einer eigenen Transaktion und aktualisiert
        schema_version als letzten Schritt — bei Fehler vollständiger Rollback."""
        migration_map = {
            16: self._migrate_v15_to_v16,
            17: self._migrate_v16_to_v17,
            18: self._migrate_v17_to_v18,
            19: self._migrate_v18_to_v19,
            20: self._migrate_v19_to_v20,
            21: self._migrate_v20_to_v21,
            22: self._migrate_v21_to_v22,
            23: self._migrate_v22_to_v23,
            24: self._migrate_v23_to_v24,
            25: self._migrate_v24_to_v25,
            26: self._migrate_v25_to_v26,
            27: self._migrate_v26_to_v27,
            28: self._migrate_v27_to_v28,
            29: self._migrate_v28_to_v29,
            30: self._migrate_v29_to_v30,
            31: self._migrate_v30_to_v31,
            32: self._migrate_v31_to_v32,
            33: self._migrate_v32_to_v33,
            34: self._migrate_v33_to_v34,
            35: self._migrate_v34_to_v35,
            36: self._migrate_v35_to_v36,
            37: self._migrate_v36_to_v37,
            38: self._migrate_v37_to_v38,
            39: self._migrate_v38_to_v39,
            40: self._migrate_v39_to_v40,
            41: self._migrate_v40_to_v41,
            42: self._migrate_v41_to_v42,
            43: self._migrate_v42_to_v43,
            44: self._migrate_v43_to_v44,
            45: self._migrate_v44_to_v45,
            46: self._migrate_v45_to_v46,
            47: self._migrate_v46_to_v47,
            48: self._migrate_v47_to_v48,
            49: self._migrate_v48_to_v49,
            50: self._migrate_v49_to_v50,
            51: self._migrate_v50_to_v51,
            52: self._migrate_v51_to_v52,
            53: self._migrate_v52_to_v53,
            54: self._migrate_v53_to_v54,
            55: self._migrate_v54_to_v55,
            56: self._migrate_v55_to_v56,
            57: self._migrate_v56_to_v57,
            58: self._migrate_v57_to_v58,
            59: self._migrate_v58_to_v59,
            60: self._migrate_v59_to_v60,
            61: self._migrate_v60_to_v61,
            62: self._migrate_v61_to_v62,
            63: self._migrate_v62_to_v63,
            64: self._migrate_v63_to_v64,
            65: self._migrate_v64_to_v65,
            66: self._migrate_v65_to_v66,
            67: self._migrate_v66_to_v67,
            68: self._migrate_v67_to_v68,
            69: self._migrate_v68_to_v69,
            70: self._migrate_v69_to_v70,
            71: self._migrate_v70_to_v71,
            72: self._migrate_v71_to_v72,
            73: self._migrate_v72_to_v73,
            74: self._migrate_v73_to_v74,
            75: self._migrate_v74_to_v75,
            76: self._migrate_v75_to_v76,
            77: self._migrate_v76_to_v77,
            78: self._migrate_v77_to_v78,
            79: self._migrate_v78_to_v79,
            80: self._migrate_v79_to_v80,
            81: self._migrate_v80_to_v81,
            82: self._migrate_v81_to_v82,
            83: self._migrate_v82_to_v83,
            84: self._migrate_v83_to_v84,
            85: self._migrate_v84_to_v85,
            86: self._migrate_v85_to_v86,
            87: self._migrate_v86_to_v87,
            88: self._migrate_v87_to_v88,
            89: self._migrate_v88_to_v89,
            90: self._migrate_v89_to_v90,
            91: self._migrate_v90_to_v91,
            92: self._migrate_v91_to_v92,
            93: self._migrate_v92_to_v93,
            94: self._migrate_v93_to_v94,
            95: self._migrate_v94_to_v95,
            96: self._migrate_v95_to_v96,
            97: self._migrate_v96_to_v97,
            98: self._migrate_v97_to_v98,
            99: self._migrate_v98_to_v99,
            100: self._migrate_v99_to_v100,
            101: self._migrate_v100_to_v101,
            102: self._migrate_v101_to_v102,
            103: self._migrate_v102_to_v103,
            104: self._migrate_v103_to_v104,
            105: self._migrate_v104_to_v105,
            106: self._migrate_v105_to_v106,
            107: self._migrate_v106_to_v107,
            108: self._migrate_v107_to_v108,
            109: self._migrate_v108_to_v109,
            110: self._migrate_v109_to_v110,
            111: self._migrate_v110_to_v111,
            112: self._migrate_v111_to_v112,
            113: self._migrate_v112_to_v113,
            114: self._migrate_v113_to_v114,
            115: self._migrate_v114_to_v115,
            116: self._migrate_v115_to_v116,
            117: self._migrate_v116_to_v117,
            118: self._migrate_v117_to_v118,
            119: self._migrate_v118_to_v119,
            120: self._migrate_v119_to_v120,
            121: self._migrate_v120_to_v121,
            122: self._migrate_v121_to_v122,
            123: self._migrate_v122_to_v123,
            124: self._migrate_v123_to_v124,
            125: self._migrate_v124_to_v125,
            126: self._migrate_v125_to_v126,
            127: self._migrate_v126_to_v127,
            128: self._migrate_v127_to_v128,
        }
        for target in range(current_version + 1, SCHEMA_VERSION + 1):
            fn = migration_map.get(target)
            if fn is None:
                raise RuntimeError(
                    f"Keine Migrationsfunktion für v{target} vorhanden. "
                    f"Bitte Code aktualisieren."
                )
            logger.info("Schema-Migration v%d → v%d wird ausgeführt …", target - 1, target)
            fn()
            logger.info("Schema-Migration v%d abgeschlossen.", target)

    def _migrate_v15_to_v16(self) -> None:
        """Partielle Unique-Indizes auf users.email/username (statt harter UNIQUE-Constraints),
        damit soft-gelöschte Accounts die E-Mail nicht dauerhaft blockieren."""
        with self.cursor() as cur:
            cur.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS users_email_key")
            cur.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS users_username_key")
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uix_users_email_active
                ON users (email) WHERE deleted_at IS NULL
            """)
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uix_users_username_active
                ON users (username) WHERE deleted_at IS NULL
            """)
            cur.execute("UPDATE schema_version SET version = 16 WHERE id = 1")

    def _migrate_v16_to_v17(self) -> None:
        """mitglied.user_id → users.id (optional, 1:1) + Rolle 'mitglied' im CHECK-Constraint."""
        with self.cursor() as cur:
            cur.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check")
            cur.execute("""
                ALTER TABLE users ADD CONSTRAINT users_role_check
                CHECK(role IN ('admin', 'user', 'readonly', 'special', 'mitglied'))
            """)
            cur.execute("ALTER TABLE mitglied ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES users(id)")
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uix_mitglied_user_id
                ON mitglied (user_id) WHERE user_id IS NOT NULL
            """)
            cur.execute("ALTER TABLE mitglied_history ADD COLUMN IF NOT EXISTS user_id INTEGER")
            cur.execute("UPDATE schema_version SET version = 17 WHERE id = 1")

    def _migrate_v17_to_v18(self) -> None:
        with self.cursor() as cur:
            cur.execute("ALTER TABLE beitragsregel RENAME COLUMN betrag TO betrag_pro_monat")
            cur.execute("ALTER TABLE beitragsregel RENAME COLUMN periode TO einzug_turnus")
            cur.execute("ALTER TABLE beitragsregel_history RENAME COLUMN betrag TO betrag_pro_monat")
            cur.execute("ALTER TABLE beitragsregel_history RENAME COLUMN periode TO einzug_turnus")
            cur.execute("ALTER TABLE beitragsregel ADD COLUMN IF NOT EXISTS zahler_typ TEXT NOT NULL DEFAULT 'mitglied'")
            cur.execute("ALTER TABLE beitragsregel ADD COLUMN IF NOT EXISTS zahler_kasse_id INTEGER REFERENCES kassen(id)")
            cur.execute("ALTER TABLE beitragsregel ADD COLUMN IF NOT EXISTS bedingung_abteilung_status TEXT")
            cur.execute("ALTER TABLE beitragsregel_history ADD COLUMN IF NOT EXISTS zahler_typ TEXT")
            cur.execute("ALTER TABLE beitragsregel_history ADD COLUMN IF NOT EXISTS zahler_kasse_id INTEGER")
            cur.execute("ALTER TABLE beitragsregel_history ADD COLUMN IF NOT EXISTS bedingung_abteilung_status TEXT")
            cur.execute("ALTER TABLE beitrag_sollstellung ADD COLUMN IF NOT EXISTS faelligkeitsdatum TEXT")
            cur.execute("ALTER TABLE beitrag_sollstellung ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'offen'")
            cur.execute("ALTER TABLE beitrag_sollstellung ADD COLUMN IF NOT EXISTS bezahlt_am TEXT")
            cur.execute("ALTER TABLE beitrag_sollstellung ADD COLUMN IF NOT EXISTS kassenbuchung_id INTEGER REFERENCES kassenbuchungen(id)")
            cur.execute("ALTER TABLE beitrag_sollstellung_history ADD COLUMN IF NOT EXISTS faelligkeitsdatum TEXT")
            cur.execute("ALTER TABLE beitrag_sollstellung_history ADD COLUMN IF NOT EXISTS status TEXT")
            cur.execute("ALTER TABLE beitrag_sollstellung_history ADD COLUMN IF NOT EXISTS bezahlt_am TEXT")
            cur.execute("ALTER TABLE beitrag_sollstellung_history ADD COLUMN IF NOT EXISTS kassenbuchung_id INTEGER")
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO beitragsregel_history (
                        id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                        gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                        zahler_typ, zahler_kasse_id,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                        NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                        NEW.zahler_typ, NEW.zahler_kasse_id,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO beitragsregel_history (
                            id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                            gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                            zahler_typ, zahler_kasse_id,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                            NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                            NEW.zahler_typ, NEW.zahler_kasse_id,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_beitragsregel_audit_insert
                AFTER INSERT ON beitragsregel
                FOR EACH ROW EXECUTE FUNCTION fn_beitragsregel_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_beitragsregel_audit_update
                AFTER UPDATE ON beitragsregel
                FOR EACH ROW EXECUTE FUNCTION fn_beitragsregel_audit_update();
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitrag_sollstellung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO beitrag_sollstellung_history (
                        id, version, mitglied_id, beitragsregel_id, zeitraum, betrag_soll,
                        faelligkeitsdatum, status, bezahlt_am, kassenbuchung_id,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.mitglied_id, NEW.beitragsregel_id, NEW.zeitraum, NEW.betrag_soll,
                        NEW.faelligkeitsdatum, NEW.status, NEW.bezahlt_am, NEW.kassenbuchung_id,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitrag_sollstellung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO beitrag_sollstellung_history (
                            id, version, mitglied_id, beitragsregel_id, zeitraum, betrag_soll,
                            faelligkeitsdatum, status, bezahlt_am, kassenbuchung_id,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.mitglied_id, NEW.beitragsregel_id, NEW.zeitraum, NEW.betrag_soll,
                            NEW.faelligkeitsdatum, NEW.status, NEW.bezahlt_am, NEW.kassenbuchung_id,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_beitrag_sollstellung_audit_insert
                AFTER INSERT ON beitrag_sollstellung
                FOR EACH ROW EXECUTE FUNCTION fn_beitrag_sollstellung_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_beitrag_sollstellung_audit_update
                AFTER UPDATE ON beitrag_sollstellung
                FOR EACH ROW EXECUTE FUNCTION fn_beitrag_sollstellung_audit_update();
            """)
            cur.execute("UPDATE schema_version SET version = 18 WHERE id = 1")

    def _migrate_v18_to_v19(self) -> None:
        with self.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS mitglied_funktion (
                  id             SERIAL PRIMARY KEY,
                  mitglied_id    INTEGER NOT NULL REFERENCES mitglied(id),
                  abteilung_id   INTEGER REFERENCES abteilung(id),
                  funktion       TEXT NOT NULL,
                  von            TEXT,
                  bis            TEXT,
                  version        INTEGER NOT NULL DEFAULT 1,
                  created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  created_by     TEXT,
                  updated_at     TEXT,
                  updated_by     TEXT,
                  deleted_at     TEXT,
                  deleted_by     TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS mitglied_funktion_history (
                  id             INTEGER NOT NULL,
                  version        INTEGER NOT NULL,
                  mitglied_id    INTEGER,
                  abteilung_id   INTEGER,
                  funktion       TEXT,
                  von            TEXT,
                  bis            TEXT,
                  created_at     TEXT,
                  created_by     TEXT,
                  updated_at     TEXT,
                  updated_by     TEXT,
                  deleted_at     TEXT,
                  deleted_by     TEXT,
                  PRIMARY KEY (id, version)
                )
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_mitglied_funktion_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO mitglied_funktion_history (
                        id, version, mitglied_id, abteilung_id, funktion, von, bis,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.mitglied_id, NEW.abteilung_id, NEW.funktion, NEW.von, NEW.bis,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_mitglied_funktion_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO mitglied_funktion_history (
                            id, version, mitglied_id, abteilung_id, funktion, von, bis,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.mitglied_id, NEW.abteilung_id, NEW.funktion, NEW.von, NEW.bis,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_mitglied_funktion_audit_insert
                AFTER INSERT ON mitglied_funktion
                FOR EACH ROW EXECUTE FUNCTION fn_mitglied_funktion_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_mitglied_funktion_audit_update
                AFTER UPDATE ON mitglied_funktion
                FOR EACH ROW EXECUTE FUNCTION fn_mitglied_funktion_audit_update();
            """)
            cur.execute("ALTER TABLE beitragsregel ADD COLUMN IF NOT EXISTS bedingung_funktion TEXT")
            cur.execute("ALTER TABLE beitragsregel ADD COLUMN IF NOT EXISTS ausnahme_funktion TEXT")
            cur.execute("ALTER TABLE beitragsregel ADD COLUMN IF NOT EXISTS ausnahme_funktion_abteilung_id INTEGER REFERENCES abteilung(id)")
            cur.execute("ALTER TABLE beitragsregel_history ADD COLUMN IF NOT EXISTS bedingung_funktion TEXT")
            cur.execute("ALTER TABLE beitragsregel_history ADD COLUMN IF NOT EXISTS ausnahme_funktion TEXT")
            cur.execute("ALTER TABLE beitragsregel_history ADD COLUMN IF NOT EXISTS ausnahme_funktion_abteilung_id INTEGER")
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO beitragsregel_history (
                        id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                        gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                        zahler_typ, zahler_kasse_id,
                        bedingung_funktion, ausnahme_funktion, ausnahme_funktion_abteilung_id,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                        NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                        NEW.zahler_typ, NEW.zahler_kasse_id,
                        NEW.bedingung_funktion, NEW.ausnahme_funktion, NEW.ausnahme_funktion_abteilung_id,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO beitragsregel_history (
                            id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                            gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                            zahler_typ, zahler_kasse_id,
                            bedingung_funktion, ausnahme_funktion, ausnahme_funktion_abteilung_id,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                            NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                            NEW.zahler_typ, NEW.zahler_kasse_id,
                            NEW.bedingung_funktion, NEW.ausnahme_funktion, NEW.ausnahme_funktion_abteilung_id,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("UPDATE schema_version SET version = 19 WHERE id = 1")

    def _migrate_v19_to_v20(self) -> None:
        with self.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS funktion (
                  id            SERIAL PRIMARY KEY,
                  key           TEXT NOT NULL,
                  name          TEXT NOT NULL,
                  beschreibung  TEXT,
                  version       INTEGER NOT NULL DEFAULT 1,
                  created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                  created_by    TEXT,
                  updated_at    TIMESTAMP,
                  updated_by    TEXT,
                  deleted_at    TIMESTAMP,
                  deleted_by    TEXT
                )
            """)
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uix_funktion_key_active
                ON funktion (key)
                WHERE deleted_at IS NULL
            """)
            for key, name in [
                ('schiedsrichter',   'Schiedsrichter'),
                ('uebungsleiter',    'Übungsleiter'),
                ('abteilungsleiter', 'Abteilungsleiter'),
            ]:
                cur.execute("""
                    INSERT INTO funktion (key, name, created_by)
                    SELECT %s, %s, 'system'
                    WHERE NOT EXISTS (
                        SELECT 1 FROM funktion WHERE key = %s AND deleted_at IS NULL
                    )
                """, (key, name, key))
            cur.execute("UPDATE schema_version SET version = 20 WHERE id = 1")

    def _migrate_v20_to_v21(self) -> None:
        """Benennt Permissions von mitglieder.*/users.* auf personen.* um."""
        mapping = [
            ('mitglieder.read',   'personen.read'),
            ('mitglieder.write',  'personen.write'),
            ('mitglieder.delete', 'personen.delete'),
            ('users.manage',      'personen.permissions'),
            ('users.read',        'personen.read'),
        ]
        with self.cursor() as cur:
            for old, new in mapping:
                # Neue Permission anlegen wo sie noch nicht existiert
                cur.execute("""
                    INSERT INTO user_permissions (user_id, permission, created_by, updated_by)
                    SELECT user_id, %s, created_by, created_by
                    FROM user_permissions
                    WHERE permission = %s
                      AND deleted_at IS NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM user_permissions up2
                          WHERE up2.user_id = user_permissions.user_id
                            AND up2.permission = %s
                            AND up2.deleted_at IS NULL
                      )
                """, (new, old, new))
                # Alte Permission soft-deleten
                cur.execute("""
                    UPDATE user_permissions
                    SET deleted_at = CURRENT_TIMESTAMP, deleted_by = 'migration_v21'
                    WHERE permission = %s AND deleted_at IS NULL
                """, (old,))
            # users.manage-User bekommen auch personen.read/write/delete
            for perm in ('personen.read', 'personen.write', 'personen.delete'):
                cur.execute("""
                    INSERT INTO user_permissions (user_id, permission, created_by, updated_by)
                    SELECT DISTINCT user_id, %s, 'migration_v21', 'migration_v21'
                    FROM user_permissions
                    WHERE permission = 'personen.permissions'
                      AND deleted_at IS NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM user_permissions up2
                          WHERE up2.user_id = user_permissions.user_id
                            AND up2.permission = %s
                            AND up2.deleted_at IS NULL
                      )
                """, (perm, perm))
            cur.execute("UPDATE schema_version SET version = 21 WHERE id = 1")

    def _migrate_v21_to_v22(self) -> None:
        """Fügt bedingung_funktion_abteilung_id zu beitragsregel hinzu."""
        with self.cursor() as cur:
            cur.execute("ALTER TABLE beitragsregel ADD COLUMN IF NOT EXISTS bedingung_funktion_abteilung_id INTEGER REFERENCES abteilung(id)")
            cur.execute("ALTER TABLE beitragsregel_history ADD COLUMN IF NOT EXISTS bedingung_funktion_abteilung_id INTEGER")
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO beitragsregel_history (
                        id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                        gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                        zahler_typ, zahler_kasse_id,
                        bedingung_funktion, bedingung_funktion_abteilung_id,
                        ausnahme_funktion, ausnahme_funktion_abteilung_id,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                        NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                        NEW.zahler_typ, NEW.zahler_kasse_id,
                        NEW.bedingung_funktion, NEW.bedingung_funktion_abteilung_id,
                        NEW.ausnahme_funktion, NEW.ausnahme_funktion_abteilung_id,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO beitragsregel_history (
                            id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                            gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                            zahler_typ, zahler_kasse_id,
                            bedingung_funktion, bedingung_funktion_abteilung_id,
                            ausnahme_funktion, ausnahme_funktion_abteilung_id,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                            NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                            NEW.zahler_typ, NEW.zahler_kasse_id,
                            NEW.bedingung_funktion, NEW.bedingung_funktion_abteilung_id,
                            NEW.ausnahme_funktion, NEW.ausnahme_funktion_abteilung_id,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("UPDATE schema_version SET version = 22 WHERE id = 1")

    def _migrate_v22_to_v23(self) -> None:
        """Fügt funktion_history + Audit-Trigger für die funktion-Tabelle hinzu."""
        with self.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS funktion_history (
                  id           INTEGER NOT NULL,
                  version      INTEGER NOT NULL,
                  key          TEXT,
                  name         TEXT,
                  beschreibung TEXT,
                  created_at   TIMESTAMP,
                  created_by   TEXT,
                  updated_at   TIMESTAMP,
                  updated_by   TEXT,
                  deleted_at   TIMESTAMP,
                  deleted_by   TEXT,
                  PRIMARY KEY (id, version)
                )
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_funktion_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO funktion_history (
                        id, version, key, name, beschreibung,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.key, NEW.name, NEW.beschreibung,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by,
                        NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_funktion_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO funktion_history (
                            id, version, key, name, beschreibung,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.key, NEW.name, NEW.beschreibung,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by,
                            NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_funktion_audit_insert
                AFTER INSERT ON funktion
                FOR EACH ROW EXECUTE FUNCTION fn_funktion_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_funktion_audit_update
                AFTER UPDATE ON funktion
                FOR EACH ROW EXECUTE FUNCTION fn_funktion_audit_update();
            """)
            cur.execute("UPDATE schema_version SET version = 23 WHERE id = 1")

    def _migrate_v23_to_v24(self) -> None:
        """Mehrere Kontaktdaten je Mitglied: neue Tabelle mitglied_kontakt (voll
        normalisiert). Bestehende mitglied.email/telefon werden als primäre Kontakte
        übernommen, danach werden die Spalten entfernt. mitglied_history behält seine
        email/telefon-Spalten als eingefrorene Historie."""
        with self.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS mitglied_kontakt (
                  id             SERIAL PRIMARY KEY,
                  mitglied_id    INTEGER NOT NULL REFERENCES mitglied(id),
                  typ            TEXT NOT NULL,
                  wert           TEXT NOT NULL,
                  label          TEXT,
                  ist_primaer    BOOLEAN NOT NULL DEFAULT FALSE,
                  version        INTEGER NOT NULL DEFAULT 1,
                  created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  created_by     TEXT,
                  updated_at     TEXT,
                  updated_by     TEXT,
                  deleted_at     TEXT,
                  deleted_by     TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS mitglied_kontakt_history (
                  id             INTEGER NOT NULL,
                  version        INTEGER NOT NULL,
                  mitglied_id    INTEGER,
                  typ            TEXT,
                  wert           TEXT,
                  label          TEXT,
                  ist_primaer    BOOLEAN,
                  created_at     TEXT,
                  created_by     TEXT,
                  updated_at     TEXT,
                  updated_by     TEXT,
                  deleted_at     TEXT,
                  deleted_by     TEXT,
                  PRIMARY KEY (id, version)
                )
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_mitglied_kontakt_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO mitglied_kontakt_history (
                        id, version, mitglied_id, typ, wert, label, ist_primaer,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.mitglied_id, NEW.typ, NEW.wert, NEW.label, NEW.ist_primaer,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_mitglied_kontakt_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO mitglied_kontakt_history (
                            id, version, mitglied_id, typ, wert, label, ist_primaer,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.mitglied_id, NEW.typ, NEW.wert, NEW.label, NEW.ist_primaer,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_mitglied_kontakt_audit_insert
                AFTER INSERT ON mitglied_kontakt
                FOR EACH ROW EXECUTE FUNCTION fn_mitglied_kontakt_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_mitglied_kontakt_audit_update
                AFTER UPDATE ON mitglied_kontakt
                FOR EACH ROW EXECUTE FUNCTION fn_mitglied_kontakt_audit_update();
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_mitglied_kontakt_mitglied_id ON mitglied_kontakt(mitglied_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_mitglied_kontakt_deleted_at  ON mitglied_kontakt(deleted_at)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_mitglied_kontakt_history_id  ON mitglied_kontakt_history(id)")
            cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uix_mitglied_kontakt_primaer ON mitglied_kontakt (mitglied_id, typ) WHERE ist_primaer AND deleted_at IS NULL")

            # Bestandsdaten übernehmen: vorhandene email/telefon als primäre Kontakte
            cur.execute("""
                INSERT INTO mitglied_kontakt (mitglied_id, typ, wert, ist_primaer, created_by)
                SELECT id, 'email', email, TRUE, 'migration'
                FROM mitglied WHERE email IS NOT NULL AND email <> ''
            """)
            cur.execute("""
                INSERT INTO mitglied_kontakt (mitglied_id, typ, wert, ist_primaer, created_by)
                SELECT id, 'telefon', telefon, TRUE, 'migration'
                FROM mitglied WHERE telefon IS NOT NULL AND telefon <> ''
            """)

            # mitglied-Audit-Funktionen ohne email/telefon neu definieren …
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_mitglied_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO mitglied_history (
                        id, version, mitgliedsnummer, vorname, nachname, geburtsdatum,
                        strasse, plz, ort, land,
                        eintrittsdatum, austrittsdatum, status,
                        zahlungsart, iban, bic, kontoinhaber, abgerechnet_bis,
                        user_id, created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.mitgliedsnummer, NEW.vorname, NEW.nachname, NEW.geburtsdatum,
                        NEW.strasse, NEW.plz, NEW.ort, NEW.land,
                        NEW.eintrittsdatum, NEW.austrittsdatum, NEW.status,
                        NEW.zahlungsart, NEW.iban, NEW.bic, NEW.kontoinhaber, NEW.abgerechnet_bis,
                        NEW.user_id, NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_mitglied_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO mitglied_history (
                            id, version, mitgliedsnummer, vorname, nachname, geburtsdatum,
                            strasse, plz, ort, land,
                            eintrittsdatum, austrittsdatum, status,
                            zahlungsart, iban, bic, kontoinhaber, abgerechnet_bis,
                            user_id, created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.mitgliedsnummer, NEW.vorname, NEW.nachname, NEW.geburtsdatum,
                            NEW.strasse, NEW.plz, NEW.ort, NEW.land,
                            NEW.eintrittsdatum, NEW.austrittsdatum, NEW.status,
                            NEW.zahlungsart, NEW.iban, NEW.bic, NEW.kontoinhaber, NEW.abgerechnet_bis,
                            NEW.user_id, NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            # … und erst danach die Spalten entfernen (Funktion referenziert sie nicht mehr)
            cur.execute("ALTER TABLE mitglied DROP COLUMN IF EXISTS email")
            cur.execute("ALTER TABLE mitglied DROP COLUMN IF EXISTS telefon")

            cur.execute("UPDATE schema_version SET version = 24 WHERE id = 1")

    def _migrate_v24_to_v25(self) -> None:
        """Funktions-Zeitraum verpflichtend: mitglied_funktion.von wird NOT NULL.
        Bestehende NULL/leere Werte werden auf das Anlagedatum (created_at) gesetzt."""
        with self.cursor() as cur:
            cur.execute("""
                UPDATE mitglied_funktion
                SET von = COALESCE(NULLIF(von, ''), LEFT(created_at, 10), CURRENT_DATE::text)
                WHERE von IS NULL OR von = ''
            """)
            cur.execute("ALTER TABLE mitglied_funktion ALTER COLUMN von SET NOT NULL")
            cur.execute("UPDATE schema_version SET version = 25 WHERE id = 1")

    def _migrate_v25_to_v26(self) -> None:
        """Altersabhängige Beitragsregeln: bedingung_alter_min/max an beitragsregel."""
        with self.cursor() as cur:
            cur.execute("ALTER TABLE beitragsregel ADD COLUMN IF NOT EXISTS bedingung_alter_min INTEGER")
            cur.execute("ALTER TABLE beitragsregel ADD COLUMN IF NOT EXISTS bedingung_alter_max INTEGER")
            cur.execute("ALTER TABLE beitragsregel_history ADD COLUMN IF NOT EXISTS bedingung_alter_min INTEGER")
            cur.execute("ALTER TABLE beitragsregel_history ADD COLUMN IF NOT EXISTS bedingung_alter_max INTEGER")
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO beitragsregel_history (
                        id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                        gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                        zahler_typ, zahler_kasse_id,
                        bedingung_funktion, ausnahme_funktion, ausnahme_funktion_abteilung_id,
                        bedingung_alter_min, bedingung_alter_max,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                        NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                        NEW.zahler_typ, NEW.zahler_kasse_id,
                        NEW.bedingung_funktion, NEW.ausnahme_funktion, NEW.ausnahme_funktion_abteilung_id,
                        NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO beitragsregel_history (
                            id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                            gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                            zahler_typ, zahler_kasse_id,
                            bedingung_funktion, ausnahme_funktion, ausnahme_funktion_abteilung_id,
                            bedingung_alter_min, bedingung_alter_max,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                            NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                            NEW.zahler_typ, NEW.zahler_kasse_id,
                            NEW.bedingung_funktion, NEW.ausnahme_funktion, NEW.ausnahme_funktion_abteilung_id,
                            NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("UPDATE schema_version SET version = 26 WHERE id = 1")

    def _migrate_v26_to_v27(self) -> None:
        """Mannschaften/Teams: mannschaft + mitglied_mannschaft (mit Rolle/Zeitraum)."""
        with self.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS mannschaft (
                  id             SERIAL PRIMARY KEY,
                  abteilung_id   INTEGER NOT NULL REFERENCES abteilung(id),
                  name           TEXT NOT NULL,
                  saison         TEXT,
                  beschreibung   TEXT,
                  version        INTEGER NOT NULL DEFAULT 1,
                  created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  created_by     TEXT,
                  updated_at     TEXT,
                  updated_by     TEXT,
                  deleted_at     TEXT,
                  deleted_by     TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS mannschaft_history (
                  id INTEGER NOT NULL, version INTEGER NOT NULL,
                  abteilung_id INTEGER, name TEXT, saison TEXT, beschreibung TEXT,
                  created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
                  deleted_at TEXT, deleted_by TEXT,
                  PRIMARY KEY (id, version)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS mitglied_mannschaft (
                  id             SERIAL PRIMARY KEY,
                  mitglied_id    INTEGER NOT NULL REFERENCES mitglied(id),
                  mannschaft_id  INTEGER NOT NULL REFERENCES mannschaft(id),
                  rolle          TEXT NOT NULL,
                  von            TEXT NOT NULL,
                  bis            TEXT,
                  version        INTEGER NOT NULL DEFAULT 1,
                  created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  created_by     TEXT,
                  updated_at     TEXT,
                  updated_by     TEXT,
                  deleted_at     TEXT,
                  deleted_by     TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS mitglied_mannschaft_history (
                  id INTEGER NOT NULL, version INTEGER NOT NULL,
                  mitglied_id INTEGER, mannschaft_id INTEGER, rolle TEXT, von TEXT, bis TEXT,
                  created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
                  deleted_at TEXT, deleted_by TEXT,
                  PRIMARY KEY (id, version)
                )
            """)
            for sql in (
                """CREATE OR REPLACE FUNCTION fn_mannschaft_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                   BEGIN INSERT INTO mannschaft_history (id, version, abteilung_id, name, saison, beschreibung,
                       created_at, created_by, updated_at, updated_by, deleted_at, deleted_by)
                   VALUES (NEW.id, NEW.version, NEW.abteilung_id, NEW.name, NEW.saison, NEW.beschreibung,
                       NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by);
                   RETURN NEW; END; $$;""",
                """CREATE OR REPLACE FUNCTION fn_mannschaft_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                   BEGIN IF NEW.version != OLD.version THEN INSERT INTO mannschaft_history (id, version, abteilung_id, name, saison, beschreibung,
                       created_at, created_by, updated_at, updated_by, deleted_at, deleted_by)
                   VALUES (NEW.id, NEW.version, NEW.abteilung_id, NEW.name, NEW.saison, NEW.beschreibung,
                       NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by);
                   END IF; RETURN NEW; END; $$;""",
                """CREATE OR REPLACE FUNCTION fn_mitglied_mannschaft_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                   BEGIN INSERT INTO mitglied_mannschaft_history (id, version, mitglied_id, mannschaft_id, rolle, von, bis,
                       created_at, created_by, updated_at, updated_by, deleted_at, deleted_by)
                   VALUES (NEW.id, NEW.version, NEW.mitglied_id, NEW.mannschaft_id, NEW.rolle, NEW.von, NEW.bis,
                       NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by);
                   RETURN NEW; END; $$;""",
                """CREATE OR REPLACE FUNCTION fn_mitglied_mannschaft_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                   BEGIN IF NEW.version != OLD.version THEN INSERT INTO mitglied_mannschaft_history (id, version, mitglied_id, mannschaft_id, rolle, von, bis,
                       created_at, created_by, updated_at, updated_by, deleted_at, deleted_by)
                   VALUES (NEW.id, NEW.version, NEW.mitglied_id, NEW.mannschaft_id, NEW.rolle, NEW.von, NEW.bis,
                       NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by);
                   END IF; RETURN NEW; END; $$;""",
                "CREATE OR REPLACE TRIGGER trig_mannschaft_audit_insert AFTER INSERT ON mannschaft FOR EACH ROW EXECUTE FUNCTION fn_mannschaft_audit_insert()",
                "CREATE OR REPLACE TRIGGER trig_mannschaft_audit_update AFTER UPDATE ON mannschaft FOR EACH ROW EXECUTE FUNCTION fn_mannschaft_audit_update()",
                "CREATE OR REPLACE TRIGGER trig_mitglied_mannschaft_audit_insert AFTER INSERT ON mitglied_mannschaft FOR EACH ROW EXECUTE FUNCTION fn_mitglied_mannschaft_audit_insert()",
                "CREATE OR REPLACE TRIGGER trig_mitglied_mannschaft_audit_update AFTER UPDATE ON mitglied_mannschaft FOR EACH ROW EXECUTE FUNCTION fn_mitglied_mannschaft_audit_update()",
                "CREATE INDEX IF NOT EXISTS idx_mannschaft_abteilung_id ON mannschaft(abteilung_id)",
                "CREATE INDEX IF NOT EXISTS idx_mannschaft_deleted_at ON mannschaft(deleted_at)",
                "CREATE INDEX IF NOT EXISTS idx_mannschaft_history_id ON mannschaft_history(id)",
                "CREATE INDEX IF NOT EXISTS idx_mitglied_mannschaft_mitglied_id ON mitglied_mannschaft(mitglied_id)",
                "CREATE INDEX IF NOT EXISTS idx_mitglied_mannschaft_mannschaft_id ON mitglied_mannschaft(mannschaft_id)",
                "CREATE INDEX IF NOT EXISTS idx_mitglied_mannschaft_deleted_at ON mitglied_mannschaft(deleted_at)",
                "CREATE INDEX IF NOT EXISTS idx_mitglied_mannschaft_history_id ON mitglied_mannschaft_history(id)",
            ):
                cur.execute(sql)
            cur.execute("UPDATE schema_version SET version = 27 WHERE id = 1")

    def _migrate_v27_to_v28(self) -> None:
        """Aufnahme-/Einmalgebühren: gebuehr (Katalog mit Gültigkeit) + gebuehr_forderung
        (einmalige Forderung je Mitglied, einziehbar wie Beiträge)."""
        with self.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS gebuehr (
                  id              SERIAL PRIMARY KEY,
                  name            TEXT NOT NULL,
                  abteilung_id    INTEGER REFERENCES abteilung(id),
                  betrag          REAL NOT NULL,
                  anlass          TEXT NOT NULL DEFAULT 'aufnahme',
                  gueltig_ab      TEXT NOT NULL,
                  gueltig_bis     TEXT,
                  zahler_typ      TEXT NOT NULL DEFAULT 'mitglied',
                  zahler_kasse_id INTEGER REFERENCES kassen(id),
                  version         INTEGER NOT NULL DEFAULT 1,
                  created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  created_by      TEXT, updated_at TEXT, updated_by TEXT,
                  deleted_at      TEXT, deleted_by TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS gebuehr_history (
                  id INTEGER NOT NULL, version INTEGER NOT NULL,
                  name TEXT, abteilung_id INTEGER, betrag REAL, anlass TEXT,
                  gueltig_ab TEXT, gueltig_bis TEXT, zahler_typ TEXT, zahler_kasse_id INTEGER,
                  created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
                  deleted_at TEXT, deleted_by TEXT,
                  PRIMARY KEY (id, version)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS gebuehr_forderung (
                  id                SERIAL PRIMARY KEY,
                  mitglied_id       INTEGER NOT NULL REFERENCES mitglied(id),
                  gebuehr_id        INTEGER NOT NULL REFERENCES gebuehr(id),
                  datum             TEXT NOT NULL,
                  betrag_soll       REAL NOT NULL,
                  status            TEXT NOT NULL DEFAULT 'offen',
                  bezahlt_am        TEXT,
                  kassenbuchung_id  INTEGER REFERENCES kassenbuchungen(id),
                  version           INTEGER NOT NULL DEFAULT 1,
                  created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  created_by        TEXT, updated_at TEXT, updated_by TEXT,
                  deleted_at        TEXT, deleted_by TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS gebuehr_forderung_history (
                  id INTEGER NOT NULL, version INTEGER NOT NULL,
                  mitglied_id INTEGER, gebuehr_id INTEGER, datum TEXT, betrag_soll REAL,
                  status TEXT, bezahlt_am TEXT, kassenbuchung_id INTEGER,
                  created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
                  deleted_at TEXT, deleted_by TEXT,
                  PRIMARY KEY (id, version)
                )
            """)
            for sql in (
                """CREATE OR REPLACE FUNCTION fn_gebuehr_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                   BEGIN INSERT INTO gebuehr_history (id, version, name, abteilung_id, betrag, anlass, gueltig_ab, gueltig_bis,
                       zahler_typ, zahler_kasse_id, created_at, created_by, updated_at, updated_by, deleted_at, deleted_by)
                   VALUES (NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag, NEW.anlass, NEW.gueltig_ab, NEW.gueltig_bis,
                       NEW.zahler_typ, NEW.zahler_kasse_id, NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by);
                   RETURN NEW; END; $$;""",
                """CREATE OR REPLACE FUNCTION fn_gebuehr_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                   BEGIN IF NEW.version != OLD.version THEN INSERT INTO gebuehr_history (id, version, name, abteilung_id, betrag, anlass, gueltig_ab, gueltig_bis,
                       zahler_typ, zahler_kasse_id, created_at, created_by, updated_at, updated_by, deleted_at, deleted_by)
                   VALUES (NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag, NEW.anlass, NEW.gueltig_ab, NEW.gueltig_bis,
                       NEW.zahler_typ, NEW.zahler_kasse_id, NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by);
                   END IF; RETURN NEW; END; $$;""",
                """CREATE OR REPLACE FUNCTION fn_gebuehr_forderung_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                   BEGIN INSERT INTO gebuehr_forderung_history (id, version, mitglied_id, gebuehr_id, datum, betrag_soll, status, bezahlt_am, kassenbuchung_id,
                       created_at, created_by, updated_at, updated_by, deleted_at, deleted_by)
                   VALUES (NEW.id, NEW.version, NEW.mitglied_id, NEW.gebuehr_id, NEW.datum, NEW.betrag_soll, NEW.status, NEW.bezahlt_am, NEW.kassenbuchung_id,
                       NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by);
                   RETURN NEW; END; $$;""",
                """CREATE OR REPLACE FUNCTION fn_gebuehr_forderung_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                   BEGIN IF NEW.version != OLD.version THEN INSERT INTO gebuehr_forderung_history (id, version, mitglied_id, gebuehr_id, datum, betrag_soll, status, bezahlt_am, kassenbuchung_id,
                       created_at, created_by, updated_at, updated_by, deleted_at, deleted_by)
                   VALUES (NEW.id, NEW.version, NEW.mitglied_id, NEW.gebuehr_id, NEW.datum, NEW.betrag_soll, NEW.status, NEW.bezahlt_am, NEW.kassenbuchung_id,
                       NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by);
                   END IF; RETURN NEW; END; $$;""",
                "CREATE OR REPLACE TRIGGER trig_gebuehr_audit_insert AFTER INSERT ON gebuehr FOR EACH ROW EXECUTE FUNCTION fn_gebuehr_audit_insert()",
                "CREATE OR REPLACE TRIGGER trig_gebuehr_audit_update AFTER UPDATE ON gebuehr FOR EACH ROW EXECUTE FUNCTION fn_gebuehr_audit_update()",
                "CREATE OR REPLACE TRIGGER trig_gebuehr_forderung_audit_insert AFTER INSERT ON gebuehr_forderung FOR EACH ROW EXECUTE FUNCTION fn_gebuehr_forderung_audit_insert()",
                "CREATE OR REPLACE TRIGGER trig_gebuehr_forderung_audit_update AFTER UPDATE ON gebuehr_forderung FOR EACH ROW EXECUTE FUNCTION fn_gebuehr_forderung_audit_update()",
                "CREATE INDEX IF NOT EXISTS idx_gebuehr_abteilung_id ON gebuehr(abteilung_id)",
                "CREATE INDEX IF NOT EXISTS idx_gebuehr_deleted_at ON gebuehr(deleted_at)",
                "CREATE INDEX IF NOT EXISTS idx_gebuehr_history_id ON gebuehr_history(id)",
                "CREATE INDEX IF NOT EXISTS idx_gebuehr_forderung_mitglied_id ON gebuehr_forderung(mitglied_id)",
                "CREATE INDEX IF NOT EXISTS idx_gebuehr_forderung_gebuehr_id ON gebuehr_forderung(gebuehr_id)",
                "CREATE INDEX IF NOT EXISTS idx_gebuehr_forderung_status ON gebuehr_forderung(status)",
                "CREATE INDEX IF NOT EXISTS idx_gebuehr_forderung_deleted_at ON gebuehr_forderung(deleted_at)",
                "CREATE INDEX IF NOT EXISTS idx_gebuehr_forderung_history_id ON gebuehr_forderung_history(id)",
            ):
                cur.execute(sql)
            cur.execute("UPDATE schema_version SET version = 28 WHERE id = 1")

    def _migrate_v28_to_v29(self) -> None:
        """Import-Zusatzfelder am Mitglied: Geschlecht, Bemerkungen, SEPA-Mandatsreferenz
        (+ -datum). Für die Übernahme aus dem SPG-Verein-Export."""
        with self.cursor() as cur:
            for col in ('geschlecht', 'bemerkungen', 'sepa_mandatsref', 'sepa_mandatsdatum'):
                cur.execute(f"ALTER TABLE mitglied ADD COLUMN IF NOT EXISTS {col} TEXT")
                cur.execute(f"ALTER TABLE mitglied_history ADD COLUMN IF NOT EXISTS {col} TEXT")
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_mitglied_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO mitglied_history (
                        id, version, mitgliedsnummer, vorname, nachname, geburtsdatum,
                        strasse, plz, ort, land,
                        eintrittsdatum, austrittsdatum, status,
                        zahlungsart, iban, bic, kontoinhaber, abgerechnet_bis,
                        geschlecht, bemerkungen, sepa_mandatsref, sepa_mandatsdatum,
                        user_id, created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.mitgliedsnummer, NEW.vorname, NEW.nachname, NEW.geburtsdatum,
                        NEW.strasse, NEW.plz, NEW.ort, NEW.land,
                        NEW.eintrittsdatum, NEW.austrittsdatum, NEW.status,
                        NEW.zahlungsart, NEW.iban, NEW.bic, NEW.kontoinhaber, NEW.abgerechnet_bis,
                        NEW.geschlecht, NEW.bemerkungen, NEW.sepa_mandatsref, NEW.sepa_mandatsdatum,
                        NEW.user_id, NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_mitglied_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO mitglied_history (
                            id, version, mitgliedsnummer, vorname, nachname, geburtsdatum,
                            strasse, plz, ort, land,
                            eintrittsdatum, austrittsdatum, status,
                            zahlungsart, iban, bic, kontoinhaber, abgerechnet_bis,
                            geschlecht, bemerkungen, sepa_mandatsref, sepa_mandatsdatum,
                            user_id, created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.mitgliedsnummer, NEW.vorname, NEW.nachname, NEW.geburtsdatum,
                            NEW.strasse, NEW.plz, NEW.ort, NEW.land,
                            NEW.eintrittsdatum, NEW.austrittsdatum, NEW.status,
                            NEW.zahlungsart, NEW.iban, NEW.bic, NEW.kontoinhaber, NEW.abgerechnet_bis,
                            NEW.geschlecht, NEW.bemerkungen, NEW.sepa_mandatsref, NEW.sepa_mandatsdatum,
                            NEW.user_id, NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("UPDATE schema_version SET version = 29 WHERE id = 1")

    def _migrate_v29_to_v30(self) -> None:
        """Entfernt die 'Kasse für Umbuchung' (zahler_kasse_id) aus beitragsregel und
        gebuehr (inkl. *_history). Beiträge/Gebühren werden nie auf Kassen gebucht;
        zahler_typ='abteilung' bleibt als reine Zahler-Zuordnung erhalten."""
        with self.cursor() as cur:
            # Audit-Trigger-Funktionen ohne zahler_kasse_id neu schreiben (sonst brechen
            # sie beim nächsten INSERT/UPDATE, weil NEW.zahler_kasse_id wegfällt).
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO beitragsregel_history (
                        id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                        gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                        zahler_typ,
                        bedingung_funktion, ausnahme_funktion, ausnahme_funktion_abteilung_id,
                        bedingung_alter_min, bedingung_alter_max,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                        NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                        NEW.zahler_typ,
                        NEW.bedingung_funktion, NEW.ausnahme_funktion, NEW.ausnahme_funktion_abteilung_id,
                        NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO beitragsregel_history (
                            id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                            gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                            zahler_typ,
                            bedingung_funktion, ausnahme_funktion, ausnahme_funktion_abteilung_id,
                            bedingung_alter_min, bedingung_alter_max,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                            NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                            NEW.zahler_typ,
                            NEW.bedingung_funktion, NEW.ausnahme_funktion, NEW.ausnahme_funktion_abteilung_id,
                            NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_gebuehr_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO gebuehr_history (
                        id, version, name, abteilung_id, betrag, anlass, gueltig_ab, gueltig_bis,
                        zahler_typ,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag, NEW.anlass, NEW.gueltig_ab, NEW.gueltig_bis,
                        NEW.zahler_typ,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_gebuehr_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO gebuehr_history (
                            id, version, name, abteilung_id, betrag, anlass, gueltig_ab, gueltig_bis,
                            zahler_typ,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag, NEW.anlass, NEW.gueltig_ab, NEW.gueltig_bis,
                            NEW.zahler_typ,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            # Spalte überall entfernen (FK auf kassen wird mit gedroppt)
            for tbl in ('beitragsregel', 'beitragsregel_history', 'gebuehr', 'gebuehr_history'):
                cur.execute(f"ALTER TABLE {tbl} DROP COLUMN IF EXISTS zahler_kasse_id")
            cur.execute("UPDATE schema_version SET version = 30 WHERE id = 1")

    def _migrate_v30_to_v31(self) -> None:
        """Matrix-ID/Telegram-ID-Unique-Indizes schließen soft-gelöschte User aus.
        Bisher blockierte ein gelöschter Account die Matrix-/Telegram-ID dauerhaft,
        sodass sie kein anderer (lebender) Benutzer mehr verwenden konnte –
        analog zu uix_users_email_active/uix_users_username_active."""
        with self.cursor() as cur:
            cur.execute("DROP INDEX IF EXISTS uix_users_matrix_id")
            cur.execute("DROP INDEX IF EXISTS uix_users_telegram_id")
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uix_users_matrix_id
                ON users (matrix_id) WHERE matrix_id IS NOT NULL AND deleted_at IS NULL
            """)
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uix_users_telegram_id
                ON users (telegram_id) WHERE telegram_id IS NOT NULL AND deleted_at IS NULL
            """)
            cur.execute("UPDATE schema_version SET version = 31 WHERE id = 1")

    def _migrate_v31_to_v32(self) -> None:
        """Fehlende Audit-Trigger auf beitragsregel und beitrag_sollstellung nachziehen.
        Beide Tabellen entstanden in der v17→v18-Migration; DBs, die diese Migration
        durchliefen, bevor die Trigger-Erzeugung dort ergänzt wurde, haben zwar die
        fn_*_audit_*-Funktionen, aber keine angebrachten Trigger – es wurde also keine
        *_history geschrieben. Frischaufbauten sind nicht betroffen (siehe _create_triggers).
        CREATE OR REPLACE TRIGGER ist idempotent: auf bereits korrekten DBs ein No-Op."""
        with self.cursor() as cur:
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_beitragsregel_audit_insert
                AFTER INSERT ON beitragsregel
                FOR EACH ROW EXECUTE FUNCTION fn_beitragsregel_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_beitragsregel_audit_update
                AFTER UPDATE ON beitragsregel
                FOR EACH ROW EXECUTE FUNCTION fn_beitragsregel_audit_update();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_beitrag_sollstellung_audit_insert
                AFTER INSERT ON beitrag_sollstellung
                FOR EACH ROW EXECUTE FUNCTION fn_beitrag_sollstellung_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_beitrag_sollstellung_audit_update
                AFTER UPDATE ON beitrag_sollstellung
                FOR EACH ROW EXECUTE FUNCTION fn_beitrag_sollstellung_audit_update();
            """)
            cur.execute("UPDATE schema_version SET version = 32 WHERE id = 1")

    def _migrate_v32_to_v33(self) -> None:
        """Ein-/Ausschluss von Funktionen je Beitragsregel von Einzelwert auf
        Mehrfachauswahl umstellen: bedingung_funktion/ausnahme_funktion (TEXT) →
        bedingung_funktionen/ausnahme_funktionen (TEXT[]). Bestehende Einzelwerte
        werden in einelementige Arrays migriert, danach die Altspalten entfernt.
        Die Abteilungs-Qualifizierer (…_abteilung_id) bleiben unverändert."""
        with self.cursor() as cur:
            # 1) Neue Array-Spalten anlegen
            for tbl in ('beitragsregel', 'beitragsregel_history'):
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS bedingung_funktionen TEXT[]")
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS ausnahme_funktionen TEXT[]")

            # 2) Backfill: vorhandene Einzelwerte in einelementige Arrays überführen
            for tbl in ('beitragsregel', 'beitragsregel_history'):
                cur.execute(
                    f"UPDATE {tbl} SET bedingung_funktionen = ARRAY[bedingung_funktion] "
                    f"WHERE bedingung_funktion IS NOT NULL AND bedingung_funktion <> ''"
                )
                cur.execute(
                    f"UPDATE {tbl} SET ausnahme_funktionen = ARRAY[ausnahme_funktion] "
                    f"WHERE ausnahme_funktion IS NOT NULL AND ausnahme_funktion <> ''"
                )

            # 3) Audit-Trigger-Funktionen auf die neuen Spalten umstellen (vor dem Drop,
            #    damit die Funktionskörper keine entfallenden Spalten mehr referenzieren)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO beitragsregel_history (
                        id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                        gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                        zahler_typ,
                        bedingung_funktionen, bedingung_funktion_abteilung_id,
                        ausnahme_funktionen, ausnahme_funktion_abteilung_id,
                        bedingung_alter_min, bedingung_alter_max,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                        NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                        NEW.zahler_typ,
                        NEW.bedingung_funktionen, NEW.bedingung_funktion_abteilung_id,
                        NEW.ausnahme_funktionen, NEW.ausnahme_funktion_abteilung_id,
                        NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO beitragsregel_history (
                            id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                            gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                            zahler_typ,
                            bedingung_funktionen, bedingung_funktion_abteilung_id,
                            ausnahme_funktionen, ausnahme_funktion_abteilung_id,
                            bedingung_alter_min, bedingung_alter_max,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                            NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                            NEW.zahler_typ,
                            NEW.bedingung_funktionen, NEW.bedingung_funktion_abteilung_id,
                            NEW.ausnahme_funktionen, NEW.ausnahme_funktion_abteilung_id,
                            NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)

            # 4) Altspalten entfernen
            for tbl in ('beitragsregel', 'beitragsregel_history'):
                cur.execute(f"ALTER TABLE {tbl} DROP COLUMN IF EXISTS bedingung_funktion")
                cur.execute(f"ALTER TABLE {tbl} DROP COLUMN IF EXISTS ausnahme_funktion")

            cur.execute("UPDATE schema_version SET version = 33 WHERE id = 1")

    def _migrate_v33_to_v34(self) -> None:
        """Echtes Aktivitäts-Feld users.last_seen einführen.

        Bisher diente last_login doppelt: als Login-Zeitpunkt UND (durch den Bump
        bei jedem GET /me) als "zuletzt aktiv". Das war mehrdeutig. Ab jetzt:
        - last_login = echter Login (Passwort/Magic-Link)
        - last_seen  = letzter authentifizierter Request (im Auth-Dependency gebumpt)
        Bestandswerte werden mit last_login vorbelegt, damit "Zuletzt aktiv" nicht leer ist."""
        with self.cursor() as cur:
            for tbl in ('users', 'users_history'):
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS last_seen TEXT")
                cur.execute(f"UPDATE {tbl} SET last_seen = last_login WHERE last_seen IS NULL")

            # Audit-Trigger-Funktionen auf last_seen erweitern
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_users_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO users_history (
                        id, version, username, email, password_hash, role, active, last_login, last_seen,
                        telegram_id, matrix_id, preferred_contact,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.username, NEW.email, NEW.password_hash, NEW.role,
                        NEW.active, NEW.last_login, NEW.last_seen, NEW.telegram_id, NEW.matrix_id, NEW.preferred_contact,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_users_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO users_history (
                            id, version, username, email, password_hash, role, active, last_login, last_seen,
                            telegram_id, matrix_id, preferred_contact,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.username, NEW.email, NEW.password_hash, NEW.role,
                            NEW.active, NEW.last_login, NEW.last_seen, NEW.telegram_id, NEW.matrix_id, NEW.preferred_contact,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)

            cur.execute("UPDATE schema_version SET version = 34 WHERE id = 1")

    def _migrate_v34_to_v35(self) -> None:
        """Funktionsbasierte Berechtigungen – Stufe A (siehe BERECHTIGUNGEN.md).

        1. Neue Tabelle funktion_permission: Berechtigungsmatrix pro Katalog-Funktion.
           Referenz über funktion_id (nicht key): FK auf den partiellen Unique-Index
           uix_funktion_key_active ist nicht möglich, und Key-Reuse nach Soft-Delete
           darf alte Rechte nicht wiederbeleben.
        2. user_permissions wird zum Tri-State-Override: effect 'grant'|'deny'.
           Bestandszeilen werden durch DEFAULT 'grant' automatisch zu individuellen
           Grants – kein Datenumbau nötig, niemand verliert Rechte.
        3. abteilung_id als Scope-Reserve (Stufe A immer NULL).
        """
        with self.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS funktion_permission (
                  id           SERIAL PRIMARY KEY,
                  funktion_id  INTEGER NOT NULL REFERENCES funktion(id),
                  permission   TEXT NOT NULL,
                  version      INTEGER NOT NULL DEFAULT 1,
                  created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  created_by   TEXT NOT NULL,
                  updated_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  updated_by   TEXT NOT NULL,
                  deleted_at   TEXT,
                  deleted_by   TEXT,
                  UNIQUE (funktion_id, permission)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS funktion_permission_history (
                  id           INTEGER NOT NULL,
                  version      INTEGER NOT NULL,
                  funktion_id  INTEGER NOT NULL,
                  permission   TEXT NOT NULL,
                  created_at   TEXT NOT NULL,
                  created_by   TEXT NOT NULL,
                  updated_at   TEXT NOT NULL,
                  updated_by   TEXT NOT NULL,
                  deleted_at   TEXT,
                  deleted_by   TEXT,
                  PRIMARY KEY (id, version)
                )
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_funktion_permission_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO funktion_permission_history (
                        id, version, funktion_id, permission,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.funktion_id, NEW.permission,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_funktion_permission_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO funktion_permission_history (
                            id, version, funktion_id, permission,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.funktion_id, NEW.permission,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_funktion_permission_audit_insert
                AFTER INSERT ON funktion_permission
                FOR EACH ROW EXECUTE FUNCTION fn_funktion_permission_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_funktion_permission_audit_update
                AFTER UPDATE ON funktion_permission
                FOR EACH ROW EXECUTE FUNCTION fn_funktion_permission_audit_update();
            """)

            # user_permissions → Tri-State-Override (+ Scope-Reserve)
            cur.execute("""
                ALTER TABLE user_permissions
                ADD COLUMN IF NOT EXISTS effect TEXT NOT NULL DEFAULT 'grant'
                CHECK (effect IN ('grant', 'deny'))
            """)
            cur.execute("""
                ALTER TABLE user_permissions
                ADD COLUMN IF NOT EXISTS abteilung_id INTEGER REFERENCES abteilung(id)
            """)
            cur.execute("ALTER TABLE user_permissions_history ADD COLUMN IF NOT EXISTS effect TEXT")
            cur.execute("ALTER TABLE user_permissions_history ADD COLUMN IF NOT EXISTS abteilung_id INTEGER")

            # Audit-Trigger-Funktionen auf die neuen Spalten erweitern (Muster v34)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_user_permissions_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO user_permissions_history (
                        id, version, user_id, permission, effect, abteilung_id,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.user_id, NEW.permission, NEW.effect, NEW.abteilung_id,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_user_permissions_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO user_permissions_history (
                            id, version, user_id, permission, effect, abteilung_id,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.user_id, NEW.permission, NEW.effect, NEW.abteilung_id,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)

            cur.execute("CREATE INDEX IF NOT EXISTS idx_funktion_permission_funktion_id ON funktion_permission(funktion_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_funktion_permission_deleted_at ON funktion_permission(deleted_at)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_funktion_permission_history_id ON funktion_permission_history(id)")

            # Konsistenz-Check (nur WARN): mitglied_funktion.funktion ohne aktiven Katalog-Key.
            # Echte FK ist auf den partiellen Unique-Index nicht möglich (bekannte Altlast).
            cur.execute("""
                SELECT DISTINCT mf.funktion
                FROM mitglied_funktion mf
                WHERE mf.deleted_at IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM funktion f
                      WHERE f.key = mf.funktion AND f.deleted_at IS NULL
                  )
            """)
            verwaiste = [row['funktion'] for row in cur.fetchall()]
            if verwaiste:
                logger.warning(
                    "mitglied_funktion enthält Zuordnungen ohne aktiven Katalog-Eintrag: %s "
                    "– diese tragen keine Berechtigungen.", verwaiste
                )

            cur.execute("UPDATE schema_version SET version = 35 WHERE id = 1")

    def _migrate_v35_to_v36(self) -> None:
        """Rollen-Ablösung – Stufe D (siehe BERECHTIGUNGEN.md).

        Das Berechtigungssystem ist jetzt funktionsbasiert; feste Rollen entfallen.
        Es bleibt nur noch 'admin' (uneingeschränkt) und 'mitglied'. Alle anderen
        Bestands-Rollen ('user', 'readonly', 'special') werden auf 'mitglied'
        normalisiert.

        Niemand verliert dabei Rechte: Rollen-Defaults wurden seit jeher beim
        Anlegen in user_permissions materialisiert (es gab nie einen
        Rollen-Fallback zur Laufzeit). Diese Einträge bleiben als individuelle
        Grants bestehen.

        users_history bleibt unangetastet (immutable Audit-Historie) – die
        reduzierte CHECK-Constraint gilt nur für die Live-Tabelle.
        """
        with self.cursor() as cur:
            cur.execute("UPDATE users SET role = 'mitglied' WHERE role <> 'admin'")
            cur.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check")
            cur.execute("""
                ALTER TABLE users ADD CONSTRAINT users_role_check
                CHECK(role IN ('admin', 'mitglied'))
            """)
            cur.execute("UPDATE schema_version SET version = 36 WHERE id = 1")

    def _migrate_v36_to_v37(self) -> None:
        """Serverseitige Sessions – „eigene angemeldete Geräte" (Ticket #24).

        Bisher war die Authentifizierung zustandslos (JWT trägt nur sub+exp).
        Damit Nutzer ihre angemeldeten Geräte sehen und einzeln/„en bloc"
        abmelden können, wird je Login eine Session-Zeile gespeichert und ihre
        ID (sid) in den JWT eingebettet.

        Bestandstoken ohne sid bleiben bis zum Ablauf gültig (werden geduldet),
        tauchen mangels Datensatz aber nicht in der Geräteliste auf.

        Abmelden ist Soft-Revoke (revoked_at) – kein Hard-Delete; abgelaufene
        Sessions können später per Prune-Job entfernt werden.
        """
        with self.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS user_sessions (
                  id            SERIAL PRIMARY KEY,
                  user_id       INTEGER NOT NULL REFERENCES users(id),
                  sid           TEXT UNIQUE NOT NULL,
                  user_agent    TEXT,
                  ip            TEXT,
                  device_label  TEXT,
                  expires_at    TEXT NOT NULL,
                  last_seen_at  TEXT,
                  revoked_at    TEXT,
                  revoked_by    TEXT,
                  version       INTEGER NOT NULL DEFAULT 1,
                  created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS user_sessions_history (
                  id            INTEGER NOT NULL,
                  version       INTEGER NOT NULL,
                  user_id       INTEGER NOT NULL,
                  sid           TEXT NOT NULL,
                  user_agent    TEXT,
                  ip            TEXT,
                  device_label  TEXT,
                  expires_at    TEXT NOT NULL,
                  last_seen_at  TEXT,
                  revoked_at    TEXT,
                  revoked_by    TEXT,
                  created_at    TEXT NOT NULL,
                  PRIMARY KEY (id, version)
                )
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_user_sessions_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO user_sessions_history (
                        id, version, user_id, sid, user_agent, ip, device_label,
                        expires_at, last_seen_at, revoked_at, revoked_by, created_at
                    ) VALUES (
                        NEW.id, NEW.version, NEW.user_id, NEW.sid, NEW.user_agent, NEW.ip, NEW.device_label,
                        NEW.expires_at, NEW.last_seen_at, NEW.revoked_at, NEW.revoked_by, NEW.created_at
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_user_sessions_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO user_sessions_history (
                            id, version, user_id, sid, user_agent, ip, device_label,
                            expires_at, last_seen_at, revoked_at, revoked_by, created_at
                        ) VALUES (
                            NEW.id, NEW.version, NEW.user_id, NEW.sid, NEW.user_agent, NEW.ip, NEW.device_label,
                            NEW.expires_at, NEW.last_seen_at, NEW.revoked_at, NEW.revoked_by, NEW.created_at
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_user_sessions_audit_insert
                AFTER INSERT ON user_sessions
                FOR EACH ROW EXECUTE FUNCTION fn_user_sessions_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_user_sessions_audit_update
                AFTER UPDATE ON user_sessions
                FOR EACH ROW EXECUTE FUNCTION fn_user_sessions_audit_update();
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_user_sessions_sid ON user_sessions(sid)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_user_sessions_user_id ON user_sessions(user_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_user_sessions_expires_at ON user_sessions(expires_at)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_user_sessions_revoked_at ON user_sessions(revoked_at)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_user_sessions_history_id ON user_sessions_history(id)")
            cur.execute("UPDATE schema_version SET version = 37 WHERE id = 1")

    def _migrate_v37_to_v38(self) -> None:
        """Verwaltete Kassen-Kategorien statt Freitext (TODO „Kassenbuch").

        Bisher war kassenbuchungen.kategorie ein freies Textfeld, was
        uneinheitliche Schreibweisen und damit zersplitterte Kategorien-Summen
        im Bericht erlaubte. Neue Stammdaten-Tabelle steuert die Auswahl bei der
        Erfassung (Dropdown). Geltungsbereich:
          kasse_id IS NULL → allgemeine Kategorie (bei jeder Kasse wählbar)
          kasse_id gesetzt → nur bei der zugeordneten Kasse wählbar.

        Die Buchung speichert die Kategorie weiterhin als Text (denormalisiert);
        Bestands-Buchungen behalten ihren Freitext unangetastet (Legacy).
        Soft-Delete-only; History via Trigger.
        """
        with self.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS kassen_kategorien (
                  id          SERIAL PRIMARY KEY,
                  kasse_id    INTEGER REFERENCES kassen(id),
                  name        TEXT NOT NULL,
                  version     INTEGER NOT NULL DEFAULT 1,
                  created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  created_by  TEXT NOT NULL,
                  updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  updated_by  TEXT NOT NULL,
                  deleted_at  TEXT,
                  deleted_by  TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS kassen_kategorien_history (
                  id          INTEGER NOT NULL,
                  version     INTEGER NOT NULL,
                  kasse_id    INTEGER,
                  name        TEXT,
                  created_at  TEXT,
                  created_by  TEXT,
                  updated_at  TEXT,
                  updated_by  TEXT,
                  deleted_at  TEXT,
                  deleted_by  TEXT,
                  PRIMARY KEY (id, version)
                )
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_kassen_kategorien_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO kassen_kategorien_history (
                        id, version, kasse_id, name,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.kasse_id, NEW.name,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_kassen_kategorien_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO kassen_kategorien_history (
                            id, version, kasse_id, name,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.kasse_id, NEW.name,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_kassen_kategorien_audit_insert
                AFTER INSERT ON kassen_kategorien
                FOR EACH ROW EXECUTE FUNCTION fn_kassen_kategorien_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_kassen_kategorien_audit_update
                AFTER UPDATE ON kassen_kategorien
                FOR EACH ROW EXECUTE FUNCTION fn_kassen_kategorien_audit_update();
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_kassen_kategorien_kasse_id ON kassen_kategorien(kasse_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_kassen_kategorien_deleted_at ON kassen_kategorien(deleted_at)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_kassen_kategorien_history_id ON kassen_kategorien_history(id)")
            cur.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uix_kassen_kategorien_scope_name "
                "ON kassen_kategorien (COALESCE(kasse_id, 0), lower(name)) WHERE deleted_at IS NULL"
            )
            cur.execute("UPDATE schema_version SET version = 38 WHERE id = 1")

    def _migrate_v38_to_v39(self) -> None:
        """Robuster Text→Datum-Cast `safe_to_date(text)` für die Statistik-Queries.

        Die Datumsfelder (geburtsdatum/eintrittsdatum/austrittsdatum) sind als TEXT
        gespeichert. Die bisherigen Aggregat-Queries schützten den ::date-Cast nur per
        Regex `^\\d{4}-\\d{2}-\\d{2}$`, der zwar das Format, aber nicht die kalendarische
        Gültigkeit prüft: format-gültige Unmöglichkeiten wie '2026-02-30' passierten den
        Guard und ließen den Cast – und damit die Query (HTTP 500) – fehlschlagen.
        Die Funktion fängt das ab und liefert in solchen Fällen NULL.
        """
        with self.cursor() as cur:
            cur.execute("""
                CREATE OR REPLACE FUNCTION safe_to_date(txt text) RETURNS date
                LANGUAGE plpgsql STABLE STRICT AS $$
                BEGIN
                    RETURN txt::date;
                EXCEPTION WHEN others THEN
                    RETURN NULL;
                END; $$;
            """)
            cur.execute("UPDATE schema_version SET version = 39 WHERE id = 1")

    def _migrate_v39_to_v40(self) -> None:
        """Zugriffsprotokoll `access_log` – append-only Log für Anmelde- und
        Seitenaufruf-Ereignisse.

        Erfasst erfolgreiche/fehlgeschlagene Logins, Magic-Link-Vorgänge, Logout
        (category 'auth', dauerhaft) sowie Seitenaufrufe (category 'page', wird nach
        90 Tagen geprunt). Bewusst KEIN *_history/Soft-Delete/Audit-Trigger – das Log
        IST der Audit-Datensatz. Bei fehlgeschlagenem Login mit unbekanntem Benutzer
        wird der eingegebene Name als Text gespeichert (user_id NULL); Passwörter nie.
        """
        with self.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS access_log (
                  id          BIGSERIAL PRIMARY KEY,
                  event_type  TEXT NOT NULL,
                  category    TEXT NOT NULL DEFAULT 'auth',
                  user_id     INTEGER REFERENCES users(id) ON DELETE SET NULL,
                  username    TEXT,
                  ip          TEXT,
                  user_agent  TEXT,
                  detail      TEXT,
                  created_at  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_access_log_created  ON access_log(created_at DESC)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_access_log_event    ON access_log(event_type)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_access_log_user     ON access_log(user_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_access_log_category ON access_log(category, created_at)")
            cur.execute("UPDATE schema_version SET version = 40 WHERE id = 1")

    def _migrate_v40_to_v41(self) -> None:
        """Flexible Beitrags-Ausnahmen: `ausnahme_abteilung_ids INTEGER[]`.

        Bisher trug eine Regel EINE Ausnahme-Funktionsliste (`ausnahme_funktionen`)
        mit EINEM gemeinsamen Abteilungs-Bezug (`ausnahme_funktion_abteilung_id`).
        Das reichte für „Schiedsrichter nur Fußball", aber nicht für mehrere
        unterschiedlich begrenzte Ausnahmen (z.B. zusätzlich „Ehrenmitglied
        vereinsweit"). Neu: ein zu `ausnahme_funktionen` **index-gleiches** Array
        `ausnahme_abteilung_ids` – Eintrag i gilt für (Funktion i, Abteilung i),
        wobei NULL = vereinsweit. So sind beliebig viele, je eigen begrenzte
        Ausnahmen pro Regel möglich.

        Die alte Skalar-Spalte `ausnahme_funktion_abteilung_id` bleibt (vestigial,
        wie schon `ausnahme_funktion`/`bedingung_funktion` seit der Array-Umstellung)
        für Historie/Rollback erhalten; die App liest/schreibt sie nicht mehr.
        """
        with self.cursor() as cur:
            for tbl in ("beitragsregel", "beitragsregel_history"):
                cur.execute(
                    f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS ausnahme_abteilung_ids INTEGER[]"
                )
            # Backfill: pro vorhandener Ausnahme-Funktion den alten gemeinsamen
            # Abteilungs-Bezug übernehmen → semantisch identisch zur bisherigen Regel.
            for tbl in ("beitragsregel", "beitragsregel_history"):
                cur.execute(
                    f"""
                    UPDATE {tbl}
                    SET ausnahme_abteilung_ids = CASE
                        WHEN ausnahme_funktionen IS NULL
                          OR cardinality(ausnahme_funktionen) = 0 THEN NULL
                        ELSE array_fill(ausnahme_funktion_abteilung_id,
                                        ARRAY[cardinality(ausnahme_funktionen)])
                    END
                    WHERE ausnahme_abteilung_ids IS NULL
                    """
                )
            # Audit-Trigger neu definieren, damit die neue Spalte mit in die Historie wandert.
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO beitragsregel_history (
                        id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                        gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                        zahler_typ,
                        bedingung_funktionen, bedingung_funktion_abteilung_id,
                        ausnahme_funktionen, ausnahme_funktion_abteilung_id, ausnahme_abteilung_ids,
                        bedingung_alter_min, bedingung_alter_max,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                        NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                        NEW.zahler_typ,
                        NEW.bedingung_funktionen, NEW.bedingung_funktion_abteilung_id,
                        NEW.ausnahme_funktionen, NEW.ausnahme_funktion_abteilung_id, NEW.ausnahme_abteilung_ids,
                        NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO beitragsregel_history (
                            id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                            gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                            zahler_typ,
                            bedingung_funktionen, bedingung_funktion_abteilung_id,
                            ausnahme_funktionen, ausnahme_funktion_abteilung_id, ausnahme_abteilung_ids,
                            bedingung_alter_min, bedingung_alter_max,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                            NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                            NEW.zahler_typ,
                            NEW.bedingung_funktionen, NEW.bedingung_funktion_abteilung_id,
                            NEW.ausnahme_funktionen, NEW.ausnahme_funktion_abteilung_id, NEW.ausnahme_abteilung_ids,
                            NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("UPDATE schema_version SET version = 41 WHERE id = 1")

    def _migrate_v41_to_v42(self) -> None:
        """Flexible Beitrags-Einschlüsse: `bedingung_abteilung_ids INTEGER[]`.

        Symmetrisch zu den flexiblen Ausnahmen (v41): bisher trug eine Regel EINE
        Einschluss-Funktionsliste (`bedingung_funktionen`) mit EINEM gemeinsamen
        Abteilungs-Bezug (`bedingung_funktion_abteilung_id`). Neu: ein zu
        `bedingung_funktionen` **index-gleiches** Array `bedingung_abteilung_ids`
        (NULL = vereinsweit). Eintrag i schließt (Funktion i, Abteilung i) ein;
        eingeschlossen wird, wer MINDESTENS einen Eintrag erfüllt (ODER). So sind
        z.B. „Trainer in Fußball" UND „Übungsleiter in Handball" in einer Regel
        möglich.

        Die alte Skalar-Spalte `bedingung_funktion_abteilung_id` bleibt (vestigial)
        für Historie/Rollback erhalten; die App liest/schreibt sie nicht mehr.
        """
        with self.cursor() as cur:
            for tbl in ("beitragsregel", "beitragsregel_history"):
                cur.execute(
                    f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS bedingung_abteilung_ids INTEGER[]"
                )
            # Backfill: pro vorhandener Einschluss-Funktion den alten gemeinsamen
            # Abteilungs-Bezug übernehmen → semantisch identisch zur bisherigen Regel.
            for tbl in ("beitragsregel", "beitragsregel_history"):
                cur.execute(
                    f"""
                    UPDATE {tbl}
                    SET bedingung_abteilung_ids = CASE
                        WHEN bedingung_funktionen IS NULL
                          OR cardinality(bedingung_funktionen) = 0 THEN NULL
                        ELSE array_fill(bedingung_funktion_abteilung_id,
                                        ARRAY[cardinality(bedingung_funktionen)])
                    END
                    WHERE bedingung_abteilung_ids IS NULL
                    """
                )
            # Audit-Trigger neu definieren, damit die neue Spalte mit in die Historie wandert.
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO beitragsregel_history (
                        id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                        gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                        zahler_typ,
                        bedingung_funktionen, bedingung_funktion_abteilung_id, bedingung_abteilung_ids,
                        ausnahme_funktionen, ausnahme_funktion_abteilung_id, ausnahme_abteilung_ids,
                        bedingung_alter_min, bedingung_alter_max,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                        NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                        NEW.zahler_typ,
                        NEW.bedingung_funktionen, NEW.bedingung_funktion_abteilung_id, NEW.bedingung_abteilung_ids,
                        NEW.ausnahme_funktionen, NEW.ausnahme_funktion_abteilung_id, NEW.ausnahme_abteilung_ids,
                        NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_beitragsregel_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO beitragsregel_history (
                            id, version, name, abteilung_id, betrag_pro_monat, einzug_turnus,
                            gueltig_ab, gueltig_bis, bedingung_raw, bedingung_abteilung_status,
                            zahler_typ,
                            bedingung_funktionen, bedingung_funktion_abteilung_id, bedingung_abteilung_ids,
                            ausnahme_funktionen, ausnahme_funktion_abteilung_id, ausnahme_abteilung_ids,
                            bedingung_alter_min, bedingung_alter_max,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag_pro_monat, NEW.einzug_turnus,
                            NEW.gueltig_ab, NEW.gueltig_bis, NEW.bedingung_raw, NEW.bedingung_abteilung_status,
                            NEW.zahler_typ,
                            NEW.bedingung_funktionen, NEW.bedingung_funktion_abteilung_id, NEW.bedingung_abteilung_ids,
                            NEW.ausnahme_funktionen, NEW.ausnahme_funktion_abteilung_id, NEW.ausnahme_abteilung_ids,
                            NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("UPDATE schema_version SET version = 42 WHERE id = 1")

    def _migrate_v42_to_v43(self) -> None:
        """Zählprotokoll (Kassenzählung / Stückelung) – TODO „Kassenbuch".

        Neue Tabelle `kassen_zaehlungen` hält je Zählung die gezählte Stückelung
        (JSONB: Cent-Wert → Anzahl) sowie den Soll-/Ist-Abgleich. `soll_cent` wird
        beim Zählen eingefroren. Jede Zählung erzeugt eine „Zähl-Buchung"
        (`buchung_id`), an der das Protokoll-PDF hängt und über die Uhrzeit/Ersteller
        dokumentiert sind; eine evtl. auslösende Buchung (Kategorie-Trigger) wird in
        `ausloesende_buchung_id` referenziert.

        Außerdem Flag `loest_zaehlung_aus` auf `kassen_kategorien`: Buchungen mit so
        markierter Kategorie fordern eine Kassenzählung an. Die Kategorie-Audit-
        Funktionen werden um die neue Spalte ergänzt.

        Soft-Delete-only; History via Trigger.
        """
        with self.cursor() as cur:
            # --- Kategorie-Flag (+ History-Spalte + Audit-Funktionen) ---
            cur.execute(
                "ALTER TABLE kassen_kategorien "
                "ADD COLUMN IF NOT EXISTS loest_zaehlung_aus BOOLEAN NOT NULL DEFAULT false"
            )
            cur.execute(
                "ALTER TABLE kassen_kategorien_history "
                "ADD COLUMN IF NOT EXISTS loest_zaehlung_aus BOOLEAN"
            )
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_kassen_kategorien_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO kassen_kategorien_history (
                        id, version, kasse_id, name, loest_zaehlung_aus,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.kasse_id, NEW.name, NEW.loest_zaehlung_aus,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_kassen_kategorien_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO kassen_kategorien_history (
                            id, version, kasse_id, name, loest_zaehlung_aus,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.kasse_id, NEW.name, NEW.loest_zaehlung_aus,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)

            # --- Zählungen ---
            cur.execute("""
                CREATE TABLE IF NOT EXISTS kassen_zaehlungen (
                  id                     SERIAL PRIMARY KEY,
                  kasse_id               INTEGER NOT NULL REFERENCES kassen(id),
                  buchung_id             INTEGER REFERENCES kassenbuchungen(id),
                  ausloesende_buchung_id INTEGER REFERENCES kassenbuchungen(id),
                  stueckelung            JSONB NOT NULL DEFAULT '{}',
                  ist_cent               INTEGER NOT NULL,
                  soll_cent              INTEGER NOT NULL,
                  differenz_cent         INTEGER NOT NULL,
                  notiz                  TEXT,
                  version                INTEGER NOT NULL DEFAULT 1,
                  created_at             TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  created_by             TEXT NOT NULL,
                  updated_at             TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  updated_by             TEXT NOT NULL,
                  deleted_at             TEXT,
                  deleted_by             TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS kassen_zaehlungen_history (
                  id                     INTEGER NOT NULL,
                  version                INTEGER NOT NULL,
                  kasse_id               INTEGER,
                  buchung_id             INTEGER,
                  ausloesende_buchung_id INTEGER,
                  stueckelung            JSONB,
                  ist_cent               INTEGER,
                  soll_cent              INTEGER,
                  differenz_cent         INTEGER,
                  notiz                  TEXT,
                  created_at             TEXT,
                  created_by             TEXT,
                  updated_at             TEXT,
                  updated_by             TEXT,
                  deleted_at             TEXT,
                  deleted_by             TEXT,
                  PRIMARY KEY (id, version)
                )
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_kassen_zaehlungen_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO kassen_zaehlungen_history (
                        id, version, kasse_id, buchung_id, ausloesende_buchung_id,
                        stueckelung, ist_cent, soll_cent, differenz_cent, notiz,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.kasse_id, NEW.buchung_id, NEW.ausloesende_buchung_id,
                        NEW.stueckelung, NEW.ist_cent, NEW.soll_cent, NEW.differenz_cent, NEW.notiz,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_kassen_zaehlungen_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO kassen_zaehlungen_history (
                            id, version, kasse_id, buchung_id, ausloesende_buchung_id,
                            stueckelung, ist_cent, soll_cent, differenz_cent, notiz,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.kasse_id, NEW.buchung_id, NEW.ausloesende_buchung_id,
                            NEW.stueckelung, NEW.ist_cent, NEW.soll_cent, NEW.differenz_cent, NEW.notiz,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_kassen_zaehlungen_audit_insert
                AFTER INSERT ON kassen_zaehlungen
                FOR EACH ROW EXECUTE FUNCTION fn_kassen_zaehlungen_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_kassen_zaehlungen_audit_update
                AFTER UPDATE ON kassen_zaehlungen
                FOR EACH ROW EXECUTE FUNCTION fn_kassen_zaehlungen_audit_update();
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_kassen_zaehlungen_kasse_id ON kassen_zaehlungen(kasse_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_kassen_zaehlungen_deleted_at ON kassen_zaehlungen(deleted_at)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_kassen_zaehlungen_buchung_id ON kassen_zaehlungen(buchung_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_kassen_zaehlungen_history_id ON kassen_zaehlungen_history(id)")
            cur.execute("UPDATE schema_version SET version = 43 WHERE id = 1")

    def _migrate_v43_to_v44(self) -> None:
        """Audit/History für ticket_teilnehmer (TODO „nicht versionierte Tabellen").

        ticket_teilnehmer war ein reines Join-Table mit Hard-Delete. Umstellung auf das
        Standard-Muster (analog ticket_bereich_berechtigungen): Surrogat-`id` + `version`
        + Soft-Delete + Audit-Trigger. Aktive Teilnahme bleibt eindeutig über einen
        partiellen Unique-Index; nach Soft-Delete ist erneutes Hinzufügen möglich.

        Bestehende Zeilen werden mit created_*/updated_* befüllt (created_by = Username
        zu hinzugefuegt_von) und als v1 in die History übernommen.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE ticket_teilnehmer ADD COLUMN IF NOT EXISTS id SERIAL")
            cur.execute("ALTER TABLE ticket_teilnehmer ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1")
            cur.execute("ALTER TABLE ticket_teilnehmer ADD COLUMN IF NOT EXISTS created_at TEXT")
            cur.execute("ALTER TABLE ticket_teilnehmer ADD COLUMN IF NOT EXISTS created_by TEXT")
            cur.execute("ALTER TABLE ticket_teilnehmer ADD COLUMN IF NOT EXISTS updated_at TEXT")
            cur.execute("ALTER TABLE ticket_teilnehmer ADD COLUMN IF NOT EXISTS updated_by TEXT")
            cur.execute("ALTER TABLE ticket_teilnehmer ADD COLUMN IF NOT EXISTS deleted_at TEXT")
            cur.execute("ALTER TABLE ticket_teilnehmer ADD COLUMN IF NOT EXISTS deleted_by TEXT")
            # Audit-Felder aus den vorhandenen Hinzufügungs-Daten backfillen.
            cur.execute("""
                UPDATE ticket_teilnehmer t
                SET created_at = COALESCE(t.created_at, t.hinzugefuegt_am),
                    updated_at = COALESCE(t.updated_at, t.hinzugefuegt_am),
                    created_by = COALESCE(t.created_by,
                                          (SELECT u.username FROM users u WHERE u.id = t.hinzugefuegt_von),
                                          'SYSTEM'),
                    updated_by = COALESCE(t.updated_by,
                                          (SELECT u.username FROM users u WHERE u.id = t.hinzugefuegt_von),
                                          'SYSTEM')
            """)
            cur.execute("ALTER TABLE ticket_teilnehmer ALTER COLUMN created_at SET NOT NULL")
            cur.execute("ALTER TABLE ticket_teilnehmer ALTER COLUMN updated_at SET NOT NULL")
            cur.execute("ALTER TABLE ticket_teilnehmer ALTER COLUMN created_by SET NOT NULL")
            cur.execute("ALTER TABLE ticket_teilnehmer ALTER COLUMN updated_by SET NOT NULL")
            cur.execute("ALTER TABLE ticket_teilnehmer ALTER COLUMN created_at SET DEFAULT CURRENT_TIMESTAMP")
            cur.execute("ALTER TABLE ticket_teilnehmer ALTER COLUMN updated_at SET DEFAULT CURRENT_TIMESTAMP")
            # PK von (ticket_id, user_id) auf die Surrogat-id umstellen.
            cur.execute("ALTER TABLE ticket_teilnehmer DROP CONSTRAINT IF EXISTS ticket_teilnehmer_pkey")
            cur.execute("ALTER TABLE ticket_teilnehmer ADD PRIMARY KEY (id)")
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uix_ticket_teilnehmer_active
                ON ticket_teilnehmer (ticket_id, user_id) WHERE deleted_at IS NULL
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS ticket_teilnehmer_history (
                  id               INTEGER NOT NULL,
                  version          INTEGER NOT NULL,
                  ticket_id        INTEGER,
                  user_id          INTEGER,
                  hinzugefuegt_von INTEGER,
                  hinzugefuegt_am  TEXT,
                  created_at       TEXT,
                  created_by       TEXT,
                  updated_at       TEXT,
                  updated_by       TEXT,
                  deleted_at       TEXT,
                  deleted_by       TEXT,
                  PRIMARY KEY (id, version)
                )
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_ticket_teilnehmer_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO ticket_teilnehmer_history (
                        id, version, ticket_id, user_id, hinzugefuegt_von, hinzugefuegt_am,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.ticket_id, NEW.user_id, NEW.hinzugefuegt_von, NEW.hinzugefuegt_am,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_ticket_teilnehmer_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO ticket_teilnehmer_history (
                            id, version, ticket_id, user_id, hinzugefuegt_von, hinzugefuegt_am,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.ticket_id, NEW.user_id, NEW.hinzugefuegt_von, NEW.hinzugefuegt_am,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_ticket_teilnehmer_audit_insert
                AFTER INSERT ON ticket_teilnehmer
                FOR EACH ROW EXECUTE FUNCTION fn_ticket_teilnehmer_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_ticket_teilnehmer_audit_update
                AFTER UPDATE ON ticket_teilnehmer
                FOR EACH ROW EXECUTE FUNCTION fn_ticket_teilnehmer_audit_update();
            """)
            # Bestehende Zeilen als v1 in die History übernehmen (Trigger feuern nur auf neue Writes).
            cur.execute("""
                INSERT INTO ticket_teilnehmer_history (
                    id, version, ticket_id, user_id, hinzugefuegt_von, hinzugefuegt_am,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                )
                SELECT id, version, ticket_id, user_id, hinzugefuegt_von, hinzugefuegt_am,
                       created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                FROM ticket_teilnehmer
                ON CONFLICT (id, version) DO NOTHING
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_ticket_teilnehmer_deleted_at ON ticket_teilnehmer(deleted_at)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_ticket_teilnehmer_history_id ON ticket_teilnehmer_history(id)")
            cur.execute("UPDATE schema_version SET version = 44 WHERE id = 1")

    def _migrate_v44_to_v45(self) -> None:
        """Altersbedingung für Aufnahmegebühren (Ticket #42).

        Gebühren erhalten – analog zu beitragsregel – `bedingung_alter_min`/`max`
        (Alter in Jahren am Stichtag). Damit kann bei Neuanlage/Neuzuordnung anhand
        des Geburtsdatums die altersrichtige Aufnahmegebühr vorgeschlagen werden.

        Bestehender Katalog kodiert Erwachsene/Kinder nur im Namen → Best-Effort-
        Backfill: „Kinder"/„Jugend" → bis 17 Jahre, „Erwachsene" → ab 18 Jahre.
        Der Backfill läuft ohne Versions-Bump (kein History-Eintrag).
        """
        with self.cursor() as cur:
            for tbl in ('gebuehr', 'gebuehr_history'):
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS bedingung_alter_min INTEGER")
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS bedingung_alter_max INTEGER")
            # Audit-Trigger neu anlegen, damit die neuen Spalten mitgeschrieben werden.
            # Spaltensatz wie seit v30 (ohne zahler_kasse_id) + die neuen Felder.
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_gebuehr_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO gebuehr_history (
                        id, version, name, abteilung_id, betrag, anlass, gueltig_ab, gueltig_bis,
                        zahler_typ, bedingung_alter_min, bedingung_alter_max,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag, NEW.anlass, NEW.gueltig_ab, NEW.gueltig_bis,
                        NEW.zahler_typ, NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_gebuehr_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO gebuehr_history (
                            id, version, name, abteilung_id, betrag, anlass, gueltig_ab, gueltig_bis,
                            zahler_typ, bedingung_alter_min, bedingung_alter_max,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.name, NEW.abteilung_id, NEW.betrag, NEW.anlass, NEW.gueltig_ab, NEW.gueltig_bis,
                            NEW.zahler_typ, NEW.bedingung_alter_min, NEW.bedingung_alter_max,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            # Best-Effort-Backfill aus dem Namen – ohne Versions-Bump (kein History-Rauschen).
            cur.execute("""
                UPDATE gebuehr SET bedingung_alter_max = 17
                WHERE bedingung_alter_max IS NULL AND bedingung_alter_min IS NULL
                  AND (name ILIKE '%kinder%' OR name ILIKE '%jugend%')
            """)
            cur.execute("""
                UPDATE gebuehr SET bedingung_alter_min = 18
                WHERE bedingung_alter_max IS NULL AND bedingung_alter_min IS NULL
                  AND name ILIKE '%erwachsene%'
            """)
            cur.execute("UPDATE schema_version SET version = 45 WHERE id = 1")

    def _migrate_v45_to_v46(self) -> None:
        """Fibu-Delta-Export der Sollstellungen (Format hmd FBASC).

        - Export-Lauf-Header `fibu_exporte` (+ History, Insert-Audit) analog kassenbuch_exporte.
        - Export-Markierungen an beitrag_sollstellung UND gebuehr_forderung:
          `exportiert_in_export_id` (Forderung exportiert) + `storno_exportiert_in_export_id`
          (Gegenbuchung exportiert) → voll rekonstruierbarer Re-Download je Lauf.
        - Konten-Stammdaten: `gegenkonto`/`steuerschluessel` an beitragsregel + gebuehr,
          zusätzlich `kostenstelle`/`kostentraeger` an gebuehr, `kostenstelle` an abteilung.
        - Globale Konfiguration `fibu_einstellungen` (Single-Row): Debitor-Konto-Basis,
          Default-Gegenkonto/-Steuerschlüssel, Verein-Kostenstelle (12), Kostenträger (1).
        Audit-Trigger-Funktionen werden um die neuen Spalten ergänzt.
        """
        with self.cursor() as cur:
            # --- Export-Lauf-Header -------------------------------------------------
            cur.execute("""
                CREATE TABLE IF NOT EXISTS fibu_exporte (
                  id                  SERIAL PRIMARY KEY,
                  exportiert_am       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  exportiert_von      TEXT NOT NULL,
                  dateiname           TEXT NOT NULL,
                  format              TEXT NOT NULL DEFAULT 'fbasc',
                  anzahl_positionen   INTEGER NOT NULL DEFAULT 0,
                  summe_cent          INTEGER NOT NULL DEFAULT 0,
                  storno_von_export_id INTEGER REFERENCES fibu_exporte(id),
                  version             INTEGER NOT NULL DEFAULT 1,
                  created_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  created_by          TEXT NOT NULL,
                  deleted_at          TEXT,
                  deleted_by          TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS fibu_exporte_history (
                  id                  INTEGER NOT NULL,
                  version             INTEGER NOT NULL,
                  exportiert_am       TEXT,
                  exportiert_von      TEXT,
                  dateiname           TEXT,
                  format              TEXT,
                  anzahl_positionen   INTEGER,
                  summe_cent          INTEGER,
                  storno_von_export_id INTEGER,
                  created_at          TEXT,
                  created_by          TEXT,
                  deleted_at          TEXT,
                  deleted_by          TEXT,
                  PRIMARY KEY (id, version)
                )
            """)
            # Idempotent für bereits angelegte v46-Tabellen (Storno-Verknüpfung des Gegenbuchungs-Laufs).
            cur.execute("ALTER TABLE fibu_exporte ADD COLUMN IF NOT EXISTS storno_von_export_id INTEGER REFERENCES fibu_exporte(id)")
            cur.execute("ALTER TABLE fibu_exporte_history ADD COLUMN IF NOT EXISTS storno_von_export_id INTEGER")
            cur.execute(_FN_FIBU_EXPORTE_AUDIT_INSERT)
            cur.execute(_FN_FIBU_EXPORTE_AUDIT_UPDATE)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_fibu_exporte_audit_insert
                AFTER INSERT ON fibu_exporte
                FOR EACH ROW EXECUTE FUNCTION fn_fibu_exporte_audit_insert();
            """)
            cur.execute("""
                CREATE OR REPLACE TRIGGER trig_fibu_exporte_audit_update
                AFTER UPDATE ON fibu_exporte
                FOR EACH ROW EXECUTE FUNCTION fn_fibu_exporte_audit_update();
            """)

            # --- Globale Konfiguration (Single-Row) --------------------------------
            cur.execute("""
                CREATE TABLE IF NOT EXISTS fibu_einstellungen (
                  id                       INTEGER PRIMARY KEY DEFAULT 1,
                  debitor_konto_basis      INTEGER,
                  default_gegenkonto       TEXT,
                  default_steuerschluessel TEXT,
                  verein_kostenstelle      INTEGER NOT NULL DEFAULT 12,
                  default_kostentraeger    INTEGER NOT NULL DEFAULT 1,
                  version                  INTEGER NOT NULL DEFAULT 1,
                  created_at               TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  created_by               TEXT,
                  updated_at               TEXT,
                  updated_by               TEXT,
                  CHECK (id = 1)
                )
            """)
            cur.execute("INSERT INTO fibu_einstellungen (id, debitor_konto_basis) VALUES (1, 200000) ON CONFLICT (id) DO NOTHING")

            # --- Konten-Spalten an den Stammdaten ----------------------------------
            for tbl in ('abteilung', 'abteilung_history'):
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS kostenstelle INTEGER")
            for tbl in ('beitragsregel', 'beitragsregel_history'):
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS gegenkonto TEXT")
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS steuerschluessel TEXT")
            for tbl in ('gebuehr', 'gebuehr_history'):
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS gegenkonto TEXT")
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS steuerschluessel TEXT")
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS kostenstelle INTEGER")
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS kostentraeger INTEGER")

            # --- Export-Markierungen an den Sollstellungen -------------------------
            for tbl in ('beitrag_sollstellung', 'gebuehr_forderung'):
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS exportiert_in_export_id INTEGER REFERENCES fibu_exporte(id)")
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS storno_exportiert_in_export_id INTEGER REFERENCES fibu_exporte(id)")
                cur.execute(f"ALTER TABLE {tbl}_history ADD COLUMN IF NOT EXISTS exportiert_in_export_id INTEGER")
                cur.execute(f"ALTER TABLE {tbl}_history ADD COLUMN IF NOT EXISTS storno_exportiert_in_export_id INTEGER")

            # --- Audit-Trigger-Funktionen mit den neuen Spalten --------------------
            cur.execute(_FN_ABTEILUNG_AUDIT_INSERT)
            cur.execute(_FN_ABTEILUNG_AUDIT_UPDATE)
            cur.execute(_FN_BEITRAGSREGEL_AUDIT_INSERT)
            cur.execute(_FN_BEITRAGSREGEL_AUDIT_UPDATE)
            cur.execute(_FN_GEBUEHR_AUDIT_INSERT)
            cur.execute(_FN_GEBUEHR_AUDIT_UPDATE)
            cur.execute(_FN_BEITRAG_SOLLSTELLUNG_AUDIT_INSERT)
            cur.execute(_FN_BEITRAG_SOLLSTELLUNG_AUDIT_UPDATE)
            cur.execute(_FN_GEBUEHR_FORDERUNG_AUDIT_INSERT)
            cur.execute(_FN_GEBUEHR_FORDERUNG_AUDIT_UPDATE)

            # --- Indizes -----------------------------------------------------------
            for name, target in [
                ("idx_beitrag_sollstellung_export_id",        "beitrag_sollstellung(exportiert_in_export_id)"),
                ("idx_beitrag_sollstellung_storno_export_id", "beitrag_sollstellung(storno_exportiert_in_export_id)"),
                ("idx_gebuehr_forderung_export_id",           "gebuehr_forderung(exportiert_in_export_id)"),
                ("idx_gebuehr_forderung_storno_export_id",    "gebuehr_forderung(storno_exportiert_in_export_id)"),
                ("idx_fibu_exporte_storno_von_export_id",     "fibu_exporte(storno_von_export_id)"),
                ("idx_fibu_exporte_history_id",               "fibu_exporte_history(id)"),
            ]:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")

            cur.execute("UPDATE schema_version SET version = 46 WHERE id = 1")

    def _migrate_v46_to_v47(self) -> None:
        """Magic-Link-Härtung (Ticket #48): Auth-Tokens nur noch als Hash speichern.

        Bisher lag der Token im Klartext in `auth_tokens.token` (und via Audit-Trigger
        gespiegelt in `auth_tokens_history`) – bei einem DB-Leak sofort missbrauchbar.
        Ab v47:
        - Spalte `token` → `token_hash` (in beiden Tabellen), Inhalt ist der
          SHA-256-Hex-Hash des Tokens.
        - Vorhandene Klartext-Tokens werden in-place gehasht, damit bereits
          verschickte Magic-Links bis zum Ablauf gültig bleiben.
        - Audit-Trigger-Funktionen + Index auf die neue Spalte umgestellt.

        Atomares Single-Use (UPDATE … RETURNING) und das Rate-Limiting sitzen im
        Repository bzw. im Auth-Endpoint und brauchen keine Schema-Änderung.
        """
        import hashlib

        def _sha256(value: str) -> str:
            return hashlib.sha256(value.encode("utf-8")).hexdigest()

        with self.cursor() as cur:
            # 1) Spalte token → token_hash (idempotent: nur wenn 'token' noch existiert).
            #    Tabellennamen stammen aus dieser festen Liste, daher f-String unkritisch.
            for table in ("auth_tokens", "auth_tokens_history"):
                cur.execute(
                    """
                    SELECT 1 FROM information_schema.columns
                    WHERE table_name = %s AND column_name = 'token'
                    """,
                    (table,),
                )
                if cur.fetchone():
                    cur.execute(f"ALTER TABLE {table} RENAME COLUMN token TO token_hash")

            # 2) Audit-Trigger-Funktionen auf token_hash umstellen (vor dem Daten-Update,
            #    damit ein evtl. feuernder Trigger nicht die alte Spalte referenziert).
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_auth_tokens_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO auth_tokens_history (
                        id, version, user_id, token_hash, token_type, expires_at, used_at, created_at
                    ) VALUES (
                        NEW.id, NEW.version, NEW.user_id, NEW.token_hash, NEW.token_type,
                        NEW.expires_at, NEW.used_at, NEW.created_at
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_auth_tokens_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO auth_tokens_history (
                            id, version, user_id, token_hash, token_type, expires_at, used_at, created_at
                        ) VALUES (
                            NEW.id, NEW.version, NEW.user_id, NEW.token_hash, NEW.token_type,
                            NEW.expires_at, NEW.used_at, NEW.created_at
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)

            # 3) Bestehende Klartext-Werte hashen. Hash ist 64 Hex-Zeichen lang,
            #    token_urlsafe(32) nie → length(...) <> 64 erkennt noch ungehashte Zeilen
            #    und macht den Schritt re-run-sicher.
            cur.execute("SELECT id, token_hash FROM auth_tokens WHERE length(token_hash) <> 64")
            for row in cur.fetchall():
                cur.execute(
                    "UPDATE auth_tokens SET token_hash = %s WHERE id = %s",
                    (_sha256(row["token_hash"]), row["id"]),
                )
            cur.execute(
                "SELECT id, version, token_hash FROM auth_tokens_history WHERE length(token_hash) <> 64"
            )
            for row in cur.fetchall():
                cur.execute(
                    "UPDATE auth_tokens_history SET token_hash = %s WHERE id = %s AND version = %s",
                    (_sha256(row["token_hash"]), row["id"], row["version"]),
                )

            # 4) Indizes auf die neue Spalte ausrichten (Namensgleichheit mit Fresh-Schema).
            cur.execute("ALTER INDEX IF EXISTS idx_auth_tokens_token RENAME TO idx_auth_tokens_token_hash")
            cur.execute("ALTER INDEX IF EXISTS auth_tokens_token_key RENAME TO auth_tokens_token_hash_key")

            cur.execute("UPDATE schema_version SET version = 47 WHERE id = 1")

    def _migrate_v47_to_v48(self) -> None:
        """Prune-Konfiguration (Branch feature/prune): pro Entität einstellbare Tunables.

        Legt die Override-Tabelle `prune_einstellungen` an. Sie speichert NUR vom Admin
        gesetzte Abweichungen (Tage / Mindestanzahl / History-Tage) je Entität – nicht
        gesetzte Entitäten nutzen weiterhin die Code-Defaults aus dem PruneService. Damit
        bleibt die Entitäts-/Struktur-Registry alleinige Quelle der Wahrheit; die DB hält
        nur die Stellschrauben. Reines Config-Tabelle ⇒ kein Soft-Delete, keine History.
        """
        with self.cursor() as cur:
            self._create_prune_einstellungen(cur)
            cur.execute("UPDATE schema_version SET version = 48 WHERE id = 1")

    @staticmethod
    def _create_prune_einstellungen(cur) -> None:
        """CREATE der Prune-Override-Tabelle (idempotent, von Fresh-Schema + Migration genutzt).

        Seit v61 folgt auch diese Config-Tabelle dem „History + Soft-Delete"-Prinzip:
        versioniert (`version`), auditiert (`created_*`) und ohne Hart-Löschen
        (`deleted_*`; ein zurückgesetzter Override wird soft-deleted, nicht entfernt).
        Die ALTERs ziehen Bestands-DBs idempotent nach.
        """
        cur.execute("""
            CREATE TABLE IF NOT EXISTS prune_einstellungen (
              entity                 TEXT PRIMARY KEY,
              retention_days         INTEGER NOT NULL,
              keep_min               INTEGER NOT NULL,
              history_retention_days INTEGER NOT NULL,
              version                INTEGER NOT NULL DEFAULT 1,
              created_at             TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by             TEXT,
              updated_at             TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by             TEXT,
              deleted_at             TEXT,
              deleted_by             TEXT
            )
        """)
        for ddl in (
            "ALTER TABLE prune_einstellungen ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE prune_einstellungen ADD COLUMN IF NOT EXISTS created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP",
            "ALTER TABLE prune_einstellungen ADD COLUMN IF NOT EXISTS created_by TEXT",
            "ALTER TABLE prune_einstellungen ADD COLUMN IF NOT EXISTS deleted_at TEXT",
            "ALTER TABLE prune_einstellungen ADD COLUMN IF NOT EXISTS deleted_by TEXT",
        ):
            cur.execute(ddl)

    @staticmethod
    def _create_einstellungen_history(cur) -> None:
        """History-Tabellen der Konfig-Tabellen (idempotent; Fresh-Schema + Migration v61).

        Spiegeln jeweils die Spalten ihrer Basistabelle; PK (id|entity, version). Kein FK
        auf die Basis (reines Audit-Log), analog zu den übrigen *_history-Tabellen. Timestamp-
        Spalten werden – wie überall – am Ende via _normalize_audit_timestamps auf TIMESTAMPTZ
        gezogen."""
        cur.execute("""
            CREATE TABLE IF NOT EXISTS fibu_einstellungen_history (
              id                       INTEGER NOT NULL,
              version                  INTEGER NOT NULL,
              debitor_konto_basis      INTEGER,
              default_gegenkonto       TEXT,
              default_steuerschluessel TEXT,
              verein_kostenstelle      INTEGER,
              default_kostentraeger    INTEGER,
              ul_aufwand_konto         TEXT,
              ul_kreditor_konto_basis  INTEGER,
              kassendifferenz_gegenkonto TEXT,
              rechnung_kreditor_konto  TEXT,
              sepa_glaeubiger_id       TEXT,
              sepa_glaeubiger_name     TEXT,
              sepa_iban                TEXT,
              sepa_bic                 TEXT,
              sepa_vorlauftage         INTEGER,
              created_at               TEXT,
              created_by               TEXT,
              updated_at               TEXT,
              updated_by               TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS beitrag_einstellungen_history (
              id                  INTEGER NOT NULL,
              version             INTEGER NOT NULL,
              quartale_rueckschau INTEGER,
              created_at          TEXT,
              created_by          TEXT,
              updated_at          TEXT,
              updated_by          TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS prune_einstellungen_history (
              entity                 TEXT NOT NULL,
              version                INTEGER NOT NULL,
              retention_days         INTEGER,
              keep_min               INTEGER,
              history_retention_days INTEGER,
              created_at             TEXT,
              created_by             TEXT,
              updated_at             TEXT,
              updated_by             TEXT,
              deleted_at             TEXT,
              deleted_by             TEXT,
              PRIMARY KEY (entity, version)
            )
        """)

    def _migrate_v48_to_v49(self) -> None:
        """Prune Phase 1: fehlende deleted_at-Indizes für die Kandidaten-Scans (Performance)."""
        with self.cursor() as cur:
            self._create_prune_indexes(cur)
            cur.execute("UPDATE schema_version SET version = 49 WHERE id = 1")

    @staticmethod
    def _create_prune_indexes(cur) -> None:
        """deleted_at-Indizes für Prune-Bereiche, die noch keinen haben (idempotent)."""
        for table in ("mitglied", "mitglied_abteilung", "mitglied_funktion"):
            cur.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{table}_deleted_at ON {table}(deleted_at)"
            )

    def _migrate_v49_to_v50(self) -> None:
        """Beitragsabrechnung: einstellbare Quartals-Rückschau (Aufhol-Abrechnung).

        Legt die globale Single-Row-Konfig `beitrag_einstellungen` an. `quartale_rueckschau`
        steuert, wie viele Quartale VOR dem aktuellen eine Abrechnung mitnimmt (Default 1 =
        Vorquartal als Sicherheitsnetz). Die harte Untergrenze 2026-04-01 lebt als Code-
        Konstante im BeitragsService und ist hier bewusst nicht abgebildet.
        """
        with self.cursor() as cur:
            self._create_beitrag_einstellungen(cur)
            cur.execute("UPDATE schema_version SET version = 50 WHERE id = 1")

    @staticmethod
    def _create_beitrag_einstellungen(cur) -> None:
        """CREATE der Beitrags-Konfig (Single-Row, idempotent; Fresh-Schema + Migration)."""
        cur.execute("""
            CREATE TABLE IF NOT EXISTS beitrag_einstellungen (
              id                  INTEGER PRIMARY KEY DEFAULT 1,
              quartale_rueckschau INTEGER NOT NULL DEFAULT 1,
              version             INTEGER NOT NULL DEFAULT 1,
              created_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by          TEXT,
              updated_at          TEXT,
              updated_by          TEXT,
              CHECK (id = 1),
              CHECK (quartale_rueckschau >= 0)
            )
        """)
        cur.execute(
            "INSERT INTO beitrag_einstellungen (id) VALUES (1) ON CONFLICT (id) DO NOTHING"
        )

    def _migrate_v50_to_v51(self) -> None:
        """Zeitstempel-Stringenz: Audit-/Aktivitäts-Instants tabellenweit auf TIMESTAMPTZ.

        Bisher lagen created_at/updated_at/deleted_at (sowie exportiert_am, hochgeladen_am,
        hinzugefuegt_am, last_login, last_seen) je nach Tabelle als TEXT (timestamptz::text
        mit '+00') oder als naives TIMESTAMP vor. Dadurch trug der serialisierte Wert mal
        einen Offset, mal nicht – im Frontend führte das zu UTC-/GMT-Anzeige. Die Konvertierung
        auf TIMESTAMPTZ liefert über psycopg überall ein aware datetime mit Offset.

        Bewusst NICHT angefasst: reine Datumsfelder sowie die Auth-Token-/Session-Spalten
        (expires_at, used_at, revoked_at, last_seen_at), die im SQL bereits per
        ::timestamptz-Cast arbeiten und nicht angezeigt werden.
        """
        with self.cursor() as cur:
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 51 WHERE id = 1")

    def _migrate_v51_to_v52(self) -> None:
        """Fibu-Export-Storno-Spalte `fibu_exporte.storno_von_export_id` nachziehen.

        Die Spalte (Gegenbuchungs-Lauf → Original) wurde nachträglich in die v46-Migration
        aufgenommen. Datenbanken, die v46 schon vor dieser Ergänzung durchlaufen hatten,
        besitzen sie nicht – das Repository (SELECT … storno_von_export_id …) lief daher
        auf »UndefinedColumn«. Frisch erstellte Schemas haben die Spalte bereits, hier wird
        sie idempotent für Bestands-DBs nachgezogen: Spalte (Tabelle + History), Index und
        die beiden Audit-Trigger-Funktionen, die die Spalte mitschreiben.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE fibu_exporte ADD COLUMN IF NOT EXISTS "
                        "storno_von_export_id INTEGER REFERENCES fibu_exporte(id)")
            cur.execute("ALTER TABLE fibu_exporte_history ADD COLUMN IF NOT EXISTS "
                        "storno_von_export_id INTEGER")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_fibu_exporte_storno_von_export_id "
                        "ON fibu_exporte(storno_von_export_id)")
            cur.execute(_FN_FIBU_EXPORTE_AUDIT_INSERT)
            cur.execute(_FN_FIBU_EXPORTE_AUDIT_UPDATE)
            cur.execute("UPDATE schema_version SET version = 52 WHERE id = 1")

    def _migrate_v52_to_v53(self) -> None:
        """Übungsleiter-Stundenerfassung: ul_abrechnung/ul_stunde/ul_satz (+History,
        Audit-Trigger, Indizes) sowie Standard-Berechtigungen je Funktion.

        Idempotent (CREATE TABLE/INDEX IF NOT EXISTS, ON CONFLICT). Fresh-Schema und
        Migration teilen sich DDL/Trigger/Index-Definitionen (Modul-Konstanten), damit
        beide Pfade garantiert identische Schemata erzeugen.
        """
        with self.cursor() as cur:
            cur.execute(_DDL_UL_TABLES)
            # Audit-Trigger-Funktionen + Trigger
            for fn_sql in (
                _FN_UL_ABRECHNUNG_AUDIT_INSERT, _FN_UL_ABRECHNUNG_AUDIT_UPDATE,
                _FN_UL_STUNDE_AUDIT_INSERT, _FN_UL_STUNDE_AUDIT_UPDATE,
                _FN_UL_SATZ_AUDIT_INSERT, _FN_UL_SATZ_AUDIT_UPDATE,
            ):
                cur.execute(fn_sql)
            for name, event, table, fn in _UL_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _UL_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            # Standard-Berechtigungen an die Funktionen 'uebungsleiter'/'abteilungsleiter' hängen
            for fkey, perm in _UL_FUNKTION_PERMISSIONS:
                cur.execute(
                    """
                    INSERT INTO funktion_permission (funktion_id, permission, created_by, updated_by)
                    SELECT f.id, %s, 'SYSTEM', 'SYSTEM' FROM funktion f
                    WHERE f.key=%s AND f.deleted_at IS NULL
                    ON CONFLICT (funktion_id, permission) DO NOTHING
                    """,
                    (perm, fkey),
                )
            # eingereicht_am/bestaetigt_am als TIMESTAMPTZ (gleiche Routine wie Fresh-Schema)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 53 WHERE id = 1")

    def _migrate_v53_to_v54(self) -> None:
        """Mitglied-Stammdaten für den ÜL-Stundennachweis: trainerlizenz_nr, qualifikation.

        Spalten (Tabelle + History) idempotent nachziehen und die Mitglied-Audit-Trigger
        auf die neuen Spalten erweitern (geteilte Modul-Konstanten, identisch zum Fresh-Schema).
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE mitglied ADD COLUMN IF NOT EXISTS trainerlizenz_nr TEXT")
            cur.execute("ALTER TABLE mitglied ADD COLUMN IF NOT EXISTS qualifikation TEXT")
            cur.execute("ALTER TABLE mitglied_history ADD COLUMN IF NOT EXISTS trainerlizenz_nr TEXT")
            cur.execute("ALTER TABLE mitglied_history ADD COLUMN IF NOT EXISTS qualifikation TEXT")
            cur.execute(_FN_MITGLIED_AUDIT_INSERT)
            cur.execute(_FN_MITGLIED_AUDIT_UPDATE)
            cur.execute("UPDATE schema_version SET version = 54 WHERE id = 1")

    def _migrate_v54_to_v55(self) -> None:
        """ÜL-Lizenz mit Gültigkeitsdatum: mitglied.trainerlizenz_gueltig_bis.

        Aus diesem Datum wird beim Anlegen einer Abrechnung die Lizenz-Klassifikation
        (mit/ohne Lizenz) abgeleitet, statt sie im Dialog abzufragen. Spalte (Tabelle +
        History) idempotent nachziehen und die Mitglied-Audit-Trigger auf die neue
        Spalte erweitern (geteilte Modul-Konstanten, identisch zum Fresh-Schema)."""
        with self.cursor() as cur:
            cur.execute("ALTER TABLE mitglied ADD COLUMN IF NOT EXISTS trainerlizenz_gueltig_bis TEXT")
            cur.execute("ALTER TABLE mitglied_history ADD COLUMN IF NOT EXISTS trainerlizenz_gueltig_bis TEXT")
            cur.execute(_FN_MITGLIED_AUDIT_INSERT)
            cur.execute(_FN_MITGLIED_AUDIT_UPDATE)
            cur.execute("UPDATE schema_version SET version = 55 WHERE id = 1")

    def _migrate_v55_to_v56(self) -> None:
        """ÜL-Honorar im Fibu-Export (Kreditor je ÜL): Konten an fibu_einstellungen.

        Zwei einstellbare Konten zur globalen Fibu-Konfiguration nachziehen:
        `ul_aufwand_konto` (Soll-Sachkonto ÜL-Honorar = Gegenkonto) und
        `ul_kreditor_konto_basis` (Kreditor-Konto = Basis + Mitgliedsnummer). Die
        Kostenstelle stammt aus der Abteilung – dafür ist keine neue Spalte nötig.
        fibu_einstellungen ist eine Single-Row-Konfig ohne History/Trigger; die Spalten
        idempotent nachziehen (identisch zum Fresh-Schema)."""
        with self.cursor() as cur:
            cur.execute("ALTER TABLE fibu_einstellungen ADD COLUMN IF NOT EXISTS ul_aufwand_konto TEXT")
            cur.execute("ALTER TABLE fibu_einstellungen ADD COLUMN IF NOT EXISTS ul_kreditor_konto_basis INTEGER")
            cur.execute("UPDATE schema_version SET version = 56 WHERE id = 1")

    def _migrate_v56_to_v57(self) -> None:
        """Zutrittskontrolle/Schließsystem (TT-Lock): ttlock_konto, tuer_schloss,
        schluessel_chip, tuer_berechtigung (+History, Audit-Trigger) sowie das
        append-only tuer_zutritt_log; plus die drei schliessanlage.*-Permissions an
        bestehende Admin-User.

        Idempotent (CREATE TABLE/INDEX IF NOT EXISTS, ON CONFLICT). Fresh-Schema und
        Migration teilen DDL/Trigger/Index-Konstanten (Modul-Konstanten), damit beide
        Pfade identische Schemata erzeugen.
        """
        with self.cursor() as cur:
            cur.execute(_DDL_ZUTRITT_TABLES)
            for fn_sql in (
                _FN_TUER_SCHLOSS_AUDIT_INSERT, _FN_TUER_SCHLOSS_AUDIT_UPDATE,
                _FN_SCHLUESSEL_CHIP_AUDIT_INSERT, _FN_SCHLUESSEL_CHIP_AUDIT_UPDATE,
                _FN_TUER_BERECHTIGUNG_AUDIT_INSERT, _FN_TUER_BERECHTIGUNG_AUDIT_UPDATE,
            ):
                cur.execute(fn_sql)
            for name, event, table, fn in _ZUTRITT_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _ZUTRITT_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _ZUTRITT_UNIQUE_INDEXES:
                cur.execute(sql)
            # Neue Permissions an Bestands-Admins hängen (Frisch-Schema seedet sie separat).
            for perm in _ZUTRITT_PERMISSIONS:
                cur.execute(
                    """
                    INSERT INTO user_permissions (user_id, permission, created_by, updated_by)
                    SELECT id, %s, 'SYSTEM', 'SYSTEM' FROM users
                    WHERE role='admin' AND deleted_at IS NULL
                    ON CONFLICT DO NOTHING
                    """,
                    (perm,),
                )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 57 WHERE id = 1")

    def _migrate_v57_to_v58(self) -> None:
        """Kurzzeitige App-Betätigungs-Berechtigung: tuer_app_berechtigung (+History,
        Audit-Trigger, Indizes). Befristetes App-Öffnen je User+Schloss ohne Chip.

        Idempotent; geteilte DDL/Trigger/Index-Konstanten mit dem Fresh-Schema.
        """
        with self.cursor() as cur:
            cur.execute(_DDL_TUER_APP_BERECHTIGUNG)
            cur.execute(_FN_TUER_APP_BERECHTIGUNG_AUDIT_INSERT)
            cur.execute(_FN_TUER_APP_BERECHTIGUNG_AUDIT_UPDATE)
            for name, event, table, fn in _TUER_APP_BERECHTIGUNG_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _TUER_APP_BERECHTIGUNG_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            # schliessanlage.oeffnen kam mit dem Fernöffnen (v58-Ära) dazu und stand bisher
            # nur im Fresh-Seed → Bestands-Admins beim Upgrade nachziehen (Fresh==Upgrade).
            cur.execute(
                """
                INSERT INTO user_permissions (user_id, permission, created_by, updated_by)
                SELECT id, 'schliessanlage.oeffnen', 'SYSTEM', 'SYSTEM' FROM users
                WHERE role='admin' AND deleted_at IS NULL
                ON CONFLICT DO NOTHING
                """
            )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 58 WHERE id = 1")

    def _migrate_v58_to_v59(self) -> None:
        """Read-only Credential-Mirror je Schloss (tuer_credential): Fingerprints,
        Passcodes, App-/eKeys und IC-Karten aus der TTLock-Cloud spiegeln. Reiner Mirror
        (kein History/Audit/Soft-Delete) – macht Credential-Typen sichtbar, die NICHT über
        unsere App liefen (Fingerprints/Funk-Keys = bisheriger blinder Fleck).

        Idempotent; geteilte DDL (inkl. Indizes) mit dem Fresh-Schema.
        """
        with self.cursor() as cur:
            cur.execute(_DDL_TUER_CREDENTIAL)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 59 WHERE id = 1")

    def _migrate_v59_to_v60(self) -> None:
        """ÜL-Lizenz koppeln + festschreiben (#63):
        - mitglied.trainerlizenz_gueltig_von (Lizenz-Startdatum) → mit/ohne Lizenz wird
          aus dem Fenster [gueltig_von, gueltig_bis] abgeleitet statt nur aus gueltig_bis.
        - ul_abrechnung.trainerlizenz_nr + qualifikation als Snapshot beim Einreichen,
          damit ein eingereichter/exportierter Beleg nicht rückwirkend von späteren
          Stammdatenänderungen abhängt (analog verguetung_pro_stunde).

        Spalten (Tabelle + History) idempotent nachziehen und BEIDE Audit-Trigger auf die
        neuen Spalten erweitern (geteilte Modul-Konstanten, identisch zum Fresh-Schema).
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE mitglied ADD COLUMN IF NOT EXISTS trainerlizenz_gueltig_von TEXT")
            cur.execute("ALTER TABLE mitglied_history ADD COLUMN IF NOT EXISTS trainerlizenz_gueltig_von TEXT")
            cur.execute(_FN_MITGLIED_AUDIT_INSERT)
            cur.execute(_FN_MITGLIED_AUDIT_UPDATE)
            cur.execute("ALTER TABLE ul_abrechnung ADD COLUMN IF NOT EXISTS trainerlizenz_nr TEXT")
            cur.execute("ALTER TABLE ul_abrechnung ADD COLUMN IF NOT EXISTS qualifikation TEXT")
            cur.execute("ALTER TABLE ul_abrechnung_history ADD COLUMN IF NOT EXISTS trainerlizenz_nr TEXT")
            cur.execute("ALTER TABLE ul_abrechnung_history ADD COLUMN IF NOT EXISTS qualifikation TEXT")
            cur.execute(_FN_UL_ABRECHNUNG_AUDIT_INSERT)
            cur.execute(_FN_UL_ABRECHNUNG_AUDIT_UPDATE)
            cur.execute("UPDATE schema_version SET version = 60 WHERE id = 1")

    def _migrate_v60_to_v61(self) -> None:
        """„History + Smart-Delete" auf die Konfig-Tabellen ausweiten; fehlende Export-UPDATE-
        Trigger nachziehen; Alembic-Altlast droppen.

        Bislang waren die Config-Tabellen bewusst vom Prinzip ausgenommen. Diese Migration
        holt das nach:
          * fibu_/beitrag_einstellungen (Single-Row, id=1): versions-gategetriggerte History.
          * prune_einstellungen: um version/created_*/deleted_* erweitert – ein zurückgesetzter
            Override wird ab jetzt soft-deleted statt hart gelöscht (Repo-Anpassung) – + History.
        Zusätzlich zwei fehlende Audit-UPDATE-Trigger auf den Export-Headern: fibu_exporte
        (auf migrierten DBs nie angelegt, weil nachträglich in den v46-Block editiert) und
        kassenbuch_exporte (fehlte generell). Ohne sie lief der Un-Export/das Umbenennen nicht
        in die *_history. schema_version (kein Audit nötig) bleibt außen vor; die leere
        Alembic-Tabelle wird entfernt.
        """
        with self.cursor() as cur:
            # 1) prune_einstellungen um Versions-/Audit-/Soft-Delete-Spalten erweitern (idempotent)
            #    und alle drei Konfig-History-Tabellen anlegen.
            self._create_prune_einstellungen(cur)
            self._create_einstellungen_history(cur)

            # 2) Audit-Funktionen (CREATE OR REPLACE – idempotent)
            cur.execute(_FN_FIBU_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_FIBU_EINSTELLUNGEN_AUDIT_UPDATE)
            cur.execute(_FN_BEITRAG_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_BEITRAG_EINSTELLUNGEN_AUDIT_UPDATE)
            cur.execute(_FN_PRUNE_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_PRUNE_EINSTELLUNGEN_AUDIT_UPDATE)
            cur.execute(_FN_KASSENBUCH_EXPORTE_AUDIT_UPDATE)

            # 3) Trigger anlegen bzw. nachziehen (CREATE OR REPLACE greift auch auf Bestands-DBs)
            for name, event, table, fn in (
                ('trig_fibu_einstellungen_audit_insert',    'INSERT', 'fibu_einstellungen',    'fn_fibu_einstellungen_audit_insert'),
                ('trig_fibu_einstellungen_audit_update',    'UPDATE', 'fibu_einstellungen',    'fn_fibu_einstellungen_audit_update'),
                ('trig_beitrag_einstellungen_audit_insert', 'INSERT', 'beitrag_einstellungen', 'fn_beitrag_einstellungen_audit_insert'),
                ('trig_beitrag_einstellungen_audit_update', 'UPDATE', 'beitrag_einstellungen', 'fn_beitrag_einstellungen_audit_update'),
                ('trig_prune_einstellungen_audit_insert',   'INSERT', 'prune_einstellungen',   'fn_prune_einstellungen_audit_insert'),
                ('trig_prune_einstellungen_audit_update',   'UPDATE', 'prune_einstellungen',   'fn_prune_einstellungen_audit_update'),
                ('trig_fibu_exporte_audit_update',          'UPDATE', 'fibu_exporte',          'fn_fibu_exporte_audit_update'),
                ('trig_kassenbuch_exporte_audit_update',    'UPDATE', 'kassenbuch_exporte',    'fn_kassenbuch_exporte_audit_update'),
            ):
                cur.execute(f"""
                    CREATE OR REPLACE TRIGGER {name}
                    AFTER {event} ON {table}
                    FOR EACH ROW EXECUTE FUNCTION {fn}();
                """)

            # 4) Altlast: leere Alembic-Tabelle entfernen (Laufzeit-Migrationen laufen über database.py)
            cur.execute("DROP TABLE IF EXISTS alembic_version")

            # 5) Neue Timestamp-Spalten (prune_einstellungen.created_at/deleted_at + *_history)
            #    einheitlich auf TIMESTAMPTZ ziehen – dieselbe Routine wie im Fresh-Schema.
            self._normalize_audit_timestamps(cur)

            cur.execute("UPDATE schema_version SET version = 61 WHERE id = 1")

    def _migrate_v61_to_v62(self) -> None:
        """FBASC-Kassenexport: Konten-Felder + Export-Format nachziehen.

        Der Kassenexport wird von generischem CSV auf das hmd-FBASC-Format umgestellt.
        Dafür brauchen die Buchungszeilen ein Konto (Kassen-Sachkonto) und ein Gegenkonto
        (je Kategorie):
          * kassen.sachkonto            – Feld 00 der FBASC-Zeile (Sachkonto der Barkasse).
          * kassen_kategorien.gegenkonto – Feld 01 (Erlös-/Aufwands-Sachkonto je Kategorie).
          * kassenbuch_exporte.format    – 'csv' (Altbestand) | 'fbasc' (neu). Alle bereits
            vorhandenen Exporte waren CSV und werden entsprechend markiert.
        Die Audit-Trigger dieser drei Tabellen werden per CREATE OR REPLACE auf die neuen
        Spalten gezogen (die Funktionsrümpfe stehen identisch im Fresh-Schema).
        """
        with self.cursor() as cur:
            # 1) Neue Spalten (idempotent).
            cur.execute("ALTER TABLE kassen ADD COLUMN IF NOT EXISTS sachkonto TEXT")
            cur.execute("ALTER TABLE kassen_history ADD COLUMN IF NOT EXISTS sachkonto TEXT")
            cur.execute("ALTER TABLE kassen_kategorien ADD COLUMN IF NOT EXISTS gegenkonto TEXT")
            cur.execute("ALTER TABLE kassen_kategorien_history ADD COLUMN IF NOT EXISTS gegenkonto TEXT")
            cur.execute("ALTER TABLE kassenbuch_exporte ADD COLUMN IF NOT EXISTS format TEXT NOT NULL DEFAULT 'fbasc'")
            cur.execute("ALTER TABLE kassenbuch_exporte_history ADD COLUMN IF NOT EXISTS format TEXT")
            # Alle bestehenden Exporte waren CSV (FBASC gab es vorher nicht) → korrekt kennzeichnen.
            cur.execute("UPDATE kassenbuch_exporte SET format = 'csv'")

            # 2) Audit-Funktionen auf die neuen Spalten ziehen (CREATE OR REPLACE, idempotent).
            #    kassen + kassenbuch_exporte-INSERT über die geteilten Konstanten (byte-identisch
            #    zum Frischaufbau); kassen_kategorien hier noch gegenkonto-only (v64 zieht kostentraeger nach).
            cur.execute(_FN_KASSEN_AUDIT_INSERT)
            cur.execute(_FN_KASSEN_AUDIT_UPDATE)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_kassen_kategorien_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO kassen_kategorien_history (
                        id, version, kasse_id, name, loest_zaehlung_aus, gegenkonto,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.kasse_id, NEW.name, NEW.loest_zaehlung_aus, NEW.gegenkonto,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                    RETURN NEW;
                END; $$;
            """)
            cur.execute("""
                CREATE OR REPLACE FUNCTION fn_kassen_kategorien_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.version != OLD.version THEN
                        INSERT INTO kassen_kategorien_history (
                            id, version, kasse_id, name, loest_zaehlung_aus, gegenkonto,
                            created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                        ) VALUES (
                            NEW.id, NEW.version, NEW.kasse_id, NEW.name, NEW.loest_zaehlung_aus, NEW.gegenkonto,
                            NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                        );
                    END IF;
                    RETURN NEW;
                END; $$;
            """)
            cur.execute(_FN_KASSENBUCH_EXPORTE_AUDIT_INSERT)
            cur.execute(_FN_KASSENBUCH_EXPORTE_AUDIT_UPDATE)

            cur.execute("UPDATE schema_version SET version = 62 WHERE id = 1")

    def _migrate_v62_to_v63(self) -> None:
        """Gegenkonto für die System-Kategorie „Kassendifferenz" konfigurierbar machen.

        Die Differenzbuchung einer Kassenzählung trägt die System-Kategorie
        „Kassendifferenz", die es nicht in der Kategorie-Verwaltung gibt – ihr Gegenkonto
        (FBASC Feld 01) wird daher global in den Fibu-Einstellungen gepflegt.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE fibu_einstellungen ADD COLUMN IF NOT EXISTS kassendifferenz_gegenkonto TEXT")
            cur.execute("ALTER TABLE fibu_einstellungen_history ADD COLUMN IF NOT EXISTS kassendifferenz_gegenkonto TEXT")
            # Audit-Funktionen auf die neue Spalte ziehen (CREATE OR REPLACE, idempotent).
            cur.execute(_FN_FIBU_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_FIBU_EINSTELLUNGEN_AUDIT_UPDATE)
            cur.execute("UPDATE schema_version SET version = 63 WHERE id = 1")

    def _migrate_v63_to_v64(self) -> None:
        """Kostenträger (FBASC Feld 08) je Buchungskategorie konfigurierbar machen.

        Der globale Default-Kostenträger passt nicht überall; jede Kassen-Kategorie kann
        nun einen eigenen Kostenträger hinterlegen (NULL = Default aus den Fibu-Einstellungen).
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE kassen_kategorien ADD COLUMN IF NOT EXISTS kostentraeger INTEGER")
            cur.execute("ALTER TABLE kassen_kategorien_history ADD COLUMN IF NOT EXISTS kostentraeger INTEGER")
            # Trigger auf die neue Spalte ziehen – geteilte Konstante = byte-identisch zum Frischaufbau.
            cur.execute(_FN_KASSEN_KATEGORIEN_AUDIT_INSERT)
            cur.execute(_FN_KASSEN_KATEGORIEN_AUDIT_UPDATE)
            cur.execute("UPDATE schema_version SET version = 64 WHERE id = 1")

    def _migrate_v64_to_v65(self) -> None:
        """Konnektivitäts-Log je Schloss (#82): seit wann ist ein Schloss offline?

        Bislang wurde nur der aktuelle `gateway_online`-Bool gespiegelt – ohne Zeitpunkt,
        wann er zuletzt wechselte. Neue append-only Tabelle `tuer_schloss_status_log` hält
        jeden online↔offline-Wechsel mit Zeitstempel fest; „seit wann" = jüngster Eintrag.

        Best-effort-Backfill aus `tuer_schloss_history`: dort ist `gateway_online` je Version
        gesnapshottet, also lassen sich die bisherigen Wechsel (inkl. der ersten Version als
        Startpunkt) rekonstruieren – so ist der aktuelle Offline-Zeitraum sofort bekannt.
        DDL geteilt mit dem Frischaufbau (_DDL_TUER_SCHLOSS_STATUS_LOG). Idempotent.
        """
        with self.cursor() as cur:
            cur.execute(_DDL_TUER_SCHLOSS_STATUS_LOG)
            # Nur backfillen, wenn noch leer (Migration bei Bedarf gefahrlos wiederholbar).
            cur.execute("SELECT NOT EXISTS (SELECT 1 FROM tuer_schloss_status_log) AS leer")
            if cur.fetchone()["leer"]:
                cur.execute(
                    """
                    INSERT INTO tuer_schloss_status_log (schloss_id, online, geaendert_am)
                    SELECT schloss_id, gateway_online, ts
                    FROM (
                        SELECT id AS schloss_id, version, gateway_online,
                               COALESCE(updated_at, created_at) AS ts,
                               LAG(gateway_online) OVER (PARTITION BY id ORDER BY version) AS prev,
                               ROW_NUMBER()        OVER (PARTITION BY id ORDER BY version) AS rn
                        FROM tuer_schloss_history
                    ) h
                    WHERE ts IS NOT NULL
                      AND (rn = 1 OR gateway_online IS DISTINCT FROM prev)
                    ORDER BY schloss_id, ts
                    """
                )
            cur.execute("UPDATE schema_version SET version = 65 WHERE id = 1")

    def _migrate_v65_to_v66(self) -> None:
        """Passwort-Tresor (#85): verschlüsselte Zugangsdaten in benannten Tresoren.

        Neue Tabellen tresor / tresor_freigabe / tresor_eintrag (+ *_history, Audit-Trigger)
        sowie das append-only tresor_zugriff_log. Zugriff wird je Tresor über tresor_freigabe
        geregelt (Freigabe an User/Abteilung/Funktion, read|write) – NICHT über globale Rechte;
        nur das Verwalten (Tresore anlegen/löschen, Freigaben) hängt am neuen globalen Recht
        `tresor.verwalten`, das Bestands-Admins hier nachgezogen bekommen (Fresh == Upgrade).

        Idempotent; geteilte DDL/Trigger/Index-Konstanten mit dem Fresh-Schema. Zum Schluss
        `_normalize_audit_timestamps`, damit die neuen TEXT-Zeitstempel – wie im Frischaufbau –
        auf TIMESTAMPTZ gezogen werden (identische Spaltentypen fresh == migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_TRESOR)
            cur.execute(_FN_TRESOR_AUDIT_INSERT)
            cur.execute(_FN_TRESOR_AUDIT_UPDATE)
            cur.execute(_FN_TRESOR_FREIGABE_AUDIT_INSERT)
            cur.execute(_FN_TRESOR_FREIGABE_AUDIT_UPDATE)
            cur.execute(_FN_TRESOR_EINTRAG_AUDIT_INSERT)
            cur.execute(_FN_TRESOR_EINTRAG_AUDIT_UPDATE)
            for name, event, table, fn in _TRESOR_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _TRESOR_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _TRESOR_UNIQUE_INDEXES:
                cur.execute(sql)
            cur.execute(
                """
                INSERT INTO user_permissions (user_id, permission, created_by, updated_by)
                SELECT id, 'tresor.verwalten', 'SYSTEM', 'SYSTEM' FROM users
                WHERE role='admin' AND deleted_at IS NULL
                ON CONFLICT DO NOTHING
                """
            )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 66 WHERE id = 1")

    def _migrate_v66_to_v67(self) -> None:
        """Web-Push-Subscriptions (#96): push_subscriptions als zusätzlicher
        Benachrichtigungskanal.

        Neue Tabelle push_subscriptions (+ _history, Audit-Trigger), analog
        user_sessions geräte-gebunden mit Soft-Revoke (revoked_at/by). Kein neues
        globales Recht – jeder Nutzer verwaltet nur seine eigenen Geräte über die
        Push-Endpunkte. Idempotent; geteilte DDL/Trigger/Index-Konstanten mit dem
        Fresh-Schema. Zum Schluss _normalize_audit_timestamps (Typen fresh == migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_PUSH_SUBSCRIPTIONS)
            cur.execute(_FN_PUSH_SUBSCRIPTIONS_AUDIT_INSERT)
            cur.execute(_FN_PUSH_SUBSCRIPTIONS_AUDIT_UPDATE)
            for name, event, table, fn in _PUSH_SUBSCRIPTIONS_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _PUSH_SUBSCRIPTIONS_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 67 WHERE id = 1")

    def _migrate_v67_to_v68(self) -> None:
        """Mannschafts-Termine (#95, Spielbetrieb Etappe 1).

        Neue Tabelle termine (+ _history, Audit-Trigger): Training/Spiel/Sonstiges
        je Mannschaft. Zugriff über die Kader-ACL (mitglied_mannschaft) – trainer/
        betreuer/uebungsleiter verwalten, aktive Kader-Mitglieder lesen; nur das
        übergreifende Verwalten hängt am neuen globalen Recht `termine.verwalten`,
        das Bestands-Admins hier nachgezogen bekommen (Fresh == Upgrade).

        Idempotent; geteilte DDL/Trigger/Index-Konstanten mit dem Fresh-Schema.
        Zum Schluss _normalize_audit_timestamps (Typen fresh == migriert);
        beginn/ende bleiben bewusst TEXT (Wandzeit, keine Audit-Instants).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_TERMINE)
            cur.execute(_FN_TERMINE_AUDIT_INSERT)
            cur.execute(_FN_TERMINE_AUDIT_UPDATE)
            for name, event, table, fn in _TERMINE_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _TERMINE_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _TERMINE_UNIQUE_INDEXES:
                cur.execute(sql)
            cur.execute(
                """
                INSERT INTO user_permissions (user_id, permission, created_by, updated_by)
                SELECT id, 'termine.verwalten', 'SYSTEM', 'SYSTEM' FROM users
                WHERE role='admin' AND deleted_at IS NULL
                ON CONFLICT DO NOTHING
                """
            )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 68 WHERE id = 1")

    def _migrate_v68_to_v69(self) -> None:
        """Termin-Zusagen (RSVP, #95 Etappe 2).

        Neue Tabelle termin_zusage (+ _history, Audit-Trigger): je Termin eine
        aktive Antwort ('zu'/'vielleicht'/'ab') pro Kader-Mitglied. Zugriff über
        dieselbe Kader-ACL wie die Termine – KEIN neues globales Recht. Aktive
        Eindeutigkeit via partiellem Unique-Index (Muster wie ticket_teilnehmer).

        Idempotent; geteilte DDL/Trigger/Index-Konstanten mit dem Fresh-Schema.
        Zum Schluss _normalize_audit_timestamps (Typen fresh == migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_TERMIN_ZUSAGE)
            cur.execute(_FN_TERMIN_ZUSAGE_AUDIT_INSERT)
            cur.execute(_FN_TERMIN_ZUSAGE_AUDIT_UPDATE)
            for name, event, table, fn in _TERMIN_ZUSAGE_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _TERMIN_ZUSAGE_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _TERMIN_ZUSAGE_UNIQUE_INDEXES:
                cur.execute(sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 69 WHERE id = 1")

    def _migrate_v69_to_v70(self) -> None:
        """Terminserien (#95): wöchentliche Vorlage, rollierend materialisiert.

        Neue Tabelle termin_serie (+ _history, Audit-Trigger): je Mannschaft eine
        wöchentliche Vorlage (Anker start_datum = Wochentag, optionales ende_datum,
        Wasserzeichen materialisiert_bis für den rollierenden Generator). Der seit
        v68 lose vorbereitete termine.serie_id bekommt jetzt den FK (+ Index).

        Idempotent; geteilte DDL/Trigger/Index/FK-Konstanten mit dem Fresh-Schema.
        Zum Schluss _normalize_audit_timestamps (Typen fresh == migriert);
        start_datum/ende_datum/materialisiert_bis/beginn_zeit bleiben bewusst TEXT
        (Wandzeit/Datum, keine Audit-Instants).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_TERMIN_SERIE)
            cur.execute(_FN_TERMIN_SERIE_AUDIT_INSERT)
            cur.execute(_FN_TERMIN_SERIE_AUDIT_UPDATE)
            for name, event, table, fn in _TERMIN_SERIE_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _TERMIN_SERIE_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _TERMIN_SERIE_FK:
                cur.execute(sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 70 WHERE id = 1")

    def _migrate_v70_to_v71(self) -> None:
        """Kader-Rolle 'trainer' entfällt (#103): Trainer und Übungsleiter sind
        im Verein dasselbe – 'uebungsleiter' reicht.

        Reine Daten-Migration (kein DDL – rolle ist ein freies TEXT-Feld, ohne
        CHECK): bestehende Kader-Zuordnungen mit rolle='trainer' werden auf
        'uebungsleiter' gezogen. Der version-Bump lässt den Audit-Trigger die
        Umstellung in mitglied_mannschaft_history festhalten. Idempotent: ein
        erneuter Lauf findet keine 'trainer'-Zeilen mehr.
        """
        with self.cursor() as cur:
            cur.execute(
                """
                UPDATE mitglied_mannschaft
                SET rolle = 'uebungsleiter',
                    version = version + 1,
                    updated_at = CURRENT_TIMESTAMP,
                    updated_by = 'SYSTEM'
                WHERE rolle = 'trainer'
                """
            )
            cur.execute("UPDATE schema_version SET version = 71 WHERE id = 1")

    def _migrate_v71_to_v72(self) -> None:
        """Personenart 'gastspieler' (#95 Teil 2): Spalte mitglied.art.

        Gastspieler (Gastspielgenehmigung) sind keine Vereinsmitglieder, dürfen
        aber trainieren/spielen: eigener Personenstamm-Datensatz mit
        art='gastspieler' (ohne Mitgliedsnummer), von Beitragsläufen,
        Aufnahmegebühr-Vorschlägen und der Mitglieder-Statistik ausgeklammert.
        Bestandsdaten sind durchweg Vereinsmitglieder → DEFAULT 'mitglied'.
        Freies TEXT-Feld ohne CHECK (analog mitglied_mannschaft.rolle); die
        gültigen Werte erzwingt die API-Schicht. Der Audit-Trigger wird über die
        geteilte Spaltenliste (_MITGLIED_COLS) neu erzeugt, damit art in
        mitglied_history mitgeschrieben wird. Idempotent.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE mitglied ADD COLUMN IF NOT EXISTS "
                        "art TEXT NOT NULL DEFAULT 'mitglied'")
            cur.execute("ALTER TABLE mitglied_history ADD COLUMN IF NOT EXISTS art TEXT")
            cur.execute(_FN_MITGLIED_AUDIT_INSERT)
            cur.execute(_FN_MITGLIED_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 72 WHERE id = 1")

    def _migrate_v72_to_v73(self) -> None:
        """Tresor-Kontakte (#106): wichtige Ansprechpartner (Firma/Telefon) je Tresor.

        Neue Tabelle tresor_kontakt (+_history, Audit-Trigger, Indexe) für unverschlüsselte
        Kontaktdaten (Handwerker, Notdienste u. ä.) — Telefonnummern sind keine Secrets und
        sollen direkt anklickbar sein. Zugriff über die bestehenden tresor_freigaben.
        Idempotent; DDL/Trigger/Index-Konstanten geteilt mit dem Frischaufbau, zum Schluss
        `_normalize_audit_timestamps` (identische Spaltentypen fresh == migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_TRESOR_KONTAKT)
            cur.execute(_FN_TRESOR_KONTAKT_AUDIT_INSERT)
            cur.execute(_FN_TRESOR_KONTAKT_AUDIT_UPDATE)
            for name, event, table, fn in _TRESOR_KONTAKT_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _TRESOR_KONTAKT_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 73 WHERE id = 1")

    def _migrate_v73_to_v74(self) -> None:
        """Einzugsermächtigung im Profil-Bank-Panel: Haken == zahlungsart 'lastschrift'.

        Bestandsdaten: Wer zum Zeitpunkt der Migration eine Bankverbindung (IBAN)
        hinterlegt hat, gilt als einzugswillig → zahlungsart 'lastschrift' (steuert
        den SEPA-Einzug im Fibu-Export, Feld 36). Reine Datenmigration ohne DDL,
        der Frischaufbau hat keine Bestandsdaten und braucht kein Pendant. Der
        version-Bump schreibt die Umstellung über den Audit-Trigger nach
        mitglied_history. Idempotent (bereits Umgestellte fallen aus dem WHERE).
        """
        with self.cursor() as cur:
            cur.execute(
                """
                UPDATE mitglied
                SET zahlungsart = 'lastschrift',
                    version = version + 1,
                    updated_at = CURRENT_TIMESTAMP,
                    updated_by = 'migration_v74'
                WHERE deleted_at IS NULL
                  AND COALESCE(TRIM(iban), '') <> ''
                  AND zahlungsart IS DISTINCT FROM 'lastschrift'
                """
            )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 74 WHERE id = 1")

    def _migrate_v74_to_v75(self) -> None:
        """Teamkasse/Clubdeckel (#98): mannschaftsinterne Strichliste.

        Neue Tabellen clubdeckel, clubdeckel_berechtigung (Wart-ACL),
        clubdeckel_artikel, clubdeckel_buchung (+_history, Audit-Trigger, Indexe).
        Kein Permission-Seed: Die Rechte laufen komplett teamintern über die
        Kader-Rolle (uebungsleiter/betreuer) und die Wart-ACL — bewusst ohne
        globalen Key und ohne Vorstands-Einblick. DDL/Trigger/Index-Konstanten
        geteilt mit dem Frischaufbau (Fresh == Migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_CLUBDECKEL)
            for fn_sql in _CLUBDECKEL_FNS:
                cur.execute(fn_sql)
            for name, event, table, fn in _CLUBDECKEL_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _CLUBDECKEL_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _CLUBDECKEL_UNIQUE_INDEXES:
                cur.execute(sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 75 WHERE id = 1")

    def _migrate_v75_to_v76(self) -> None:
        """Teamkasse „komplett löschen mit Wiederherstellung" (#125).

        Batch-Marker `loesch_ref` (uuid) auf allen 6 clubdeckel-Live-Tabellen: Ein
        Admin-Löschvorgang soft-löscht Deckel + alle Kinder in einem Batch mit
        gemeinsamer loesch_ref; die Wiederherstellung reaktiviert exakt diesen Batch
        (vorher einzeln stornierte Zeilen bleiben gelöscht). Bewusst NICHT in den
        *_history-Tabellen / Audit-Spaltenlisten (reine Buchhaltungsspalte); die
        Audit-Trigger nutzen feste Spaltenlisten und bleiben unverändert gültig.
        DDL/Index-Konstanten geteilt mit dem Frischaufbau (Fresh == Migriert).
        """
        with self.cursor() as cur:
            for table in ("clubdeckel", "clubdeckel_berechtigung", "clubdeckel_gruppe",
                          "clubdeckel_artikel", "clubdeckel_beitrag_befreiung",
                          "clubdeckel_buchung"):
                cur.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS loesch_ref TEXT")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_clubdeckel_buchung_loesch_ref "
                        "ON clubdeckel_buchung(loesch_ref)")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 76 WHERE id = 1")

    def _migrate_v76_to_v77(self) -> None:
        """Ticket-„Gesehen"-Log (#130-Nachgang): append-only `ticket_zugriff_log`.

        Protokolliert je Sicht-Session, welcher User wann ein Ticket geöffnet hat
        („wann haben die Verantwortlichen das Ticket gesehen"). Kein Soft-Delete/History
        – das Log IST der Audit-Datensatz (analog access_log / tresor_zugriff_log);
        Bereinigung über den zeitbasierten Prune, nicht über das PRUNE_REGISTRY.
        DDL/Index-Konstanten geteilt mit dem Frischaufbau (Fresh == Migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_TICKET_ZUGRIFF_LOG)
            for name, target in _TICKET_ZUGRIFF_LOG_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 77 WHERE id = 1")

    def _migrate_v77_to_v78(self) -> None:
        """Rechnungen einreichen & freigeben.

        Neue Tabellen rechnung, rechnung_kategorie, rechnung_exporte (+_history,
        Audit-Trigger, Indexe) sowie rechnung_anhaenge (Blatt ohne History – die
        Beleg-Datei liegt im Upload-Pfad). Berechtigungen: die drei neuen Keys für
        Bestands-Admins nachziehen und 'rechnungen.einreichen'/'rechnungen.freigeben'
        an die Funktion 'abteilungsleiter' hängen (Fresh == Upgrade). Dazu die
        Start-Kategorien, damit der Bereich nicht mit leerer Auswahl startet.
        DDL/Trigger/Index-Konstanten geteilt mit dem Frischaufbau (Fresh == Migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_RECHNUNGEN)
            for fn_sql in _RECHNUNG_FNS:
                cur.execute(fn_sql)
            for name, event, table, fn in _RECHNUNG_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _RECHNUNG_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            self._seed_rechnung_kategorien(cur)
            self._seed_rechnung_funktion_permissions(cur)
            # Bestands-Admins bekommen die neuen Rechte (Rolle 'admin' darf ohnehin
            # alles – das hier hält die Rechte-Matrix in der UI konsistent).
            for perm in ('rechnungen.einreichen', 'rechnungen.freigeben',
                         'rechnungen.verwalten'):
                cur.execute(
                    """
                    INSERT INTO user_permissions (user_id, permission, created_by, updated_by)
                    SELECT u.id, %s, 'migration_v78', 'migration_v78' FROM users u
                    WHERE u.role = 'admin' AND u.deleted_at IS NULL
                    ON CONFLICT DO NOTHING
                    """,
                    (perm,),
                )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 78 WHERE id = 1")

    def _migrate_v78_to_v79(self) -> None:
        """SEPA-Lastschrift: eigener Einzug per pain.008 (Ticket #114).

        Neue Tabellen sepa_lauf + sepa_lauf_position (je mit _history, Audit-Triggern,
        Indexen) sowie die Gläubiger-Angaben an fibu_einstellungen (+ History-Spalten),
        aus denen die pain.008 ihren CreditorSchemeId/Creditor-Block füllt. Die
        Sollstellungen selbst bleiben unangetastet – ob ein Posten schon eingezogen wurde,
        steht in sepa_lauf_position (partieller Unique-Index über die lebenden Zeilen).
        DDL/Trigger/Index-Konstanten geteilt mit dem Frischaufbau (Fresh == Migriert).
        """
        with self.cursor() as cur:
            for spalte, typ in (
                ('sepa_glaeubiger_id', 'TEXT'),
                ('sepa_glaeubiger_name', 'TEXT'),
                ('sepa_iban', 'TEXT'),
                ('sepa_bic', 'TEXT'),
            ):
                cur.execute(f"ALTER TABLE fibu_einstellungen "
                            f"ADD COLUMN IF NOT EXISTS {spalte} {typ}")
                cur.execute(f"ALTER TABLE fibu_einstellungen_history "
                            f"ADD COLUMN IF NOT EXISTS {spalte} {typ}")
            cur.execute("ALTER TABLE fibu_einstellungen ADD COLUMN IF NOT EXISTS "
                        "sepa_vorlauftage INTEGER NOT NULL DEFAULT 2")
            cur.execute("ALTER TABLE fibu_einstellungen_history ADD COLUMN IF NOT EXISTS "
                        "sepa_vorlauftage INTEGER")
            cur.execute(_DDL_SEPA)
            for fn_sql in _SEPA_FNS:
                cur.execute(fn_sql)
            for name, event, table, fn in _SEPA_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _SEPA_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _SEPA_UNIQUE_INDEXES:
                cur.execute(sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 79 WHERE id = 1")

    def _migrate_v79_to_v80(self) -> None:
        """Spielstätten-Stammdaten + Pflichtfeld am Termin (Ticket #95).

        Neue Tabelle spielstaette (+ _history, Audit-Trigger, Indexe) und die
        Spalte spielstaette_id an termine/termin_serie. Der Altbestand bekommt
        den Platzhalter 'unbekannt' („Nicht erfasst"), danach wird NOT NULL
        gesetzt – bewusst nicht 'auswaerts', denn die meisten Bestandstrainings
        finden sehr wohl auf dem Platz statt; eine falsche Aussage wäre für den
        späteren Belegungsplan schlechter als ein sichtbares „nicht erfasst".

        Die Audit-Funktionen von termine/termin_serie werden neu erzeugt, damit
        die neue Spalte in der History landet. DDL/Sequenz/Platzhalter sind mit
        dem Frischaufbau geteilt (Fresh == Migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_SPIELSTAETTE)
            cur.execute(_FN_SPIELSTAETTE_AUDIT_INSERT)
            cur.execute(_FN_SPIELSTAETTE_AUDIT_UPDATE)
            for name, event, table, fn in _SPIELSTAETTE_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for sql in _SPIELSTAETTE_UNIQUE_INDEXES:
                cur.execute(sql)
            # Platzhalter vor der ALTER-Sequenz: der Altbestand verweist darauf.
            self._seed_spielstaette_platzhalter(cur)
            for sql in _SPIELSTAETTE_TERMIN_SQL:
                cur.execute(sql)
            for name, target in _SPIELSTAETTE_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            # Erst jetzt, mit der Spalte in den History-Tabellen, die Audit-
            # Funktionen auf den erweiterten Spaltensatz heben.
            cur.execute(_FN_TERMINE_AUDIT_INSERT)
            cur.execute(_FN_TERMINE_AUDIT_UPDATE)
            cur.execute(_FN_TERMIN_SERIE_AUDIT_INSERT)
            cur.execute(_FN_TERMIN_SERIE_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 80 WHERE id = 1")

    def _migrate_v80_to_v81(self) -> None:
        """DFBnet-Zuordnung an der Mannschaft (Ticket #95, Etappe 1).

        `dfbnet_name` + `dfbnet_mannschaftsart` an mannschaft (+ History) und die
        Alias-Tabelle für Spielgemeinschaften. Der Name allein taugt nicht als
        Schlüssel: „VTB Chemnitz 2" ist im selben Spielplan-Export sowohl die
        2. Herren als auch eine E-Junioren-Mannschaft.

        Die Audit-Funktionen der Mannschaft werden neu erzeugt, damit die neuen
        Spalten in der History landen. DDL/Sequenz geteilt mit dem Frischaufbau.
        """
        with self.cursor() as cur:
            for sql in _MANNSCHAFT_DFBNET_SQL:
                cur.execute(sql)
            cur.execute(_DDL_MANNSCHAFT_DFBNET_ALIAS)
            cur.execute(_FN_ALIAS_AUDIT_INSERT)
            cur.execute(_FN_ALIAS_AUDIT_UPDATE)
            for name, event, table, fn in _MANNSCHAFT_DFBNET_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _MANNSCHAFT_DFBNET_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _MANNSCHAFT_DFBNET_UNIQUE_INDEXES:
                cur.execute(sql)
            # Erst mit den Spalten in der History den Spaltensatz anheben
            cur.execute(_FN_MANNSCHAFT_AUDIT_INSERT)
            cur.execute(_FN_MANNSCHAFT_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 81 WHERE id = 1")

    def _migrate_v81_to_v82(self) -> None:
        """Spielkennung je Mannschaft eindeutig statt vereinsweit (Ticket #95).

        Bei einem vereinsinternen Spiel (zwei eigene Teams) muss in BEIDEN
        Mannschaftskalendern ein Termin stehen — sonst kann nur einer der beiden
        Kader zu- oder absagen. Der bisherige globale Unique-Index über
        `extern_ref` hätte den zweiten Termin verhindert.

        Der alte Index wird abgeräumt, der neue über (mannschaft_id, extern_ref)
        kommt aus der geteilten Konstante (Fresh == Migriert).
        """
        with self.cursor() as cur:
            cur.execute("DROP INDEX IF EXISTS uix_termine_extern_ref")
            for sql in _TERMINE_UNIQUE_INDEXES:
                cur.execute(sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 82 WHERE id = 1")

    def _migrate_v82_to_v83(self) -> None:
        """Schnappschuss des zuletzt importierten Stands am Termin (Ticket #95).

        `extern_stand` trägt die Werte, die beim letzten Spielplan-Import aus dem
        DFBnet kamen. Erst damit lässt sich unterscheiden, ob sich die Quelle
        geändert hat oder das Team den Termin angepasst hat — ohne den
        Schnappschuss fragte die App bei jedem Lauf erneut nach.

        Bestandstermine bleiben NULL: Für sie ist kein Importstand bekannt, und
        ein erfundener Wert würde eine Aussage behaupten, die niemand geprüft hat.
        Der Import setzt ihn beim ersten Lauf, sobald App und DFBnet übereinstimmen.
        """
        with self.cursor() as cur:
            for sql in _TERMINE_EXTERN_STAND_SQL:
                cur.execute(sql)
            cur.execute(_FN_TERMINE_AUDIT_INSERT)
            cur.execute(_FN_TERMINE_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 83 WHERE id = 1")

    def _migrate_v83_to_v84(self) -> None:
        """Offene Abweichungen des Spielplan-Imports (Ticket #95, Etappe 4).

        Neue Tabelle termin_abweichung (+ _history, Audit-Trigger, Indexe). Sie
        nimmt auf, was der Import NICHT allein entscheiden darf: Felder, die seit
        dem letzten Lauf sowohl im DFBnet als auch in der App anders sind.

        Reine Zusatz-Tabelle, kein Bestandsdatum wird angefasst — bisherige
        Konflikte tauchen beim nächsten Lauf ohnehin wieder auf und werden dann
        erstmals hier festgehalten. DDL/Trigger/Indexe sind mit dem Frischaufbau
        geteilt (Fresh == Migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_TERMIN_ABWEICHUNG)
            cur.execute(_FN_TERMIN_ABWEICHUNG_AUDIT_INSERT)
            cur.execute(_FN_TERMIN_ABWEICHUNG_AUDIT_UPDATE)
            for name, event, table, fn in _TERMIN_ABWEICHUNG_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _TERMIN_ABWEICHUNG_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _TERMIN_ABWEICHUNG_UNIQUE_INDEXES:
                cur.execute(sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 84 WHERE id = 1")

    def _migrate_v84_to_v85(self) -> None:
        """Untergrund der Spielstätte (Rasen, Kunstrasen, Halle …) – #95.

        Reine Anzeige-Information, die aber jeder Spieler vor der Anfahrt wissen
        will (Schuhwahl). Freitext statt CHECK-Liste: Der DFBnet-Export kennt
        eigene Bezeichnungen, und Hallen-/Sonderböden lassen sich nicht sinnvoll
        vorab aufzählen. Die Audit-Funktionen werden neu erzeugt, weil ihre
        Spaltenliste die neue Spalte mitführen muss — sonst fehlte sie in der
        History. DDL/Trigger sind mit dem Frischaufbau geteilt (Fresh == Migriert).
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE spielstaette "
                        "ADD COLUMN IF NOT EXISTS untergrund TEXT")
            cur.execute("ALTER TABLE spielstaette_history "
                        "ADD COLUMN IF NOT EXISTS untergrund TEXT")
            cur.execute(_FN_SPIELSTAETTE_AUDIT_INSERT)
            cur.execute(_FN_SPIELSTAETTE_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 85 WHERE id = 1")

    def _migrate_v85_to_v86(self) -> None:
        """Eigenes Recht `spielstaetten.verwalten` (#95).

        Bisher hing die Spielstätten-Pflege an `system.config` — zusammen mit der
        Datenbereinigung (endgültiges Löschen) und dem Mitglieder-Import. Wer die
        Plätze pflegen soll, brauchte damit weit mehr Rechte als die Aufgabe
        hergibt. Der neue Key trennt das; `system.config` bleibt im Endpoint als
        Obermenge zulässig, deshalb verliert niemand Zugriff.

        Bestandswahrung: Der Key geht an alle Admins (analog Frisch-Seed) und an
        alle, die `system.config` heute direkt oder über eine Funktion halten —
        so steht in der UI angehakt, was ohnehin schon gilt. Deny-Einträge werden
        nicht mitgezogen: Ein Deny auf `system.config` ist eine Aussage über
        `system.config`, nicht über die Spielstätten.
        """
        with self.cursor() as cur:
            cur.execute(
                """
                INSERT INTO user_permissions (user_id, permission, created_by, updated_by)
                SELECT id, %s, 'SYSTEM', 'SYSTEM' FROM users
                WHERE role = 'admin' AND deleted_at IS NULL
                ON CONFLICT DO NOTHING
                """,
                (_PERM_SPIELSTAETTEN_VERWALTEN,),
            )
            cur.execute(
                """
                INSERT INTO user_permissions
                    (user_id, permission, effect, abteilung_id, created_by, updated_by)
                SELECT up.user_id, %s, 'grant', up.abteilung_id, 'SYSTEM', 'SYSTEM'
                FROM user_permissions up
                WHERE up.permission = %s AND up.effect = 'grant'
                  AND up.deleted_at IS NULL
                ON CONFLICT DO NOTHING
                """,
                (_PERM_SPIELSTAETTEN_VERWALTEN, _PERM_SYSTEM_CONFIG),
            )
            cur.execute(
                """
                INSERT INTO funktion_permission
                    (funktion_id, permission, created_by, updated_by)
                SELECT fp.funktion_id, %s, 'SYSTEM', 'SYSTEM'
                FROM funktion_permission fp
                WHERE fp.permission = %s AND fp.deleted_at IS NULL
                ON CONFLICT DO NOTHING
                """,
                (_PERM_SPIELSTAETTEN_VERWALTEN, _PERM_SYSTEM_CONFIG),
            )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 86 WHERE id = 1")

    def _migrate_v86_to_v87(self) -> None:
        """Zwei Abweichungen zwischen Frischaufbau und gewachsenem Schema einebnen.

        Beim Schema-Diff (leere DB gegen durchmigrierte DB) aufgefallen:

        1. `fn_fibu_einstellungen_audit_insert/update` kennen auf migrierten DBs die
           SEPA-Spalten nicht. v78→v79 hat `sepa_glaeubiger_id/-name/-iban/-bic` an
           `fibu_einstellungen` und die History gehängt, aber die Audit-Funktionen nicht
           neu erzeugt — die stammen dort noch aus v62→v63. Folge: Änderungen an den
           Gläubiger-Angaben landen zwar in `fibu_einstellungen_history`, die fünf
           SEPA-Spalten bleiben dort aber NULL. Der Frischaufbau ist korrekt, weil er
           die Konstante nutzt; nur Bestands-DBs tragen die alte Fassung.
        2. `idx_ticket_teilnehmer_deleted_at` und `idx_ticket_teilnehmer_history_id`
           entstehen nur in v43→v44, nicht in `_create_indexes`. Umgekehrter Fall:
           gewachsene DBs haben sie, frisch aufgesetzte nie. `_create_indexes` ist
           mitgezogen; hier stehen sie für DBs, die irgendwann frisch angelegt wurden.

        Beides idempotent (CREATE OR REPLACE bzw. IF NOT EXISTS). Alte History-Zeilen
        werden nicht nachgefüllt — was beim Schreiben nicht mitgeschnitten wurde, lässt
        sich nachträglich nicht rekonstruieren.
        """
        with self.cursor() as cur:
            cur.execute(_FN_FIBU_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_FIBU_EINSTELLUNGEN_AUDIT_UPDATE)
            for name, ziel in _TICKET_TEILNEHMER_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {ziel}")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 87 WHERE id = 1")

    def _migrate_v87_to_v88(self) -> None:
        """Neues Recht 'personen.freischalten' für Bestands-Admins nachziehen.

        Reine Rechte-Migration, kein DDL: Das Freischalten eines Logins hing bisher
        an personen.permissions (Rechtevergabe, fremde Passwörter) und ist damit für
        die Leute, die beim Rollout Zugänge verteilen sollen, deutlich zu groß.
        Admins haben ohnehin implizit alles (User.has_permission), die Zeile hier
        hält nur den Frischaufbau (_seed_data) und gewachsene DBs deckungsgleich.
        """
        with self.cursor() as cur:
            cur.execute(
                """
                INSERT INTO user_permissions (user_id, permission, created_by, updated_by)
                SELECT id, %s, 'SYSTEM', 'SYSTEM' FROM users
                WHERE role='admin' AND deleted_at IS NULL
                ON CONFLICT DO NOTHING
                """,
                (_PERM_PERSONEN_FREISCHALTEN,),
            )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 88 WHERE id = 1")

    def _migrate_v88_to_v89(self) -> None:
        """Kalender-Abos (#153): Tabelle + History, Trigger und Indexe anlegen.

        Reines DDL, keine Datenübernahme — Abos entstehen erst, wenn jemand im
        Profil einen Link erzeugt. DDL/Trigger/Indexe kommen aus denselben
        Konstanten wie der Frischaufbau (Fresh == Migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_KALENDER_ABO)
            cur.execute(_FN_KALENDER_ABO_AUDIT_INSERT)
            cur.execute(_FN_KALENDER_ABO_AUDIT_UPDATE)
            for name, event, table, fn in _KALENDER_ABO_TRIGGERS:
                cur.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
                cur.execute(
                    f"CREATE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}()"
                )
            for name, target in _KALENDER_ABO_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _KALENDER_ABO_UNIQUE_INDEXES:
                cur.execute(sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 89 WHERE id = 1")

    def _migrate_v89_to_v90(self) -> None:
        """Externes Schloss (nicht in der TTLock-Cloud) samt Log-Import ermöglichen.

        Das Tor an der Einfahrt hängt an einer eigenen Anlage, wird aber mit
        denselben Chips geöffnet. Bisher setzte das Schema voraus, dass jedes
        Schloss eine TTLock-lockId hat und jede Log-Zeile eine recordId — beides
        gibt es dort nicht. Deshalb werden beide Spalten optional, `quelle`
        trennt die Welten (nur 'ttlock' läuft in Cloud-Syncs und Fernöffnen), und
        `schluessel_chip.externe_kennung` hält den Kontonamen desselben Chips in
        der Fremdanlage, über den ihr CSV-Export auf Chip → Mitglied auflöst.

        Bestandsdaten bleiben unangetastet: `quelle` bekommt per DEFAULT 'ttlock',
        was für alles Vorhandene stimmt. Die Audit-Funktionen werden neu erzeugt,
        weil ihre Spaltenlisten die neuen Spalten mitführen müssen — sonst fehlten
        sie in der History. DDL/Indexe kommen aus denselben Konstanten wie der
        Frischaufbau (Fresh == Migriert).
        """
        with self.cursor() as cur:
            for sql in _ZUTRITT_EXTERN_SQL:
                cur.execute(sql)
            cur.execute(_FN_TUER_SCHLOSS_AUDIT_INSERT)
            cur.execute(_FN_TUER_SCHLOSS_AUDIT_UPDATE)
            cur.execute(_FN_SCHLUESSEL_CHIP_AUDIT_INSERT)
            cur.execute(_FN_SCHLUESSEL_CHIP_AUDIT_UPDATE)
            for name, target in _ZUTRITT_EXTERN_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _ZUTRITT_EXTERN_UNIQUE_INDEXES:
                cur.execute(sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 90 WHERE id = 1")

    def _migrate_v90_to_v91(self) -> None:
        """Chips auch an Benutzer ohne Mitgliedsdatensatz ausgeben können.

        Bisher kannte ein Chip nur `mitglied_id` als Inhaber. Wer keinen
        Mitgliedsdatensatz hat, aber ein App-Konto — Platzwart, Hausmeister,
        Betreuer eines Gastvereins — bekam seinen Chip deshalb nur als „nicht
        zugeordnet" in die Liste (seit #160 sogar standardmäßig ausgeblendet).
        `user_id` ist die zweite mögliche Inhaberschaft.

        Bestandsdaten bleiben unangetastet: die neue Spalte ist NULL, alle
        bisherigen Zuordnungen laufen weiter über `mitglied_id`. Die Audit-
        Funktionen werden neu erzeugt, weil ihre Spaltenlisten die neue Spalte
        mitführen müssen — sonst bliebe sie in der History still leer. DDL und
        Index kommen aus denselben Konstanten wie der Frischaufbau.
        """
        with self.cursor() as cur:
            for sql in _ZUTRITT_CHIP_USER_SQL:
                cur.execute(sql)
            cur.execute(_FN_SCHLUESSEL_CHIP_AUDIT_INSERT)
            cur.execute(_FN_SCHLUESSEL_CHIP_AUDIT_UPDATE)
            for name, target in _ZUTRITT_CHIP_USER_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 91 WHERE id = 1")

    def _migrate_v91_to_v92(self) -> None:
        """Auslösenden Benutzer in der Log-Zeile festhalten statt ihn herzuleiten.

        `tuer_zutritt_log.mitglied_id` ist seit jeher eine Momentaufnahme: beim
        Einfügen aus dem damaligen Chip-Inhaber gestempelt und danach fest. Für
        die Inhaber ohne Mitgliedsdatensatz (v91) fehlte dieses Gegenstück — sie
        ließen sich nur über den HEUTIGEN `schluessel_chip.user_id` auflösen. Wird
        ein Chip weitergegeben, schriebe das die alten Öffnungen dem neuen Inhaber
        zu; in der Selbstauskunft („Mein Zugang", ohne Protokoll-Recht) wären das
        fremde Bewegungsdaten. `user_id` schließt die Lücke.

        Kein Backfill: Chips konnten erst ab v91 auf ein Benutzerkonto laufen, für
        alles Ältere gibt es also nichts richtig zuzuordnen — und aus dem heutigen
        Chip-Inhaber zu schließen wäre genau der Fehler, den die Spalte behebt.
        Zeilen aus dem schmalen Fenster zwischen v91 und v92 bleiben NULL und
        tauchen in der Selbstauskunft ihres Inhabers nicht auf (fail closed).
        """
        with self.cursor() as cur:
            for sql in _ZUTRITT_LOG_USER_SQL:
                cur.execute(sql)
            for name, target in _ZUTRITT_LOG_USER_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 92 WHERE id = 1")

    def _migrate_v92_to_v93(self) -> None:
        """Chip-Rechtegruppen (#169): eine Gruppe bündelt Türen und wird Chips
        dauerhaft zugeordnet.

        Bisher war jede Zutrittsberechtigung ein einzelner Vorgang – Chip an Schloss
        anlernen, für jede Tür erneut. Wer neu dazukommt, braucht damit so viele
        Handgriffe, wie die Rolle Türen hat, und eine neue Tür für „alle
        Übungsleiter" heißt: jeden Chip einzeln nachziehen. Die Gruppe hält den
        SOLL-Zustand fest, aus dem der Abgleich die Einzelberechtigungen ableitet.

        `tuer_berechtigung.gruppe_id` sagt, woher eine Berechtigung stammt. Bestand
        bleibt NULL und damit ausdrücklich „von Hand erteilt": Der Abgleich fasst
        nur an, was er selbst angelegt hat – sonst nähme die erste Gruppe einem
        Chip die Türen weg, die jemand bewusst einzeln vergeben hat.

        Die Audit-Funktion von tuer_berechtigung wird neu erzeugt, weil ihre
        Spaltenliste die neue Spalte mitführen muss; sonst bliebe sie in der
        History still leer. DDL, Trigger und Indizes kommen aus denselben
        Konstanten wie der Frischaufbau.
        """
        with self.cursor() as cur:
            cur.execute(_DDL_CHIP_GRUPPE)
            for fn_sql in _CHIP_GRUPPE_FNS:
                cur.execute(fn_sql)
            cur.execute(_FN_TUER_BERECHTIGUNG_AUDIT_INSERT)
            cur.execute(_FN_TUER_BERECHTIGUNG_AUDIT_UPDATE)
            for name, event, table, fn in _CHIP_GRUPPE_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            for name, target in _CHIP_GRUPPE_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _CHIP_GRUPPE_UNIQUE_INDEXES:
                cur.execute(sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 93 WHERE id = 1")

    def _migrate_v93_to_v94(self) -> None:
        """Stand des Spielplan-Imports festhalten (#171).

        Im Terminkalender war nicht zu erkennen, von wann der Spielplan stammt –
        ob eine Verlegung schon drin ist oder der letzte Import zwei Monate alt
        ist, wusste nur, wer ihn selbst gemacht hat. Die Tabelle hält genau eine
        Zeile: Name und Änderungsdatum der zuletzt eingelesenen Datei plus wer
        sie wann übernommen hat.

        Wie fast überall im Haus hängt eine History daran: Jeder Import bumpt
        `version`, der Audit-Trigger schreibt den vorigen Stand fort. Damit ist
        die eine Zeile zugleich ein Import-Protokoll – wer wie oft eingelesen
        hat, lässt sich im Zweifel nachsehen.

        Bestandsdaten gibt es nicht nachzutragen – für frühere Importe wurde
        nichts festgehalten, und ein geratener Zeitpunkt wäre schlechter als
        keiner. Bis zum nächsten Import bleibt die Anzeige deshalb leer.
        """
        with self.cursor() as cur:
            cur.execute(_DDL_DFBNET_IMPORT_STAND)
            cur.execute(_FN_DFBNET_IMPORT_STAND_AUDIT_INSERT)
            cur.execute(_FN_DFBNET_IMPORT_STAND_AUDIT_UPDATE)
            for name, event, table, fn in _DFBNET_IMPORT_STAND_TRIGGERS:
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}();"
                )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 94 WHERE id = 1")

    def _migrate_v94_to_v95(self) -> None:
        """Zeitraum der importierten Spielplan-Datei festhalten.

        Der Verlauf nannte Dateinamen, Zeitpunkt und Zeilenzahl – aber nicht, für
        welche Wochen die Datei überhaupt galt. Genau das ist die Frage, die man
        vor einem Import stellt: „Ist der November schon drin?" Zwei gleich große
        Dateien können völlig verschiedene Quartale abdecken, der Dateiname sagt
        dazu nichts (er heißt immer spielplan.csv).

        Die Spanne ist zugleich das Fenster, in dem der Import nach fehlenden
        Spielen sucht (`ImportBericht.zeitraum`): Der DFBnet-Export liefert
        höchstens ein Quartal, „nicht mehr angesetzt" kann also nur innerhalb
        dieser Grenzen etwas heißen. Angezeigt wird damit genau der Bereich, für
        den die Aussage gilt.

        Für frühere Läufe bleibt die Spanne leer – aus den gespeicherten Daten
        lässt sie sich nicht rekonstruieren, und ein geratener Zeitraum wäre
        schlechter als keiner (vgl. v93→v94).
        """
        with self.cursor() as cur:
            for tbl in ("dfbnet_import_stand", "dfbnet_import_stand_history"):
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS zeitraum_von DATE")
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS zeitraum_bis DATE")
            # Die Audit-Funktionen tragen die Spaltenliste fest im Rumpf – ohne
            # Neuanlage schriebe der Trigger die neuen Spalten nie in die History.
            cur.execute(_FN_DFBNET_IMPORT_STAND_AUDIT_INSERT)
            cur.execute(_FN_DFBNET_IMPORT_STAND_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 95 WHERE id = 1")

    def _migrate_v95_to_v96(self) -> None:
        """Benutzer ohne Zugang: E-Mail wird optional.

        Anlass ist die Schlüsselzuordnung. Ein Chip gehört einem Mitglied ODER einem
        Benutzer ohne Mitgliedsdatensatz (Platzwart, Hausmeister, Betreuer eines
        Gastvereins) – solche Leute tragen einen Schlüssel, aber sie bekommen kein
        App-Konto. Bisher zwang `email NOT NULL` dazu, für den Hausmeister eine
        Adresse zu erfinden, nur damit sein Name an einem Chip stehen kann.

        NULL statt Leerstring, aus zwei Gründen: Der Unique-Index würde zwei
        Leerstrings kollidieren lassen (mehrere Konten ohne Mail sind der Normalfall),
        und die Magic-Link-Suche `WHERE email = %s` fände mit einer leer abgeschickten
        Adresse sonst ein fremdes Konto – NULL ist nie gleich irgendetwas.

        Kein Anmeldeweg heißt: `email IS NULL` UND `password_hash = ''`. Beides prüft
        der UserService beim Aktivieren; ein aktives Konto ohne beides gäbe es sonst
        als Karteileiche, die nie jemand benutzen kann.
        """
        with self.cursor() as cur:
            for tbl in ("users", "users_history"):
                cur.execute(f"ALTER TABLE {tbl} ALTER COLUMN email DROP NOT NULL")
            # Altbestand: eine leer gespeicherte Adresse meint dasselbe wie „keine".
            # Ohne version-Bump, der Audit-Trigger schreibt hier also keine History –
            # gewollt, das ist eine Schreibweisen-Korrektur, keine fachliche Änderung.
            cur.execute("UPDATE users         SET email = NULL WHERE email = ''")
            cur.execute("UPDATE users_history SET email = NULL WHERE email = ''")
            # Index neu: alt galt er für ALLE nicht gelöschten Zeilen und ließe damit
            # nur ein einziges Konto ohne Mail zu.
            cur.execute("DROP INDEX IF EXISTS uix_users_email_active")
            cur.execute(_UIX_USERS_EMAIL_ACTIVE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 96 WHERE id = 1")

    def _migrate_v96_to_v97(self) -> None:
        """Ergebnis der letzten Einladungs-Mail am Konto festhalten.

        Bisher verschwand der Versand im Nichts: `UserService.create` warf das
        Ergebnis von `send_welcome_email` weg, und die Zugänge-Liste versuchte den
        Zeitpunkt aus dem Zugriffsprotokoll zu holen – über `access_log.user_id`,
        wo aber der *Handelnde* steht, nicht der Eingeladene. Die Anzeige „Einladung
        zuletzt …" blieb deshalb praktisch immer leer, und ob überhaupt etwas
        rausging, war nirgends zu sehen.

        Zwei Spalten am Konto, geschrieben ohne version-Bump (wie last_login): der
        Zeitpunkt und das Ergebnis ('ok' | 'fehler'). Bewusst nicht in
        users_history – ohne version-Bump gäbe es dort nichts fortzuschreiben, und
        ein Versandprotokoll ist die History nicht.

        `einladung_status` bleibt absichtlich ohne CHECK: Käme später ein dritter
        Zustand dazu (etwa ein Bounce-Rücklauf), wäre eine Migration nötig, nur um
        einen Wert zuzulassen.

        Für den Bestand bleiben beide Spalten leer. Wann an wen zuletzt eine Mail
        ging, ließe sich aus den Magic-Link-Tokens nur raten (dort stehen auch
        selbst angeforderte Links), und ein geratener Wert wäre schlechter als
        keiner – die Anzeige füllt sich ab der nächsten Einladung.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS "
                        "einladung_zuletzt TIMESTAMPTZ")
            cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS "
                        "einladung_status TEXT")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 97 WHERE id = 1")

    def _migrate_v97_to_v98(self) -> None:
        """Teamkassen-Buchung kennt ihren Termin (#167).

        Am Tresen wird während eines Trainings oder Spiels gebucht. Bisher blieb von
        diesem Zusammenhang nichts übrig: eine Buchung trug nur ihren Zeitstempel, und
        „was lief eigentlich beim Heimspiel am Samstag?" ließ sich nur über Uhrzeiten
        zusammenraten. Mit `termin_id` hängt der Strich am Ereignis, womit sich der
        Abend im Nachhinein aufrufen, prüfen und korrigieren lässt.

        Bewusst NULL-bar: Bestandsbuchungen bekommen rückwirkend keinen Termin
        angedichtet, und Buchungen außerhalb jedes Termins (jemand holt sich Freitag
        früh ein Wasser) sollen auch keinen bekommen.

        Der FK kommt aus der geteilten Konstante, die im Frischaufbau erst nach
        `termine` läuft (dort steht clubdeckel vorher) — hier existieren beide
        Tabellen längst, die Reihenfolge ist also unkritisch.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE clubdeckel_buchung "
                        "ADD COLUMN IF NOT EXISTS termin_id INTEGER")
            cur.execute("ALTER TABLE clubdeckel_buchung_history "
                        "ADD COLUMN IF NOT EXISTS termin_id INTEGER")
            for sql in _CLUBDECKEL_BUCHUNG_TERMIN_FK:
                cur.execute(sql)
            # Audit-Funktionen neu bauen: sie sind f-Strings über
            # _CLUBDECKEL_BUCHUNG_COLS und kennen die neue Spalte sonst nicht.
            for fn_sql in (_FN_CLUBDECKEL_BUCHUNG_AUDIT_INSERT,
                           _FN_CLUBDECKEL_BUCHUNG_AUDIT_UPDATE):
                cur.execute(fn_sql)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_clubdeckel_buchung_termin_id "
                        "ON clubdeckel_buchung(termin_id)")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 97 WHERE id = 1")

    def _migrate_v98_to_v99(self) -> None:
        """Preisstände der Teamkassen-Artikel hängen an Terminen (#167).

        Mit dem Nachbuchen (v97) entstand ein stiller Fehler: Ein Strich, den der
        Wart für das Spiel vor drei Wochen nachträgt, wurde mit dem HEUTIGEN Preis
        eingefroren. Wer zwischendurch das Bier verteuert hat, buchte damit
        rückwirkend falsche Beträge — und niemand sah es, weil der Betrag ja
        plausibel aussieht.

        Ein reiner Zeitstempel würde das nicht sauber lösen: Preise ändert der
        Wart „ab dem nächsten Heimspiel", nicht „ab 14:37 Uhr". Deshalb hängt ein
        Preisstand ausdrücklich an einem Termin; `termin_id IS NULL` ist der
        Basisstand, der von Anfang an gilt.

        Der Altbestand bekommt genau diesen Basisstand aus dem aktuellen Preis:
        Rückwirkend gab es keine Preisänderungen, die wir kennen würden — die
        Artikel-History führt zwar alte Preise, aber ohne Termin-Bezug, und ein
        geratener Bezug wäre schlechter als der ehrliche eine Stand.

        HINWEIS: v100 verwirft diese Tabelle wieder — die Termin-Bindung sitzt
        seitdem an der GRUPPE, nicht am einzelnen Artikel (s. _migrate_v99_to_v100).
        Die Migration bleibt trotzdem stehen und funktionsfähig: Eine Datenbank auf
        v98 läuft über sie hinweg nach v100. Sie ist deshalb bewusst SELBSTTRAGEND
        und greift nicht mehr auf die geteilten Index-/Trigger-Tupel zu — die
        beschreiben den heutigen Stand, in dem es diese Tabelle nicht mehr gibt.
        """
        with self.cursor() as cur:
            cur.execute(_DDL_CLUBDECKEL_ARTIKEL_PREIS)
            for fn_sql in (_FN_CLUBDECKEL_ARTIKEL_PREIS_AUDIT_INSERT,
                           _FN_CLUBDECKEL_ARTIKEL_PREIS_AUDIT_UPDATE):
                cur.execute(fn_sql)
            for ereignis in ('INSERT', 'UPDATE'):
                cur.execute(
                    f"CREATE OR REPLACE TRIGGER "
                    f"trig_clubdeckel_artikel_preis_audit_{ereignis.lower()} "
                    f"AFTER {ereignis} ON clubdeckel_artikel_preis "
                    f"FOR EACH ROW EXECUTE FUNCTION "
                    f"fn_clubdeckel_artikel_preis_audit_{ereignis.lower()}();")
            # deckel_id kam erst NACH der ersten Fassung dieser Migration dazu;
            # idempotent nachziehen, damit eine Datenbank mit der alten Fassung
            # nicht dauerhaft ohne die Spalte dasteht.
            for tbl in ("clubdeckel_artikel_preis", "clubdeckel_artikel_preis_history"):
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS deckel_id INTEGER")
                cur.execute(
                    f"UPDATE {tbl} s SET deckel_id = a.deckel_id "
                    "FROM clubdeckel_artikel a "
                    "WHERE a.id = s.artikel_id AND s.deckel_id IS NULL")
            cur.execute("ALTER TABLE clubdeckel_artikel_preis "
                        "ALTER COLUMN deckel_id SET NOT NULL")
            for name, spalten in (
                    ("idx_clubdeckel_artikel_preis_deckel_id", "deckel_id"),
                    ("idx_clubdeckel_artikel_preis_artikel_id", "artikel_id"),
                    ("idx_clubdeckel_artikel_preis_termin_id", "termin_id"),
                    ("idx_clubdeckel_artikel_preis_deleted_at", "deleted_at")):
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} "
                            f"ON clubdeckel_artikel_preis({spalten})")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_clubdeckel_artikel_preis_history_id "
                        "ON clubdeckel_artikel_preis_history(id)")
            cur.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uix_clubdeckel_artikel_preis_termin "
                "ON clubdeckel_artikel_preis (artikel_id, termin_id) "
                "WHERE termin_id IS NOT NULL AND deleted_at IS NULL")
            cur.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uix_clubdeckel_artikel_preis_basis "
                "ON clubdeckel_artikel_preis (artikel_id) "
                "WHERE termin_id IS NULL AND deleted_at IS NULL")
            for spalte, ziel in (("deckel_id", "clubdeckel(id)"),
                                 ("termin_id", "termine(id)")):
                name = f"fk_clubdeckel_artikel_preis_{spalte.split('_')[0]}"
                cur.execute(f"ALTER TABLE clubdeckel_artikel_preis "
                            f"DROP CONSTRAINT IF EXISTS {name}")
                cur.execute(f"ALTER TABLE clubdeckel_artikel_preis ADD CONSTRAINT {name} "
                            f"FOREIGN KEY ({spalte}) REFERENCES {ziel}")
            # Basisstand je Artikel aus dem heutigen Preis (idempotent über den
            # partiellen Unique-Index auf termin_id IS NULL).
            cur.execute(
                """
                INSERT INTO clubdeckel_artikel_preis
                    (deckel_id, artikel_id, termin_id, preis, created_by, updated_by)
                SELECT a.deckel_id, a.id, NULL, a.preis, 'migration_v98', 'migration_v98'
                FROM clubdeckel_artikel a
                WHERE a.deleted_at IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM clubdeckel_artikel_preis p
                      WHERE p.artikel_id = a.id AND p.termin_id IS NULL
                        AND p.deleted_at IS NULL)
                """
            )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 99 WHERE id = 1")

    def _migrate_v99_to_v100(self) -> None:
        """Sortiments-Stände hängen an der GRUPPE, nicht am einzelnen Artikel (#167).

        v98 band Preise je Artikel an einen Termin. Das griff zu kurz: Zwischen
        zwei Spieltagen ändert sich nicht nur der Preis, sondern auch die
        Bezeichnung und vor allem der VERKÄUFER — und der hängt an der Gruppe,
        nicht am Artikel. Ein Artikel-Preisstand konnte davon nichts wissen.

        Deshalb wird die Gruppe zum Stand: `stamm_id` bündelt alle Generationen
        derselben Gruppe, `gilt_ab_termin_id` sagt, ab welchem Spieltag eine
        Generation gilt (NULL = von Anfang an). Eine Änderung am Sortiment legt
        eine neue Generation samt Artikelkopien an; ältere Termine sehen weiter
        ihren Stand. Damit stimmen Nachbuchungen bei Preis, Bezeichnung UND
        Verkäufer, statt nur beim Preis.

        clubdeckel_artikel_preis entfällt ersatzlos. Ihr Inhalt war nach v98 genau
        ein Basisstand je Artikel mit dem aktuellen Preis — dieselbe Aussage, die
        `clubdeckel_artikel.preis` ohnehin trägt. Es geht also nichts verloren.
        """
        with self.cursor() as cur:
            for spalte in ("stamm_id", "gilt_ab_termin_id"):
                for tbl in ("clubdeckel_gruppe", "clubdeckel_gruppe_history"):
                    cur.execute(f"ALTER TABLE {tbl} "
                                f"ADD COLUMN IF NOT EXISTS {spalte} INTEGER")
            # Jede vorhandene Gruppe ist ihre eigene erste Generation und gilt
            # von Anfang an — rückwirkend gab es keine Stände, die wir kennen.
            cur.execute("UPDATE clubdeckel_gruppe SET stamm_id = id WHERE stamm_id IS NULL")
            cur.execute("UPDATE clubdeckel_gruppe_history SET stamm_id = id "
                        "WHERE stamm_id IS NULL")
            for fn_sql in (_FN_CLUBDECKEL_GRUPPE_AUDIT_INSERT,
                           _FN_CLUBDECKEL_GRUPPE_AUDIT_UPDATE):
                cur.execute(fn_sql)
            for name, target in _CLUBDECKEL_INDEXES:
                if name in ("idx_clubdeckel_gruppe_stamm_id",
                            "idx_clubdeckel_gruppe_gilt_ab"):
                    cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            for sql in _CLUBDECKEL_GRUPPE_STAND_FKS:
                cur.execute(sql)
            # Die Artikel-Preisstände aus v99 sind damit gegenstandslos.
            cur.execute("DROP TABLE IF EXISTS clubdeckel_artikel_preis")
            cur.execute("DROP TABLE IF EXISTS clubdeckel_artikel_preis_history")
            for fn in ("fn_clubdeckel_artikel_preis_audit_insert",
                       "fn_clubdeckel_artikel_preis_audit_update"):
                cur.execute(f"DROP FUNCTION IF EXISTS {fn}()")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 100 WHERE id = 1")

    def _migrate_v100_to_v101(self) -> None:
        """Artikel, die nur der Wart bucht (#167): clubdeckel_artikel.nur_wart.

        Nicht alles im Katalog gehört an den Tresen. „Wäsche" trägt nach dem
        Spiel der Wart für die ein, die mitgemacht haben — als Selbstbedienung
        stünde der Posten dort nur im Weg und wäre falsch klickbar. Solche
        Artikel bleiben im Sortiment (Preis, Stand, Verkäufer wie immer), sind
        aber am Tresen unsichtbar und tauchen nur in der Buchen-Matrix auf.

        Bestand bekommt 0: Was bisher im Katalog stand, stand auch am Tresen.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE clubdeckel_artikel "
                        "ADD COLUMN IF NOT EXISTS nur_wart INTEGER NOT NULL DEFAULT 0")
            cur.execute("ALTER TABLE clubdeckel_artikel_history "
                        "ADD COLUMN IF NOT EXISTS nur_wart INTEGER")
            # Audit-Funktionen kennen die Spaltenliste als f-String — ohne das
            # Neuanlegen schriebe der Trigger weiter ohne nur_wart.
            for fn_sql in (_FN_CLUBDECKEL_ARTIKEL_AUDIT_INSERT,
                           _FN_CLUBDECKEL_ARTIKEL_AUDIT_UPDATE):
                cur.execute(fn_sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 101 WHERE id = 1")

    def _migrate_v101_to_v102(self) -> None:
        """Gäste einladen statt für sie zuzusagen – und das Recht dazu.

        Zwei Dinge für denselben Anlass: die gelegentliche abteilungsübergreifende
        Runde (Vorstand, einmal im Jahr die Abteilungsleiter).

        1. `termin_zusage.antwort` wird nullable: NULL heißt „eingeladen, noch nicht
           geantwortet". Bisher entstand ein Gast nur dadurch, dass jemand FÜR ihn
           zusagte – einladen ließ sich niemand, weil der Gast-Status an der
           Antwortzeile hängt. NULL statt eines vierten Werts 'offen', weil der
           Rest des Hauses „keine Antwort" schon als NULL kennt (answer_for, die
           Gruppe „Offen" im Kader-Dialog) und jeder Vergleich gegen 'zu'/'ab' so
           von selbst richtig bleibt.
        2. Recht 'termine.gaeste_vereinsweit' für Bestands-Admins (Muster v87→v88):
           Wer es hat, darf über die Abteilung der Mannschaft hinaus einladen.
           Admins haben ohnehin implizit alles (User.has_permission) – die Zeile
           hält nur Frischaufbau (_seed_data) und gewachsene DBs deckungsgleich.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE termin_zusage ALTER COLUMN antwort DROP NOT NULL")
            # Der Constraint hieß bisher automatisch nach Tabelle+Spalte; die neue
            # Fassung trägt denselben Namen, damit frisch und migriert gleich aussehen.
            cur.execute("ALTER TABLE termin_zusage "
                        "DROP CONSTRAINT IF EXISTS termin_zusage_antwort_check")
            cur.execute("ALTER TABLE termin_zusage ADD CONSTRAINT termin_zusage_antwort_check "
                        "CHECK (antwort IS NULL OR antwort IN ('zu', 'vielleicht', 'ab'))")
            cur.execute("ALTER TABLE termin_zusage_history ALTER COLUMN antwort DROP NOT NULL")
            cur.execute(
                """
                INSERT INTO user_permissions (user_id, permission, created_by, updated_by)
                SELECT id, %s, 'SYSTEM', 'SYSTEM' FROM users
                WHERE role='admin' AND deleted_at IS NULL
                ON CONFLICT DO NOTHING
                """,
                (_PERM_TERMINE_GAESTE_VEREINSWEIT,),
            )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 102 WHERE id = 1")

    def _migrate_v102_to_v103(self) -> None:
        """Mitgliedsstatus auf 'aktiv'/'passiv' eindampfen (#173).

        `status` beschrieb zwei Dinge auf einmal: die Form der Mitgliedschaft
        (aktiv/passiv) und ob jemand noch dabei ist ('ausgetreten', 'inaktiv').
        Das Zweite steht schon in eintrittsdatum/austrittsdatum – und zwar
        verlässlicher, weil es einen Zeitpunkt kennt. Zwei Quellen für dieselbe
        Aussage gehen irgendwann auseinander; die Statistik trug den Konflikt
        bereits als Kommentar ("wer als 'ausgetreten' geführt wird, aber erst
        künftig geht, ist heute noch dabei"). Eine inaktive Mitgliedschaft gibt es
        im Verein ohnehin nicht.

        Bestand: 'ausgetreten'/'inaktiv' werden zu 'aktiv'. Das ist keine Aussage
        über die Mitgliedschaft – die entscheidet ab jetzt allein das
        Austrittsdatum. Für Zeilen OHNE Austrittsdatum steht danach niemand mehr
        auf „ausgetreten": Sie zählen wieder zum Bestand. Ein Datum zu raten wäre
        schlechter als keines, deshalb wird ihre Zahl nur protokolliert – wer sie
        prüfen will, findet sie über den alten Stand in mitglied_history.

        Der version-Bump ist Absicht: eine fachliche Änderung an der Zeile, die der
        Audit-Trigger festhalten soll.
        """
        with self.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS n FROM mitglied "
                "WHERE status IN ('ausgetreten', 'inaktiv') AND deleted_at IS NULL "
                "AND COALESCE(austrittsdatum, '') = ''"
            )
            ohne_datum = cur.fetchone()["n"]
            cur.execute(
                "UPDATE mitglied SET status = 'aktiv', version = version + 1, "
                "updated_at = CURRENT_TIMESTAMP, updated_by = 'SYSTEM' "
                "WHERE status IN ('ausgetreten', 'inaktiv')"
            )
            umgestellt = cur.rowcount
            cur.execute("ALTER TABLE mitglied DROP CONSTRAINT IF EXISTS mitglied_status_check")
            cur.execute("ALTER TABLE mitglied ADD CONSTRAINT mitglied_status_check "
                        "CHECK (status IN ('aktiv', 'passiv'))")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 103 WHERE id = 1")
        logger.info("Mitgliedsstatus vereinheitlicht: %d Zeilen auf 'aktiv' gesetzt.",
                    umgestellt)
        if ohne_datum:
            logger.warning(
                "%d davon hatten kein Austrittsdatum – sie zählen ab jetzt wieder zum "
                "Bestand. Bitte das Austrittsdatum nachtragen, wo es fehlt.", ohne_datum)

    # Rollen, die früher im Abteilungs-Status steckten. Sie werden zu 'aktiv' –
    # siehe Begründung in _migrate_v103_to_v104.
    _ABGESCHAFFTE_ABTEILUNG_STATUS = ('trainer', 'vorstand', 'ehrenmitglied')

    def _migrate_v103_to_v104(self) -> None:
        """Abteilungs-Status auf 'aktiv'/'passiv' eindampfen.

        `mitglied_abteilung.status` trug zwei Dinge in einem Feld: ob die
        Zuordnung beitragsrelevant ist (aktiv/passiv) und welche Rolle jemand dort
        hat (trainer/vorstand/ehrenmitglied). Weil beides dieselbe Spalte belegte,
        konnte ein „trainer" nicht passiv sein. Rollen gehören zu den Funktionen –
        die kennen Zeitraum, Abteilung und Rechte und werden von den Beitragsregeln
        zeitraumgenau ausgewertet. Der SPG-Import legt Vorstand und Ehrenmitglieder
        ohnehin längst als Funktion an.

        **Bestand wird zu 'aktiv', nicht zu 'passiv'** – das erhält die bisherige
        Abrechnung unverändert: Beitragsfrei war bislang allein 'passiv'
        (`ABTEILUNG_STATUS_BEITRAGSFREI`), jeder andere Wert war beitragspflichtig.
        Auf 'passiv' abzubilden hieße, jemandem den Beitrag stillschweigend zu
        erlassen. Wer wirklich beitragsfrei sein soll, wird danach einzeln
        umgestellt – als Entscheidung, nicht als Nebenwirkung einer Migration.

        Beitragsregeln, die einen wegfallenden Wert in `bedingung_abteilung_status`
        nennen, werden mitgezogen (Wert → 'aktiv', entdoppelt). Ohne das würde die
        Regel **still stumm**: keine Fehlermeldung, nur fehlende Beiträge im
        nächsten Lauf.
        """
        weg = list(self._ABGESCHAFFTE_ABTEILUNG_STATUS)
        with self.cursor() as cur:
            if not self._hat_spalte(cur, 'mitglied_abteilung', 'status'):
                # v105 hat die Spalte bereits entfernt (aus „passiv" wurde eine
                # Funktion) – dann gibt es hier nichts mehr einzudampfen.
                cur.execute("UPDATE schema_version SET version = 104 WHERE id = 1")
                logger.info("Abteilungs-Status: Spalte existiert nicht mehr – übersprungen.")
                return
            cur.execute(
                "SELECT status, COUNT(*) AS n FROM mitglied_abteilung "
                "WHERE status = ANY(%s) AND deleted_at IS NULL GROUP BY status",
                (weg,))
            verteilung = {r["status"]: r["n"] for r in cur.fetchall()}
            cur.execute(
                "UPDATE mitglied_abteilung SET status = 'aktiv', version = version + 1, "
                "updated_at = CURRENT_TIMESTAMP, updated_by = 'SYSTEM' "
                "WHERE status = ANY(%s)", (weg,))
            umgestellt = cur.rowcount

            # Beitragsregeln nachziehen, bevor der CHECK steht.
            cur.execute(
                "SELECT id, bedingung_abteilung_status AS b FROM beitragsregel "
                "WHERE COALESCE(bedingung_abteilung_status, '') <> ''")
            regeln_geaendert = []
            for zeile in cur.fetchall():
                gewaehlt = [s.strip() for s in zeile["b"].split(',') if s.strip()]
                neu = []
                for status in gewaehlt:
                    ersatz = 'aktiv' if status in weg else status
                    if ersatz not in neu:
                        neu.append(ersatz)
                if neu != gewaehlt:
                    regeln_geaendert.append((zeile["id"], zeile["b"], ','.join(neu)))
            for regel_id, _alt, neu_wert in regeln_geaendert:
                cur.execute(
                    "UPDATE beitragsregel SET bedingung_abteilung_status = %s, "
                    "version = version + 1, updated_at = CURRENT_TIMESTAMP, "
                    "updated_by = 'SYSTEM' WHERE id = %s", (neu_wert, regel_id))

            cur.execute("ALTER TABLE mitglied_abteilung "
                        "DROP CONSTRAINT IF EXISTS mitglied_abteilung_status_check")
            cur.execute("ALTER TABLE mitglied_abteilung ADD CONSTRAINT "
                        "mitglied_abteilung_status_check CHECK (status IN ('aktiv', 'passiv'))")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 104 WHERE id = 1")
        logger.info("Abteilungs-Status eingedampft: %d Zeilen auf 'aktiv' gesetzt%s.",
                    umgestellt,
                    (" (" + ", ".join(f"{k}: {v}" for k, v in sorted(verteilung.items())) + ")")
                    if verteilung else "")
        for regel_id, alt_wert, neu_wert in regeln_geaendert:
            logger.warning("Beitragsregel %d: bedingung_abteilung_status '%s' → '%s' "
                           "(sonst hätte die Regel stillschweigend nicht mehr gegriffen).",
                           regel_id, alt_wert, neu_wert)

    def _migrate_v104_to_v105(self) -> None:
        """„Passiv" wird eine Funktion; der Abteilungs-Status fällt weg.

        `mitglied_abteilung.status` war die letzte Aussage im Modell **ohne
        eigenes Datum**. Im Beitragslauf war er ein reines Zeilen-Filter; monats-
        genau wurde die Rechnung erst dadurch, dass man die Zuordnung aufteilte.
        Funktionen dagegen werden längst monatsweise ausgewertet
        (`funktions_monats_restriktion`) und haben einen Abteilungsbezug — „ab
        August passiv in Tischtennis" ist damit direkt ausdrückbar. Für den
        Erfasser ist es dieselbe Logik wie bei Übungsleiter oder Ehrenmitglied.

        Die Wirkung ergibt sich aus dem Abteilungsbezug der **Regel**, nicht aus
        einem Sonderfall: Ausgeschlossen werden nur Regeln mit Abteilung, der
        Vereinsbeitrag läuft weiter. Passiv für eine Abteilung trifft genau deren
        Beitrag; passiv ohne Abteilung alle Abteilungsbeiträge.

        Was die Migration deshalb tut:

        * Je Zuordnung mit `status = 'passiv'` eine Funktions-Zeile `passiv` mit
          derselben Abteilung und demselben Zeitraum.
        * Bestandsregeln umschreiben — und hier **kehrt sich die Bedeutung um**:
          `bedingung_abteilung_status = 'passiv'` ist der reduzierte Passiv-Beitrag,
          der Passive gerade *treffen* soll. Aus ihm wird ein Einschluss, aus dem
          Normalfall eine Ausnahme. Wer das verwechselt, verliert Beiträge.
        * Ein `version`-Bump auf allen Zuordnungen, damit der alte Status in
          `mitglied_abteilung_history` steht, **bevor** die Spalte fällt.
        """
        umgestellt = angelegt = 0
        regeln: list[tuple[int, str, str]] = []
        with self.cursor() as cur:
            cur.execute(_SEED_FUNKTION_PASSIV)
            if not self._hat_spalte(cur, 'mitglied_abteilung', 'status'):
                # Schon gelaufen (oder frisch aufgebaut): nichts zu übertragen.
                cur.execute("UPDATE schema_version SET version = 105 WHERE id = 1")
                return

            # 1) Passiv-Zuordnungen → Funktions-Zeilen (idempotent).
            cur.execute(
                """
                INSERT INTO mitglied_funktion
                    (mitglied_id, abteilung_id, funktion, von, bis, created_by, updated_at, updated_by)
                SELECT ma.mitglied_id, ma.abteilung_id, 'passiv', ma.von, ma.bis,
                       'SYSTEM', CURRENT_TIMESTAMP, 'SYSTEM'
                FROM mitglied_abteilung ma
                WHERE ma.status = 'passiv' AND ma.deleted_at IS NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM mitglied_funktion mf
                    WHERE mf.mitglied_id = ma.mitglied_id AND mf.funktion = 'passiv'
                      AND mf.abteilung_id IS NOT DISTINCT FROM ma.abteilung_id
                      AND mf.deleted_at IS NULL
                  )
                """)
            angelegt = cur.rowcount

            # 2) Alten Stand in die History heben, solange die Spalte noch da ist.
            cur.execute(
                "UPDATE mitglied_abteilung SET version = version + 1, "
                "updated_at = CURRENT_TIMESTAMP, updated_by = 'SYSTEM' "
                "WHERE deleted_at IS NULL")
            umgestellt = cur.rowcount

            # 3) Bestandsregeln auf Bedingung/Ausnahme umschreiben.
            cur.execute(
                "SELECT id, abteilung_id, COALESCE(bedingung_abteilung_status, '') AS b, "
                "       COALESCE(bedingung_funktionen, '{}') AS bf, "
                "       COALESCE(bedingung_abteilung_ids, '{}') AS ba, "
                "       COALESCE(ausnahme_funktionen, '{}') AS af, "
                "       COALESCE(ausnahme_abteilung_ids, '{}') AS aa "
                "FROM beitragsregel WHERE abteilung_id IS NOT NULL AND deleted_at IS NULL")
            for r in cur.fetchall():
                genannt = {s.strip() for s in r['b'].split(',') if s.strip()}
                if genannt == {'passiv'}:
                    ziel, feld = 'Bedingung', 'bedingung'
                    funktionen = list(r['bf']) + ['passiv']
                    abteilungen = list(r['ba']) + [r['abteilung_id']]
                    rest = (list(r['af']), list(r['aa']))
                elif 'passiv' in genannt:
                    continue                      # 'aktiv,passiv' = alle, nichts zu tun
                else:
                    ziel, feld = 'Ausnahme', 'ausnahme'
                    funktionen = list(r['af']) + ['passiv']
                    abteilungen = list(r['aa']) + [r['abteilung_id']]
                    rest = (list(r['bf']), list(r['ba']))
                if feld == 'bedingung':
                    werte = (funktionen, abteilungen, rest[0], rest[1])
                else:
                    werte = (rest[0], rest[1], funktionen, abteilungen)
                cur.execute(
                    "UPDATE beitragsregel SET bedingung_funktionen = %s, "
                    "bedingung_abteilung_ids = %s, ausnahme_funktionen = %s, "
                    "ausnahme_abteilung_ids = %s, version = version + 1, "
                    "updated_at = CURRENT_TIMESTAMP, updated_by = 'SYSTEM' WHERE id = %s",
                    (*werte, r['id']))
                regeln.append((r['id'], r['b'] or '(leer)', ziel))

            # 4) Trigger ohne die Spalten, dann die Spalten selbst.
            cur.execute(_FN_MITGLIED_ABTEILUNG_AUDIT_INSERT)
            cur.execute(_FN_MITGLIED_ABTEILUNG_AUDIT_UPDATE)
            cur.execute(_FN_BEITRAGSREGEL_AUDIT_INSERT)
            cur.execute(_FN_BEITRAGSREGEL_AUDIT_UPDATE)
            cur.execute("ALTER TABLE mitglied_abteilung DROP COLUMN IF EXISTS status")
            cur.execute("ALTER TABLE beitragsregel DROP COLUMN IF EXISTS bedingung_abteilung_status")

            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 105 WHERE id = 1")
        logger.info("Passiv ist jetzt eine Funktion: %d Zuordnungen umgeschrieben, "
                    "%d Passiv-Funktionen angelegt.", umgestellt, angelegt)
        for regel_id, alt_wert, ziel in regeln:
            logger.warning("Beitragsregel %d: Status '%s' → %s 'passiv'.",
                           regel_id, alt_wert, ziel)

    def _migrate_v105_to_v106(self) -> None:
        """Nicht jeder Übungsleiter wird nach Stunden bezahlt (#84).

        Bisher war die Vergütung im Modell eine einzige Multiplikation: erfasste
        Stunden × €/h. Das trifft zwei reale Vereinbarungen nicht — den Monatsfestbetrag
        und den ÜL, der überhaupt nicht über die App abgerechnet wird (Honorarvertrag,
        Lohnbuchhaltung). Beide sollen ihre Stunden trotzdem lückenlos erfassen, weil der
        Stundennachweis für Förderung und Prüfung gebraucht wird — die Aufzeichnung ist
        also gerade *nicht* an die Auszahlung gekoppelt.

        Deshalb bekommt die Vereinbarung (`ul_satz`) eine `verguetungsart`, die allein
        die Betragsformel steuert; Erfassung, Sperr-Wasserzeichen und Workflow bleiben
        für alle Arten identisch. Der Default 'stundensatz' bildet den Altbestand
        unverändert ab — bestehende Sätze und Abrechnungen rechnen weiter wie bisher.

        `ul_abrechnung.verguetungsart` ist der Snapshot beim Einreichen, analog zu
        `verguetung_pro_stunde`: Ändert sich die Vereinbarung später, darf sich eine
        bestätigte Abrechnung nicht rückwirkend verwandeln.

        Dazu kommt `verguetung_monate` — die Bemessungsgrundlage der Pauschale. Sie steht
        hier und nicht in einer Formel, weil sie von den *anderen* Abrechnungen des ÜL
        abhängt: Ein Kalendermonat darf nur einmal vergütet werden, auch wenn zwei
        Abrechnungen hineinragen (15.05.–15.06. und 16.06.–10.07. sind drei Monate, nicht
        vier). Diese Abgrenzung ist zum Zeitpunkt des Einreichens entschieden und muss
        danach fest stehen, sonst verschöbe eine spätere Nachbarabrechnung den Betrag.

        Zusätzlich wird `ul_satz.lizenz_klassifikation` nullable (NULL = gilt für beide).
        Die Spalte war als Pflichtfeld gedacht, solange jeder Satz ein €/h-Satz war und
        die Lizenz den Satz bestimmte. Bei einer individuellen Festbetrags-Vereinbarung
        ist sie dagegen eine Falle: Läuft die Trainerlizenz aus, greift der Satz nicht
        mehr und die Auflösung fällt still auf den vereinsweiten Stundensatz zurück.
        Bestandszeilen behalten ihren Wert, ein exakter Treffer gewinnt weiterhin.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE ul_satz ADD COLUMN IF NOT EXISTS "
                        "verguetungsart TEXT NOT NULL DEFAULT 'stundensatz'")
            cur.execute("ALTER TABLE ul_satz_history ADD COLUMN IF NOT EXISTS "
                        "verguetungsart TEXT")
            cur.execute("ALTER TABLE ul_abrechnung ADD COLUMN IF NOT EXISTS "
                        "verguetungsart TEXT NOT NULL DEFAULT 'stundensatz'")
            cur.execute("ALTER TABLE ul_abrechnung ADD COLUMN IF NOT EXISTS "
                        "verguetung_monate INTEGER")
            cur.execute("ALTER TABLE ul_abrechnung_history ADD COLUMN IF NOT EXISTS "
                        "verguetungsart TEXT")
            cur.execute("ALTER TABLE ul_abrechnung_history ADD COLUMN IF NOT EXISTS "
                        "verguetung_monate INTEGER")
            cur.execute("ALTER TABLE ul_satz ALTER COLUMN lizenz_klassifikation DROP NOT NULL")
            cur.execute("ALTER TABLE ul_satz ALTER COLUMN lizenz_klassifikation DROP DEFAULT")
            # Audit-Funktionen neu schreiben – sonst fehlt die neue Spalte in der History.
            for fn_sql in (_FN_UL_SATZ_AUDIT_INSERT, _FN_UL_SATZ_AUDIT_UPDATE,
                           _FN_UL_ABRECHNUNG_AUDIT_INSERT, _FN_UL_ABRECHNUNG_AUDIT_UPDATE):
                cur.execute(fn_sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 106 WHERE id = 1")

    def _migrate_v106_to_v107(self) -> None:
        """Gesperrte Chips sollen auch an ihren Türen als gesperrt zu erkennen sein.

        `sync_status` beantwortet die Frage „steht an dieser Tür, was stehen soll?".
        Beim Sperren eines Chips schrieb der Dienst dort bisher 'aktiv' – fachlich
        richtig (der Cloud-Write ist durch), für den Leser aber die falsche Auskunft:
        In der Türliste eines verlorenen Chips stand an jeder Zeile „aktiv", obwohl
        die Karte am Schloss ein abgelaufenes Fenster trägt und nichts mehr öffnet.

        Ab jetzt schreibt `chip_status_setzen` dort 'gesperrt' (der Wert war längst
        vorgesehen — `user_has_valid_for_schloss` filtert ihn bereits heraus). Diese
        Migration zieht die Zeilen nach, die vor der Änderung gesperrt wurden; Zeilen
        ohne Karte am Schloss ('pending') und Fehlerzeilen bleiben, wie sie sind, denn
        die sagen bereits etwas anderes und Wichtigeres.
        """
        with self.cursor() as cur:
            cur.execute(
                """
                UPDATE tuer_berechtigung b
                SET sync_status = 'gesperrt', version = b.version + 1,
                    updated_at = CURRENT_TIMESTAMP, updated_by = 'SYSTEM'
                FROM schluessel_chip c
                WHERE c.id = b.chip_id
                  AND c.status <> 'aktiv'
                  AND c.deleted_at IS NULL
                  AND b.sync_status = 'aktiv'
                  AND b.ttlock_card_id IS NOT NULL
                  AND b.deleted_at IS NULL
                """
            )
            if cur.rowcount:
                logger.info("Migration v107: %d Berechtigungen gesperrter Chips "
                            "auf sync_status='gesperrt' gesetzt.", cur.rowcount)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 107 WHERE id = 1")

    def _migrate_v107_to_v108(self) -> None:
        """Interne Tickets (#178): ein Ticket kann als „nur intern" gekennzeichnet werden.

        Bis hierher durfte jeder angemeldete Benutzer jedes Ticket lesen — die
        Bereichs-ACL regelte nur das Schreiben und Schließen. Wer etwas Heikles
        melden wollte (Personal, Beschwerde über eine Person, Sicherheitslücke),
        hatte keine Möglichkeit dazu. `intern` schließt das: gesetzt, sehen das
        Ticket nur noch Melder, Zugewiesener, die am Bereich Berechtigten und
        Admins.

        Bestandstickets bleiben ausdrücklich offen (DEFAULT FALSE) — die Spalte
        schränkt nichts nachträglich ein, sie schafft nur die Möglichkeit.
        """
        with self.cursor() as cur:
            cur.execute(
                "ALTER TABLE tickets "
                "ADD COLUMN IF NOT EXISTS intern BOOLEAN NOT NULL DEFAULT FALSE"
            )
            # In der History bewusst NULL-bar und ohne Default: Zeilen, die vor
            # dieser Migration entstanden sind, wissen nichts über `intern`, und
            # ein aufgedrücktes FALSE würde behaupten, jemand hätte das damals so
            # entschieden. Der Verlauf im Frontend liest NULL wie „nicht intern".
            cur.execute(
                "ALTER TABLE tickets_history ADD COLUMN IF NOT EXISTS intern BOOLEAN"
            )
            # Die Audit-Funktionen müssen die neue Spalte mitschreiben, sonst
            # fehlt sie im Verlauf (Fresh == Migriert).
            cur.execute(_FN_TICKETS_AUDIT_INSERT)
            cur.execute(_FN_TICKETS_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 108 WHERE id = 1")

    def _migrate_v108_to_v109(self) -> None:
        """Standard-Kreditor für den FBASC-Export der Rechnungen.

        Der Rechnungs-Export lieferte bisher einen Belegstapel plus `uebersicht.csv`;
        die Buchungszeile entstand von Hand in der Fibu. Jetzt rendert er wie
        Kassenbuch und Sollstellungen eine `fbasc.hia` – eine freigegebene Rechnung
        ist eine Verbindlichkeit: Aufwand (Kategorie-Sachkonto) im Soll gegen
        Kreditor im Haben.

        Für eine Erstattung an ein Mitglied ist der Kreditor dessen Personenkonto
        aus `ul_kreditor_konto_basis` + Mitgliedsnummer – dieselbe Person hat nur
        ein Kreditorkonto, gleich ob sie Honorar oder Auslagen bekommt. Geht das
        Geld nicht an den Einreicher, greift dieser eine Standard-Kreditor: Ein
        externer Aussteller hat weder Mitgliedsnummer noch Stammsatz in der App.
        Gepflegt wird der Wert im Rechnungs-Bereich, nicht auf der Fibu-Seite –
        wer Rechnungen verwaltet, braucht dafür kein Fibu-Export-Recht.

        Bewusst ohne Vorbelegung: Ein geratener Kontenrahmen-Wert wäre schlimmer als
        keiner – ohne gesetztes Konto verweigert der Export den Lauf mit einer
        klaren Meldung, statt auf ein falsches Konto zu buchen.
        """
        with self.cursor() as cur:
            for tbl in ('fibu_einstellungen', 'fibu_einstellungen_history'):
                cur.execute(
                    f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS rechnung_kreditor_konto TEXT"
                )
            # Audit-Funktionen neu erzeugen, sonst fehlt die Spalte in der History
            # (Fresh == Migriert).
            cur.execute(_FN_FIBU_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_FIBU_EINSTELLUNGEN_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 109 WHERE id = 1")

    def _migrate_v109_to_v110(self) -> None:
        """Akku-Überwachung der Schlösser meldet sich selbst per Ticket.

        Der Akkustand kam mit jedem Inventar-Sync herein und stand in der Liste;
        gehandelt hat trotzdem nur, wer hinschaute. Ab hier legt die App unterhalb
        einer einstellbaren Schwelle selbst ein internes Ticket im konfigurierten
        Bereich an – und zwar genau eines je Entladung, nicht eines je Sync-Lauf
        (Merker `tuer_schloss.akku_ticket_id`, zurückgesetzt beim Batteriewechsel).

        Ohne hinterlegten Ticket-Bereich passiert nichts: Die Funktion ist nach der
        Migration aus, bis jemand sie im Bereich Schließanlage einrichtet.

        Damit die App überhaupt melden kann, wird außerdem `tickets.gemeldet_von`
        optional: Hinter einem automatischen Ticket steht kein Mensch.

        DDL geteilt mit dem Frischaufbau (_ZUTRITT_AKKU_TICKET_SQL,
        _DDL_SCHLIESSANLAGE_EINSTELLUNGEN); die Audit-Funktion von `tuer_schloss`
        wird neu erzeugt, sonst fehlte die neue Spalte in der History.
        """
        with self.cursor() as cur:
            for sql in _ZUTRITT_AKKU_TICKET_SQL:
                cur.execute(sql)
            cur.execute(_DDL_SCHLIESSANLAGE_EINSTELLUNGEN)
            # Ein Ticket, das die App selbst schreibt, hat keinen Melder. Bisher war
            # `gemeldet_von` NOT NULL – ein Platzhalter-Benutzer an dieser Stelle wäre
            # eine Behauptung über einen Menschen (samt dessen Benachrichtigungen und
            # Leserecht am internen Ticket). Bestandstickets bleiben unberührt.
            cur.execute("ALTER TABLE tickets ALTER COLUMN gemeldet_von DROP NOT NULL")
            cur.execute(_FN_TUER_SCHLOSS_AUDIT_INSERT)
            cur.execute(_FN_TUER_SCHLOSS_AUDIT_UPDATE)
            cur.execute(_FN_SCHLIESSANLAGE_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_SCHLIESSANLAGE_EINSTELLUNGEN_AUDIT_UPDATE)
            for name, event, table, fn in _SCHLIESSANLAGE_EINSTELLUNGEN_TRIGGERS:
                cur.execute(f"""
                    CREATE OR REPLACE TRIGGER {name}
                    AFTER {event} ON {table}
                    FOR EACH ROW EXECUTE FUNCTION {fn}();
                """)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 110 WHERE id = 1")

    def _migrate_v110_to_v111(self) -> None:
        """Die Fristen der Ticket-Erinnerungen werden einstellbar (#179-Nachgang).

        Seit #179 mahnt der Sidecar-Lauf Tickets an, die noch NIEMAND geöffnet hat.
        Der zweite Fall kommt jetzt dazu: gelesen, vielleicht sogar angefasst – und
        dann liegen geblieben. Beide Fristen standen als Konstanten im Code; wie
        lange „zu lange" ist, weiß aber nicht der Code, sondern wer die Tickets
        bearbeitet. Ab hier stehen sie in `ticket_erinnerung_einstellungen`
        (Single-Row, id=1) und lassen sich in der Ticket-Verwaltung setzen.

        Die Vorgabewerte der neuen Zeile sind exakt die bisherigen Konstanten
        (Sicherheit/Hoch 1 Tag, Normal 3, Niedrig 7, Wiederholung 7) – nach der
        Migration mahnt der Lauf also unverändert weiter. Neu ist allein der
        Stillstands-Zweig, der mit 3/7/28/28 Tagen startet.

        DDL geteilt mit dem Frischaufbau (_DDL_TICKET_ERINNERUNG_EINSTELLUNGEN).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_TICKET_ERINNERUNG_EINSTELLUNGEN)
            cur.execute(_FN_TICKET_ERINNERUNG_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_TICKET_ERINNERUNG_EINSTELLUNGEN_AUDIT_UPDATE)
            for name, event, table, fn in _TICKET_ERINNERUNG_EINSTELLUNGEN_TRIGGERS:
                cur.execute(f"""
                    CREATE OR REPLACE TRIGGER {name}
                    AFTER {event} ON {table}
                    FOR EACH ROW EXECUTE FUNCTION {fn}();
                """)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 111 WHERE id = 1")

    def _migrate_v111_to_v112(self) -> None:
        """Vorlauf der Termin-Erinnerungen wird einstellbar (#95-Nachgang).

        Neu ist der Erinnerungslauf zu Terminen: Wer bis kurz vor dem Termin keine
        Meldung abgegeben hat, wird daran erinnert (termin_erinnerung_service,
        Sidecar `termin-erinnerung`). Wann das passiert, gehört nicht in den Code –
        drei Tage Vorlauf passen dem einen Verein, dem nächsten fünf. Ab hier steht
        es in `termin_erinnerung_einstellungen` (Single-Row, id=1) und lässt sich in
        den Terminen unter „Erinnerungen" setzen.

        Die neue Zeile startet mit den Vorgabewerten 3 und 1 Tag Vorlauf und aktiv –
        wer das nicht will, schaltet es dort ab. Es gibt nichts zu übernehmen: Vor
        dieser Version hat niemand an Termine erinnert.

        DDL geteilt mit dem Frischaufbau (_DDL_TERMIN_ERINNERUNG_EINSTELLUNGEN).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_TERMIN_ERINNERUNG_EINSTELLUNGEN)
            cur.execute(_FN_TERMIN_ERINNERUNG_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_TERMIN_ERINNERUNG_EINSTELLUNGEN_AUDIT_UPDATE)
            for name, event, table, fn in _TERMIN_ERINNERUNG_EINSTELLUNGEN_TRIGGERS:
                cur.execute(f"""
                    CREATE OR REPLACE TRIGGER {name}
                    AFTER {event} ON {table}
                    FOR EACH ROW EXECUTE FUNCTION {fn}();
                """)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 112 WHERE id = 1")

    def _migrate_v112_to_v113(self) -> None:
        """Erinnerung am Spieltag selbst (#95-Nachgang, zweiter Aufschlag).

        v112 erinnert nur mit Vorlauf und schweigt am Termintag – aus der Idee,
        dass die Meldung dann fürs Planen zu spät kommt. Der erste Praxistag hat
        das widerlegt: Ein Lauf um 9 Uhr erreicht ein Spiel um 18 Uhr früh genug,
        um noch zu- oder abzusagen, und genau dort zählt jeder Kopf. Beim Training
        stimmt der alte Gedanke weiterhin, deshalb gilt die Stufe NUR für Spiele
        (und nur, solange der Anpfiff noch bevorsteht – s. termin_erinnerung_service).

        Neue Spalte `spieltag_aktiv` in Tabelle und History, Vorgabe an. Die
        Audit-Funktionen müssen mit: Sie sind f-Strings über
        _TERMIN_ERINNERUNG_EINSTELLUNGEN_COLS – wer nur die Tabelle erweitert,
        bekommt eine History, die die neue Spalte nie mitschreibt, ohne dass
        irgendetwas kracht.

        DDL/Funktionen geteilt mit dem Frischaufbau (Fresh == Migriert).
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE termin_erinnerung_einstellungen "
                        "ADD COLUMN IF NOT EXISTS spieltag_aktiv BOOLEAN NOT NULL "
                        "DEFAULT TRUE")
            cur.execute("ALTER TABLE termin_erinnerung_einstellungen_history "
                        "ADD COLUMN IF NOT EXISTS spieltag_aktiv BOOLEAN")
            cur.execute(_FN_TERMIN_ERINNERUNG_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_TERMIN_ERINNERUNG_EINSTELLUNGEN_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 113 WHERE id = 1")

    def _migrate_v113_to_v114(self) -> None:
        """Sammlungen/Events der Teamkasse (#181).

        Eine einmalige Umlage auf den Kader — „60. Geburtstag Klaus: 5 € von
        allen". Neu sind clubdeckel_event (Name, Betrag je Kopf, das ausgenommene
        Mitglied, für das gesammelt wird) und clubdeckel_event_opt_out (der
        generelle „macht bei Sammlungen nicht mit"-Haken je Mitglied, am DECKEL
        statt am Event), jeweils mit History und Audit-Triggern.

        An clubdeckel_buchung kommt event_id dazu, und der typ-CHECK bekommt
        'event'. Die Audit-Funktionen der Buchung müssen mit: Sie sind f-Strings
        über _CLUBDECKEL_BUCHUNG_COLS — wer nur die Tabelle erweitert, bekommt
        eine History, die die neue Spalte nie mitschreibt, ohne dass irgendetwas
        kracht.

        DDL/Funktionen/Indizes geteilt mit dem Frischaufbau (Fresh == Migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_CLUBDECKEL_EVENT)
            for sql in _CLUBDECKEL_BUCHUNG_EVENT_DDL:
                cur.execute(sql)
            for fn_sql in (*_CLUBDECKEL_EVENT_FNS,
                           _FN_CLUBDECKEL_BUCHUNG_AUDIT_INSERT,
                           _FN_CLUBDECKEL_BUCHUNG_AUDIT_UPDATE):
                cur.execute(fn_sql)
            for name, ereignis, tabelle, fn in _CLUBDECKEL_EVENT_TRIGGERS:
                cur.execute(f"CREATE OR REPLACE TRIGGER {name} AFTER {ereignis} "
                            f"ON {tabelle} FOR EACH ROW EXECUTE FUNCTION {fn}();")
            for name, ziel in _CLUBDECKEL_EVENT_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {ziel}")
            for sql in _CLUBDECKEL_EVENT_UNIQUE_INDEXES:
                cur.execute(sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 114 WHERE id = 1")

    def _migrate_v114_to_v115(self) -> None:
        """Stichtag am Anfangsbestand einer Kasse (#189).

        Die Alters-Archivierung schiebt Kassenbuchungen nach zehn Jahren in den
        Papierkorb; der Bestand rechnet aber nur über aktive Buchungen. Ohne
        Gegenmaßnahme springt der Kassenbestand beim ersten Prune-Lauf um die
        Summe der archivierten Buchungen. Die Summe wandert deshalb künftig in
        ``anfangsbestand_cent`` — und damit dieser Wert nicht mehr als „so viel
        lag am ersten Tag in der Kasse" missverstanden (und von Hand überschrieben)
        wird, merkt sich ``anfangsbestand_ab``, ab wann er gilt.

        Nur eine neue, nullbare Spalte auf kassen + History. Die Audit-Funktionen
        müssen mit: Sie zählen ihre Spalten einzeln auf, wer nur die Tabelle
        erweitert, bekommt eine History, die die neue Spalte nie mitschreibt.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE kassen ADD COLUMN IF NOT EXISTS anfangsbestand_ab TEXT")
            cur.execute("ALTER TABLE kassen_history ADD COLUMN IF NOT EXISTS anfangsbestand_ab TEXT")
            cur.execute(_FN_KASSEN_AUDIT_INSERT)
            cur.execute(_FN_KASSEN_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 115 WHERE id = 1")

    def _migrate_v115_to_v116(self) -> None:
        """Verbergen eines Tickets als Batch mit Wiederherstellung (#190).

        Bisher setzte `mark_ticket_deleted` nur das Ticket auf `deleted_at` — die
        Kommentare, Anhänge und Teilnehmer blieben aktiv, damit `restore_ticket`
        das Ticket vollständig zurückbringt. Die Absicht war richtig, die Folge
        nicht: Tor 4 des Prune fragt `NOT EXISTS` OHNE `deleted_at`-Filter, also
        nach der PHYSISCHEN Existenz einer Kind-Zeile. Ein aktiv gebliebenes Kind
        hielt das verborgene Ticket damit dauerhaft im Papierkorb — es wurde nie
        endgültig gelöscht, und niemandem fiel es auf.

        `loesch_ref` löst beides zugleich, wie bei der Teamkasse (v76): Die
        Kaskade markiert Ticket und Kinder mit derselben UUID, `restore`
        reaktiviert exakt diesen Batch. Vorher einzeln gelöschte Kommentare
        bleiben dabei korrekt gelöscht — genau deshalb reicht kein pauschales
        „alles wieder an".

        Der Bestand wird mitrepariert: Jedes schon verborgene Ticket bekommt
        nachträglich eine `loesch_ref`, seine noch aktiven Kinder werden
        nachgezogen. Ohne diesen Schritt blieben genau die Tickets für immer
        hängen, für die das Ticket geschrieben wurde.
        """
        with self.cursor() as cur:
            for table in _TICKET_LOESCH_REF_TABLES:
                cur.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS loesch_ref TEXT")
            for name, ziel in _TICKET_LOESCH_REF_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {ziel}")

            # Bestand: verborgene Tickets ohne Batch-Marker nachziehen. KEIN
            # version-Bump am Ticket selbst – an ihm ändert sich fachlich nichts,
            # und `loesch_ref` steht ohnehin nicht in der History; ein Bump
            # erzeugte nur eine inhaltsgleiche History-Zeile.
            cur.execute("""
                UPDATE tickets
                SET loesch_ref = replace(gen_random_uuid()::text, '-', '')
                WHERE deleted_at IS NOT NULL AND loesch_ref IS NULL
            """)
            # Die Kinder erben Zeitpunkt und Urheber vom Ticket: Sie sind mit ihm
            # verschwunden, nicht heute. So stimmt auch ihre Prune-Frist.
            for table, bump in (("ticket_kommentare", True), ("ticket_teilnehmer", True),
                                ("ticket_anhaenge", False)):
                # k.version qualifizieren: tickets führt die Spalte auch.
                version = ", version = k.version + 1" if bump else ""
                cur.execute(f"""
                    UPDATE {table} k
                    SET deleted_at = t.deleted_at, deleted_by = t.deleted_by,
                        loesch_ref = t.loesch_ref{version}
                    FROM tickets t
                    WHERE k.ticket_id = t.id
                      AND t.deleted_at IS NOT NULL AND t.loesch_ref IS NOT NULL
                      AND k.deleted_at IS NULL
                """)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 116 WHERE id = 1")

    def _migrate_v116_to_v117(self) -> None:
        """Saldovortrag im Teamkassen-Ledger (#187).

        Der Saldo eines Mitglieds ist `SUM(betrag)` über seine AKTIVEN Zeilen —
        es gibt keinen Periodenabschluss. Alte Buchungen zu entfernen verschiebt
        deshalb den Saldo, lautlos und ohne dass eine Buchung fehlte. Genau
        darum stand `clubdeckel_buchung` als einzige Bewegungstabelle ohne
        Alters-Regel da, und über Tor 4 (`NOT EXISTS` ohne `deleted_at`-Filter)
        hielt jede je gebuchte Zeile ihr Mitglied dauerhaft im Papierkorb fest.

        Der neue Buchungstyp 'vortrag' löst das: Ein Abschlusslauf fasst die
        fälligen Zeilen je Mitglied und Deckel zu einer Zeile zusammen, die
        exakt ihre Summe trägt. `vortrag_ref` markiert, welche Zeilen zu
        welchem Abschluss gehören — und ist zugleich die Sperre gegen
        `restore`, das ihren Betrag sonst ein zweites Mal in den Saldo rechnete.

        Rein strukturell: Es entstehen keine Vortragszeilen, der Bestand bleibt
        unangetastet. Den ersten Abschluss löst der Admin über die
        Datenbereinigungs-Seite aus.
        """
        with self.cursor() as cur:
            for sql in _CLUBDECKEL_BUCHUNG_VORTRAG_DDL:
                cur.execute(sql)
            for name, ziel in _CLUBDECKEL_VORTRAG_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {ziel}")
            for sql in _CLUBDECKEL_VORTRAG_UNIQUE_INDEXES:
                cur.execute(sql)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 117 WHERE id = 1")

    def _migrate_v117_to_v118(self) -> None:
        """Neues Recht `spielstaetten.belegung` (#152).

        Reine Rechte-Migration, kein Schema. Der Belegungsplan zeigt, wer wann auf
        welchem eigenen Platz ist — quer über alle Mannschaften und damit über alle
        Abteilungen. Gedacht für Platzwarte, die weder Termine verwalten noch
        Stammdaten pflegen müssen.

        Nachgezogen wird nur für Admins (analog Frisch-Seed). Wer
        `spielstaetten.verwalten` oder `termine.verwalten` hält, sieht den Plan
        ohnehin, weil der Endpoint beide als Obermenge akzeptiert — dasselbe Muster,
        mit dem `system.config` bei den Spielstätten-Stammdaten weitergilt. Ein
        zweiter Eintrag in `user_permissions` brächte dort nichts als Rauschen in der
        Rechte-Matrix.
        """
        with self.cursor() as cur:
            cur.execute(
                """
                INSERT INTO user_permissions (user_id, permission, created_by, updated_by)
                SELECT id, %s, 'SYSTEM', 'SYSTEM' FROM users
                WHERE role = 'admin' AND deleted_at IS NULL
                ON CONFLICT DO NOTHING
                """,
                (_PERM_SPIELSTAETTEN_BELEGUNG,),
            )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 118 WHERE id = 1")

    def _migrate_v118_to_v119(self) -> None:
        """Spitzname je Kader-Zuordnung (#194).

        Wie eine Mannschaft ihre Leute nennt, ist eine mannschaftsinterne
        Angelegenheit — deshalb hängt der Spitzname am Kader-Eintrag und nicht am
        Mitglied. Das hat zwei Gründe, und beide sind Rechte-Gründe:

        * Pflegen darf ihn damit genau der, der ihn kennt: Betreuer und
          Übungsleiter der Mannschaft über das Kader-Schreibrecht, das sie
          ohnehin haben (backend/api/mannschaften.py::_require_kader_write).
          Ein Feld am `mitglied` wäre ein Personen-Stammdatum und bräuchte
          `personen.write` — für die vielen Mitglieder ohne App-Konto bliebe es
          leer, weil ausgerechnet die Mannschaft es nicht eintragen könnte.
        * Er kann nicht in die Vereinsunterlagen auswandern. Rechnungen, SEPA,
          Fibu und Beitragslisten lesen das Mitglied, nie den Kader — ein
          Spitzname landet dort also gar nicht erst.

        Bewusst KEINE eigene Tabelle: `mitglied_mannschaft` ist bereits
        soft-delete-, History- und Prune-geführt (PRUNE_REGISTRY-Eintrag samt
        ChildRefs unter Mannschaft und Mitglied), eine neue Tabelle für ein
        einzelnes Textfeld brächte nur denselben Apparat noch einmal. Der Preis
        steht in mitglied_mannschaft_repository.set_spitzname: Wer die
        Mannschaft verlässt und später zurückkommt, bekommt eine neue Zuordnung
        und damit einen leeren Spitznamen.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE mitglied_mannschaft ADD COLUMN IF NOT EXISTS spitzname TEXT")
            cur.execute("ALTER TABLE mitglied_mannschaft_history ADD COLUMN IF NOT EXISTS spitzname TEXT")
            # Die Audit-Trigger schreiben die neue Spalte erst mit, wenn ihre
            # Funktionen neu angelegt sind — sonst fehlte sie in jeder History-Zeile.
            cur.execute(_FN_MITGLIED_MANNSCHAFT_AUDIT_INSERT)
            cur.execute(_FN_MITGLIED_MANNSCHAFT_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 119 WHERE id = 1")

    def _migrate_v119_to_v120(self) -> None:
        """Sync-Takt der Schließanlage wird in der App eingestellt (#61).

        Sicherheits-Alarme der Schlösser (Sabotage, mehrfach falscher Passcode)
        kommen ausschließlich über den Log-Sync herein — bis dahin weiß die App
        nichts von ihnen. Wie schnell sie ankommen, hing bisher an
        `TTLOCK_SYNC_INTERVAL_HOURS` in der `.env`: änderbar nur für den, der an
        die Datei und an einen Container-Neustart kommt. Das ist die falsche
        Hürde für eine Frage, die der Verein beantworten sollte.

        Deshalb zwei Spalten neben der Akku-Schwelle, mit demselben Recht
        (`schliessanlage.verwalten`) und derselben History:

        * `sync_intervall_stunden` — Takt des vollen Laufs (Inventar, IC-Karten,
          Credential-Mirror, Soll-Ist-Abgleich, Akku-Tickets, Logs).
        * `logs_intervall_minuten` — Takt des reinen Log-Laufs dazwischen. Der
          holt nur Zutrittslogs und trägt damit die Alarme, ohne die teuren
          Inventar-Abfragen mitzuziehen.

        Der Sidecar ruft dafür `tools/zutritt_sync.py --wenn-faellig` in einem
        festen kurzen Takt; entschieden wird gegen die beiden neuen Merker in
        `ttlock_konto` (`letzter_voll_sync_at`, `letzter_log_sync_at`). Die
        bestehende Spalte `letzter_sync_at` bleibt, was sie war: der Zeitpunkt
        des letzten erfolgreichen Syncs für die Anzeige auf der Seite.

        Bestehende Installationen behalten ihren Takt: Der Startwert kommt aus
        der bisher gesetzten Env, auf den erlaubten Bereich begrenzt. Ab dann
        ist die DB die Wahrheit und die Env nur noch der Startwert eines
        Frischaufbaus.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE schliessanlage_einstellungen ADD COLUMN IF NOT EXISTS "
                        "sync_intervall_stunden INTEGER NOT NULL DEFAULT 4")
            cur.execute("ALTER TABLE schliessanlage_einstellungen ADD COLUMN IF NOT EXISTS "
                        "logs_intervall_minuten INTEGER NOT NULL DEFAULT 15")
            cur.execute("ALTER TABLE schliessanlage_einstellungen_history ADD COLUMN IF NOT EXISTS "
                        "sync_intervall_stunden INTEGER")
            cur.execute("ALTER TABLE schliessanlage_einstellungen_history ADD COLUMN IF NOT EXISTS "
                        "logs_intervall_minuten INTEGER")
            cur.execute("ALTER TABLE ttlock_konto ADD COLUMN IF NOT EXISTS letzter_voll_sync_at TEXT")
            cur.execute("ALTER TABLE ttlock_konto ADD COLUMN IF NOT EXISTS letzter_log_sync_at TEXT")
            # Ohne neu angelegte Audit-Funktionen fehlten die beiden Spalten in
            # jeder künftigen History-Zeile.
            cur.execute(_FN_SCHLIESSANLAGE_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_SCHLIESSANLAGE_EINSTELLUNGEN_AUDIT_UPDATE)
            # Startwert aus der bisherigen Env übernehmen (Grenzen wie in
            # app/models/schliessanlage.py: 1–6 h bzw. 5–240 min). Bewusst ohne
            # version-Bump: Das ist keine Änderung durch einen Menschen und
            # gehört nicht in die History.
            stunden = _env_int_begrenzt("TTLOCK_SYNC_INTERVAL_HOURS", 4, 1, 6)
            minuten = _env_int_begrenzt("TTLOCK_LOGS_INTERVAL_MINUTES", 15, 5, 240)
            cur.execute(
                "UPDATE schliessanlage_einstellungen "
                "SET sync_intervall_stunden = %s, logs_intervall_minuten = %s WHERE id = 1",
                (stunden, minuten),
            )
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 120 WHERE id = 1")

    def _migrate_v120_to_v121(self) -> None:
        """14-täglicher Takt für Terminserien (#95-Nachgang).

        Der Platzbelegungsplan tauscht mittwochs zwei Mannschaften wochenweise
        zwischen den beiden Plätzen. Als wöchentliche Serie ist das nicht
        abbildbar — bisher blieb nur, jede zweite Instanz von Hand umzustellen,
        und zwar nach jeder Planverlängerung erneut.

        Deshalb `intervall_wochen` an der Serie: 1 = wöchentlich (der Bestand,
        daher DEFAULT 1 statt Datenmigration), 2 = 14-täglich. Zusammen mit
        `start_datum` ergibt das Wochentag UND Phase, sodass sich der Tausch als
        zwei um eine Woche versetzte Serien abbilden lässt.

        Die Audit-Funktion wird neu erzeugt, NACHDEM die History-Tabelle die
        Spalte hat — sonst schriebe der Trigger weiter den alten Spaltensatz und
        der Takt fehlte in jeder künftigen History-Zeile (wie bei
        spielstaette_id in v80). DDL/CHECK sind mit dem Frischaufbau geteilt.
        """
        with self.cursor() as cur:
            for sql in _TERMIN_SERIE_INTERVALL_SQL:
                cur.execute(sql)
            cur.execute(_FN_TERMIN_SERIE_AUDIT_INSERT)
            cur.execute(_FN_TERMIN_SERIE_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 121 WHERE id = 1")

    def _migrate_v121_to_v122(self) -> None:
        """Uhrzeit der Erinnerungsläufe (#95-/#179-Nachgang).

        Bisher stand nur der Abstand zweier Läufe fest (`*_INTERVAL_HOURS`,
        Vorgabe 24 h). WANN am Tag gelaufen wird, ergab sich daraus nicht: Der
        Takt hing am ersten Lauf nach dem Update und blieb auf dessen zufälliger
        Uhrzeit stehen. Für die Spieltags-Stufe ist das keine Kleinigkeit – sie
        geht nur raus, solange der Anpfiff noch bevorsteht (v113), fällt der Lauf
        also nachmittags, fällt sie für Vormittagsspiele ersatzlos aus.

        Deshalb `lauf_stunde` in beiden Erinnerungs-Einstellungen: Der Lauf
        startet frühestens zu dieser vollen Stunde (Ortszeit des Containers), und
        der Abstand zählt ab ihr statt ab der tatsächlichen Startzeit – ein
        verspäteter Lauf zieht den nächsten damit nicht mit (s. lauf_takt).
        Vorgabe 7: früh genug vor dem ersten Anpfiff, spät genug, dass niemand
        nachts eine Push-Nachricht bekommt.

        Die Uhrzeit steht in der App und nicht in der Env, weil sie den Verein
        betrifft und nicht den Betrieb – anders als die Frequenz, die weiter im
        Container-Takt bleibt.

        Die Audit-Funktionen werden neu erzeugt, NACHDEM beide History-Tabellen
        die Spalte haben: Sie sind f-Strings über die `*_COLS`-Konstanten, und wer
        nur die Tabelle erweitert, bekommt eine History, die die neue Spalte nie
        mitschreibt, ohne dass irgendetwas kracht (dieselbe Falle wie in v113).

        DDL/CHECK geteilt mit dem Frischaufbau (Fresh == Migriert); den
        Constraint-Namen vergibt Postgres in beiden Pfaden gleich.
        """
        with self.cursor() as cur:
            for tabelle in ('termin_erinnerung_einstellungen',
                            'ticket_erinnerung_einstellungen'):
                cur.execute(f"ALTER TABLE {tabelle} ADD COLUMN IF NOT EXISTS "
                            f"lauf_stunde INTEGER NOT NULL DEFAULT 7 "
                            f"CHECK (lauf_stunde BETWEEN 0 AND 23)")
                cur.execute(f"ALTER TABLE {tabelle}_history "
                            f"ADD COLUMN IF NOT EXISTS lauf_stunde INTEGER")
            cur.execute(_FN_TERMIN_ERINNERUNG_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_TERMIN_ERINNERUNG_EINSTELLUNGEN_AUDIT_UPDATE)
            cur.execute(_FN_TICKET_ERINNERUNG_EINSTELLUNGEN_AUDIT_INSERT)
            cur.execute(_FN_TICKET_ERINNERUNG_EINSTELLUNGEN_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 122 WHERE id = 1")

    def _migrate_v122_to_v123(self) -> None:
        """Ticket-Bereiche tragen ihre Sonderrolle selbst (Hilfeseite / Screenshot).

        Zwei Stellen mussten „ihren" Bereich bisher am Namen erkennen: der
        Melde-Dialog schaltete das Screenshot-Angebot über
        `name.toLowerCase().includes('vtb-app')`, und der Anlaufstellen-Hinweis am
        Fuß der neuen Hilfeseite hätte es genauso mit „Frag KI-Jochen!" tun müssen.
        Beides ist in einer Zweitinstanz schlicht falsch — der Seed legt bewusst nur
        „Allgemein" an, jeder Verein schneidet seine Bereiche selbst zu. Und schon
        innerhalb dieser Instanz war es brüchig: Ein umbenannter Bereich verlor die
        Screenshot-Funktion, ohne dass irgendwo etwas gemeldet wurde.

        Statt dessen zwei Flags am Bereich, gepflegt in der Ticket-Verwaltung.
        Beide `DEFAULT FALSE`: Eine frische Instanz bewirbt keinen Bereich, bis ein
        Admin einen markiert.

        Der Backfill bildet die alte Namensregel ein letztes Mal nach, damit dieser
        Instanz beim Update nichts wegbricht, was sie heute hat. Bewusst OHNE
        `version`-Bump — das ist Schema-Nachzug, kein fachlicher Vorgang; ein
        History-Eintrag „jemand hat den Bereich geändert" wäre schlicht gelogen.

        Die Audit-Funktionen werden neu erzeugt, NACHDEM die History-Tabelle die
        Spalten hat: Sie sind f-Strings über `_TICKET_BEREICH_COLS`, und wer nur die
        Tabellen erweitert, bekommt eine History, die die neuen Spalten nie
        mitschreibt, ohne dass irgendetwas kracht (dieselbe Falle wie in v113/v122).
        """
        with self.cursor() as cur:
            for spalte in ('hilfe_hinweis', 'screenshot_hinweis'):
                cur.execute(f"ALTER TABLE ticket_bereiche ADD COLUMN IF NOT EXISTS "
                            f"{spalte} BOOLEAN NOT NULL DEFAULT FALSE")
                cur.execute(f"ALTER TABLE ticket_bereiche_history "
                            f"ADD COLUMN IF NOT EXISTS {spalte} BOOLEAN")
            cur.execute(_FN_TICKET_BEREICHE_AUDIT_INSERT)
            cur.execute(_FN_TICKET_BEREICHE_AUDIT_UPDATE)
            cur.execute("""
                UPDATE ticket_bereiche SET screenshot_hinweis = TRUE
                 WHERE deleted_at IS NULL
                   AND (lower(name) LIKE '%vtb-app%' OR lower(name) LIKE '%vtb app%')
            """)
            cur.execute("""
                UPDATE ticket_bereiche SET hilfe_hinweis = TRUE
                 WHERE deleted_at IS NULL AND lower(name) LIKE '%jochen%'
            """)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 123 WHERE id = 1")

    def _migrate_v123_to_v124(self) -> None:
        """Sprechende Fibu-Belegnummern: `fibu_exporte.belegnummer_schema`.

        Beiträge gehen seit v124 als „Beitrag-26Q3", Gebühren als „Gebuehr-260926"
        in Feld 04 statt als B<id>/G<id> – die Nummer landet über die hmd im
        Lastschrifttext. Feld 04 ist aber auch der OPOS-Schlüssel: Eine Gegenbuchung
        gleicht nur aus, wenn sie DIESELBE Nummer trägt wie ihre Forderung. Welche
        das war, entscheidet der Lauf, mit dem die Forderung hinausging – deshalb
        das Kennzeichen am Lauf-Header und nicht am Posten.

        Bestandsläufe bekommen 'id' (sie sind mit B<id>/G<id> eingelesen, und auch
        ein Re-Download muss dieselbe Datei liefern), neue Läufe per Default
        'sprechend'. Das ADD COLUMN mit DEFAULT 'id' füllt den Bestand, danach wird
        der Default umgestellt – ohne `version`-Bump, das ist Schema-Nachzug.

        Die Audit-Funktionen werden neu erzeugt, NACHDEM die History-Tabelle die
        Spalte hat (dieselbe Falle wie in v113/v122/v123).
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE fibu_exporte ADD COLUMN IF NOT EXISTS "
                        "belegnummer_schema TEXT NOT NULL DEFAULT 'id'")
            cur.execute("ALTER TABLE fibu_exporte ALTER COLUMN belegnummer_schema "
                        "SET DEFAULT 'sprechend'")
            cur.execute("ALTER TABLE fibu_exporte_history ADD COLUMN IF NOT EXISTS "
                        "belegnummer_schema TEXT")
            cur.execute(_FN_FIBU_EXPORTE_AUDIT_INSERT)
            cur.execute(_FN_FIBU_EXPORTE_AUDIT_UPDATE)
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 124 WHERE id = 1")

    def _migrate_v124_to_v125(self) -> None:
        """Login-Code zum Login-Link (Ticket #208): `auth_tokens.code_*`.

        Ein Link aus der Mail öffnet am Handy den Browser, nicht die installierte
        App – deren Cookie-Speicher ist getrennt, die Anmeldung landet also am
        falschen Ort. Deshalb trägt dieselbe Mail zusätzlich einen 6-stelligen Code,
        den man in der App eintippt. Code und Link hängen an DERSELBEN Zeile:
        Wer eins von beiden einlöst, setzt `used_at` und verbraucht damit auch das
        andere.

        Die History bekommt die Spalten bewusst nicht: `code_versuche` zählt ohne
        `version`-Bump hoch (wie `used_at`), und der Code-Hash ist nach 15 Minuten
        ohnehin wertlos – er hat in der dauerhaft aufbewahrten Historie nichts zu
        suchen.
        """
        with self.cursor() as cur:
            cur.execute("ALTER TABLE auth_tokens ADD COLUMN IF NOT EXISTS code_hash TEXT")
            cur.execute("ALTER TABLE auth_tokens ADD COLUMN IF NOT EXISTS code_expires_at TEXT")
            cur.execute("ALTER TABLE auth_tokens ADD COLUMN IF NOT EXISTS "
                        "code_versuche INTEGER NOT NULL DEFAULT 0")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 125 WHERE id = 1")

    def _migrate_v125_to_v126(self) -> None:
        """Passkeys (WebAuthn): `webauthn_credential` (+History) und `webauthn_challenge`.

        Reines DDL, keine Datenübernahme – Passkeys entstehen erst, wenn jemand im
        Profil sein Handy einrichtet. DDL/Trigger/Indexe kommen aus denselben
        Konstanten wie der Frischaufbau (Fresh == Migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_WEBAUTHN)
            cur.execute(_FN_WEBAUTHN_CREDENTIAL_AUDIT_INSERT)
            cur.execute(_FN_WEBAUTHN_CREDENTIAL_AUDIT_UPDATE)
            for name, event, table, fn in _WEBAUTHN_TRIGGERS:
                cur.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
                cur.execute(
                    f"CREATE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}()"
                )
            for name, target in _WEBAUTHN_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 126 WHERE id = 1")

    def _migrate_v126_to_v127(self) -> None:
        """Teamkasse: Warteschlange `clubdeckel_meldung` für die Meldung von
        Fremdbuchungen an den Kontoinhaber.

        Reines DDL ohne Datenübernahme – gemeldet wird nur, was ab jetzt gebucht
        wird, nicht rückwirkend. DDL/Indexe aus denselben Konstanten wie der
        Frischaufbau (Fresh == Migriert).
        """
        with self.cursor() as cur:
            cur.execute(_DDL_CLUBDECKEL_MELDUNG)
            for name, target in _CLUBDECKEL_MELDUNG_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 127 WHERE id = 1")

    def _migrate_v127_to_v128(self) -> None:
        """Frühere Mitgliedszeiten: `mitglied_vorzeit` (+History), Ticket #221.

        Reines DDL ohne Datenübernahme – wer schon einmal ausgetreten und wieder
        eingetreten ist, steht so nur in `mitglied_history`, und daraus lässt sich eine
        Vorzeit nicht sicher von einer bloßen Datumskorrektur unterscheiden.
        DDL/Trigger/Indexe aus denselben Konstanten wie der Frischaufbau.
        """
        with self.cursor() as cur:
            cur.execute(_DDL_MITGLIED_VORZEIT)
            cur.execute(_FN_MITGLIED_VORZEIT_AUDIT_INSERT)
            cur.execute(_FN_MITGLIED_VORZEIT_AUDIT_UPDATE)
            for name, event, table, fn in _MITGLIED_VORZEIT_TRIGGERS:
                cur.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
                cur.execute(
                    f"CREATE TRIGGER {name} AFTER {event} ON {table} "
                    f"FOR EACH ROW EXECUTE FUNCTION {fn}()"
                )
            for name, target in _MITGLIED_VORZEIT_INDEXES:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            self._normalize_audit_timestamps(cur)
            cur.execute("UPDATE schema_version SET version = 128 WHERE id = 1")

    @staticmethod
    def _seed_spielstaette_platzhalter(cur) -> None:
        """Die beiden Platzhalter-Spielstätten anlegen – idempotent.

        Gehört zum Schema, nicht zu den Anwender-Stammdaten: Ohne diese Zeilen
        ließe sich `termine.spielstaette_id` nicht NOT NULL setzen. Wird deshalb
        aus dem Frischaufbau UND aus der Migration gerufen, jeweils bevor die
        Termine befüllt werden.
        """
        for schluessel, name in _SPIELSTAETTE_PLATZHALTER:
            cur.execute(
                """
                INSERT INTO spielstaette (name, platzhalter, created_by, updated_by)
                SELECT %s, %s, 'SYSTEM', 'SYSTEM'
                WHERE NOT EXISTS (
                    SELECT 1 FROM spielstaette
                    WHERE platzhalter = %s AND deleted_at IS NULL
                )
                """,
                (name, schluessel, schluessel),
            )

    @staticmethod
    def _seed_rechnung_kategorien(cur) -> None:
        """Start-Kategorien anlegen – idempotent, und nur solange noch keine da sind.

        Ohne die Leerprüfung würden vom Anwender gelöschte Vorgaben bei jedem
        Schema-Check wieder auftauchen.
        """
        cur.execute("SELECT COUNT(*) AS anzahl FROM rechnung_kategorie")
        if cur.fetchone()["anzahl"]:
            return
        for name in _RECHNUNG_KATEGORIEN_SEED:
            cur.execute(
                """
                INSERT INTO rechnung_kategorie (name, created_by, updated_at, updated_by)
                VALUES (%s, 'SYSTEM', CURRENT_TIMESTAMP, 'SYSTEM')
                """,
                (name,),
            )

    @staticmethod
    def _seed_rechnung_funktion_permissions(cur) -> None:
        """Rechnungs-Rechte an die Funktion 'abteilungsleiter' hängen (Seed + Migration)."""
        for fkey, perm in _RECHNUNG_FUNKTION_PERMISSIONS:
            cur.execute(
                """
                INSERT INTO funktion_permission (funktion_id, permission, created_by, updated_by)
                SELECT f.id, %s, 'SYSTEM', 'SYSTEM' FROM funktion f
                WHERE f.key=%s AND f.deleted_at IS NULL
                ON CONFLICT (funktion_id, permission) DO NOTHING
                """,
                (perm, fkey),
            )

    # Audit-/Aktivitäts-Zeitstempel, die als echte Instants (UTC) geführt werden.
    _AUDIT_TS_COLUMNS = (
        "created_at", "updated_at", "deleted_at",
        "exportiert_am", "hochgeladen_am", "hinzugefuegt_am",
        "last_login", "last_seen",
        "eingereicht_am", "bestaetigt_am", "freigegeben_am",
        "erkannt_am", "entschieden_am",
    )

    def _normalize_audit_timestamps(self, cur) -> None:
        """Zieht alle Audit-Zeitstempel (TEXT/naives TIMESTAMP) auf TIMESTAMPTZ.

        Einzige Quelle der Wahrheit für Fresh-Schema UND Migration: beide Pfade rufen diese
        Routine, damit neue und migrierte Datenbanken garantiert identische Spaltentypen
        haben. Idempotent – bereits konvertierte (timestamptz) Spalten fallen über den
        data_type-Filter heraus.

        Werte gelten als UTC: Strings mit Offset ('…+00') tragen ihn explizit; offsetlose
        Strings und naive Timestamps werden dank fixer Session-TZ ebenfalls als UTC gelesen
        (so wurden sie via CURRENT_TIMESTAMP auch geschrieben).
        """
        cur.execute("SET LOCAL TIME ZONE 'UTC'")
        cur.execute(
            """
            SELECT table_name, column_name, column_default
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND column_name = ANY(%s)
              AND data_type IN ('text', 'timestamp without time zone')
            ORDER BY table_name, column_name
            """,
            (list(self._AUDIT_TS_COLUMNS),),
        )
        for r in cur.fetchall():
            tbl, col = r["table_name"], r["column_name"]
            has_default = r["column_default"] is not None
            if has_default:
                cur.execute(f'ALTER TABLE "{tbl}" ALTER COLUMN "{col}" DROP DEFAULT')
            cur.execute(
                f'ALTER TABLE "{tbl}" ALTER COLUMN "{col}" '
                f"TYPE TIMESTAMPTZ USING NULLIF({col}::text, '')::timestamptz"
            )
            if has_default:
                cur.execute(
                    f'ALTER TABLE "{tbl}" ALTER COLUMN "{col}" SET DEFAULT CURRENT_TIMESTAMP'
                )

    def _create_schema(self):
        """Erstellt das vollständige Schema auf einer frischen Datenbank.

        Hinweis: created_at/updated_at/deleted_at (u. a.) werden in den CREATE-Statements
        unten noch als TEXT deklariert und am Ende durch `_normalize_audit_timestamps`
        einheitlich auf TIMESTAMPTZ gezogen – dieselbe Routine wie in der Migration, damit
        frische und migrierte Datenbanken garantiert identische Spaltentypen haben.
        """
        with self.cursor() as cur:
            self._create_tables(cur)
            self._create_prune_einstellungen(cur)
            self._create_beitrag_einstellungen(cur)
            self._create_einstellungen_history(cur)
            self._create_trigger_functions(cur)
            self._create_triggers(cur)
            self._create_indexes(cur)
            self._create_prune_indexes(cur)
            self._seed_data(cur)
            self._normalize_audit_timestamps(cur)
            cur.execute(
                "INSERT INTO schema_version (id, version) VALUES (1, %s)",
                (SCHEMA_VERSION,),
            )

    # -----------------------------------
    # Tabellen
    # -----------------------------------

    def _create_tables(self, cur):
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mitglied (
              id                SERIAL PRIMARY KEY,
              mitgliedsnummer   INTEGER UNIQUE,
              vorname           TEXT NOT NULL,
              nachname          TEXT NOT NULL,
              geburtsdatum      TEXT,
              strasse           TEXT,
              plz               TEXT,
              ort               TEXT,
              land              TEXT,
              eintrittsdatum    TEXT,
              austrittsdatum    TEXT,
              -- Nur die Form der Mitgliedschaft (v103). Ob jemand noch dabei ist,
              -- sagen eintrittsdatum/austrittsdatum – 'ausgetreten' wäre eine zweite,
              -- konkurrierende Wahrheit, und eine „inaktive" Mitgliedschaft gibt es
              -- im Verein nicht.
              status            TEXT NOT NULL DEFAULT 'aktiv'
                                CHECK (status IN ('aktiv', 'passiv')),
              art               TEXT NOT NULL DEFAULT 'mitglied',
              zahlungsart       TEXT NOT NULL,
              iban              TEXT,
              bic               TEXT,
              kontoinhaber      TEXT,
              abgerechnet_bis   TEXT,
              geschlecht        TEXT,
              bemerkungen       TEXT,
              sepa_mandatsref   TEXT,
              sepa_mandatsdatum TEXT,
              user_id           INTEGER,
              trainerlizenz_nr  TEXT,
              qualifikation     TEXT,
              trainerlizenz_gueltig_bis TEXT,
              trainerlizenz_gueltig_von TEXT,
              version           INTEGER NOT NULL DEFAULT 1,
              created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by        TEXT,
              updated_at        TEXT,
              updated_by        TEXT,
              deleted_at        TEXT,
              deleted_by        TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mitglied_history (
              id                INTEGER NOT NULL,
              version           INTEGER NOT NULL,
              mitgliedsnummer   INTEGER,
              vorname           TEXT,
              nachname          TEXT,
              geburtsdatum      TEXT,
              strasse           TEXT,
              plz               TEXT,
              ort               TEXT,
              land              TEXT,
              email             TEXT,
              telefon           TEXT,
              eintrittsdatum    TEXT,
              austrittsdatum    TEXT,
              status            TEXT,
              art               TEXT,
              zahlungsart       TEXT,
              iban              TEXT,
              bic               TEXT,
              kontoinhaber      TEXT,
              abgerechnet_bis   TEXT,
              geschlecht        TEXT,
              bemerkungen       TEXT,
              sepa_mandatsref   TEXT,
              sepa_mandatsdatum TEXT,
              user_id           INTEGER,
              trainerlizenz_nr  TEXT,
              qualifikation     TEXT,
              trainerlizenz_gueltig_bis TEXT,
              trainerlizenz_gueltig_von TEXT,
              created_at        TEXT,
              created_by        TEXT,
              updated_at        TEXT,
              updated_by        TEXT,
              deleted_at        TEXT,
              deleted_by        TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mitglied_kontakt (
              id             SERIAL PRIMARY KEY,
              mitglied_id    INTEGER NOT NULL REFERENCES mitglied(id),
              typ            TEXT NOT NULL,
              wert           TEXT NOT NULL,
              label          TEXT,
              ist_primaer    BOOLEAN NOT NULL DEFAULT FALSE,
              version        INTEGER NOT NULL DEFAULT 1,
              created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by     TEXT,
              updated_at     TEXT,
              updated_by     TEXT,
              deleted_at     TEXT,
              deleted_by     TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mitglied_kontakt_history (
              id             INTEGER NOT NULL,
              version        INTEGER NOT NULL,
              mitglied_id    INTEGER,
              typ            TEXT,
              wert           TEXT,
              label          TEXT,
              ist_primaer    BOOLEAN,
              created_at     TEXT,
              created_by     TEXT,
              updated_at     TEXT,
              updated_by     TEXT,
              deleted_at     TEXT,
              deleted_by     TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS abteilung (
              id            SERIAL PRIMARY KEY,
              name          TEXT NOT NULL,
              kuerzel       TEXT,
              beschreibung  TEXT,
              kostenstelle  INTEGER,
              version       INTEGER NOT NULL DEFAULT 1,
              created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by    TEXT,
              updated_at    TEXT,
              updated_by    TEXT,
              deleted_at    TEXT,
              deleted_by    TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS abteilung_history (
              id            INTEGER NOT NULL,
              version       INTEGER NOT NULL,
              name          TEXT,
              kuerzel       TEXT,
              beschreibung  TEXT,
              kostenstelle  INTEGER,
              created_at    TEXT,
              created_by    TEXT,
              updated_at    TEXT,
              updated_by    TEXT,
              deleted_at    TEXT,
              deleted_by    TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mitglied_abteilung (
              id             SERIAL PRIMARY KEY,
              mitglied_id    INTEGER NOT NULL REFERENCES mitglied(id),
              abteilung_id   INTEGER NOT NULL REFERENCES abteilung(id),
              von            TEXT,
              bis            TEXT,
              version        INTEGER NOT NULL DEFAULT 1,
              created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by     TEXT,
              updated_at     TEXT,
              updated_by     TEXT,
              deleted_at     TEXT,
              deleted_by     TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mitglied_abteilung_history (
              id             INTEGER NOT NULL,
              version        INTEGER NOT NULL,
              mitglied_id    INTEGER,
              abteilung_id   INTEGER,
              status         TEXT,
              von            TEXT,
              bis            TEXT,
              created_at     TEXT,
              created_by     TEXT,
              updated_at     TEXT,
              updated_by     TEXT,
              deleted_at     TEXT,
              deleted_by     TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mitglied_funktion (
              id             SERIAL PRIMARY KEY,
              mitglied_id    INTEGER NOT NULL REFERENCES mitglied(id),
              abteilung_id   INTEGER REFERENCES abteilung(id),
              funktion       TEXT NOT NULL,
              von            TEXT NOT NULL,
              bis            TEXT,
              version        INTEGER NOT NULL DEFAULT 1,
              created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by     TEXT,
              updated_at     TEXT,
              updated_by     TEXT,
              deleted_at     TEXT,
              deleted_by     TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mitglied_funktion_history (
              id             INTEGER NOT NULL,
              version        INTEGER NOT NULL,
              mitglied_id    INTEGER,
              abteilung_id   INTEGER,
              funktion       TEXT,
              von            TEXT,
              bis            TEXT,
              created_at     TEXT,
              created_by     TEXT,
              updated_at     TEXT,
              updated_by     TEXT,
              deleted_at     TEXT,
              deleted_by     TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS beitragsregel (
              id                           SERIAL PRIMARY KEY,
              name                         TEXT NOT NULL,
              abteilung_id                 INTEGER REFERENCES abteilung(id),
              betrag_pro_monat             REAL NOT NULL,
              einzug_turnus                TEXT NOT NULL,
              gueltig_ab                   TEXT NOT NULL,
              gueltig_bis                  TEXT,
              bedingung_raw                TEXT,
              bedingung_funktionen         TEXT[],
              bedingung_funktion_abteilung_id INTEGER REFERENCES abteilung(id),
              bedingung_abteilung_ids      INTEGER[],
              ausnahme_funktionen          TEXT[],
              ausnahme_funktion_abteilung_id INTEGER REFERENCES abteilung(id),
              ausnahme_abteilung_ids       INTEGER[],
              bedingung_alter_min          INTEGER,
              bedingung_alter_max          INTEGER,
              zahler_typ                   TEXT NOT NULL DEFAULT 'mitglied',
              gegenkonto                   TEXT,
              steuerschluessel             TEXT,
              version        INTEGER NOT NULL DEFAULT 1,
              created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by     TEXT,
              updated_at     TEXT,
              updated_by     TEXT,
              deleted_at     TEXT,
              deleted_by     TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS beitragsregel_history (
              id                           INTEGER NOT NULL,
              version                      INTEGER NOT NULL,
              name                         TEXT,
              abteilung_id                 INTEGER,
              betrag_pro_monat             REAL,
              einzug_turnus                TEXT,
              gueltig_ab                   TEXT,
              gueltig_bis                  TEXT,
              bedingung_raw                TEXT,
              bedingung_abteilung_status   TEXT,
              bedingung_funktionen         TEXT[],
              bedingung_funktion_abteilung_id INTEGER,
              bedingung_abteilung_ids      INTEGER[],
              ausnahme_funktionen          TEXT[],
              ausnahme_funktion_abteilung_id INTEGER,
              ausnahme_abteilung_ids       INTEGER[],
              bedingung_alter_min          INTEGER,
              bedingung_alter_max          INTEGER,
              zahler_typ                   TEXT,
              gegenkonto                   TEXT,
              steuerschluessel             TEXT,
              created_at     TEXT,
              created_by     TEXT,
              updated_at     TEXT,
              updated_by     TEXT,
              deleted_at     TEXT,
              deleted_by     TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS beitrag_sollstellung (
              id                SERIAL PRIMARY KEY,
              mitglied_id       INTEGER NOT NULL REFERENCES mitglied(id),
              beitragsregel_id  INTEGER NOT NULL REFERENCES beitragsregel(id),
              zeitraum          TEXT NOT NULL,
              betrag_soll       REAL NOT NULL,
              faelligkeitsdatum TEXT,
              status            TEXT NOT NULL DEFAULT 'offen',
              bezahlt_am        TEXT,
              kassenbuchung_id  INTEGER,
              exportiert_in_export_id        INTEGER,
              storno_exportiert_in_export_id INTEGER,
              version          INTEGER NOT NULL DEFAULT 1,
              created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by       TEXT,
              updated_at       TEXT,
              updated_by       TEXT,
              deleted_at       TEXT,
              deleted_by       TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS beitrag_sollstellung_history (
              id                INTEGER NOT NULL,
              version           INTEGER NOT NULL,
              mitglied_id       INTEGER,
              beitragsregel_id  INTEGER,
              zeitraum          TEXT,
              betrag_soll       REAL,
              faelligkeitsdatum TEXT,
              status            TEXT,
              bezahlt_am        TEXT,
              kassenbuchung_id  INTEGER,
              exportiert_in_export_id        INTEGER,
              storno_exportiert_in_export_id INTEGER,
              created_at       TEXT,
              created_by       TEXT,
              updated_at       TEXT,
              updated_by       TEXT,
              deleted_at       TEXT,
              deleted_by       TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS users (
              id                SERIAL PRIMARY KEY,
              username          TEXT NOT NULL,
              -- NULL = Konto ohne Zugang (reiner Namensträger, z. B. Schlüsselträger
              -- ohne App-Konto). password_hash ist dann '' – beides zusammen heißt:
              -- kein Anmeldeweg, weder Magic-Link noch Passwort.
              email             TEXT,
              password_hash     TEXT NOT NULL,
              role              TEXT NOT NULL CHECK(role IN ('admin', 'mitglied')),
              active            INTEGER NOT NULL DEFAULT 1,
              last_login        TEXT,
              last_seen         TEXT,
              -- Ergebnis der zuletzt an dieses Konto gesendeten Einladung
              -- (Willkommens-/Anmelde-Mail): wann und ob der Mailserver sie
              -- angenommen hat ('ok' | 'fehler'). Rein betrieblich, wird ohne
              -- version-Bump geschrieben – wie last_login und daher auch nicht
              -- in users_history gespiegelt.
              einladung_zuletzt TIMESTAMPTZ,
              einladung_status  TEXT,
              telegram_id       TEXT,
              matrix_id         TEXT,
              preferred_contact TEXT DEFAULT 'email',
              version           INTEGER NOT NULL DEFAULT 1,
              created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by        TEXT NOT NULL,
              updated_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by        TEXT NOT NULL,
              deleted_at        TEXT,
              deleted_by        TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS users_history (
              id                INTEGER NOT NULL,
              version           INTEGER NOT NULL,
              username          TEXT NOT NULL,
              email             TEXT,
              password_hash     TEXT NOT NULL,
              role              TEXT NOT NULL,
              active            INTEGER NOT NULL,
              last_login        TEXT,
              last_seen         TEXT,
              telegram_id       TEXT,
              matrix_id         TEXT,
              preferred_contact TEXT,
              created_at        TEXT NOT NULL,
              created_by        TEXT NOT NULL,
              updated_at        TEXT NOT NULL,
              updated_by        TEXT NOT NULL,
              deleted_at        TEXT,
              deleted_by        TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS auth_tokens (
              id          SERIAL PRIMARY KEY,
              user_id     INTEGER NOT NULL REFERENCES users(id),
              token_hash  TEXT UNIQUE NOT NULL,
              token_type  TEXT NOT NULL CHECK(token_type IN ('magic_link', 'remember_me')),
              expires_at  TEXT NOT NULL,
              used_at     TEXT,
              code_hash       TEXT,
              code_expires_at TEXT,
              code_versuche   INTEGER NOT NULL DEFAULT 0,
              version     INTEGER NOT NULL DEFAULT 1,
              created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS auth_tokens_history (
              id          INTEGER NOT NULL,
              version     INTEGER NOT NULL,
              user_id     INTEGER NOT NULL,
              token_hash  TEXT NOT NULL,
              token_type  TEXT NOT NULL,
              expires_at  TEXT NOT NULL,
              used_at     TEXT,
              created_at  TEXT NOT NULL,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS user_sessions (
              id            SERIAL PRIMARY KEY,
              user_id       INTEGER NOT NULL REFERENCES users(id),
              sid           TEXT UNIQUE NOT NULL,
              user_agent    TEXT,
              ip            TEXT,
              device_label  TEXT,
              expires_at    TEXT NOT NULL,
              last_seen_at  TEXT,
              revoked_at    TEXT,
              revoked_by    TEXT,
              version       INTEGER NOT NULL DEFAULT 1,
              created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS user_sessions_history (
              id            INTEGER NOT NULL,
              version       INTEGER NOT NULL,
              user_id       INTEGER NOT NULL,
              sid           TEXT NOT NULL,
              user_agent    TEXT,
              ip            TEXT,
              device_label  TEXT,
              expires_at    TEXT NOT NULL,
              last_seen_at  TEXT,
              revoked_at    TEXT,
              revoked_by    TEXT,
              created_at    TEXT NOT NULL,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS user_permissions (
              id           SERIAL PRIMARY KEY,
              user_id      INTEGER NOT NULL REFERENCES users(id),
              permission   TEXT NOT NULL,
              effect       TEXT NOT NULL DEFAULT 'grant' CHECK (effect IN ('grant', 'deny')),
              abteilung_id INTEGER REFERENCES abteilung(id),
              version      INTEGER NOT NULL DEFAULT 1,
              created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by   TEXT NOT NULL,
              updated_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by   TEXT NOT NULL,
              deleted_at   TEXT,
              deleted_by   TEXT,
              UNIQUE (user_id, permission)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS user_permissions_history (
              id           INTEGER NOT NULL,
              version      INTEGER NOT NULL,
              user_id      INTEGER NOT NULL,
              permission   TEXT NOT NULL,
              effect       TEXT,
              abteilung_id INTEGER,
              created_at   TEXT NOT NULL,
              created_by   TEXT NOT NULL,
              updated_at   TEXT NOT NULL,
              updated_by   TEXT NOT NULL,
              deleted_at   TEXT,
              deleted_by   TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS access_log (
              id          BIGSERIAL PRIMARY KEY,
              event_type  TEXT NOT NULL,
              category    TEXT NOT NULL DEFAULT 'auth',
              user_id     INTEGER REFERENCES users(id) ON DELETE SET NULL,
              username    TEXT,
              ip          TEXT,
              user_agent  TEXT,
              detail      TEXT,
              created_at  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kassen (
              id                  SERIAL PRIMARY KEY,
              name                TEXT NOT NULL,
              beschreibung        TEXT,
              anfangsbestand_cent INTEGER NOT NULL DEFAULT 0,
              -- Stichtag, ab dem der Anfangsbestand gilt. NULL = seit Bestehen der
              -- Kasse (rein manuell erfasst). Gesetzt wird er nur vom Saldovortrag
              -- der Alters-Archivierung: dort wandert die Summe der archivierten
              -- Buchungen in anfangsbestand_cent, damit der Bestand nicht springt.
              anfangsbestand_ab   TEXT,
              abteilung_id        INTEGER REFERENCES abteilung(id),
              sachkonto           TEXT,
              version             INTEGER NOT NULL DEFAULT 1,
              created_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by          TEXT NOT NULL,
              updated_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by          TEXT NOT NULL,
              deleted_at          TEXT,
              deleted_by          TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kassen_history (
              id                  INTEGER NOT NULL,
              version             INTEGER NOT NULL,
              name                TEXT,
              beschreibung        TEXT,
              anfangsbestand_cent INTEGER,
              anfangsbestand_ab   TEXT,
              abteilung_id        INTEGER,
              sachkonto           TEXT,
              created_at          TEXT,
              created_by          TEXT,
              updated_at          TEXT,
              updated_by          TEXT,
              deleted_at          TEXT,
              deleted_by          TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kassenbuch_exporte (
              id               SERIAL PRIMARY KEY,
              kasse_id         INTEGER NOT NULL REFERENCES kassen(id),
              zeitraum_von     TEXT NOT NULL,
              zeitraum_bis     TEXT NOT NULL,
              exportiert_am    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              exportiert_von   TEXT NOT NULL,
              dateiname        TEXT NOT NULL,
              format           TEXT NOT NULL DEFAULT 'fbasc',
              anzahl_buchungen INTEGER NOT NULL,
              version          INTEGER NOT NULL DEFAULT 1,
              created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by       TEXT NOT NULL,
              deleted_at       TEXT,
              deleted_by       TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kassenbuch_exporte_history (
              id               INTEGER NOT NULL,
              version          INTEGER NOT NULL,
              kasse_id         INTEGER,
              zeitraum_von     TEXT,
              zeitraum_bis     TEXT,
              exportiert_am    TEXT,
              exportiert_von   TEXT,
              dateiname        TEXT,
              format           TEXT,
              anzahl_buchungen INTEGER,
              created_at       TEXT,
              created_by       TEXT,
              deleted_at       TEXT,
              deleted_by       TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kassenbuchungen (
              id                      SERIAL PRIMARY KEY,
              kasse_id                INTEGER NOT NULL REFERENCES kassen(id),
              buchungsdatum           TEXT NOT NULL,
              belegnummer             TEXT NOT NULL,
              buchungstext            TEXT NOT NULL,
              kategorie               TEXT NOT NULL,
              einnahme_cent           INTEGER NOT NULL DEFAULT 0,
              ausgabe_cent            INTEGER NOT NULL DEFAULT 0,
              notiz                   TEXT,
              exportiert_in_export_id INTEGER REFERENCES kassenbuch_exporte(id),
              version                 INTEGER NOT NULL DEFAULT 1,
              created_at              TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by              TEXT NOT NULL,
              updated_at              TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by              TEXT NOT NULL,
              deleted_at              TEXT,
              deleted_by              TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kassenbuchungen_history (
              id                      INTEGER NOT NULL,
              version                 INTEGER NOT NULL,
              kasse_id                INTEGER,
              buchungsdatum           TEXT,
              belegnummer             TEXT,
              buchungstext            TEXT,
              kategorie               TEXT,
              einnahme_cent           INTEGER,
              ausgabe_cent            INTEGER,
              notiz                   TEXT,
              exportiert_in_export_id INTEGER,
              created_at              TEXT,
              created_by              TEXT,
              updated_at              TEXT,
              updated_by              TEXT,
              deleted_at              TEXT,
              deleted_by              TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kasse_berechtigungen (
              id               SERIAL PRIMARY KEY,
              kasse_id         INTEGER NOT NULL REFERENCES kassen(id),
              user_id          INTEGER NOT NULL REFERENCES users(id),
              darf_lesen       INTEGER NOT NULL DEFAULT 0,
              darf_schreiben   INTEGER NOT NULL DEFAULT 0,
              darf_exportieren INTEGER NOT NULL DEFAULT 0,
              version          INTEGER NOT NULL DEFAULT 1,
              created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by       TEXT NOT NULL,
              updated_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by       TEXT NOT NULL,
              deleted_at       TEXT,
              deleted_by       TEXT,
              UNIQUE (kasse_id, user_id)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kasse_berechtigungen_history (
              id               INTEGER NOT NULL,
              version          INTEGER NOT NULL,
              kasse_id         INTEGER,
              user_id          INTEGER,
              darf_lesen       INTEGER,
              darf_schreiben   INTEGER,
              darf_exportieren INTEGER,
              created_at       TEXT,
              created_by       TEXT,
              updated_at       TEXT,
              updated_by       TEXT,
              deleted_at       TEXT,
              deleted_by       TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kassen_kategorien (
              id          SERIAL PRIMARY KEY,
              kasse_id    INTEGER REFERENCES kassen(id),
              name        TEXT NOT NULL,
              loest_zaehlung_aus BOOLEAN NOT NULL DEFAULT false,
              gegenkonto  TEXT,
              kostentraeger INTEGER,
              version     INTEGER NOT NULL DEFAULT 1,
              created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by  TEXT NOT NULL,
              updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by  TEXT NOT NULL,
              deleted_at  TEXT,
              deleted_by  TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kassen_kategorien_history (
              id          INTEGER NOT NULL,
              version     INTEGER NOT NULL,
              kasse_id    INTEGER,
              name        TEXT,
              loest_zaehlung_aus BOOLEAN,
              gegenkonto  TEXT,
              kostentraeger INTEGER,
              created_at  TEXT,
              created_by  TEXT,
              updated_at  TEXT,
              updated_by  TEXT,
              deleted_at  TEXT,
              deleted_by  TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kassen_zaehlungen (
              id                     SERIAL PRIMARY KEY,
              kasse_id               INTEGER NOT NULL REFERENCES kassen(id),
              buchung_id             INTEGER REFERENCES kassenbuchungen(id),
              ausloesende_buchung_id INTEGER REFERENCES kassenbuchungen(id),
              stueckelung            JSONB NOT NULL DEFAULT '{}',
              ist_cent               INTEGER NOT NULL,
              soll_cent              INTEGER NOT NULL,
              differenz_cent         INTEGER NOT NULL,
              notiz                  TEXT,
              version                INTEGER NOT NULL DEFAULT 1,
              created_at             TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by             TEXT NOT NULL,
              updated_at             TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by             TEXT NOT NULL,
              deleted_at             TEXT,
              deleted_by             TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kassen_zaehlungen_history (
              id                     INTEGER NOT NULL,
              version                INTEGER NOT NULL,
              kasse_id               INTEGER,
              buchung_id             INTEGER,
              ausloesende_buchung_id INTEGER,
              stueckelung            JSONB,
              ist_cent               INTEGER,
              soll_cent              INTEGER,
              differenz_cent         INTEGER,
              notiz                  TEXT,
              created_at             TEXT,
              created_by             TEXT,
              updated_at             TEXT,
              updated_by             TEXT,
              deleted_at             TEXT,
              deleted_by             TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_bereiche (
              id                 SERIAL PRIMARY KEY,
              name               TEXT NOT NULL,
              beschreibung       TEXT,
              hilfe_hinweis      BOOLEAN NOT NULL DEFAULT FALSE,
              screenshot_hinweis BOOLEAN NOT NULL DEFAULT FALSE,
              version       INTEGER NOT NULL DEFAULT 1,
              created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by    TEXT NOT NULL,
              updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by    TEXT NOT NULL,
              deleted_at    TEXT,
              deleted_by    TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_bereiche_history (
              id            INTEGER NOT NULL,
              version       INTEGER NOT NULL,
              name          TEXT,
              beschreibung  TEXT,
              hilfe_hinweis      BOOLEAN,
              screenshot_hinweis BOOLEAN,
              created_at    TEXT,
              created_by    TEXT,
              updated_at    TEXT,
              updated_by    TEXT,
              deleted_at    TEXT,
              deleted_by    TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_kategorien (
              id          SERIAL PRIMARY KEY,
              name        TEXT NOT NULL,
              icon        TEXT,
              version     INTEGER NOT NULL DEFAULT 1,
              created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by  TEXT NOT NULL,
              updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by  TEXT NOT NULL,
              deleted_at  TEXT,
              deleted_by  TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_kategorien_history (
              id          INTEGER NOT NULL,
              version     INTEGER NOT NULL,
              name        TEXT,
              icon        TEXT,
              created_at  TEXT,
              created_by  TEXT,
              updated_at  TEXT,
              updated_by  TEXT,
              deleted_at  TEXT,
              deleted_by  TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
              id              SERIAL PRIMARY KEY,
              titel           TEXT NOT NULL,
              beschreibung    TEXT NOT NULL,
              status          TEXT NOT NULL DEFAULT 'offen'
                              CHECK(status IN ('offen','in_pruefung','eingeplant','rueckfrage','erledigt','abgelehnt')),
              prioritaet      TEXT NOT NULL DEFAULT 'normal'
                              CHECK(prioritaet IN ('niedrig','normal','hoch','sicherheit')),
              intern          BOOLEAN NOT NULL DEFAULT FALSE,
              bereich_id      INTEGER REFERENCES ticket_bereiche(id),
              kategorie_id    INTEGER REFERENCES ticket_kategorien(id),
              -- Melder: NULL heißt „von der App selbst erstellt" (v110, Akku-
              -- Überwachung der Schließanlage). Hinter einem solchen Ticket steht
              -- kein Mensch – ein aufgedrückter Platzhalter-Benutzer würde
              -- behaupten, jemand hätte es gemeldet, und bekäme dessen
              -- Benachrichtigungen und Leserechte.
              -- Batch-Marker: Verbergen eines Tickets soft-löscht Ticket UND Kinder
              -- mit gemeinsamer loesch_ref, restore reaktiviert genau diesen Batch
              -- (#190). Bewusst NICHT in tickets_history – reine Buchhaltungsspalte.
              loesch_ref      TEXT,
              gemeldet_von    INTEGER REFERENCES users(id),
              zugewiesen_an   INTEGER REFERENCES users(id),
              faellig_am      TEXT,
              geschlossen_am  TEXT,
              geschlossen_von INTEGER REFERENCES users(id),
              version         INTEGER NOT NULL DEFAULT 1,
              created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by      TEXT NOT NULL,
              updated_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by      TEXT NOT NULL,
              deleted_at      TEXT,
              deleted_by      TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tickets_history (
              id              INTEGER NOT NULL,
              version         INTEGER NOT NULL,
              titel           TEXT,
              beschreibung    TEXT,
              status          TEXT,
              prioritaet      TEXT,
              intern          BOOLEAN,
              bereich_id      INTEGER,
              kategorie_id    INTEGER,
              gemeldet_von    INTEGER,
              zugewiesen_an   INTEGER,
              faellig_am      TEXT,
              geschlossen_am  TEXT,
              geschlossen_von INTEGER,
              created_at      TEXT,
              created_by      TEXT,
              updated_at      TEXT,
              updated_by      TEXT,
              deleted_at      TEXT,
              deleted_by      TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_kommentare (
              id            SERIAL PRIMARY KEY,
              ticket_id     INTEGER NOT NULL REFERENCES tickets(id),
              loesch_ref    TEXT,
              autor_id      INTEGER NOT NULL REFERENCES users(id),
              inhalt        TEXT NOT NULL,
              sichtbarkeit  TEXT NOT NULL DEFAULT 'oeffentlich'
                            CHECK(sichtbarkeit IN ('oeffentlich', 'intern')),
              version       INTEGER NOT NULL DEFAULT 1,
              created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by    TEXT NOT NULL,
              updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by    TEXT NOT NULL,
              deleted_at    TEXT,
              deleted_by    TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_kommentare_history (
              id            INTEGER NOT NULL,
              version       INTEGER NOT NULL,
              ticket_id     INTEGER,
              autor_id      INTEGER,
              inhalt        TEXT,
              sichtbarkeit  TEXT,
              created_at    TEXT,
              created_by    TEXT,
              updated_at    TEXT,
              updated_by    TEXT,
              deleted_at    TEXT,
              deleted_by    TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_anhaenge (
              id              SERIAL PRIMARY KEY,
              ticket_id       INTEGER NOT NULL REFERENCES tickets(id),
              loesch_ref      TEXT,
              kommentar_id    INTEGER REFERENCES ticket_kommentare(id),
              original_name   TEXT NOT NULL,
              stored_name     TEXT UNIQUE,
              mime_type       TEXT NOT NULL,
              dateigroesse    INTEGER NOT NULL,
              hochgeladen_von INTEGER NOT NULL REFERENCES users(id),
              hochgeladen_am  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              deleted_at      TEXT,
              deleted_by      TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_teilnehmer (
              id               SERIAL PRIMARY KEY,
              ticket_id        INTEGER NOT NULL REFERENCES tickets(id),
              loesch_ref       TEXT,
              user_id          INTEGER NOT NULL REFERENCES users(id),
              hinzugefuegt_von INTEGER NOT NULL REFERENCES users(id),
              hinzugefuegt_am  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              version          INTEGER NOT NULL DEFAULT 1,
              created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by       TEXT NOT NULL,
              updated_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by       TEXT NOT NULL,
              deleted_at       TEXT,
              deleted_by       TEXT
            )
        """)
        # Aktive Teilnahme eindeutig; nach Soft-Delete ist erneutes Hinzufügen möglich.
        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS uix_ticket_teilnehmer_active
            ON ticket_teilnehmer (ticket_id, user_id) WHERE deleted_at IS NULL
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_teilnehmer_history (
              id               INTEGER NOT NULL,
              version          INTEGER NOT NULL,
              ticket_id        INTEGER,
              user_id          INTEGER,
              hinzugefuegt_von INTEGER,
              hinzugefuegt_am  TEXT,
              created_at       TEXT,
              created_by       TEXT,
              updated_at       TEXT,
              updated_by       TEXT,
              deleted_at       TEXT,
              deleted_by       TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_bereich_berechtigungen (
              id              SERIAL PRIMARY KEY,
              bereich_id      INTEGER NOT NULL REFERENCES ticket_bereiche(id),
              user_id         INTEGER NOT NULL REFERENCES users(id),
              darf_lesen      INTEGER NOT NULL DEFAULT 0,
              darf_bearbeiten INTEGER NOT NULL DEFAULT 0,
              darf_schliessen INTEGER NOT NULL DEFAULT 0,
              version         INTEGER NOT NULL DEFAULT 1,
              created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by      TEXT NOT NULL,
              updated_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by      TEXT NOT NULL,
              deleted_at      TEXT,
              deleted_by      TEXT,
              UNIQUE (bereich_id, user_id)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_bereich_berechtigungen_history (
              id              INTEGER NOT NULL,
              version         INTEGER NOT NULL,
              bereich_id      INTEGER,
              user_id         INTEGER,
              darf_lesen      INTEGER,
              darf_bearbeiten INTEGER,
              darf_schliessen INTEGER,
              created_at      TEXT,
              created_by      TEXT,
              updated_at      TEXT,
              updated_by      TEXT,
              deleted_at      TEXT,
              deleted_by      TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute(_DDL_TICKET_ZUGRIFF_LOG)
        # Fristen der Ticket-Erinnerungen (Schema v111). Geteilt mit Migration v110→v111.
        cur.execute(_DDL_TICKET_ERINNERUNG_EINSTELLUNGEN)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS kassenbuchung_anhaenge (
              id              SERIAL PRIMARY KEY,
              buchung_id      INTEGER NOT NULL REFERENCES kassenbuchungen(id),
              original_name   TEXT NOT NULL,
              stored_name     TEXT UNIQUE,
              mime_type       TEXT NOT NULL,
              dateigroesse    INTEGER NOT NULL,
              hochgeladen_von INTEGER NOT NULL REFERENCES users(id),
              hochgeladen_am  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              deleted_at      TEXT,
              deleted_by      TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mannschaft (
              id             SERIAL PRIMARY KEY,
              abteilung_id   INTEGER NOT NULL REFERENCES abteilung(id),
              name           TEXT NOT NULL,
              saison         TEXT,
              beschreibung   TEXT,
              version        INTEGER NOT NULL DEFAULT 1,
              created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by     TEXT,
              updated_at     TEXT,
              updated_by     TEXT,
              deleted_at     TEXT,
              deleted_by     TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mannschaft_history (
              id             INTEGER NOT NULL,
              version        INTEGER NOT NULL,
              abteilung_id   INTEGER,
              name           TEXT,
              saison         TEXT,
              beschreibung   TEXT,
              created_at     TEXT,
              created_by     TEXT,
              updated_at     TEXT,
              updated_by     TEXT,
              deleted_at     TEXT,
              deleted_by     TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mitglied_mannschaft (
              id             SERIAL PRIMARY KEY,
              mitglied_id    INTEGER NOT NULL REFERENCES mitglied(id),
              mannschaft_id  INTEGER NOT NULL REFERENCES mannschaft(id),
              rolle          TEXT NOT NULL,
              spitzname      TEXT,
              von            TEXT NOT NULL,
              bis            TEXT,
              version        INTEGER NOT NULL DEFAULT 1,
              created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by     TEXT,
              updated_at     TEXT,
              updated_by     TEXT,
              deleted_at     TEXT,
              deleted_by     TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mitglied_mannschaft_history (
              id             INTEGER NOT NULL,
              version        INTEGER NOT NULL,
              mitglied_id    INTEGER,
              mannschaft_id  INTEGER,
              rolle          TEXT,
              spitzname      TEXT,
              von            TEXT,
              bis            TEXT,
              created_at     TEXT,
              created_by     TEXT,
              updated_at     TEXT,
              updated_by     TEXT,
              deleted_at     TEXT,
              deleted_by     TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS gebuehr (
              id              SERIAL PRIMARY KEY,
              name            TEXT NOT NULL,
              abteilung_id    INTEGER REFERENCES abteilung(id),
              betrag          REAL NOT NULL,
              anlass          TEXT NOT NULL DEFAULT 'aufnahme',
              gueltig_ab      TEXT NOT NULL,
              gueltig_bis     TEXT,
              zahler_typ      TEXT NOT NULL DEFAULT 'mitglied',
              bedingung_alter_min INTEGER,
              bedingung_alter_max INTEGER,
              gegenkonto      TEXT,
              steuerschluessel TEXT,
              kostenstelle    INTEGER,
              kostentraeger   INTEGER,
              version         INTEGER NOT NULL DEFAULT 1,
              created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by      TEXT,
              updated_at      TEXT,
              updated_by      TEXT,
              deleted_at      TEXT,
              deleted_by      TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS gebuehr_history (
              id INTEGER NOT NULL, version INTEGER NOT NULL,
              name TEXT, abteilung_id INTEGER, betrag REAL, anlass TEXT,
              gueltig_ab TEXT, gueltig_bis TEXT, zahler_typ TEXT,
              bedingung_alter_min INTEGER, bedingung_alter_max INTEGER,
              gegenkonto TEXT, steuerschluessel TEXT, kostenstelle INTEGER, kostentraeger INTEGER,
              created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
              deleted_at TEXT, deleted_by TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS gebuehr_forderung (
              id                SERIAL PRIMARY KEY,
              mitglied_id       INTEGER NOT NULL REFERENCES mitglied(id),
              gebuehr_id        INTEGER NOT NULL REFERENCES gebuehr(id),
              datum             TEXT NOT NULL,
              betrag_soll       REAL NOT NULL,
              status            TEXT NOT NULL DEFAULT 'offen',
              bezahlt_am        TEXT,
              kassenbuchung_id  INTEGER REFERENCES kassenbuchungen(id),
              exportiert_in_export_id        INTEGER,
              storno_exportiert_in_export_id INTEGER,
              version           INTEGER NOT NULL DEFAULT 1,
              created_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by        TEXT,
              updated_at        TEXT,
              updated_by        TEXT,
              deleted_at        TEXT,
              deleted_by        TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS gebuehr_forderung_history (
              id INTEGER NOT NULL, version INTEGER NOT NULL,
              mitglied_id INTEGER, gebuehr_id INTEGER, datum TEXT, betrag_soll REAL,
              status TEXT, bezahlt_am TEXT, kassenbuchung_id INTEGER,
              exportiert_in_export_id INTEGER, storno_exportiert_in_export_id INTEGER,
              created_at TEXT, created_by TEXT, updated_at TEXT, updated_by TEXT,
              deleted_at TEXT, deleted_by TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS funktion (
              id            SERIAL PRIMARY KEY,
              key           TEXT NOT NULL,
              name          TEXT NOT NULL,
              beschreibung  TEXT,
              version       INTEGER NOT NULL DEFAULT 1,
              created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
              created_by    TEXT,
              updated_at    TIMESTAMP,
              updated_by    TEXT,
              deleted_at    TIMESTAMP,
              deleted_by    TEXT
            )
        """)
        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS uix_funktion_key_active
            ON funktion (key) WHERE deleted_at IS NULL
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS funktion_history (
              id           INTEGER NOT NULL,
              version      INTEGER NOT NULL,
              key          TEXT,
              name         TEXT,
              beschreibung TEXT,
              created_at   TIMESTAMP,
              created_by   TEXT,
              updated_at   TIMESTAMP,
              updated_by   TEXT,
              deleted_at   TIMESTAMP,
              deleted_by   TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        # Berechtigungsmatrix pro Katalog-Funktion (siehe BERECHTIGUNGEN.md).
        # Referenz über funktion_id: FK auf den partiellen Unique-Index
        # uix_funktion_key_active ist nicht möglich; Key-Reuse nach Soft-Delete
        # darf alte Rechte nicht wiederbeleben.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS funktion_permission (
              id           SERIAL PRIMARY KEY,
              funktion_id  INTEGER NOT NULL REFERENCES funktion(id),
              permission   TEXT NOT NULL,
              version      INTEGER NOT NULL DEFAULT 1,
              created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by   TEXT NOT NULL,
              updated_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_by   TEXT NOT NULL,
              deleted_at   TEXT,
              deleted_by   TEXT,
              UNIQUE (funktion_id, permission)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS funktion_permission_history (
              id           INTEGER NOT NULL,
              version      INTEGER NOT NULL,
              funktion_id  INTEGER NOT NULL,
              permission   TEXT NOT NULL,
              created_at   TEXT NOT NULL,
              created_by   TEXT NOT NULL,
              updated_at   TEXT NOT NULL,
              updated_by   TEXT NOT NULL,
              deleted_at   TEXT,
              deleted_by   TEXT,
              PRIMARY KEY (id, version)
            )
        """)

        # Übungsleiter-Stundenerfassung (Schema v53): Abrechnung (Header) + Einzeltermine
        # + konfigurierbare Vergütungssätze. DDL geteilt mit Migration v52→v53.
        cur.execute(_DDL_UL_TABLES)

        # Rechnungen einreichen & freigeben (Schema v78): Kategorie-Stammdaten, Export-Läufe,
        # Rechnung (+History) und Beleg-Anhänge. DDL geteilt mit Migration v77→v78.
        cur.execute(_DDL_RECHNUNGEN)

        # SEPA-Lastschrift (Schema v79): Einzugs-Läufe (pain.008) mit Positions-Snapshot.
        # DDL geteilt mit Migration v78→v79.
        cur.execute(_DDL_SEPA)

        # Zutrittskontrolle/Schließsystem (Schema v57): TTLock-Konto, Schlösser, Chips,
        # Berechtigungen (+History) und append-only Zutrittslog. DDL geteilt mit v56→v57.
        cur.execute(_DDL_ZUTRITT_TABLES)
        # Externes (nicht-TTLock-)Schloss + Chip-Kennung dort (Schema v90).
        # Geteilt mit Migration v89→v90.
        for sql in _ZUTRITT_EXTERN_SQL:
            cur.execute(sql)
        # Chip an einen Benutzer ohne Mitgliedsdatensatz (Schema v91).
        # Geteilt mit Migration v90→v91.
        for sql in _ZUTRITT_CHIP_USER_SQL:
            cur.execute(sql)
        # Auslösender Benutzer als Momentaufnahme in der Log-Zeile (Schema v92).
        # Geteilt mit Migration v91→v92.
        for sql in _ZUTRITT_LOG_USER_SQL:
            cur.execute(sql)
        # Konnektivitäts-/Status-Log je Schloss (Schema v65). DDL geteilt mit v64→v65.
        cur.execute(_DDL_TUER_SCHLOSS_STATUS_LOG)
        # Akku-Merker am Schloss + Konfiguration der Akku-Tickets (Schema v110).
        # Geteilt mit Migration v109→v110.
        for sql in _ZUTRITT_AKKU_TICKET_SQL:
            cur.execute(sql)
        cur.execute(_DDL_SCHLIESSANLAGE_EINSTELLUNGEN)
        # Chip-Rechtegruppen (Schema v93, #169) – setzt tuer_schloss/schluessel_chip
        # voraus und ergänzt tuer_berechtigung.gruppe_id. Geteilt mit v92→v93.
        cur.execute(_DDL_CHIP_GRUPPE)
        # Kurzzeitige App-Betätigungs-Berechtigung (Schema v58). DDL geteilt mit v57→v58.
        cur.execute(_DDL_TUER_APP_BERECHTIGUNG)
        # Read-only Credential-Mirror je Schloss (Schema v59). DDL geteilt mit v58→v59.
        cur.execute(_DDL_TUER_CREDENTIAL)
        # Passwort-Tresor (Schema v66): Tresore, Freigaben, verschlüsselte Einträge +
        # append-only Zugriffslog. DDL geteilt mit Migration v65→v66.
        cur.execute(_DDL_TRESOR)
        # Tresor-Kontakte (Schema v73, #106): unverschlüsselte Ansprechpartner je
        # Tresor. DDL geteilt mit Migration v72→v73.
        cur.execute(_DDL_TRESOR_KONTAKT)
        # Teamkasse/Clubdeckel (Schema v75, #98): mannschaftsinterne Strichliste.
        # DDL geteilt mit Migration v74→v75.
        cur.execute(_DDL_CLUBDECKEL)
        # Sammlungen/Events der Teamkasse (Schema v114, #181): einmalige Umlage
        # auf den Kader + genereller Opt-out je Mitglied. Die event_id an der
        # Buchung muss hier stehen und nicht in _DDL_CLUBDECKEL: Sie zeigt auf
        # clubdeckel_event, das es dort noch nicht gibt. DDL geteilt mit v113→v114.
        cur.execute(_DDL_CLUBDECKEL_EVENT)
        for sql in _CLUBDECKEL_BUCHUNG_EVENT_DDL:
            cur.execute(sql)
        # Saldovortrag im Ledger (Schema v117, #187): vortrag_id + der um 'vortrag'
        # erweiterte typ-CHECK. Muss NACH _CLUBDECKEL_BUCHUNG_EVENT_DDL laufen — beide
        # ersetzen denselben CHECK, und der Vortrag ist der spätere Stand.
        for sql in _CLUBDECKEL_BUCHUNG_VORTRAG_DDL:
            cur.execute(sql)
        # Meldung von Fremdbuchungen (Schema v127): Warteschlange für den Sidecar.
        # DDL geteilt mit Migration v126→v127.
        cur.execute(_DDL_CLUBDECKEL_MELDUNG)
        # Frühere Mitgliedszeiten (Schema v128, #221). DDL geteilt mit v127→v128.
        cur.execute(_DDL_MITGLIED_VORZEIT)
        # Web-Push-Subscriptions (Schema v67): geräte-gebundene Push-Abos +History.
        # DDL geteilt mit Migration v66→v67.
        cur.execute(_DDL_PUSH_SUBSCRIPTIONS)
        # Passkeys (Schema v126): öffentliche Schlüssel je Gerät + Challenges.
        # DDL geteilt mit Migration v125→v126.
        cur.execute(_DDL_WEBAUTHN)
        # Mannschafts-Termine (Schema v68): Training/Spiel/Sonstiges je Mannschaft,
        # Zugriff über Kader-ACL. DDL geteilt mit Migration v67→v68.
        cur.execute(_DDL_TERMINE)
        # Termin-Zusagen (Schema v69): RSVP je Kader-Mitglied. DDL geteilt mit v68→v69.
        cur.execute(_DDL_TERMIN_ZUSAGE)
        # Terminserien (Schema v70): wöchentliche Vorlage, rollierend materialisiert.
        # DDL + FK auf termine.serie_id geteilt mit v69→v70.
        cur.execute(_DDL_TERMIN_SERIE)
        for sql in _TERMIN_SERIE_FK:
            cur.execute(sql)
        # Termin-Bezug der Teamkassen-Buchung (Schema v98, #167). Steht hier und
        # nicht bei _DDL_CLUBDECKEL, weil erst jetzt beide Tabellen existieren.
        # Geteilt mit Migration v97→v98.
        for sql in _CLUBDECKEL_BUCHUNG_TERMIN_FK:
            cur.execute(sql)
        # Generationen der Artikel-Gruppen (Schema v100) — dito, geteilt mit v98→v99.
        for sql in _CLUBDECKEL_GRUPPE_STAND_FKS:
            cur.execute(sql)
        # Spielstätten (Schema v80) + Pflichtfeld am Termin/an der Serie.
        # Die Platzhalter müssen VOR der ALTER-Sequenz stehen, die den Altbestand
        # auf 'unbekannt' setzt und dann NOT NULL zieht. DDL/Sequenz geteilt mit
        # Migration v79→v80.
        cur.execute(_DDL_SPIELSTAETTE)
        self._seed_spielstaette_platzhalter(cur)
        for sql in _SPIELSTAETTE_TERMIN_SQL:
            cur.execute(sql)
        # DFBnet-Zuordnung der Mannschaft (Schema v81) – Felder + Alias-Tabelle.
        # DDL/Sequenz geteilt mit Migration v80→v81.
        for sql in _MANNSCHAFT_DFBNET_SQL:
            cur.execute(sql)
        cur.execute(_DDL_MANNSCHAFT_DFBNET_ALIAS)
        # Stand des letzten Spielplan-Imports (Schema v94, #171) – geteilt mit v93→v94.
        cur.execute(_DDL_DFBNET_IMPORT_STAND)
        # Schnappschuss des Importstands (Schema v83) – geteilt mit v82→v83
        for sql in _TERMINE_EXTERN_STAND_SQL:
            cur.execute(sql)
        # Offene Abweichungen aus dem Spielplan-Import (Schema v84) – geteilt
        # mit Migration v83→v84. Steht nach termine (FK auf termine.id).
        cur.execute(_DDL_TERMIN_ABWEICHUNG)
        # Kalender-Abos (Schema v89, #153): ein ICS-Feed je User, adressiert über
        # einen gehashten Token. DDL geteilt mit Migration v88→v89.
        cur.execute(_DDL_KALENDER_ABO)
        # Vorlauf der Termin-Erinnerungen (Schema v112): wann vor einem Termin die
        # erinnert werden, von denen noch keine Meldung vorliegt. Geteilt mit v111→v112.
        cur.execute(_DDL_TERMIN_ERINNERUNG_EINSTELLUNGEN)

        # Fibu-Export (Format hmd FBASC): Export-Lauf-Header + globale Konten-Konfiguration.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS fibu_exporte (
              id                  SERIAL PRIMARY KEY,
              exportiert_am       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              exportiert_von      TEXT NOT NULL,
              dateiname           TEXT NOT NULL,
              format              TEXT NOT NULL DEFAULT 'fbasc',
              anzahl_positionen   INTEGER NOT NULL DEFAULT 0,
              summe_cent          INTEGER NOT NULL DEFAULT 0,
              storno_von_export_id INTEGER REFERENCES fibu_exporte(id),
              -- 'id' = B<id>/G<id> (Läufe vor v124) | 'sprechend' = Beitrag-26Q3/Gebuehr-260926
              belegnummer_schema  TEXT NOT NULL DEFAULT 'sprechend',
              version             INTEGER NOT NULL DEFAULT 1,
              created_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by          TEXT NOT NULL,
              deleted_at          TEXT,
              deleted_by          TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS fibu_exporte_history (
              id                  INTEGER NOT NULL,
              version             INTEGER NOT NULL,
              exportiert_am       TEXT,
              exportiert_von      TEXT,
              dateiname           TEXT,
              format              TEXT,
              anzahl_positionen   INTEGER,
              summe_cent          INTEGER,
              storno_von_export_id INTEGER,
              belegnummer_schema  TEXT,
              created_at          TEXT,
              created_by          TEXT,
              deleted_at          TEXT,
              deleted_by          TEXT,
              PRIMARY KEY (id, version)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS fibu_einstellungen (
              id                       INTEGER PRIMARY KEY DEFAULT 1,
              debitor_konto_basis      INTEGER,
              default_gegenkonto       TEXT,
              default_steuerschluessel TEXT,
              verein_kostenstelle      INTEGER NOT NULL DEFAULT 12,
              default_kostentraeger    INTEGER NOT NULL DEFAULT 1,
              ul_aufwand_konto         TEXT,
              ul_kreditor_konto_basis  INTEGER,
              kassendifferenz_gegenkonto TEXT,
              -- Standard-Kreditor für Rechnungen (v109): Wohin das Geld geht, wenn
              -- NICHT an den Einreicher erstattet wird. Mitglieder bekommen ihr
              -- Personenkonto aus ul_kreditor_konto_basis, ein Fremdaussteller hat
              -- keine Mitgliedsnummer und läuft über dieses eine Konto. Gepflegt
              -- wird der Wert im Rechnungs-Bereich (Reiter Einstellungen).
              rechnung_kreditor_konto  TEXT,
              -- SEPA-Lastschrift (eigener Einzug, Ticket #114): Gläubiger-Angaben für
              -- die pain.008 und die Vorlauffrist bis zum Ausführungsdatum.
              sepa_glaeubiger_id       TEXT,
              sepa_glaeubiger_name     TEXT,
              sepa_iban                TEXT,
              sepa_bic                 TEXT,
              sepa_vorlauftage         INTEGER NOT NULL DEFAULT 2,
              version                  INTEGER NOT NULL DEFAULT 1,
              created_at               TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              created_by               TEXT,
              updated_at               TEXT,
              updated_by               TEXT,
              CHECK (id = 1)
            )
        """)
        cur.execute("INSERT INTO fibu_einstellungen (id, debitor_konto_basis) VALUES (1, 200000) ON CONFLICT (id) DO NOTHING")

        # Forward-Referenzen: Diese FKs werden erst NACH allen CREATE TABLE gesetzt,
        # weil ihre Ziel-Tabelle in der Erzeugungsreihenfolge später kommt
        # (mitglied vor users, beitrag_sollstellung vor kassenbuchungen).
        # Inline-REFERENCES würden beim Frischaufbau mit UndefinedTable abbrechen.
        # Constraint-Namen entsprechen den Postgres-Defaults, damit frisch gebaute
        # und hochmigrierte DBs identisch sind.
        cur.execute("""
            ALTER TABLE mitglied
            ADD CONSTRAINT mitglied_user_id_fkey
            FOREIGN KEY (user_id) REFERENCES users(id)
        """)
        cur.execute("""
            ALTER TABLE beitrag_sollstellung
            ADD CONSTRAINT beitrag_sollstellung_kassenbuchung_id_fkey
            FOREIGN KEY (kassenbuchung_id) REFERENCES kassenbuchungen(id)
        """)
        for tbl in ('beitrag_sollstellung', 'gebuehr_forderung'):
            cur.execute(f"""
                ALTER TABLE {tbl}
                ADD CONSTRAINT {tbl}_exportiert_in_export_id_fkey
                FOREIGN KEY (exportiert_in_export_id) REFERENCES fibu_exporte(id)
            """)
            cur.execute(f"""
                ALTER TABLE {tbl}
                ADD CONSTRAINT {tbl}_storno_exportiert_in_export_id_fkey
                FOREIGN KEY (storno_exportiert_in_export_id) REFERENCES fibu_exporte(id)
            """)

    # -----------------------------------
    # Trigger-Funktionen (PL/pgSQL)
    # -----------------------------------

    def _create_trigger_functions(self, cur):
        # Robuster Text→Datum-Cast: liefert NULL statt einer Exception, wenn der
        # Wert leer/ungültig ist (format- ODER kalendarisch, z. B. '2026-02-30').
        # Genutzt von Aggregat-Queries (StatistikRepository), die auf den als TEXT
        # gespeicherten Datumsfeldern rechnen. STABLE, da der ::date-Cast vom
        # DateStyle abhängen kann; STRICT → NULL-Eingabe ergibt NULL.
        cur.execute("""
            CREATE OR REPLACE FUNCTION safe_to_date(txt text) RETURNS date
            LANGUAGE plpgsql STABLE STRICT AS $$
            BEGIN
                RETURN txt::date;
            EXCEPTION WHEN others THEN
                RETURN NULL;
            END; $$;
        """)
        cur.execute(_FN_MITGLIED_AUDIT_INSERT)
        cur.execute(_FN_MITGLIED_AUDIT_UPDATE)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_mitglied_kontakt_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO mitglied_kontakt_history (
                    id, version, mitglied_id, typ, wert, label, ist_primaer,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.mitglied_id, NEW.typ, NEW.wert, NEW.label, NEW.ist_primaer,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_mitglied_kontakt_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO mitglied_kontakt_history (
                        id, version, mitglied_id, typ, wert, label, ist_primaer,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.mitglied_id, NEW.typ, NEW.wert, NEW.label, NEW.ist_primaer,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)
        # Seit v81 mit den DFBnet-Feldern – geteilte Konstanten, damit Frischaufbau
        # und Migration denselben Spaltensatz in die History schreiben.
        cur.execute(_FN_MANNSCHAFT_AUDIT_INSERT)
        cur.execute(_FN_MANNSCHAFT_AUDIT_UPDATE)
        cur.execute(_FN_MITGLIED_MANNSCHAFT_AUDIT_INSERT)
        cur.execute(_FN_MITGLIED_MANNSCHAFT_AUDIT_UPDATE)
        cur.execute(_FN_GEBUEHR_AUDIT_INSERT)
        cur.execute(_FN_GEBUEHR_AUDIT_UPDATE)
        cur.execute(_FN_GEBUEHR_FORDERUNG_AUDIT_INSERT)
        cur.execute(_FN_GEBUEHR_FORDERUNG_AUDIT_UPDATE)
        cur.execute(_FN_UL_ABRECHNUNG_AUDIT_INSERT)
        cur.execute(_FN_UL_ABRECHNUNG_AUDIT_UPDATE)
        cur.execute(_FN_UL_STUNDE_AUDIT_INSERT)
        cur.execute(_FN_UL_STUNDE_AUDIT_UPDATE)
        cur.execute(_FN_UL_SATZ_AUDIT_INSERT)
        cur.execute(_FN_UL_SATZ_AUDIT_UPDATE)
        for fn_sql in _RECHNUNG_FNS:
            cur.execute(fn_sql)
        for fn_sql in _SEPA_FNS:
            cur.execute(fn_sql)
        cur.execute(_FN_TUER_SCHLOSS_AUDIT_INSERT)
        cur.execute(_FN_TUER_SCHLOSS_AUDIT_UPDATE)
        cur.execute(_FN_SCHLUESSEL_CHIP_AUDIT_INSERT)
        cur.execute(_FN_SCHLUESSEL_CHIP_AUDIT_UPDATE)
        cur.execute(_FN_TUER_BERECHTIGUNG_AUDIT_INSERT)
        cur.execute(_FN_TUER_BERECHTIGUNG_AUDIT_UPDATE)
        cur.execute(_FN_SCHLIESSANLAGE_EINSTELLUNGEN_AUDIT_INSERT)
        cur.execute(_FN_SCHLIESSANLAGE_EINSTELLUNGEN_AUDIT_UPDATE)
        cur.execute(_FN_TICKET_ERINNERUNG_EINSTELLUNGEN_AUDIT_INSERT)
        cur.execute(_FN_TICKET_ERINNERUNG_EINSTELLUNGEN_AUDIT_UPDATE)
        cur.execute(_FN_TERMIN_ERINNERUNG_EINSTELLUNGEN_AUDIT_INSERT)
        cur.execute(_FN_TERMIN_ERINNERUNG_EINSTELLUNGEN_AUDIT_UPDATE)
        for fn_sql in _CHIP_GRUPPE_FNS:
            cur.execute(fn_sql)
        cur.execute(_FN_DFBNET_IMPORT_STAND_AUDIT_INSERT)
        cur.execute(_FN_DFBNET_IMPORT_STAND_AUDIT_UPDATE)
        cur.execute(_FN_TUER_APP_BERECHTIGUNG_AUDIT_INSERT)
        cur.execute(_FN_TUER_APP_BERECHTIGUNG_AUDIT_UPDATE)
        cur.execute(_FN_TRESOR_AUDIT_INSERT)
        cur.execute(_FN_TRESOR_AUDIT_UPDATE)
        cur.execute(_FN_TRESOR_FREIGABE_AUDIT_INSERT)
        cur.execute(_FN_TRESOR_FREIGABE_AUDIT_UPDATE)
        cur.execute(_FN_TRESOR_EINTRAG_AUDIT_INSERT)
        cur.execute(_FN_TRESOR_EINTRAG_AUDIT_UPDATE)
        cur.execute(_FN_TRESOR_KONTAKT_AUDIT_INSERT)
        cur.execute(_FN_TRESOR_KONTAKT_AUDIT_UPDATE)
        for fn_sql in (*_CLUBDECKEL_FNS, *_CLUBDECKEL_EVENT_FNS):
            cur.execute(fn_sql)
        cur.execute(_FN_PUSH_SUBSCRIPTIONS_AUDIT_INSERT)
        cur.execute(_FN_PUSH_SUBSCRIPTIONS_AUDIT_UPDATE)
        cur.execute(_FN_WEBAUTHN_CREDENTIAL_AUDIT_INSERT)
        cur.execute(_FN_WEBAUTHN_CREDENTIAL_AUDIT_UPDATE)
        cur.execute(_FN_MITGLIED_VORZEIT_AUDIT_INSERT)
        cur.execute(_FN_MITGLIED_VORZEIT_AUDIT_UPDATE)
        cur.execute(_FN_TERMINE_AUDIT_INSERT)
        cur.execute(_FN_TERMINE_AUDIT_UPDATE)
        cur.execute(_FN_TERMIN_ZUSAGE_AUDIT_INSERT)
        cur.execute(_FN_TERMIN_ZUSAGE_AUDIT_UPDATE)
        cur.execute(_FN_TERMIN_SERIE_AUDIT_INSERT)
        cur.execute(_FN_TERMIN_SERIE_AUDIT_UPDATE)
        cur.execute(_FN_SPIELSTAETTE_AUDIT_INSERT)
        cur.execute(_FN_SPIELSTAETTE_AUDIT_UPDATE)
        cur.execute(_FN_TERMIN_ABWEICHUNG_AUDIT_INSERT)
        cur.execute(_FN_TERMIN_ABWEICHUNG_AUDIT_UPDATE)
        cur.execute(_FN_KALENDER_ABO_AUDIT_INSERT)
        cur.execute(_FN_KALENDER_ABO_AUDIT_UPDATE)
        cur.execute(_FN_ALIAS_AUDIT_INSERT)
        cur.execute(_FN_ALIAS_AUDIT_UPDATE)
        cur.execute(_FN_ABTEILUNG_AUDIT_INSERT)
        cur.execute(_FN_ABTEILUNG_AUDIT_UPDATE)
        cur.execute(_FN_MITGLIED_ABTEILUNG_AUDIT_INSERT)
        cur.execute(_FN_MITGLIED_ABTEILUNG_AUDIT_UPDATE)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_users_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO users_history (
                    id, version, username, email, password_hash, role, active, last_login, last_seen,
                    telegram_id, matrix_id, preferred_contact,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.username, NEW.email, NEW.password_hash, NEW.role,
                    NEW.active, NEW.last_login, NEW.last_seen, NEW.telegram_id, NEW.matrix_id, NEW.preferred_contact,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_users_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO users_history (
                        id, version, username, email, password_hash, role, active, last_login, last_seen,
                        telegram_id, matrix_id, preferred_contact,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.username, NEW.email, NEW.password_hash, NEW.role,
                        NEW.active, NEW.last_login, NEW.last_seen, NEW.telegram_id, NEW.matrix_id, NEW.preferred_contact,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_auth_tokens_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO auth_tokens_history (
                    id, version, user_id, token_hash, token_type, expires_at, used_at, created_at
                ) VALUES (
                    NEW.id, NEW.version, NEW.user_id, NEW.token_hash, NEW.token_type,
                    NEW.expires_at, NEW.used_at, NEW.created_at
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_auth_tokens_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO auth_tokens_history (
                        id, version, user_id, token_hash, token_type, expires_at, used_at, created_at
                    ) VALUES (
                        NEW.id, NEW.version, NEW.user_id, NEW.token_hash, NEW.token_type,
                        NEW.expires_at, NEW.used_at, NEW.created_at
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_user_sessions_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO user_sessions_history (
                    id, version, user_id, sid, user_agent, ip, device_label,
                    expires_at, last_seen_at, revoked_at, revoked_by, created_at
                ) VALUES (
                    NEW.id, NEW.version, NEW.user_id, NEW.sid, NEW.user_agent, NEW.ip, NEW.device_label,
                    NEW.expires_at, NEW.last_seen_at, NEW.revoked_at, NEW.revoked_by, NEW.created_at
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_user_sessions_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO user_sessions_history (
                        id, version, user_id, sid, user_agent, ip, device_label,
                        expires_at, last_seen_at, revoked_at, revoked_by, created_at
                    ) VALUES (
                        NEW.id, NEW.version, NEW.user_id, NEW.sid, NEW.user_agent, NEW.ip, NEW.device_label,
                        NEW.expires_at, NEW.last_seen_at, NEW.revoked_at, NEW.revoked_by, NEW.created_at
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_user_permissions_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO user_permissions_history (
                    id, version, user_id, permission, effect, abteilung_id,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.user_id, NEW.permission, NEW.effect, NEW.abteilung_id,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_user_permissions_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO user_permissions_history (
                        id, version, user_id, permission, effect, abteilung_id,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.user_id, NEW.permission, NEW.effect, NEW.abteilung_id,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_funktion_permission_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO funktion_permission_history (
                    id, version, funktion_id, permission,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.funktion_id, NEW.permission,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_funktion_permission_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO funktion_permission_history (
                        id, version, funktion_id, permission,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.funktion_id, NEW.permission,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)
        cur.execute(_FN_KASSEN_AUDIT_INSERT)
        cur.execute(_FN_KASSEN_AUDIT_UPDATE)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_kassenbuchungen_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO kassenbuchungen_history (
                    id, version, kasse_id, buchungsdatum, belegnummer, buchungstext,
                    kategorie, einnahme_cent, ausgabe_cent, notiz, exportiert_in_export_id,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.kasse_id, NEW.buchungsdatum, NEW.belegnummer,
                    NEW.buchungstext, NEW.kategorie, NEW.einnahme_cent, NEW.ausgabe_cent,
                    NEW.notiz, NEW.exportiert_in_export_id,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_kassenbuchungen_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO kassenbuchungen_history (
                        id, version, kasse_id, buchungsdatum, belegnummer, buchungstext,
                        kategorie, einnahme_cent, ausgabe_cent, notiz, exportiert_in_export_id,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.kasse_id, NEW.buchungsdatum, NEW.belegnummer,
                        NEW.buchungstext, NEW.kategorie, NEW.einnahme_cent, NEW.ausgabe_cent,
                        NEW.notiz, NEW.exportiert_in_export_id,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)
        cur.execute(_FN_KASSENBUCH_EXPORTE_AUDIT_INSERT)
        cur.execute(_FN_FIBU_EXPORTE_AUDIT_INSERT)
        cur.execute(_FN_FIBU_EXPORTE_AUDIT_UPDATE)
        cur.execute(_FN_KASSENBUCH_EXPORTE_AUDIT_UPDATE)
        cur.execute(_FN_FIBU_EINSTELLUNGEN_AUDIT_INSERT)
        cur.execute(_FN_FIBU_EINSTELLUNGEN_AUDIT_UPDATE)
        cur.execute(_FN_BEITRAG_EINSTELLUNGEN_AUDIT_INSERT)
        cur.execute(_FN_BEITRAG_EINSTELLUNGEN_AUDIT_UPDATE)
        cur.execute(_FN_PRUNE_EINSTELLUNGEN_AUDIT_INSERT)
        cur.execute(_FN_PRUNE_EINSTELLUNGEN_AUDIT_UPDATE)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_kasse_berechtigungen_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO kasse_berechtigungen_history (
                    id, version, kasse_id, user_id,
                    darf_lesen, darf_schreiben, darf_exportieren,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.kasse_id, NEW.user_id,
                    NEW.darf_lesen, NEW.darf_schreiben, NEW.darf_exportieren,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_kasse_berechtigungen_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO kasse_berechtigungen_history (
                        id, version, kasse_id, user_id,
                        darf_lesen, darf_schreiben, darf_exportieren,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.kasse_id, NEW.user_id,
                        NEW.darf_lesen, NEW.darf_schreiben, NEW.darf_exportieren,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)
        cur.execute(_FN_KASSEN_KATEGORIEN_AUDIT_INSERT)
        cur.execute(_FN_KASSEN_KATEGORIEN_AUDIT_UPDATE)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_kassen_zaehlungen_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO kassen_zaehlungen_history (
                    id, version, kasse_id, buchung_id, ausloesende_buchung_id,
                    stueckelung, ist_cent, soll_cent, differenz_cent, notiz,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.kasse_id, NEW.buchung_id, NEW.ausloesende_buchung_id,
                    NEW.stueckelung, NEW.ist_cent, NEW.soll_cent, NEW.differenz_cent, NEW.notiz,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_kassen_zaehlungen_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO kassen_zaehlungen_history (
                        id, version, kasse_id, buchung_id, ausloesende_buchung_id,
                        stueckelung, ist_cent, soll_cent, differenz_cent, notiz,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.kasse_id, NEW.buchung_id, NEW.ausloesende_buchung_id,
                        NEW.stueckelung, NEW.ist_cent, NEW.soll_cent, NEW.differenz_cent, NEW.notiz,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)
        cur.execute(_FN_TICKET_BEREICHE_AUDIT_INSERT)
        cur.execute(_FN_TICKET_BEREICHE_AUDIT_UPDATE)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_ticket_kategorien_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO ticket_kategorien_history (
                    id, version, name, icon,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.name, NEW.icon,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_ticket_kategorien_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO ticket_kategorien_history (
                        id, version, name, icon,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.name, NEW.icon,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)
        cur.execute(_FN_TICKETS_AUDIT_INSERT)
        cur.execute(_FN_TICKETS_AUDIT_UPDATE)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_ticket_kommentare_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO ticket_kommentare_history (
                    id, version, ticket_id, autor_id, inhalt, sichtbarkeit,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.ticket_id, NEW.autor_id, NEW.inhalt, NEW.sichtbarkeit,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_ticket_kommentare_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO ticket_kommentare_history (
                        id, version, ticket_id, autor_id, inhalt, sichtbarkeit,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.ticket_id, NEW.autor_id, NEW.inhalt, NEW.sichtbarkeit,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_ticket_bereich_berechtigungen_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO ticket_bereich_berechtigungen_history (
                    id, version, bereich_id, user_id,
                    darf_lesen, darf_bearbeiten, darf_schliessen,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.bereich_id, NEW.user_id,
                    NEW.darf_lesen, NEW.darf_bearbeiten, NEW.darf_schliessen,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_ticket_bereich_berechtigungen_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO ticket_bereich_berechtigungen_history (
                        id, version, bereich_id, user_id,
                        darf_lesen, darf_bearbeiten, darf_schliessen,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.bereich_id, NEW.user_id,
                        NEW.darf_lesen, NEW.darf_bearbeiten, NEW.darf_schliessen,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)

        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_ticket_teilnehmer_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO ticket_teilnehmer_history (
                    id, version, ticket_id, user_id, hinzugefuegt_von, hinzugefuegt_am,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.ticket_id, NEW.user_id, NEW.hinzugefuegt_von, NEW.hinzugefuegt_am,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_ticket_teilnehmer_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO ticket_teilnehmer_history (
                        id, version, ticket_id, user_id, hinzugefuegt_von, hinzugefuegt_am,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.ticket_id, NEW.user_id, NEW.hinzugefuegt_von, NEW.hinzugefuegt_am,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)

        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_mitglied_funktion_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO mitglied_funktion_history (
                    id, version, mitglied_id, abteilung_id, funktion, von, bis,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.mitglied_id, NEW.abteilung_id, NEW.funktion, NEW.von, NEW.bis,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_mitglied_funktion_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO mitglied_funktion_history (
                        id, version, mitglied_id, abteilung_id, funktion, von, bis,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.mitglied_id, NEW.abteilung_id, NEW.funktion, NEW.von, NEW.bis,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by, NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)
        cur.execute(_FN_BEITRAGSREGEL_AUDIT_INSERT)
        cur.execute(_FN_BEITRAGSREGEL_AUDIT_UPDATE)
        cur.execute(_FN_BEITRAG_SOLLSTELLUNG_AUDIT_INSERT)
        cur.execute(_FN_BEITRAG_SOLLSTELLUNG_AUDIT_UPDATE)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_funktion_audit_insert() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO funktion_history (
                    id, version, key, name, beschreibung,
                    created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                ) VALUES (
                    NEW.id, NEW.version, NEW.key, NEW.name, NEW.beschreibung,
                    NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by,
                    NEW.deleted_at, NEW.deleted_by
                );
                RETURN NEW;
            END; $$;
        """)
        cur.execute("""
            CREATE OR REPLACE FUNCTION fn_funktion_audit_update() RETURNS TRIGGER LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.version != OLD.version THEN
                    INSERT INTO funktion_history (
                        id, version, key, name, beschreibung,
                        created_at, created_by, updated_at, updated_by, deleted_at, deleted_by
                    ) VALUES (
                        NEW.id, NEW.version, NEW.key, NEW.name, NEW.beschreibung,
                        NEW.created_at, NEW.created_by, NEW.updated_at, NEW.updated_by,
                        NEW.deleted_at, NEW.deleted_by
                    );
                END IF;
                RETURN NEW;
            END; $$;
        """)

    # -----------------------------------
    # Trigger-Bindungen
    # -----------------------------------

    def _create_triggers(self, cur):
        for name, event, table, fn in [
            ('trig_mitglied_audit_insert',                          'INSERT', 'mitglied',                          'fn_mitglied_audit_insert'),
            ('trig_mitglied_audit_update',                          'UPDATE', 'mitglied',                          'fn_mitglied_audit_update'),
            ('trig_abteilung_audit_insert',                         'INSERT', 'abteilung',                         'fn_abteilung_audit_insert'),
            ('trig_abteilung_audit_update',                         'UPDATE', 'abteilung',                         'fn_abteilung_audit_update'),
            ('trig_mitglied_abteilung_audit_insert',                'INSERT', 'mitglied_abteilung',                'fn_mitglied_abteilung_audit_insert'),
            ('trig_mitglied_abteilung_audit_update',                'UPDATE', 'mitglied_abteilung',                'fn_mitglied_abteilung_audit_update'),
            ('trig_mitglied_funktion_audit_insert',                 'INSERT', 'mitglied_funktion',                 'fn_mitglied_funktion_audit_insert'),
            ('trig_mitglied_funktion_audit_update',                 'UPDATE', 'mitglied_funktion',                 'fn_mitglied_funktion_audit_update'),
            ('trig_mitglied_kontakt_audit_insert',                  'INSERT', 'mitglied_kontakt',                  'fn_mitglied_kontakt_audit_insert'),
            ('trig_mitglied_kontakt_audit_update',                  'UPDATE', 'mitglied_kontakt',                  'fn_mitglied_kontakt_audit_update'),
            ('trig_mannschaft_audit_insert',                        'INSERT', 'mannschaft',                        'fn_mannschaft_audit_insert'),
            ('trig_mannschaft_audit_update',                        'UPDATE', 'mannschaft',                        'fn_mannschaft_audit_update'),
            ('trig_mitglied_mannschaft_audit_insert',               'INSERT', 'mitglied_mannschaft',               'fn_mitglied_mannschaft_audit_insert'),
            ('trig_mitglied_mannschaft_audit_update',               'UPDATE', 'mitglied_mannschaft',               'fn_mitglied_mannschaft_audit_update'),
            ('trig_gebuehr_audit_insert',                           'INSERT', 'gebuehr',                           'fn_gebuehr_audit_insert'),
            ('trig_gebuehr_audit_update',                           'UPDATE', 'gebuehr',                           'fn_gebuehr_audit_update'),
            ('trig_gebuehr_forderung_audit_insert',                 'INSERT', 'gebuehr_forderung',                 'fn_gebuehr_forderung_audit_insert'),
            ('trig_gebuehr_forderung_audit_update',                 'UPDATE', 'gebuehr_forderung',                 'fn_gebuehr_forderung_audit_update'),
            ('trig_users_audit_insert',                             'INSERT', 'users',                             'fn_users_audit_insert'),
            ('trig_users_audit_update',                             'UPDATE', 'users',                             'fn_users_audit_update'),
            ('trig_auth_tokens_audit_insert',                       'INSERT', 'auth_tokens',                       'fn_auth_tokens_audit_insert'),
            ('trig_auth_tokens_audit_update',                       'UPDATE', 'auth_tokens',                       'fn_auth_tokens_audit_update'),
            ('trig_user_sessions_audit_insert',                     'INSERT', 'user_sessions',                     'fn_user_sessions_audit_insert'),
            ('trig_user_sessions_audit_update',                     'UPDATE', 'user_sessions',                     'fn_user_sessions_audit_update'),
            ('trig_user_permissions_audit_insert',                  'INSERT', 'user_permissions',                  'fn_user_permissions_audit_insert'),
            ('trig_user_permissions_audit_update',                  'UPDATE', 'user_permissions',                  'fn_user_permissions_audit_update'),
            ('trig_kassen_audit_insert',                            'INSERT', 'kassen',                            'fn_kassen_audit_insert'),
            ('trig_kassen_audit_update',                            'UPDATE', 'kassen',                            'fn_kassen_audit_update'),
            ('trig_kassenbuchungen_audit_insert',                   'INSERT', 'kassenbuchungen',                   'fn_kassenbuchungen_audit_insert'),
            ('trig_kassenbuchungen_audit_update',                   'UPDATE', 'kassenbuchungen',                   'fn_kassenbuchungen_audit_update'),
            ('trig_kassenbuch_exporte_audit_insert',                'INSERT', 'kassenbuch_exporte',                'fn_kassenbuch_exporte_audit_insert'),
            ('trig_kassenbuch_exporte_audit_update',                'UPDATE', 'kassenbuch_exporte',                'fn_kassenbuch_exporte_audit_update'),
            ('trig_fibu_exporte_audit_insert',                      'INSERT', 'fibu_exporte',                      'fn_fibu_exporte_audit_insert'),
            ('trig_fibu_exporte_audit_update',                      'UPDATE', 'fibu_exporte',                      'fn_fibu_exporte_audit_update'),
            ('trig_fibu_einstellungen_audit_insert',                'INSERT', 'fibu_einstellungen',                'fn_fibu_einstellungen_audit_insert'),
            ('trig_fibu_einstellungen_audit_update',                'UPDATE', 'fibu_einstellungen',                'fn_fibu_einstellungen_audit_update'),
            ('trig_beitrag_einstellungen_audit_insert',             'INSERT', 'beitrag_einstellungen',             'fn_beitrag_einstellungen_audit_insert'),
            ('trig_beitrag_einstellungen_audit_update',             'UPDATE', 'beitrag_einstellungen',             'fn_beitrag_einstellungen_audit_update'),
            ('trig_prune_einstellungen_audit_insert',               'INSERT', 'prune_einstellungen',               'fn_prune_einstellungen_audit_insert'),
            ('trig_prune_einstellungen_audit_update',               'UPDATE', 'prune_einstellungen',               'fn_prune_einstellungen_audit_update'),
            ('trig_kasse_berechtigungen_audit_insert',              'INSERT', 'kasse_berechtigungen',              'fn_kasse_berechtigungen_audit_insert'),
            ('trig_kasse_berechtigungen_audit_update',              'UPDATE', 'kasse_berechtigungen',              'fn_kasse_berechtigungen_audit_update'),
            ('trig_kassen_kategorien_audit_insert',                 'INSERT', 'kassen_kategorien',                 'fn_kassen_kategorien_audit_insert'),
            ('trig_kassen_kategorien_audit_update',                 'UPDATE', 'kassen_kategorien',                 'fn_kassen_kategorien_audit_update'),
            ('trig_kassen_zaehlungen_audit_insert',                 'INSERT', 'kassen_zaehlungen',                 'fn_kassen_zaehlungen_audit_insert'),
            ('trig_kassen_zaehlungen_audit_update',                 'UPDATE', 'kassen_zaehlungen',                 'fn_kassen_zaehlungen_audit_update'),
            ('trig_ticket_bereiche_audit_insert',                   'INSERT', 'ticket_bereiche',                   'fn_ticket_bereiche_audit_insert'),
            ('trig_ticket_bereiche_audit_update',                   'UPDATE', 'ticket_bereiche',                   'fn_ticket_bereiche_audit_update'),
            ('trig_ticket_kategorien_audit_insert',                 'INSERT', 'ticket_kategorien',                 'fn_ticket_kategorien_audit_insert'),
            ('trig_ticket_kategorien_audit_update',                 'UPDATE', 'ticket_kategorien',                 'fn_ticket_kategorien_audit_update'),
            ('trig_tickets_audit_insert',                           'INSERT', 'tickets',                           'fn_tickets_audit_insert'),
            ('trig_tickets_audit_update',                           'UPDATE', 'tickets',                           'fn_tickets_audit_update'),
            ('trig_ticket_kommentare_audit_insert',                 'INSERT', 'ticket_kommentare',                 'fn_ticket_kommentare_audit_insert'),
            ('trig_ticket_kommentare_audit_update',                 'UPDATE', 'ticket_kommentare',                 'fn_ticket_kommentare_audit_update'),
            ('trig_ticket_bereich_berechtigungen_audit_insert',     'INSERT', 'ticket_bereich_berechtigungen',     'fn_ticket_bereich_berechtigungen_audit_insert'),
            ('trig_ticket_bereich_berechtigungen_audit_update',     'UPDATE', 'ticket_bereich_berechtigungen',     'fn_ticket_bereich_berechtigungen_audit_update'),
            ('trig_ticket_teilnehmer_audit_insert',                 'INSERT', 'ticket_teilnehmer',                 'fn_ticket_teilnehmer_audit_insert'),
            ('trig_ticket_teilnehmer_audit_update',                 'UPDATE', 'ticket_teilnehmer',                 'fn_ticket_teilnehmer_audit_update'),
            ('trig_beitragsregel_audit_insert',                     'INSERT', 'beitragsregel',                     'fn_beitragsregel_audit_insert'),
            ('trig_beitragsregel_audit_update',                     'UPDATE', 'beitragsregel',                     'fn_beitragsregel_audit_update'),
            ('trig_beitrag_sollstellung_audit_insert',              'INSERT', 'beitrag_sollstellung',              'fn_beitrag_sollstellung_audit_insert'),
            ('trig_beitrag_sollstellung_audit_update',              'UPDATE', 'beitrag_sollstellung',              'fn_beitrag_sollstellung_audit_update'),
            ('trig_funktion_audit_insert',                          'INSERT', 'funktion',                          'fn_funktion_audit_insert'),
            ('trig_funktion_audit_update',                          'UPDATE', 'funktion',                          'fn_funktion_audit_update'),
            ('trig_funktion_permission_audit_insert',               'INSERT', 'funktion_permission',               'fn_funktion_permission_audit_insert'),
            ('trig_funktion_permission_audit_update',               'UPDATE', 'funktion_permission',               'fn_funktion_permission_audit_update'),
            *_UL_TRIGGERS,
            *_RECHNUNG_TRIGGERS,
            *_SEPA_TRIGGERS,
            *_ZUTRITT_TRIGGERS,
            *_SCHLIESSANLAGE_EINSTELLUNGEN_TRIGGERS,
            *_TICKET_ERINNERUNG_EINSTELLUNGEN_TRIGGERS,
            *_TERMIN_ERINNERUNG_EINSTELLUNGEN_TRIGGERS,
            *_CHIP_GRUPPE_TRIGGERS,
            *_TUER_APP_BERECHTIGUNG_TRIGGERS,
            *_TRESOR_TRIGGERS,
            *_TRESOR_KONTAKT_TRIGGERS,
            *_CLUBDECKEL_TRIGGERS,
            *_CLUBDECKEL_EVENT_TRIGGERS,
            *_PUSH_SUBSCRIPTIONS_TRIGGERS,
            *_WEBAUTHN_TRIGGERS,
            *_MITGLIED_VORZEIT_TRIGGERS,
            *_TERMINE_TRIGGERS,
            *_TERMIN_ZUSAGE_TRIGGERS,
            *_TERMIN_SERIE_TRIGGERS,
            *_SPIELSTAETTE_TRIGGERS,
            *_MANNSCHAFT_DFBNET_TRIGGERS,
            *_DFBNET_IMPORT_STAND_TRIGGERS,
            *_TERMIN_ABWEICHUNG_TRIGGERS,
            *_KALENDER_ABO_TRIGGERS,
        ]:
            cur.execute(f"""
                CREATE OR REPLACE TRIGGER {name}
                AFTER {event} ON {table}
                FOR EACH ROW EXECUTE FUNCTION {fn}();
            """)

    # -----------------------------------
    # Indizes
    # -----------------------------------

    def _create_indexes(self, cur):
        for name, target in [
            ("idx_users_username",                                  "users(username)"),
            ("idx_users_email",                                     "users(email)"),
            ("idx_users_role",                                      "users(role)"),
            ("idx_users_active",                                    "users(active)"),
            ("idx_users_deleted_at",                                "users(deleted_at)"),
            ("idx_users_history_id",                                "users_history(id)"),
            ("idx_auth_tokens_token_hash",                          "auth_tokens(token_hash)"),
            ("idx_auth_tokens_user_id",                             "auth_tokens(user_id)"),
            ("idx_auth_tokens_expires_at",                          "auth_tokens(expires_at)"),
            ("idx_auth_tokens_token_type",                          "auth_tokens(token_type)"),
            ("idx_auth_tokens_history_id",                          "auth_tokens_history(id)"),
            ("idx_user_sessions_sid",                               "user_sessions(sid)"),
            ("idx_user_sessions_user_id",                           "user_sessions(user_id)"),
            ("idx_user_sessions_expires_at",                        "user_sessions(expires_at)"),
            ("idx_user_sessions_revoked_at",                        "user_sessions(revoked_at)"),
            ("idx_user_sessions_history_id",                        "user_sessions_history(id)"),
            ("idx_user_permissions_user_id",                        "user_permissions(user_id)"),
            ("idx_user_permissions_permission",                     "user_permissions(permission)"),
            ("idx_user_permissions_deleted_at",                     "user_permissions(deleted_at)"),
            ("idx_user_permissions_history_id",                     "user_permissions_history(id)"),
            ("idx_access_log_created",                              "access_log(created_at DESC)"),
            ("idx_access_log_event",                                "access_log(event_type)"),
            ("idx_access_log_user",                                 "access_log(user_id)"),
            ("idx_access_log_category",                             "access_log(category, created_at)"),
            ("idx_funktion_permission_funktion_id",                 "funktion_permission(funktion_id)"),
            ("idx_funktion_permission_deleted_at",                  "funktion_permission(deleted_at)"),
            ("idx_funktion_permission_history_id",                  "funktion_permission_history(id)"),
            *_UL_INDEXES,
            *_RECHNUNG_INDEXES,
            *_SEPA_INDEXES,
            ("idx_kassen_deleted_at",                               "kassen(deleted_at)"),
            ("idx_kassen_abteilung_id",                             "kassen(abteilung_id)"),
            ("idx_kassenbuchungen_kasse_id",                        "kassenbuchungen(kasse_id)"),
            ("idx_kassenbuchungen_buchungsdatum",                   "kassenbuchungen(buchungsdatum)"),
            ("idx_kassenbuchungen_deleted_at",                      "kassenbuchungen(deleted_at)"),
            ("idx_kassenbuchungen_export_id",                       "kassenbuchungen(exportiert_in_export_id)"),
            ("idx_kassenbuchungen_belegnummer",                     "kassenbuchungen(kasse_id, belegnummer)"),
            ("idx_kassenbuchungen_history_id",                      "kassenbuchungen_history(id)"),
            ("idx_kassenbuch_exporte_kasse_id",                     "kassenbuch_exporte(kasse_id)"),
            ("idx_kassenbuch_exporte_zeitraum",                     "kassenbuch_exporte(zeitraum_von, zeitraum_bis)"),
            ("idx_kasse_berechtigungen_kasse_id",                   "kasse_berechtigungen(kasse_id)"),
            ("idx_kasse_berechtigungen_user_id",                    "kasse_berechtigungen(user_id)"),
            ("idx_kasse_berechtigungen_deleted_at",                 "kasse_berechtigungen(deleted_at)"),
            ("idx_kasse_berechtigungen_history_id",                 "kasse_berechtigungen_history(id)"),
            ("idx_kassen_kategorien_kasse_id",                      "kassen_kategorien(kasse_id)"),
            ("idx_kassen_kategorien_deleted_at",                    "kassen_kategorien(deleted_at)"),
            ("idx_kassen_kategorien_history_id",                    "kassen_kategorien_history(id)"),
            ("idx_kassen_zaehlungen_kasse_id",                      "kassen_zaehlungen(kasse_id)"),
            ("idx_kassen_zaehlungen_deleted_at",                    "kassen_zaehlungen(deleted_at)"),
            ("idx_kassen_zaehlungen_buchung_id",                    "kassen_zaehlungen(buchung_id)"),
            ("idx_kassen_zaehlungen_history_id",                    "kassen_zaehlungen_history(id)"),
            ("idx_ticket_bereiche_deleted_at",                      "ticket_bereiche(deleted_at)"),
            ("idx_ticket_kategorien_deleted_at",                    "ticket_kategorien(deleted_at)"),
            ("idx_tickets_status",                                  "tickets(status)"),
            ("idx_tickets_prioritaet",                              "tickets(prioritaet)"),
            ("idx_tickets_bereich_id",                              "tickets(bereich_id)"),
            ("idx_tickets_kategorie_id",                            "tickets(kategorie_id)"),
            ("idx_tickets_gemeldet_von",                            "tickets(gemeldet_von)"),
            ("idx_tickets_zugewiesen_an",                           "tickets(zugewiesen_an)"),
            ("idx_tickets_deleted_at",                              "tickets(deleted_at)"),
            ("idx_tickets_history_id",                              "tickets_history(id)"),
            ("idx_ticket_kommentare_ticket_id",                     "ticket_kommentare(ticket_id)"),
            ("idx_ticket_kommentare_autor_id",                      "ticket_kommentare(autor_id)"),
            ("idx_ticket_kommentare_deleted_at",                    "ticket_kommentare(deleted_at)"),
            ("idx_ticket_kommentare_history_id",                    "ticket_kommentare_history(id)"),
            ("idx_ticket_anhaenge_ticket_id",                       "ticket_anhaenge(ticket_id)"),
            ("idx_ticket_anhaenge_kommentar_id",                    "ticket_anhaenge(kommentar_id)"),
            ("idx_ticket_anhaenge_deleted_at",                      "ticket_anhaenge(deleted_at)"),
            ("idx_ticket_teilnehmer_ticket_id",                     "ticket_teilnehmer(ticket_id)"),
            ("idx_ticket_teilnehmer_user_id",                       "ticket_teilnehmer(user_id)"),
            *_TICKET_TEILNEHMER_INDEXES,
            ("idx_ticket_bereich_berechtigungen_bereich_id",        "ticket_bereich_berechtigungen(bereich_id)"),
            ("idx_ticket_bereich_berechtigungen_user_id",           "ticket_bereich_berechtigungen(user_id)"),
            ("idx_ticket_bereich_berechtigungen_deleted_at",        "ticket_bereich_berechtigungen(deleted_at)"),
            ("idx_ticket_bereich_berechtigungen_history_id",        "ticket_bereich_berechtigungen_history(id)"),
            *_TICKET_ZUGRIFF_LOG_INDEXES,
            ("idx_kassenbuchung_anhaenge_buchung_id",               "kassenbuchung_anhaenge(buchung_id)"),
            ("idx_kassenbuchung_anhaenge_deleted_at",               "kassenbuchung_anhaenge(deleted_at)"),
            ("idx_mitglied_kontakt_mitglied_id",                    "mitglied_kontakt(mitglied_id)"),
            ("idx_mitglied_kontakt_deleted_at",                     "mitglied_kontakt(deleted_at)"),
            ("idx_mitglied_kontakt_history_id",                     "mitglied_kontakt_history(id)"),
            ("idx_mannschaft_abteilung_id",                         "mannschaft(abteilung_id)"),
            ("idx_mannschaft_deleted_at",                           "mannschaft(deleted_at)"),
            ("idx_mannschaft_history_id",                           "mannschaft_history(id)"),
            ("idx_mitglied_mannschaft_mitglied_id",                 "mitglied_mannschaft(mitglied_id)"),
            ("idx_mitglied_mannschaft_mannschaft_id",               "mitglied_mannschaft(mannschaft_id)"),
            ("idx_mitglied_mannschaft_deleted_at",                  "mitglied_mannschaft(deleted_at)"),
            ("idx_mitglied_mannschaft_history_id",                  "mitglied_mannschaft_history(id)"),
            ("idx_gebuehr_abteilung_id",                            "gebuehr(abteilung_id)"),
            ("idx_gebuehr_deleted_at",                              "gebuehr(deleted_at)"),
            ("idx_gebuehr_history_id",                              "gebuehr_history(id)"),
            ("idx_gebuehr_forderung_mitglied_id",                   "gebuehr_forderung(mitglied_id)"),
            ("idx_gebuehr_forderung_gebuehr_id",                    "gebuehr_forderung(gebuehr_id)"),
            ("idx_gebuehr_forderung_status",                        "gebuehr_forderung(status)"),
            ("idx_gebuehr_forderung_deleted_at",                    "gebuehr_forderung(deleted_at)"),
            ("idx_gebuehr_forderung_history_id",                    "gebuehr_forderung_history(id)"),
            ("idx_beitrag_sollstellung_export_id",                  "beitrag_sollstellung(exportiert_in_export_id)"),
            ("idx_beitrag_sollstellung_storno_export_id",           "beitrag_sollstellung(storno_exportiert_in_export_id)"),
            ("idx_gebuehr_forderung_export_id",                     "gebuehr_forderung(exportiert_in_export_id)"),
            ("idx_gebuehr_forderung_storno_export_id",              "gebuehr_forderung(storno_exportiert_in_export_id)"),
            ("idx_fibu_exporte_storno_von_export_id",               "fibu_exporte(storno_von_export_id)"),
            ("idx_fibu_exporte_history_id",                         "fibu_exporte_history(id)"),
            *_ZUTRITT_INDEXES,
            *_ZUTRITT_EXTERN_INDEXES,
            *_CHIP_GRUPPE_INDEXES,
            *_ZUTRITT_CHIP_USER_INDEXES,
            *_ZUTRITT_LOG_USER_INDEXES,
            *_TUER_APP_BERECHTIGUNG_INDEXES,
            *_TRESOR_INDEXES,
            *_TRESOR_KONTAKT_INDEXES,
            *_CLUBDECKEL_INDEXES,
            *_CLUBDECKEL_EVENT_INDEXES,
            *_CLUBDECKEL_VORTRAG_INDEXES,
            *_TICKET_LOESCH_REF_INDEXES,
            *_PUSH_SUBSCRIPTIONS_INDEXES,
            *_WEBAUTHN_INDEXES,
            *_CLUBDECKEL_MELDUNG_INDEXES,
            *_MITGLIED_VORZEIT_INDEXES,
            *_TERMINE_INDEXES,
            *_TERMIN_ZUSAGE_INDEXES,
            *_TERMIN_SERIE_INDEXES,
            *_SPIELSTAETTE_INDEXES,
            *_MANNSCHAFT_DFBNET_INDEXES,
            *_TERMIN_ABWEICHUNG_INDEXES,
            *_KALENDER_ABO_INDEXES,
        ]:
            cur.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")

        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uix_mitglied_user_id       ON mitglied (user_id)  WHERE user_id IS NOT NULL")
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uix_mitglied_kontakt_primaer ON mitglied_kontakt (mitglied_id, typ) WHERE ist_primaer AND deleted_at IS NULL")
        cur.execute(_UIX_USERS_EMAIL_ACTIVE)
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uix_users_username_active ON users (username)    WHERE deleted_at IS NULL")
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uix_users_telegram_id     ON users (telegram_id) WHERE telegram_id IS NOT NULL AND deleted_at IS NULL")
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uix_users_matrix_id       ON users (matrix_id)   WHERE matrix_id   IS NOT NULL AND deleted_at IS NULL")
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uix_kassen_kategorien_scope_name ON kassen_kategorien (COALESCE(kasse_id, 0), lower(name)) WHERE deleted_at IS NULL")
        for sql in _ZUTRITT_UNIQUE_INDEXES:
            cur.execute(sql)
        for sql in _ZUTRITT_EXTERN_UNIQUE_INDEXES:
            cur.execute(sql)
        for sql in _CHIP_GRUPPE_UNIQUE_INDEXES:
            cur.execute(sql)
        for sql in _TRESOR_UNIQUE_INDEXES:
            cur.execute(sql)
        for sql in (*_CLUBDECKEL_UNIQUE_INDEXES, *_CLUBDECKEL_EVENT_UNIQUE_INDEXES,
                    *_CLUBDECKEL_VORTRAG_UNIQUE_INDEXES):
            cur.execute(sql)
        for sql in _TERMINE_UNIQUE_INDEXES:
            cur.execute(sql)
        for sql in _TERMIN_ZUSAGE_UNIQUE_INDEXES:
            cur.execute(sql)
        for sql in _SEPA_UNIQUE_INDEXES:
            cur.execute(sql)
        for sql in _SPIELSTAETTE_UNIQUE_INDEXES:
            cur.execute(sql)
        for sql in _MANNSCHAFT_DFBNET_UNIQUE_INDEXES:
            cur.execute(sql)
        for sql in _TERMIN_ABWEICHUNG_UNIQUE_INDEXES:
            cur.execute(sql)
        for sql in _KALENDER_ABO_UNIQUE_INDEXES:
            cur.execute(sql)

    # -----------------------------------
    # Seed-Daten
    # -----------------------------------

    def _seed_data(self, cur):
        _ADMIN_PERMS = {
            'personen.read', 'personen.write', 'personen.delete', 'personen.permissions',
            'abteilungen.read', 'abteilungen.write', 'abteilungen.delete',
            'mannschaften.read', 'mannschaften.write', 'mannschaften.delete',
            'beitraege.read', 'beitraege.write', 'beitraege.abrechnen',
            'gebuehren.read', 'gebuehren.write', 'gebuehren.abrechnen',
            'fibu.export',
            'ulstunden.erfassen', 'ulstunden.erfassen_fremd', 'ulstunden.bestaetigen', 'ulstunden.verwalten',
            'rechnungen.einreichen', 'rechnungen.freigeben', 'rechnungen.verwalten',
            'berichte.read', 'berichte.export',
            'system.config',
            'tickets.access',
            'tickets.bereiche_verwalten',
            'schliessanlage.read', 'schliessanlage.verwalten', 'schliessanlage.protokoll',
            'schliessanlage.oeffnen',
            'tresor.verwalten',
            'termine.verwalten',
            'spielstaetten.verwalten',
            _PERM_SPIELSTAETTEN_BELEGUNG,
            _PERM_PERSONEN_FREISCHALTEN,
            _PERM_TERMINE_GAESTE_VEREINSWEIT,
        }

        # Startpasswort des Erst-Admins: aus der Env, sonst ein Zufallswert.
        #
        # Bis hierher stand an dieser Stelle ein fest verdrahtetes 'admin123' – und
        # damit in jeder öffentlichen Kopie des Quellcodes. Eine frisch aufgesetzte
        # Instanz war so lange übernehmbar, bis jemand daran dachte, das Passwort zu
        # wechseln; die Anmelde-Bremse hilft dagegen nicht, weil das Passwort ja
        # stimmt. Der Zufallswert steht genau einmal im Log und sonst nirgends.
        # Wer das Startpasswort lieber selbst vorgibt (z. B. beim automatisierten
        # Aufsetzen), setzt VTB_ADMIN_INITIAL_PASSWORT.
        start_passwort = (os.getenv('VTB_ADMIN_INITIAL_PASSWORT') or '').strip()
        selbst_erzeugt = not start_passwort
        if selbst_erzeugt:
            start_passwort = secrets.token_urlsafe(12)
        # bcrypt verarbeitet höchstens 72 Byte und wirft darüber (seit bcrypt 5).
        # Der Abbruch hier ist verständlich, der aus dem Schema-Aufbau heraus nicht.
        elif len(start_passwort.encode('utf-8')) > 72:
            raise ValueError(
                "VTB_ADMIN_INITIAL_PASSWORT ist zu lang (mehr als 72 Byte)."
            )
        pw_hash = bcrypt.hashpw(start_passwort.encode('utf-8'), bcrypt.gensalt()).decode()
        cur.execute("""
            INSERT INTO users (username, email, password_hash, role, active, created_by, updated_by)
            VALUES (%s, %s, %s, 'admin', 1, 'SYSTEM', 'SYSTEM')
            RETURNING id
        """, ('admin', 'admin@verein.local', pw_hash))
        admin_id = cur.fetchone()['id']
        if selbst_erzeugt:
            logger.warning(
                "Standard-Admin erstellt: Username='admin', Passwort='%s' — dieses "
                "Passwort steht NUR hier im Log. Nach der ersten Anmeldung ändern!",
                start_passwort,
            )
        else:
            logger.warning(
                "Standard-Admin erstellt: Username='admin', Passwort aus "
                "VTB_ADMIN_INITIAL_PASSWORT - BITTE NACH DEM ERSTEN LOGIN ÄNDERN!"
            )

        for perm in _ADMIN_PERMS:
            cur.execute("""
                INSERT INTO user_permissions (user_id, permission, created_by, updated_by)
                VALUES (%s, %s, 'SYSTEM', 'SYSTEM')
                ON CONFLICT DO NOTHING
            """, (admin_id, perm))

        # Startwerte bewusst neutral: je ein Bereich und eine Kategorie „Allgemein".
        # Eine vorgefundene Liste („Platz 1", „Kabinen", „Schaden" …) unterstellt einen
        # Fußballverein mit eigener Anlage und wird erfahrungsgemäß mitgeschleppt statt
        # aufgeräumt; den Zuschnitt legt jeder Verein selbst über die Ticket-Verwaltung an.
        # Ganz ohne Startwert ginge es nicht: bereich_id/kategorie_id sind zwar nullable,
        # aber ohne Bereich greifen die Bereichsrechte nicht und der Auswahl-Dialog
        # bliebe leer.
        cur.execute("""
            INSERT INTO ticket_bereiche (name, beschreibung, created_by, updated_by)
            VALUES ('Allgemein', NULL, 'SYSTEM', 'SYSTEM')
            RETURNING id
        """)
        bereich_id = cur.fetchone()['id']
        cur.execute("""
            INSERT INTO ticket_bereich_berechtigungen
                (bereich_id, user_id, darf_lesen, darf_bearbeiten, darf_schliessen, created_by, updated_by)
            VALUES (%s, %s, 1, 1, 1, 'SYSTEM', 'SYSTEM')
            ON CONFLICT DO NOTHING
        """, (bereich_id, admin_id))

        # icon = Material-Icon-Name (so heißt das Feld auch in der Ticket-Verwaltung);
        # 'label' ist zugleich der Anzeige-Fallback.
        cur.execute("""
            INSERT INTO ticket_kategorien (name, icon, created_by, updated_by)
            VALUES ('Allgemein', 'label', 'SYSTEM', 'SYSTEM')
        """)

        # Auch hier nur ein neutraler Startwert: „Vorstand" gibt es in jedem Verein,
        # alles Weitere (Übungsleiter, Abteilungsleiter, Kampfrichter …) hängt an der
        # Struktur und wird in der Funktionsverwaltung angelegt. Der Schlüssel folgt der
        # Konvention des SPG-Imports (FUNKTION_MAP), damit ein späterer Import nicht
        # dieselbe Funktion ein zweites Mal anlegt.
        cur.execute("""
            INSERT INTO funktion (key, name, created_by)
            SELECT 'vorstand', 'Vorstand', 'SYSTEM'
            WHERE NOT EXISTS (
                SELECT 1 FROM funktion WHERE key = 'vorstand' AND deleted_at IS NULL
            )
        """)
        cur.execute(_SEED_FUNKTION_PASSIV)

        # Die folgenden beiden Blöcke hängen Rechte an 'uebungsleiter'/'abteilungsleiter'.
        # Frisch aufgesetzt greifen sie ins Leere (die Funktionen gibt es dann noch nicht) –
        # sie stehen hier für den Fall, dass die Schlüssel doch existieren, und spiegeln
        # die Migrationspfade. Auf einer neuen Instanz vergibt der Admin die
        # Funktionsrechte über die Oberfläche.
        for fkey, perm in _UL_FUNKTION_PERMISSIONS:
            cur.execute("""
                INSERT INTO funktion_permission (funktion_id, permission, created_by, updated_by)
                SELECT f.id, %s, 'SYSTEM', 'SYSTEM' FROM funktion f
                WHERE f.key=%s AND f.deleted_at IS NULL
                ON CONFLICT (funktion_id, permission) DO NOTHING
            """, (perm, fkey))

        # Rechnungs-Freigabe an 'abteilungsleiter' + Start-Kategorien (geteilt mit v77→v78).
        self._seed_rechnung_funktion_permissions(cur)
        self._seed_rechnung_kategorien(cur)
