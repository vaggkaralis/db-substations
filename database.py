import sqlite3
import os

from settings import DB_PATH
from strings_proxy import STRINGS as S


def _clean_sf6_import_value(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in {"-", "#VALUE!", "#N/A", "#DIV/0!"}:
        return None
    return text


def _import_sf6_tanks(cursor, workbook_path=None):
    if workbook_path is None:
        candidates = [
            r"C:\Users\e.karalis\OneDrive - Hellenic Electricity Distribution Network Operator S.A\60_Projects\Καταγραφή SF6\Φιάλες_SF6_ΔΕΣΔ_ΚΣΥΣΜΘ_ΤΕΙ.xlsx",
            os.path.join(
                os.path.dirname(DB_PATH),
                "..",
                "Καταγραφή SF6",
                "Φιάλες_SF6_ΔΕΣΔ_ΚΣΥΣΜΘ_ΤΕΙ.xlsx",
            ),
        ]
        workbook_path = next(
            (path for path in candidates if os.path.isfile(path)), None
        )
    if not workbook_path:
        return
    workbook_path = os.path.abspath(workbook_path)
    if not os.path.isfile(workbook_path):
        return
    try:
        import openpyxl

        workbook = openpyxl.load_workbook(workbook_path, data_only=True)
        sheet = workbook.active
        for row in sheet.iter_rows(min_row=3, values_only=True):
            if not row or row[0] is None:
                continue
            try:
                tank_id = int(row[0])
            except (TypeError, ValueError):
                continue

            def _number(value):
                clean = _clean_sf6_import_value(value)
                if clean is None:
                    return None
                try:
                    return float(str(clean).replace(",", "."))
                except ValueError:
                    return None

            values = (
                tank_id,
                _clean_sf6_import_value(row[1]),
                _clean_sf6_import_value(row[2]),
                _number(row[3]),
                _clean_sf6_import_value(row[4]),
                _clean_sf6_import_value(row[5]),
                _number(row[6]),
                _number(row[7]),
                _clean_sf6_import_value(row[8]),
                _clean_sf6_import_value(row[9]),
                _clean_sf6_import_value(row[10]),
            )
            cursor.execute(
                """
                INSERT INTO sf6_tanks
                    (id, manufacturer, tank_type, size_l, serial_number,
                     manufacture_year, tare_weight_kg, nominal_quantity_kg,
                     state, position, comment)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO NOTHING
                """,
                values,
            )

            weighed_kg = _number(row[14])
            tare_weight_kg = values[6]
            nominal_quantity_kg = values[7]
            remaining_kg = (
                weighed_kg - tare_weight_kg
                if weighed_kg is not None and tare_weight_kg is not None
                else None
            )
            used_kg = (
                tare_weight_kg + nominal_quantity_kg - weighed_kg
                if tare_weight_kg is not None
                and nominal_quantity_kg is not None
                and weighed_kg is not None
                else None
            )
            measurement_values = (
                tank_id,
                "2026-12-23",
                _number(row[11]),
                _number(row[12]),
                _number(row[13]),
                weighed_kg,
                _number(row[15]),
                remaining_kg,
                used_kg,
            )
            if any(value is not None for value in measurement_values[2:]):
                cursor.execute(
                    """
                    INSERT INTO sf6_tank_measurements
                        (tank_id, measurement_date, sf6_percent, h2o,
                         so2, weighed_kg, pressure_bar, remaining_kg, used_kg)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(tank_id, measurement_date) DO NOTHING
                    """,
                    measurement_values,
                )
        workbook.close()
    except Exception:
        return


def init_db(db_path: str = None) -> sqlite3.Connection:
    if db_path is None:
        db_path = DB_PATH
    """Initialize SQLite connection, ensure tables exist, and apply lightweight migrations."""
    conn = sqlite3.connect(db_path, timeout=30.0)
    cursor = conn.cursor()

    try:
        cursor.execute("PRAGMA foreign_keys = ON")
    except Exception:
        pass
    try:
        cursor.execute("PRAGMA busy_timeout = 30000")
    except Exception:
        pass
    try:
        cursor.execute("PRAGMA journal_mode = WAL")
    except Exception:
        pass
    try:
        cursor.execute("PRAGMA synchronous = NORMAL")
    except Exception:
        pass
    try:
        cursor.execute("PRAGMA cache_size = -8192")
    except Exception:
        pass
    try:
        cursor.execute("PRAGMA temp_store = FILE")
    except Exception:
        pass
    try:
        cursor.execute("PRAGMA mmap_size = 0")
    except Exception:
        pass
    try:
        cursor.execute("PRAGMA wal_autocheckpoint = 100")
    except Exception:
        pass

    cursor.execute(
        "CREATE TABLE IF NOT EXISTS substations (id INTEGER PRIMARY KEY, name TEXT, location TEXT, adoption_date TEXT, base_distance_km REAL)"
    )
    # Element models master table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS element_models (
            id INTEGER PRIMARY KEY,
            element_category TEXT NOT NULL,
            model_name TEXT NOT NULL,
            manufacturer TEXT,
            maintenance_cycle INTEGER DEFAULT 0,
            installation_space TEXT,
            breaker_category TEXT,
            sf6_capacity_kg REAL,
            connection_group TEXT,
            rated_voltage_hv_lv TEXT,
            mounting TEXT,
            specification TEXT,
            bil_hv_lv_kv TEXT,
            total_weight_kg REAL,
            oil_weight_kg REAL,
            oil_capacity_l REAL,
            rated_normal_current_a REAL,
            rated_short_circuit_breaking_current_ka REAL,
            short_circuit_duration_s REAL,
            making_capacity_ka REAL,
            sf6_pressure_rated_bar REAL,
            sf6_multiple_valves INTEGER NOT NULL DEFAULT 0,
            drive_mechanism TEXT,
            rated_short_circuit_making_current_ka REAL,
            cubicle TEXT,
            manual_pdf TEXT,
            UNIQUE(element_category, model_name, manufacturer)
        )
    """)

    cursor.execute(
        "CREATE TABLE IF NOT EXISTS elements (id INTEGER PRIMARY KEY, substation_id INTEGER, parent_element_id INTEGER, element_type TEXT, name TEXT, serial_number TEXT, maintenance_date TEXT, voltage_level TEXT, manufacturer TEXT, type TEXT, gate TEXT, hemizygos TEXT DEFAULT '', vector_group TEXT DEFAULT '', split_mv_gates INTEGER DEFAULT 0, FOREIGN KEY(substation_id) REFERENCES substations(id), FOREIGN KEY(parent_element_id) REFERENCES elements(id) ON DELETE SET NULL)"
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS substation_conflict_exceptions (
            id INTEGER PRIMARY KEY,
            substation_id INTEGER NOT NULL,
            issue_key TEXT NOT NULL,
            issue_type TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(substation_id, issue_key),
            FOREIGN KEY(substation_id) REFERENCES substations(id) ON DELETE CASCADE
        )
        """
    )

    # Maintenance tracking tables
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS maintenance (
            id INTEGER PRIMARY KEY,
            substation_id INTEGER NOT NULL,
            name TEXT,
            date_time TEXT NOT NULL,
            overall_comments TEXT,
            responsible_id INTEGER,
            FOREIGN KEY(substation_id) REFERENCES substations(id) ON DELETE CASCADE
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS maintenance_elements (
            id INTEGER PRIMARY KEY,
            maintenance_id INTEGER NOT NULL,
            element_id INTEGER NOT NULL,
            element_comments TEXT,
            work_date TEXT,
            sf6_leak_methodology TEXT,
            FOREIGN KEY(maintenance_id) REFERENCES maintenance(id) ON DELETE CASCADE,
            FOREIGN KEY(element_id) REFERENCES elements(id) ON DELETE CASCADE
        )
    """)

    # Folder tracking per maintenance + gate/interconnection bucket
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS maintenance_storage_paths (
            id INTEGER PRIMARY KEY,
            maintenance_id INTEGER NOT NULL,
            gate_key TEXT NOT NULL,
            gate_folder TEXT,
            instance_folder TEXT,
            media_folder TEXT,
            reports_folder TEXT,
            created_at TEXT,
            FOREIGN KEY(maintenance_id) REFERENCES maintenance(id) ON DELETE CASCADE,
            UNIQUE(maintenance_id, gate_key)
        )
    """)

    # Report tracking per maintenance + element
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS maintenance_report_paths (
            id INTEGER PRIMARY KEY,
            maintenance_id INTEGER NOT NULL,
            element_id INTEGER NOT NULL,
            report_type TEXT NOT NULL DEFAULT 'pdf',
            report_path TEXT NOT NULL,
            created_at TEXT,
            updated_at TEXT,
            FOREIGN KEY(maintenance_id) REFERENCES maintenance(id) ON DELETE CASCADE,
            FOREIGN KEY(element_id) REFERENCES elements(id) ON DELETE CASCADE,
            UNIQUE(maintenance_id, element_id, report_type)
        )
    """)

    # Maintenance-level summary reports, one per maintenance folder bucket.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS maintenance_overview_report_paths (
            id INTEGER PRIMARY KEY,
            maintenance_id INTEGER NOT NULL,
            gate_key TEXT NOT NULL,
            report_type TEXT NOT NULL DEFAULT 'pdf_overview',
            report_path TEXT NOT NULL,
            created_at TEXT,
            updated_at TEXT,
            FOREIGN KEY(maintenance_id) REFERENCES maintenance(id) ON DELETE CASCADE,
            UNIQUE(maintenance_id, gate_key, report_type)
        )
    """)

    # DGA measurements (transformer-only extra report)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS dga_measurements (
            id INTEGER PRIMARY KEY,
            maintenance_id INTEGER NOT NULL,
            element_id INTEGER NOT NULL,
            substation_id INTEGER NOT NULL,
            measurement_date TEXT,
            sampling_date TEXT,
            sampling_responsible TEXT,
            measurement_responsible TEXT,
            sample_point TEXT,
            sampling_method TEXT,
            sample_temperature REAL,
            h2 REAL,
            c2h2 REAL,
            c2h4 REAL,
            c2h6 REAL,
            co REAL,
            co2 REAL,
            ch4 REAL,
            o2 REAL,
            c3h8 REAL,
            n2 REAL,
            h2o REAL,
            density REAL,
            humidity REAL,
            dielectric_strength REAL,
            loss_factor REAL,
            surface_tension REAL,
            notes TEXT,
            report_path TEXT,
            created_at TEXT,
            updated_at TEXT,
            FOREIGN KEY(maintenance_id) REFERENCES maintenance(id) ON DELETE CASCADE,
            FOREIGN KEY(element_id) REFERENCES elements(id) ON DELETE CASCADE,
            FOREIGN KEY(substation_id) REFERENCES substations(id) ON DELETE CASCADE
        )
    """)

    # People management tables
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS people (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            role TEXT NOT NULL,
            email TEXT,
            report_receiver INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS maintenance_people (
            id INTEGER PRIMARY KEY,
            maintenance_id INTEGER NOT NULL,
            person_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            FOREIGN KEY(maintenance_id) REFERENCES maintenance(id) ON DELETE CASCADE,
            FOREIGN KEY(person_id) REFERENCES people(id) ON DELETE CASCADE
        )
    """)

    # Pending tasks for incomplete maintenances
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS maintenance_pending_tasks (
            id INTEGER PRIMARY KEY,
            maintenance_id INTEGER NOT NULL,
            tasks_text TEXT,
            created_at TEXT,
            FOREIGN KEY(maintenance_id) REFERENCES maintenance(id) ON DELETE CASCADE,
            UNIQUE(maintenance_id)
        )
    """)

    # Inspections table (monthly inspection reports)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS inspections (
            id INTEGER PRIMARY KEY,
            substation_id INTEGER,
            substation_name TEXT,
            inspection_date TEXT NOT NULL,
            month_key TEXT NOT NULL,
            data_json TEXT NOT NULL,
            source_file TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(substation_id) REFERENCES substations(id) ON DELETE SET NULL
        )
    """)

    # Isolation requests table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS isolation_requests (
            id INTEGER PRIMARY KEY,
            substation_id INTEGER NOT NULL,
            start_datetime TEXT NOT NULL,
            end_datetime TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Accepted',
            notes TEXT,
            request_file_path TEXT,
            storage_folder_path TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(substation_id) REFERENCES substations(id) ON DELETE CASCADE
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS isolation_request_elements (
            id INTEGER PRIMARY KEY,
            request_id INTEGER NOT NULL,
            element_id INTEGER NOT NULL,
            FOREIGN KEY(request_id) REFERENCES isolation_requests(id) ON DELETE CASCADE,
            FOREIGN KEY(element_id) REFERENCES elements(id) ON DELETE CASCADE,
            UNIQUE(request_id, element_id)
        )
    """)

    cursor.execute("PRAGMA table_info(substations)")
    sub_columns = [column[1] for column in cursor.fetchall()]
    if "location" not in sub_columns:
        try:
            cursor.execute(
                'ALTER TABLE substations ADD COLUMN location TEXT DEFAULT ""'
            )
        except Exception:
            pass
    if "adoption_date" not in sub_columns:
        try:
            cursor.execute(
                'ALTER TABLE substations ADD COLUMN adoption_date TEXT DEFAULT ""'
            )
        except Exception:
            pass
    if "division" not in sub_columns:
        try:
            cursor.execute(
                'ALTER TABLE substations ADD COLUMN division TEXT DEFAULT "ΤΜΘ"'
            )
        except Exception:
            pass
    if "is_thessaloniki" not in sub_columns:
        try:
            cursor.execute(
                "ALTER TABLE substations ADD COLUMN is_thessaloniki INTEGER DEFAULT 0"
            )
        except Exception:
            pass
    if "last_maintenance" not in sub_columns:
        try:
            cursor.execute(
                'ALTER TABLE substations ADD COLUMN last_maintenance TEXT DEFAULT ""'
            )
        except Exception:
            pass
    if "monogram_pdf" not in sub_columns:
        try:
            cursor.execute(
                'ALTER TABLE substations ADD COLUMN monogram_pdf TEXT DEFAULT ""'
            )
        except Exception:
            pass
    if "base_distance_km" not in sub_columns:
        try:
            cursor.execute("ALTER TABLE substations ADD COLUMN base_distance_km REAL")
        except Exception:
            pass
    # Ensure a uniqueness index exists to prevent logical duplicate maintenance rows
    try:
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_maintenance_fingerprint ON maintenance(substation_id, date_time, maintenance_type, user_name)"
        )
    except Exception:
        pass

    # Block new duplicate element names within a substation without forcing a
    # destructive cleanup of older duplicate rows that may already exist.
    try:
        cursor.execute("DROP TRIGGER IF EXISTS trg_elements_no_duplicate_insert")
        cursor.execute("DROP TRIGGER IF EXISTS trg_elements_no_duplicate_update")
        cursor.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_elements_no_duplicate_insert
            BEFORE INSERT ON elements
            FOR EACH ROW
            WHEN TRIM(COALESCE(NEW.name, '')) != ''
             AND EXISTS (
                SELECT 1
                FROM elements e
                                WHERE e.substation_id = NEW.substation_id
                                    AND IFNULL(e.parent_element_id, 0) = IFNULL(NEW.parent_element_id, 0)
                                    AND TRIM(COALESCE(e.name, '')) = TRIM(COALESCE(NEW.name, ''))
            )
            BEGIN
                SELECT RAISE(ABORT, 'duplicate element name in substation');
            END;
            """
        )
        cursor.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_elements_no_duplicate_update
            BEFORE UPDATE OF substation_id, name ON elements
            FOR EACH ROW
            WHEN TRIM(COALESCE(NEW.name, '')) != ''
             AND EXISTS (
                SELECT 1
                FROM elements e
                                WHERE e.substation_id = NEW.substation_id
                                    AND IFNULL(e.parent_element_id, 0) = IFNULL(NEW.parent_element_id, 0)
                                    AND TRIM(COALESCE(e.name, '')) = TRIM(COALESCE(NEW.name, ''))
                  AND e.id != NEW.id
            )
            BEGIN
                SELECT RAISE(ABORT, 'duplicate element name in substation');
            END;
            """
        )
    except Exception:
        pass

    # Add breaker_category column to elements table
    cursor.execute("PRAGMA table_info(elements)")
    elem_columns = [column[1] for column in cursor.fetchall()]

    # Performance indexes for maintenance history views/import joins
    try:
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_maintenance_substation_date ON maintenance(substation_id, date_time DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_maintenance_date ON maintenance(date_time DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_maintenance_substation_type ON maintenance(substation_id, maintenance_type)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_maintenance_elements_maintenance ON maintenance_elements(maintenance_id)"
        )
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_maintenance_elements_maint_elem ON maintenance_elements(maintenance_id, element_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_maintenance_people_maintenance ON maintenance_people(maintenance_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_maintenance_storage_paths_maintenance ON maintenance_storage_paths(maintenance_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_maintenance_report_paths_maint_elem ON maintenance_report_paths(maintenance_id, element_id, report_type)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_maintenance_overview_report_paths_maint_gate ON maintenance_overview_report_paths(maintenance_id, gate_key, report_type)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_dga_maintenance_element ON dga_measurements(maintenance_id, element_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_elements_substation ON elements(substation_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_elements_substation_gate ON elements(substation_id, gate)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_elements_substation_status ON elements(substation_id, operating_status)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_elements_substation_type_switch ON elements(substation_id, element_type, is_main_switch)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_inspections_substation ON inspections(substation_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_substations_name ON substations(name)"
        )
    except Exception:
        pass

    # Protect maintenance_report_paths from drifting away from the actual
    # maintenance-element pairs and clean them up automatically if the pair is removed.
    try:
        cursor.execute("""
            CREATE TRIGGER IF NOT EXISTS trg_maintenance_report_paths_require_pair_insert
            BEFORE INSERT ON maintenance_report_paths
            FOR EACH ROW
            WHEN NOT EXISTS (
                SELECT 1
                FROM maintenance_elements me
                WHERE me.maintenance_id = NEW.maintenance_id
                  AND me.element_id = NEW.element_id
            )
            BEGIN
                SELECT RAISE(ABORT, 'maintenance_report_paths requires matching maintenance_elements row');
            END;
        """)
        cursor.execute("""
            CREATE TRIGGER IF NOT EXISTS trg_maintenance_report_paths_require_pair_update
            BEFORE UPDATE OF maintenance_id, element_id ON maintenance_report_paths
            FOR EACH ROW
            WHEN NOT EXISTS (
                SELECT 1
                FROM maintenance_elements me
                WHERE me.maintenance_id = NEW.maintenance_id
                  AND me.element_id = NEW.element_id
            )
            BEGIN
                SELECT RAISE(ABORT, 'maintenance_report_paths requires matching maintenance_elements row');
            END;
        """)
        cursor.execute("""
            CREATE TRIGGER IF NOT EXISTS trg_maintenance_report_paths_cleanup_after_pair_delete
            AFTER DELETE ON maintenance_elements
            FOR EACH ROW
            BEGIN
                DELETE FROM maintenance_report_paths
                WHERE maintenance_id = OLD.maintenance_id
                  AND element_id = OLD.element_id;
            END;
        """)
    except Exception:
        pass

    # Opportunistically clean existing stale report rows so startup/sync does not
    # continue carrying forward orphaned maintenance-element report links.
    try:
        cursor.execute("""
            DELETE FROM maintenance_report_paths
            WHERE NOT EXISTS (
                SELECT 1
                FROM maintenance_elements me
                WHERE me.maintenance_id = maintenance_report_paths.maintenance_id
                  AND me.element_id = maintenance_report_paths.element_id
            )
            """)
    except Exception:
        pass

    # Ensure database-level constraint: for circuit breakers (Διακόπτης ΥΤ/Διακόπτης ΜΤ)
    # breaker_category must be non-empty. We implement this by creating a new
    # `elements` table with a CHECK constraint and migrating existing data if the
    # current table does not already have the constraint.
    try:
        cursor.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='elements'"
        )
        tbl_sql_row = cursor.fetchone()
        tbl_sql = tbl_sql_row[0] if tbl_sql_row and tbl_sql_row[0] else ""
    except Exception:
        tbl_sql = ""

    # Detect whether a suitable CHECK already exists (simple substring check).
    need_migration = True
    if tbl_sql and "TRIM(breaker_category)" in tbl_sql and "CHECK" in tbl_sql:
        need_migration = False

    if need_migration:
        try:
            cursor.execute("PRAGMA table_info(elements)")
            existing_cols = [r[1] for r in cursor.fetchall()]

            # Create new table with the desired schema and CHECK constraint
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS elements_new (
                    id INTEGER PRIMARY KEY,
                    substation_id INTEGER,
                    parent_element_id INTEGER,
                    element_type TEXT,
                    name TEXT,
                    serial_number TEXT,
                    maintenance_date TEXT,
                    voltage_level TEXT,
                    manufacturer TEXT,
                    model TEXT DEFAULT "",
                    gate TEXT DEFAULT "",
                    breaker_category TEXT DEFAULT "",
                    installation_space TEXT DEFAULT "",
                    operating_status TEXT DEFAULT 'Ενεργή',
                    maintenance_cycle INTEGER DEFAULT 0,
                    element_model_id INTEGER,
                    manufacture_year TEXT DEFAULT "",
                    model_version TEXT DEFAULT "",
                    power_mva REAL,
                    is_main_switch INTEGER DEFAULT 0,
                    operations_count INTEGER DEFAULT 0,
                    vector_group TEXT DEFAULT '',
                    split_mv_gates INTEGER DEFAULT 0,
                    FOREIGN KEY(substation_id) REFERENCES substations(id),
                    FOREIGN KEY(parent_element_id) REFERENCES elements(id) ON DELETE SET NULL,
                    CHECK((element_type NOT IN ('Διακόπτης ΥΤ', 'Διακόπτης ΜΤ')) OR (breaker_category IS NOT NULL AND TRIM(breaker_category) != ''))
                )
            """)

            # Copy columns that exist in the old table into the new table
            cols_to_copy = [
                c
                for c in [
                    "id",
                    "substation_id",
                    "parent_element_id",
                    "element_type",
                    "name",
                    "serial_number",
                    "maintenance_date",
                    "voltage_level",
                    "manufacturer",
                    "model",
                    "gate",
                    "breaker_category",
                    "installation_space",
                    "operating_status",
                    "maintenance_cycle",
                    "element_model_id",
                    "manufacture_year",
                    "model_version",
                    "power_mva",
                    "is_main_switch",
                    "operations_count",
                    "vector_group",
                    "split_mv_gates",
                ]
                if c in existing_cols
            ]

            if cols_to_copy:
                cols_list = ",".join(cols_to_copy)
                cursor.execute(
                    f"INSERT INTO elements_new ({cols_list}) SELECT {cols_list} FROM elements"
                )

            cursor.execute("DROP TABLE elements")
            cursor.execute("ALTER TABLE elements_new RENAME TO elements")
            conn.commit()
        except Exception:
            # If migration fails, ensure we don't crash init_db; leave existing table as-is
            try:
                conn.rollback()
            except Exception:
                pass
    if "breaker_category" not in elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE elements ADD COLUMN breaker_category TEXT DEFAULT ""'
            )
        except Exception:
            pass

    # Rename type to model and add new columns
    if "model" not in elem_columns:
        try:
            # SQLite doesn't support column rename, so we check if old column exists
            if "type" in elem_columns:
                cursor.execute('ALTER TABLE elements ADD COLUMN model TEXT DEFAULT ""')
                # Copy data from type to model
                cursor.execute("UPDATE elements SET model = type")
            else:
                cursor.execute('ALTER TABLE elements ADD COLUMN model TEXT DEFAULT ""')
        except Exception:
            pass

    if "installation_space" not in elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE elements ADD COLUMN installation_space TEXT DEFAULT ""'
            )
        except Exception:
            pass

    if "operating_status" not in elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE elements ADD COLUMN operating_status TEXT DEFAULT "Ενεργή"'
            )
        except Exception:
            pass

    if "maintenance_cycle" not in elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE elements ADD COLUMN maintenance_cycle INTEGER DEFAULT 0"
            )
        except Exception:
            pass

    if "element_model_id" not in elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE elements ADD COLUMN element_model_id INTEGER REFERENCES element_models(id)"
            )
        except Exception:
            pass

    if "parent_element_id" not in elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE elements ADD COLUMN parent_element_id INTEGER REFERENCES elements(id)"
            )
        except Exception:
            pass

    if "vector_group" not in elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE elements ADD COLUMN vector_group TEXT DEFAULT ""'
            )
        except Exception:
            pass

    if "manufacture_year" not in elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE elements ADD COLUMN manufacture_year TEXT DEFAULT ""'
            )
        except Exception:
            pass

    if "model_version" not in elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE elements ADD COLUMN model_version TEXT DEFAULT ""'
            )
        except Exception:
            pass

    # Add power (ΙΣΧΥΣ) column to elements to store transformer power in MVA
    # This is a standard attribute for any element; allow NULL so it can be empty.
    if "power_mva" not in elem_columns:
        try:
            cursor.execute("ALTER TABLE elements ADD COLUMN power_mva REAL")
        except Exception:
            pass

    # Add gate column to elements table for organizing by transformer/gate
    if "gate" not in elem_columns:
        try:
            if "bar" in elem_columns:
                cursor.execute("ALTER TABLE elements RENAME COLUMN bar TO gate")
            else:
                cursor.execute('ALTER TABLE elements ADD COLUMN gate TEXT DEFAULT ""')
        except Exception:
            try:
                cursor.execute('ALTER TABLE elements ADD COLUMN gate TEXT DEFAULT ""')
            except Exception:
                pass

    cursor.execute("PRAGMA table_info(elements)")
    elem_columns = [column[1] for column in cursor.fetchall()]

    if "gate" in elem_columns and "bar" in elem_columns:
        try:
            cursor.execute(
                'UPDATE elements SET gate = bar WHERE (gate IS NULL OR gate = "") AND bar IS NOT NULL AND bar != ""'
            )
        except Exception:
            pass

    if "gate" in elem_columns:
        try:
            cursor.execute(
                'UPDATE elements SET gate = REPLACE(gate, "ΖΥΓΟΣ", "ΠΥΛΗ") WHERE gate LIKE "ΖΥΓΟΣ%"'
            )
        except Exception:
            pass

    if "hemizygos" not in elem_columns:
        try:
            cursor.execute('ALTER TABLE elements ADD COLUMN hemizygos TEXT DEFAULT ""')
        except Exception:
            pass

    # Add data_json column to maintenance_elements for storing arbitrary form data
    cursor.execute("PRAGMA table_info(maintenance_elements)")
    me_columns = [column[1] for column in cursor.fetchall()]
    if "data_json" not in me_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN data_json TEXT")
        except Exception:
            pass

    # Add is_main_switch flag to identify main circuit breakers (HV and MV main)
    if "is_main_switch" not in elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE elements ADD COLUMN is_main_switch INTEGER DEFAULT 0"
            )
        except Exception:
            pass

    if "split_mv_gates" not in elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE elements ADD COLUMN split_mv_gates INTEGER DEFAULT 0"
            )
        except Exception:
            pass

    # Add operations_count to track circuit breaker operations
    if "operations_count" not in elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE elements ADD COLUMN operations_count INTEGER DEFAULT 0"
            )
        except Exception:
            pass

    # Add maintenance_type and user columns to maintenance table
    cursor.execute("PRAGMA table_info(maintenance)")
    maint_columns = [column[1] for column in cursor.fetchall()]
    if "name" not in maint_columns:
        try:
            cursor.execute("ALTER TABLE maintenance ADD COLUMN name TEXT")
        except Exception:
            pass
    if "maintenance_type" not in maint_columns:
        try:
            cursor.execute(
                'ALTER TABLE maintenance ADD COLUMN maintenance_type TEXT DEFAULT "'
                + S.get("MESSAGES", {}).get(
                    "MAINT_TYPE_DEFAULT", "Επαναληπτική συντήρηση"
                )
                + '"'
            )
        except Exception:
            pass
    if "user_name" not in maint_columns:
        try:
            cursor.execute(
                'ALTER TABLE maintenance ADD COLUMN user_name TEXT DEFAULT ""'
            )
        except Exception:
            pass
    # Add a generic JSON blob on maintenance to store arbitrary extra fields
    if "data_json" not in maint_columns:
        try:
            cursor.execute("ALTER TABLE maintenance ADD COLUMN data_json TEXT")
        except Exception:
            pass
    if "responsible_id" not in maint_columns:
        try:
            cursor.execute("ALTER TABLE maintenance ADD COLUMN responsible_id INTEGER")
        except Exception:
            pass
    if "isolation_request_id" not in maint_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance ADD COLUMN isolation_request_id INTEGER"
            )
        except Exception:
            pass
    if "preparation_checklist_json" not in maint_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance ADD COLUMN preparation_checklist_json TEXT"
            )
        except Exception:
            pass

    # People table migrations
    cursor.execute("PRAGMA table_info(people)")
    people_columns = [column[1] for column in cursor.fetchall()]
    if "email" not in people_columns:
        try:
            cursor.execute("ALTER TABLE people ADD COLUMN email TEXT")
        except Exception:
            pass
    if "report_receiver" not in people_columns:
        try:
            cursor.execute(
                "ALTER TABLE people ADD COLUMN report_receiver INTEGER DEFAULT 0"
            )
        except Exception:
            pass

    # Add measurement fields to maintenance_elements table for circuit breakers
    cursor.execute("PRAGMA table_info(maintenance_elements)")
    maint_elem_columns = [column[1] for column in cursor.fetchall()]

    if "work_date" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN work_date TEXT")
        except Exception:
            pass

    cursor.execute(
        """
        UPDATE maintenance_elements
        SET work_date = (
            SELECT substr(m.date_time, 1, 10)
            FROM maintenance m
            WHERE m.id = maintenance_elements.maintenance_id
        )
        WHERE work_date IS NULL OR trim(work_date) = ''
        """
    )

    # SF6 leakage measurement (kg)
    if "sf6_leakage_kg" not in maint_elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance_elements ADD COLUMN sf6_leakage_kg REAL"
            )
        except Exception:
            pass

    if "sf6_leak_methodology" not in maint_elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance_elements ADD COLUMN sf6_leak_methodology TEXT"
            )
        except Exception:
            pass

    # Insulation resistance measurements - Switch closed (to ground)
    if "insulation_closed_fa_ground" not in maint_elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance_elements ADD COLUMN insulation_closed_fa_ground REAL"
            )
        except Exception:
            pass
    if "insulation_closed_fb_ground" not in maint_elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance_elements ADD COLUMN insulation_closed_fb_ground REAL"
            )
        except Exception:
            pass
    if "insulation_closed_fc_ground" not in maint_elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance_elements ADD COLUMN insulation_closed_fc_ground REAL"
            )
        except Exception:
            pass

    # Insulation resistance measurements - Switch open (phase to phase)
    if "insulation_open_fa_fa" not in maint_elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance_elements ADD COLUMN insulation_open_fa_fa REAL"
            )
        except Exception:
            pass
    if "insulation_open_fb_fb" not in maint_elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance_elements ADD COLUMN insulation_open_fb_fb REAL"
            )
        except Exception:
            pass
    if "insulation_open_fc_fc" not in maint_elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance_elements ADD COLUMN insulation_open_fc_fc REAL"
            )
        except Exception:
            pass

    # Contact resistance measurements - Switch closed (phase to phase)
    if "contact_resistance_fa_fa" not in maint_elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance_elements ADD COLUMN contact_resistance_fa_fa REAL"
            )
        except Exception:
            pass
    if "contact_resistance_fb_fb" not in maint_elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance_elements ADD COLUMN contact_resistance_fb_fb REAL"
            )
        except Exception:
            pass
    if "contact_resistance_fc_fc" not in maint_elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance_elements ADD COLUMN contact_resistance_fc_fc REAL"
            )
        except Exception:
            pass

    # Units for each insulation measurement
    if "insulation_closed_fa_unit" not in maint_elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE maintenance_elements ADD COLUMN insulation_closed_fa_unit TEXT DEFAULT "GΩ"'
            )
        except Exception:
            pass
    if "insulation_closed_fb_unit" not in maint_elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE maintenance_elements ADD COLUMN insulation_closed_fb_unit TEXT DEFAULT "GΩ"'
            )
        except Exception:
            pass
    if "insulation_closed_fc_unit" not in maint_elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE maintenance_elements ADD COLUMN insulation_closed_fc_unit TEXT DEFAULT "GΩ"'
            )
        except Exception:
            pass
    if "insulation_open_fa_unit" not in maint_elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE maintenance_elements ADD COLUMN insulation_open_fa_unit TEXT DEFAULT "GΩ"'
            )
        except Exception:
            pass
    if "insulation_open_fb_unit" not in maint_elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE maintenance_elements ADD COLUMN insulation_open_fb_unit TEXT DEFAULT "GΩ"'
            )
        except Exception:
            pass
    if "insulation_open_fc_unit" not in maint_elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE maintenance_elements ADD COLUMN insulation_open_fc_unit TEXT DEFAULT "GΩ"'
            )
        except Exception:
            pass

    # Operations count at maintenance time
    if "operations_count" not in maint_elem_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance_elements ADD COLUMN operations_count INTEGER"
            )
        except Exception:
            pass

    # SF6 Gas Quality measurements (for SF6 breakers only)
    # Phase A
    if "sf6_n2_fa" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN sf6_n2_fa REAL")
        except Exception:
            pass
    if "h2o_fa" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN h2o_fa REAL")
        except Exception:
            pass
    if "so2_fa" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN so2_fa REAL")
        except Exception:
            pass
    # Phase B
    if "sf6_n2_fb" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN sf6_n2_fb REAL")
        except Exception:
            pass
    if "h2o_fb" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN h2o_fb REAL")
        except Exception:
            pass
    if "so2_fb" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN so2_fb REAL")
        except Exception:
            pass
    # Phase C
    if "sf6_n2_fc" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN sf6_n2_fc REAL")
        except Exception:
            pass
    if "h2o_fc" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN h2o_fc REAL")
        except Exception:
            pass
    if "so2_fc" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN so2_fc REAL")
        except Exception:
            pass

    # Vacuum Check (VIDAR) measurements (for Vacuum breakers only)
    if "vidar_fa" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN vidar_fa REAL")
        except Exception:
            pass
    if "vidar_fb" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN vidar_fb REAL")
        except Exception:
            pass
    if "vidar_fc" not in maint_elem_columns:
        try:
            cursor.execute("ALTER TABLE maintenance_elements ADD COLUMN vidar_fc REAL")
        except Exception:
            pass

    # Add model_version column to element_models table
    cursor.execute("PRAGMA table_info(element_models)")
    model_columns = [column[1] for column in cursor.fetchall()]
    if "sf6_capacity_kg" not in model_columns:
        try:
            cursor.execute("ALTER TABLE element_models ADD COLUMN sf6_capacity_kg REAL")
        except Exception:
            pass
    # Add rated power (power_mva) to element_models so the model can carry the
    # transformer's rated power. Elements will read from the model when present.
    if "power_mva" not in model_columns:
        try:
            cursor.execute("ALTER TABLE element_models ADD COLUMN power_mva REAL")
        except Exception:
            pass
    if "connection_group" not in model_columns:
        try:
            cursor.execute(
                "ALTER TABLE element_models ADD COLUMN connection_group TEXT"
            )
        except Exception:
            pass
    if "rated_voltage_hv_lv" not in model_columns:
        try:
            cursor.execute(
                "ALTER TABLE element_models ADD COLUMN rated_voltage_hv_lv TEXT"
            )
        except Exception:
            pass
    if "mounting" not in model_columns:
        try:
            cursor.execute("ALTER TABLE element_models ADD COLUMN mounting TEXT")
        except Exception:
            pass
    if "specification" not in model_columns:
        try:
            cursor.execute("ALTER TABLE element_models ADD COLUMN specification TEXT")
        except Exception:
            pass
    if "bil_hv_lv_kv" not in model_columns:
        try:
            cursor.execute("ALTER TABLE element_models ADD COLUMN bil_hv_lv_kv TEXT")
        except Exception:
            pass
    if "total_weight_kg" not in model_columns:
        try:
            cursor.execute("ALTER TABLE element_models ADD COLUMN total_weight_kg REAL")
        except Exception:
            pass
    if "oil_weight_kg" not in model_columns:
        try:
            cursor.execute("ALTER TABLE element_models ADD COLUMN oil_weight_kg REAL")
        except Exception:
            pass
    if "oil_capacity_l" not in model_columns:
        try:
            cursor.execute("ALTER TABLE element_models ADD COLUMN oil_capacity_l REAL")
        except Exception:
            pass
    if "rated_normal_current_a" not in model_columns:
        try:
            cursor.execute(
                "ALTER TABLE element_models ADD COLUMN rated_normal_current_a REAL"
            )
        except Exception:
            pass
    if "rated_short_circuit_breaking_current_ka" not in model_columns:
        try:
            cursor.execute(
                "ALTER TABLE element_models ADD COLUMN rated_short_circuit_breaking_current_ka REAL"
            )
        except Exception:
            pass
    if "short_circuit_duration_s" not in model_columns:
        try:
            cursor.execute(
                "ALTER TABLE element_models ADD COLUMN short_circuit_duration_s REAL"
            )
        except Exception:
            pass
    if "making_capacity_ka" not in model_columns:
        try:
            cursor.execute(
                "ALTER TABLE element_models ADD COLUMN making_capacity_ka REAL"
            )
        except Exception:
            pass
    if "sf6_pressure_rated_bar" not in model_columns:
        try:
            cursor.execute(
                "ALTER TABLE element_models ADD COLUMN sf6_pressure_rated_bar REAL"
            )
        except Exception:
            pass
    if "sf6_multiple_valves" not in model_columns:
        try:
            cursor.execute(
                "ALTER TABLE element_models ADD COLUMN sf6_multiple_valves INTEGER NOT NULL DEFAULT 0"
            )
        except Exception:
            pass
    if "drive_mechanism" not in model_columns:
        try:
            cursor.execute("ALTER TABLE element_models ADD COLUMN drive_mechanism TEXT")
        except Exception:
            pass
    if "rated_short_circuit_making_current_ka" not in model_columns:
        try:
            cursor.execute(
                "ALTER TABLE element_models ADD COLUMN rated_short_circuit_making_current_ka REAL"
            )
        except Exception:
            pass
    if "cubicle" not in model_columns:
        try:
            cursor.execute("ALTER TABLE element_models ADD COLUMN cubicle TEXT")
        except Exception:
            pass
    if "model_version" not in model_columns:
        try:
            cursor.execute(
                'ALTER TABLE element_models ADD COLUMN model_version TEXT DEFAULT ""'
            )
        except Exception:
            pass
    if "manual_pdf" not in model_columns:
        try:
            cursor.execute("ALTER TABLE element_models ADD COLUMN manual_pdf TEXT")
        except Exception:
            pass

    cursor.execute("PRAGMA table_info(elements)")
    elem_columns = [column[1] for column in cursor.fetchall()]
    if elem_columns and "serial_number" not in elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE elements ADD COLUMN serial_number TEXT DEFAULT ""'
            )
        except Exception:
            pass
    if elem_columns and "maintenance_date" not in elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE elements ADD COLUMN maintenance_date TEXT DEFAULT ""'
            )
        except Exception:
            pass
    if elem_columns and "voltage_level" not in elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE elements ADD COLUMN voltage_level TEXT DEFAULT ""'
            )
        except Exception:
            pass
    if elem_columns and "manufacturer" not in elem_columns:
        try:
            cursor.execute(
                'ALTER TABLE elements ADD COLUMN manufacturer TEXT DEFAULT ""'
            )
        except Exception:
            pass
    if elem_columns and "type" not in elem_columns:
        try:
            cursor.execute('ALTER TABLE elements ADD COLUMN type TEXT DEFAULT ""')
        except Exception:
            pass

    # Migration: Split circuit breaker types from 'Διακόπτης ΜΤ/ΥΤ' to separate MV and HV types
    # Rename existing 'Διακόπτης ΜΤ/ΥΤ' to 'Διακόπτης ΥΤ' (HV) throughout the database
    try:
        # Update element_models table
        cursor.execute("""
            UPDATE element_models 
            SET element_category = 'Διακόπτης ΥΤ' 
            WHERE element_category = 'Διακόπτης ΜΤ/ΥΤ'
        """)

        # Update elements table
        cursor.execute("""
            UPDATE elements 
            SET element_type = 'Διακόπτης ΥΤ' 
            WHERE element_type = 'Διακόπτης ΜΤ/ΥΤ'
        """)

        conn.commit()
    except Exception:
        pass

    # Add OneDrive links for model manuals and maintenance media
    cursor.execute("PRAGMA table_info(element_models)")
    em_columns = [column[1] for column in cursor.fetchall()]
    if "onedrive_manual_link" not in em_columns:
        try:
            cursor.execute(
                "ALTER TABLE element_models ADD COLUMN onedrive_manual_link TEXT"
            )
        except Exception:
            pass

    if "onedrive_media_folder_link" not in maint_columns:
        try:
            cursor.execute(
                "ALTER TABLE maintenance ADD COLUMN onedrive_media_folder_link TEXT"
            )
        except Exception:
            pass

    cursor.execute("PRAGMA table_info(isolation_requests)")
    isolation_columns = [column[1] for column in cursor.fetchall()]
    if "request_file_path" not in isolation_columns:
        try:
            cursor.execute(
                "ALTER TABLE isolation_requests ADD COLUMN request_file_path TEXT"
            )
        except Exception:
            pass
    if "storage_folder_path" not in isolation_columns:
        try:
            cursor.execute(
                "ALTER TABLE isolation_requests ADD COLUMN storage_folder_path TEXT"
            )
        except Exception:
            pass

    try:
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_maintenance_isolation_request ON maintenance(isolation_request_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_isolation_request_elements_request ON isolation_request_elements(request_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_isolation_request_elements_element ON isolation_request_elements(element_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_isolation_requests_substation_dates ON isolation_requests(substation_id, start_datetime, end_datetime)"
        )
    except Exception:
        pass

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS sf6_tanks (
            id INTEGER PRIMARY KEY,
            manufacturer TEXT,
            tank_type TEXT,
            size_l REAL,
            serial_number TEXT,
            manufacture_year TEXT,
            tare_weight_kg REAL,
            nominal_quantity_kg REAL,
            state TEXT,
            position TEXT,
            comment TEXT,
            created_at TEXT,
            updated_at TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS sf6_tank_measurements (
            id INTEGER PRIMARY KEY,
            tank_id INTEGER NOT NULL,
            measurement_date TEXT NOT NULL,
            sf6_percent REAL,
            h2o REAL,
            so2 REAL,
            weighed_kg REAL,
            pressure_bar REAL,
            remaining_kg REAL,
            used_kg REAL,
            created_at TEXT,
            updated_at TEXT,
            FOREIGN KEY(tank_id) REFERENCES sf6_tanks(id) ON DELETE CASCADE,
            UNIQUE(tank_id, measurement_date)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS sf6_tank_locations (
            id INTEGER PRIMARY KEY,
            name TEXT
        )
        """
    )
    try:
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_sf6_tank_locations_name ON sf6_tank_locations(name)"
        )
    except Exception:
        pass
    cursor.executemany(
        "INSERT OR IGNORE INTO sf6_tank_locations(name) VALUES (?)",
        [("RENAULT",), ("ΑΠΟΘΗΚΗ (ΠΙΛΑΤΗ)",), ("NV",), ("ΜΟΝΤΑΖ",), ("ΑΠΟΘΗΚΗ",)],
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_sf6_tank_measurements_tank "
        "ON sf6_tank_measurements(tank_id, measurement_date)"
    )
    _import_sf6_tanks(cursor)
    cursor.execute(
        """
        INSERT OR IGNORE INTO sf6_tank_locations(name)
        SELECT DISTINCT position
        FROM sf6_tanks
        WHERE position IS NOT NULL AND TRIM(position) != ''
        """
    )
    cursor.execute(
        """
        UPDATE sf6_tank_measurements
        SET remaining_kg = (
                weighed_kg -
                (SELECT tare_weight_kg FROM sf6_tanks WHERE sf6_tanks.id = sf6_tank_measurements.tank_id)
            ),
            used_kg = (
                (SELECT tare_weight_kg FROM sf6_tanks WHERE sf6_tanks.id = sf6_tank_measurements.tank_id) +
                (SELECT nominal_quantity_kg FROM sf6_tanks WHERE sf6_tanks.id = sf6_tank_measurements.tank_id) -
                weighed_kg
            )
        WHERE weighed_kg IS NOT NULL
          AND EXISTS (
              SELECT 1 FROM sf6_tanks
              WHERE sf6_tanks.id = sf6_tank_measurements.tank_id
                AND sf6_tanks.tare_weight_kg IS NOT NULL
                AND sf6_tanks.nominal_quantity_kg IS NOT NULL
          )
        """
    )

    conn.commit()
    return conn
