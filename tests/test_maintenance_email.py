import os
import sqlite3
from datetime import datetime
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses

from maintenance_email import (
    automatic_report_date,
    collect_maintenance_photo_attachments,
    create_eml_draft,
    format_maintenance_date_range,
    greeting_for_time,
    normalize_email_recipients,
)


def test_greeting_changes_after_noon_minute():
    assert greeting_for_time(datetime(2026, 12, 15, 0, 1)) == "Καλημέρα,"
    assert greeting_for_time(datetime(2026, 12, 15, 12, 0)) == "Καλημέρα,"
    assert greeting_for_time(datetime(2026, 12, 15, 12, 1)) == "Καλησπέρα,"


def test_normalize_email_recipients_separates_addresses_embedded_in_display_name():
    assert normalize_email_recipients(
        ['"Τζελέπη Κωνσταντία E.Batsakidou@deddie.gr" <K.Tzelepi@deddie.gr>']
    ) == ["E.Batsakidou@deddie.gr", "K.Tzelepi@deddie.gr"]


def test_automatic_report_date_prefers_today_but_requires_choice_for_history():
    dates = ["2026-12-16", "2026-12-15"]

    assert automatic_report_date(dates, today="2026-12-15") == "2026-12-15"
    assert automatic_report_date(dates, today="2026-12-16") == "2026-12-16"
    assert automatic_report_date(dates, today="2026-12-22") is None
    assert automatic_report_date(["2026-12-15"], today="2026-12-22") == "2026-12-15"


def test_format_maintenance_date_range_compacts_same_month_dates():
    assert (
        format_maintenance_date_range(["2026-12-17", "2026-12-15", "2026-12-16"])
        == "15-17/12/2026"
    )
    assert format_maintenance_date_range(["2026-12-15"]) == "15/12/2026"
    assert (
        format_maintenance_date_range(["2026-11-30", "2026-12-02"])
        == "30/11-02/12/2026"
    )


def test_create_eml_draft_contains_greeting_and_attachments(tmp_path):
    report_path = tmp_path / "report.pdf"
    photo_path = tmp_path / "photo.jpg"
    report_path.write_bytes(b"%PDF-1.4\n")
    photo_path.write_bytes(b"photo")

    draft_path = create_eml_draft(
        [
            '"First E.Batsakidou@deddie.gr" <K.Tzelepi@deddie.gr>',
            "first@example.com",
        ],
        "Συντήρηση",
        "Κείμενο αναφοράς",
        [str(report_path), str(photo_path)],
        created_at=datetime(2026, 12, 15, 12, 1).astimezone(),
    )

    try:
        with open(draft_path, "rb") as draft_file:
            message = BytesParser(policy=policy.default).parse(draft_file)

        assert message["X-Unsent"] == "1"
        assert "Καλησπέρα,\n\nΚείμενο αναφοράς" in message.get_body().get_content()
        assert [part.get_filename() for part in message.iter_attachments()] == [
            "report.pdf",
            "photo.jpg",
        ]
        assert [address for _, address in getaddresses([str(message["To"])])] == [
            "E.Batsakidou@deddie.gr",
            "K.Tzelepi@deddie.gr",
            "first@example.com",
        ]
    finally:
        os.remove(draft_path)


def test_collect_photo_attachments_excludes_reports_folder(tmp_path):
    instance_folder = tmp_path / "maintenance"
    media_folder = instance_folder / "Φωτογραφίες"
    reports_folder = instance_folder / "Αναφορές"
    media_folder.mkdir(parents=True)
    reports_folder.mkdir()
    photo_path = media_folder / "breaker.jpg"
    report_image_path = reports_folder / "embedded.png"
    unrelated_path = instance_folder / "notes.txt"
    photo_path.write_bytes(b"photo")
    report_image_path.write_bytes(b"report")
    unrelated_path.write_text("notes", encoding="utf-8")

    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE maintenance (id INTEGER PRIMARY KEY, onedrive_media_folder_link TEXT)"
    )
    conn.execute(
        """
        CREATE TABLE maintenance_storage_paths (
            id INTEGER PRIMARY KEY,
            maintenance_id INTEGER,
            instance_folder TEXT,
            media_folder TEXT,
            reports_folder TEXT
        )
        """
    )
    conn.execute("INSERT INTO maintenance VALUES (?, ?)", (7, str(media_folder)))
    conn.execute(
        "INSERT INTO maintenance_storage_paths VALUES (?, ?, ?, ?, ?)",
        (
            1,
            7,
            str(instance_folder),
            str(media_folder),
            str(reports_folder),
        ),
    )

    assert collect_maintenance_photo_attachments(conn, 7) == [str(photo_path)]


def test_send_report_filters_elements_to_selected_work_date(tmp_path, monkeypatch):
    import DBrun
    import maintenance_email
    import reports
    from database import init_db

    conn = init_db(str(tmp_path / "email-report.db"))
    conn.execute("INSERT INTO substations (id, name) VALUES (1, 'Υ/Σ ΔΟΚΙΜΗ')")
    conn.execute(
        """
        INSERT INTO maintenance
            (id, substation_id, name, date_time, overall_comments)
        VALUES (
            3192,
            1,
            'Υ/Σ ΔΟΚΙΜΗ - 16/12/2026',
            '2026-12-16 09:00',
            'Γενική παρατήρηση συντήρησης'
        )
        """
    )
    conn.executemany(
        """
        INSERT INTO elements
            (id, substation_id, element_type, name, breaker_category)
        VALUES (?, 1, 'Διακόπτης ΜΤ', ?, 'SF6')
        """,
        [(1, "Q1"), (2, "Q2")],
    )
    conn.executemany(
        """
        INSERT INTO maintenance_elements
            (maintenance_id, element_id, work_date, element_comments)
        VALUES (3192, ?, ?, ?)
        """,
        [
            (1, "2026-12-15", "Έλεγχος μηχανισμού"),
            (2, "2026-12-16", "   "),
        ],
    )
    conn.execute(
        """
        INSERT INTO people (id, name, role, email, active, report_receiver)
        VALUES (1, 'Παραλήπτης', 'Μηχανικός', 'reports@example.com', 1, 1)
        """
    )
    conn.commit()

    app = object.__new__(DBrun.SubstationApp)
    app.conn = conn
    monkeypatch.setattr(app, "_get_maintenance_people", lambda _id: ("Υπεύθυνος", []))

    captured = {}

    def _ensure(_app, _maintenance_id, **kwargs):
        captured["generated_ids"] = kwargs["element_ids"]
        return {}

    def _collect(_conn, _maintenance_id, element_ids=None):
        captured["attached_report_ids"] = element_ids
        return []

    def _create(recipients, subject, body, attachments):
        captured.update(
            recipients=recipients,
            subject=subject,
            body=body,
            attachments=attachments,
        )
        return str(tmp_path / "draft.eml")

    monkeypatch.setattr(reports, "ensure_mv_company_reports_for_maintenance", _ensure)
    monkeypatch.setattr(reports, "collect_company_report_attachments", _collect)
    monkeypatch.setattr(
        maintenance_email,
        "collect_maintenance_photo_attachments",
        lambda _conn, _maintenance_id: [],
    )
    monkeypatch.setattr(maintenance_email, "create_eml_draft", _create)
    monkeypatch.setattr(maintenance_email, "open_email_draft", lambda _path: None)
    monkeypatch.setattr(DBrun, "show_message_popup", lambda *args, **kwargs: None)

    app.send_maintenance_email_report(
        3192,
        report_date="2026-12-16",
        _with_loader=False,
    )

    assert captured["generated_ids"] == [2]
    assert captured["attached_report_ids"] == [2]
    assert "Q2" in captured["body"]
    assert "Q1" not in captured["body"]
    assert "Σχόλια: Γενική παρατήρηση συντήρησης" in captured["body"]
    assert "Q1: Έλεγχος μηχανισμού" not in captured["body"]
    assert "Q2: " not in captured["body"]
    assert "Αναφορά Συντήρησης: Υ/Σ ΔΟΚΙΜΗ - 16/12/2026" in captured["body"]
    assert captured["subject"].count("16/12/2026") == 1
    assert captured["body"].count("16/12/2026") == 2

    app.send_maintenance_email_report(
        3192,
        report_date="all",
        _with_loader=False,
    )
    assert captured["generated_ids"] == [1, 2]
    assert captured["attached_report_ids"] == [1, 2]
    assert "Q1" in captured["body"]
    assert "Q2" in captured["body"]
    assert "15-16/12/2026" in captured["body"]
    assert "Q1: Έλεγχος μηχανισμού" in captured["body"]
    assert "Q2: " not in captured["body"]
    assert "Αναφορά Συντήρησης: Υ/Σ ΔΟΚΙΜΗ - 15-16/12/2026" in captured["body"]
    assert captured["subject"].count("15-16/12/2026") == 1
