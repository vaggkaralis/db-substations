import sqlite3

import pytest

from database import init_db


def test_elements_breaker_category_constraint(tmp_path):
    db_path = tmp_path / "test.db"
    conn = init_db(str(db_path))
    cur = conn.cursor()

    cur.execute(
        "INSERT INTO substations (id, name) VALUES (?, ?)",
        (1, "Test Substation"),
    )
    conn.commit()

    cur.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='elements'")
    sql = cur.fetchone()[0] or ""
    assert "CHECK" in sql or "TRIM(breaker_category" in sql

    # Inserting a circuit breaker without breaker_category should violate the constraint
    with pytest.raises(sqlite3.IntegrityError):
        cur.execute(
            (
                "INSERT INTO elements (substation_id, element_type, breaker_category) "
                "VALUES (?, ?, ?)"
            ),
            (1, "Διακόπτης ΜΤ", ""),
        )
        conn.commit()

    # Valid insert should work
    cur.execute(
        (
            "INSERT INTO elements (substation_id, element_type, breaker_category) "
            "VALUES (?, ?, ?)"
        ),
        (1, "Διακόπτης ΜΤ", "SF6"),
    )
    conn.commit()


def test_maintenance_elements_track_work_date(tmp_path):
    db_path = tmp_path / "work-dates.db"
    conn = init_db(str(db_path))
    conn.execute(
        "INSERT INTO substations (id, name) VALUES (?, ?)",
        (1, "Test Substation"),
    )
    conn.execute(
        """
        INSERT INTO maintenance (id, substation_id, date_time)
        VALUES (?, ?, ?)
        """,
        (12, 1, "2026-12-15 09:30"),
    )
    conn.execute(
        """
        INSERT INTO elements (id, substation_id, element_type, name, breaker_category)
        VALUES (?, ?, ?, ?, ?)
        """,
        (5, 1, "Διακόπτης ΜΤ", "Q1", "SF6"),
    )
    conn.execute(
        """
        INSERT INTO maintenance_elements (maintenance_id, element_id, work_date)
        VALUES (?, ?, ?)
        """,
        (12, 5, "2026-12-16"),
    )
    conn.commit()

    assert (
        conn.execute(
            "SELECT work_date FROM maintenance_elements WHERE maintenance_id=12"
        ).fetchone()[0]
        == "2026-12-16"
    )

    conn.execute(
        """
        INSERT INTO elements (id, substation_id, element_type, name, breaker_category)
        VALUES (?, ?, ?, ?, ?)
        """,
        (6, 1, "Διακόπτης ΜΤ", "Q2", "SF6"),
    )
    conn.execute(
        """
        INSERT INTO maintenance_elements (maintenance_id, element_id)
        VALUES (?, ?)
        """,
        (12, 6),
    )
    conn.commit()
    conn.close()

    reopened = init_db(str(db_path))
    assert (
        reopened.execute(
            "SELECT work_date FROM maintenance_elements WHERE element_id=6"
        ).fetchone()[0]
        == "2026-12-15"
    )
