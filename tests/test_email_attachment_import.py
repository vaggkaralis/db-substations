import sqlite3

from database import init_db
import maintenance
import maintenance_email_importer
from pdf_parser import parse_pdf_file


def test_parse_pdf_file_stages_pdf_as_attachment(tmp_path, monkeypatch):
    pdf_path = (
        tmp_path
        / "ΥΣ ΜΑΡΚΟΥ ΜΠΟΤΣΑΡΗ"
        / "ΜΣ1"
        / "ΣΥΝΤΗΡΗΣΗ ΔΙΑΚΟΠΤΩΝ 20KV"
        / "01 2024"
        / "Ρ515 , ΜΠΟΤΣΑΡΗ.PDF"
    )
    pdf_path.parent.mkdir(parents=True)
    pdf_path.write_bytes(b"%PDF-1.4\n")

    monkeypatch.setattr(
        "pdfminer.high_level.extract_text",
        lambda _path: "ΜΣ1\nΣύνδεση υδροδοχείου",
    )

    payload = parse_pdf_file(str(pdf_path))

    assert payload["attachment_paths"] == [str(pdf_path.resolve())]
    assert payload["_source_import_type"] == "pdf"
    assert payload["_maintenance_month_hint"] == "2024-01"
    assert "515" in payload["_maintenance_element_refs"]


def test_pdf_import_matches_existing_maintenance_by_element_and_month():
    conn = init_db(":memory:")
    cur = conn.cursor()
    cur.execute("INSERT INTO substations (id, name) VALUES (32, 'S32')")
    cur.execute(
        """
        INSERT INTO elements (id, substation_id, element_type, name, breaker_category)
        VALUES (865, 32, 'Διακόπτης ΜΤ', 'Ρ-515', 'SF6')
        """
    )
    cur.execute(
        """
        INSERT INTO maintenance (id, substation_id, date_time)
        VALUES (1598, 32, '2024-01-22')
        """
    )
    cur.execute(
        "INSERT INTO maintenance_elements (maintenance_id, element_id) VALUES (1598, 865)"
    )
    conn.commit()

    class FakeApp:
        def __init__(self):
            self.conn = conn

    match = maintenance._find_pdf_existing_maintenance_match(
        FakeApp(),
        32,
        {
            "_source_import_type": "pdf",
            "_maintenance_month_hint": "2024-01",
            "_maintenance_element_refs": ["515"],
        },
    )

    assert match["maintenance_id"] == 1598
    assert match["decision"] == "reuse"


def test_pdf_import_honors_active_maintenance_target(monkeypatch):
    conn = init_db(":memory:")
    cur = conn.cursor()
    cur.execute("ALTER TABLE people ADD COLUMN surname TEXT")
    cur.execute("INSERT INTO substations (id, name) VALUES (32, 'S32')")
    cur.execute(
        """
        INSERT INTO elements (id, substation_id, element_type, name, breaker_category)
        VALUES (865, 32, 'Διακόπτης ΜΤ', 'Ρ-515', 'SF6')
        """
    )
    cur.execute(
        """
        INSERT INTO maintenance (id, substation_id, name, date_time)
        VALUES (1598, 32, 'M1598', '2024-01-22')
        """
    )
    cur.execute(
        "INSERT INTO people (id, name, role, active) VALUES (5, 'Tester', 'technician', 1)"
    )
    cur.execute(
        "INSERT INTO maintenance_elements (maintenance_id, element_id) VALUES (1598, 865)"
    )
    conn.commit()

    captured = {}

    class FakeApp:
        def __init__(self):
            self.conn = conn

        def _find_substation_in_text(self, *_args, **_kwargs):
            return (32, "S32")

        def _match_person_by_sender(self, *_args, **_kwargs):
            return 5

        def _find_people_in_body(self, *_args, **_kwargs):
            return set()

        def _find_elements_in_body(self, *_args, **_kwargs):
            return {865}

        def _prompt_substation_selection(self, *_args, **_kwargs):
            raise AssertionError("Unexpected substation prompt")

        def _prompt_add_elements_then_continue(self, *_args, **_kwargs):
            raise AssertionError("Unexpected add-elements prompt")

        def _prompt_responsible_selection(self, *_args, **_kwargs):
            raise AssertionError("Unexpected responsible prompt")

        def show_maintenance_menu(self, *args, **kwargs):
            captured["kwargs"] = kwargs

    payload = {
        "subject": "Ρ515",
        "body": "",
        "received_at": "2024-01-22T00:00:00",
        "attachment_paths": [r"C:\temp\Ρ515.PDF"],
        "_source_import_type": "pdf",
        "_target_maintenance_id": 1598,
    }

    maintenance.open_maintenance_from_email_payload(
        FakeApp(),
        {},
        payload,
    )

    assert captured["kwargs"]["maintenance_id"] == 1598
    assert (
        captured["kwargs"]["prefill_data"]["attachment_paths"]
        == payload["attachment_paths"]
    )


def test_open_maintenance_from_email_payload_keeps_attachment_paths(monkeypatch):
    conn = init_db(":memory:")
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("ALTER TABLE people ADD COLUMN surname TEXT")
    cur.execute("INSERT INTO substations (id, name) VALUES (?, ?)", (1, "S1"))
    cur.execute(
        "INSERT INTO elements (id, substation_id, element_type, name, breaker_category) VALUES (?, ?, ?, ?, ?)",
        (10, 1, "Διακόπτης ΜΤ", "Ρ-1", "Κενού"),
    )
    cur.execute(
        "INSERT INTO people (id, name, role, active) VALUES (?, ?, ?, ?)",
        (5, "Tester", "technician", 1),
    )
    conn.commit()

    captured = {}

    class FakeApp:
        def __init__(self):
            self.conn = conn

        def _find_substation_in_text(self, *_args, **_kwargs):
            return (1, "S1")

        def _match_person_by_sender(self, *_args, **_kwargs):
            return 5

        def _find_people_in_body(self, *_args, **_kwargs):
            return set()

        def _find_elements_in_body(self, *_args, **_kwargs):
            return {10}

        def _prompt_substation_selection(self, *_args, **_kwargs):
            raise AssertionError("Unexpected substation prompt")

        def _prompt_add_elements_then_continue(self, *_args, **_kwargs):
            raise AssertionError("Unexpected add-elements prompt")

        def _prompt_responsible_selection(self, *_args, **_kwargs):
            raise AssertionError("Unexpected responsible prompt")

        def show_maintenance_menu(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs

    payload = {
        "subject": "S1 2026-04-27",
        "body": "maintenance body",
        "sender_name": "Tester",
        "received_at": "2026-04-27T10:00:00",
        "attachment_paths": [r"C:\temp\photo1.jpg", r"C:\temp\video1.mp4"],
    }
    after_save_callback = object()

    maintenance.open_maintenance_from_email_payload(
        FakeApp(), {}, payload, after_save_callback=after_save_callback
    )

    prefill = captured["kwargs"]["prefill_data"]
    assert prefill["attachment_paths"] == payload["attachment_paths"]
    assert captured["kwargs"]["after_save_callback"] is after_save_callback


def test_create_maintenance_from_email_forwards_attachment_paths_to_folder_creation(
    monkeypatch,
):
    conn = init_db(":memory:")
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("INSERT INTO substations (id, name) VALUES (?, ?)", (1, "S1"))
    cur.execute(
        "INSERT INTO elements (id, substation_id, element_type, name, gate, breaker_category) VALUES (?, ?, ?, ?, ?, ?)",
        (10, 1, "Διακόπτης ΜΤ", "Ρ-1", "ΠΥΛΗ 1", "Κενού"),
    )
    conn.commit()

    captured = {}

    monkeypatch.setattr(
        maintenance_email_importer,
        "_parse_subject_for_substation_and_date",
        lambda _subject: ("S1", "2026-04-27"),
    )
    monkeypatch.setattr(
        maintenance_email_importer,
        "_match_substation_by_name",
        lambda _conn, _name: {"id": 1, "name": "S1"},
    )
    monkeypatch.setattr(
        maintenance_email_importer,
        "_match_substation_in_text",
        lambda _conn, _text: None,
    )
    monkeypatch.setattr(
        maintenance_email_importer,
        "_match_person_by_sender",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        maintenance_email_importer,
        "_find_people_in_body",
        lambda *_args, **_kwargs: set(),
    )
    monkeypatch.setattr(
        maintenance_email_importer,
        "_find_elements_in_body",
        lambda *_args, **_kwargs: {10},
    )

    def fake_ensure_maintenance_folders(*args, **kwargs):
        captured["attachment_paths"] = list(kwargs.get("attachment_paths") or [])
        return {"primary_media_folder": r"C:\media", "folders": []}

    monkeypatch.setattr(
        maintenance_email_importer,
        "ensure_maintenance_folders",
        fake_ensure_maintenance_folders,
    )

    attachment_paths = [r"C:\temp\photo1.jpg", r"C:\temp\video1.mp4"]
    success, maintenance_id = maintenance_email_importer.create_maintenance_from_email(
        subject="S1 2026-04-27",
        body="maintenance body",
        sender_email="",
        sender_name="",
        received_at="2026-04-27T10:00:00",
        attachment_paths=attachment_paths,
        conn=conn,
    )

    assert success is True
    assert maintenance_id
    assert captured["attachment_paths"] == attachment_paths
    assert (
        conn.execute(
            """
        SELECT work_date
        FROM maintenance_elements
        WHERE maintenance_id=? AND element_id=?
        """,
            (maintenance_id, 10),
        ).fetchone()[0]
        == "2026-04-27"
    )
