import sqlite3
from pathlib import Path

import pytest

import reports
from pdf_reports import MaintenanceReportGenerator


def _create_pdf_schema(conn):
    cur = conn.cursor()
    # Minimal tables and columns referenced by generator
    cur.executescript(
        """
        CREATE TABLE substations (
            id INTEGER PRIMARY KEY,
            name TEXT,
            location TEXT,
            division TEXT
        );
        CREATE TABLE element_models (
            id INTEGER PRIMARY KEY,
            manufacturer TEXT,
            model_name TEXT
        );
        CREATE TABLE elements (
            id INTEGER PRIMARY KEY,
            element_type TEXT,
            name TEXT,
            serial_number TEXT,
            manufacturer TEXT,
            model TEXT,
            breaker_category TEXT,
            voltage_level TEXT,
            gate TEXT,
            manufacture_year TEXT,
            element_model_id INTEGER
        );
        CREATE TABLE maintenance (
            id INTEGER PRIMARY KEY,
            substation_id INTEGER,
            date_time TEXT,
            overall_comments TEXT,
            maintenance_type TEXT,
            user_name TEXT,
            responsible_id INTEGER
        );
        CREATE TABLE people (
            id INTEGER PRIMARY KEY,
            name TEXT
        );
        CREATE TABLE maintenance_elements (
            maintenance_id INTEGER,
            element_id INTEGER,
            element_comments TEXT,
            insulation_closed_fa_ground TEXT,
            insulation_closed_fa_unit TEXT,
            insulation_closed_fb_ground TEXT,
            insulation_closed_fb_unit TEXT,
            insulation_closed_fc_ground TEXT,
            insulation_closed_fc_unit TEXT,
            insulation_open_fa_fa TEXT,
            insulation_open_fa_unit TEXT,
            insulation_open_fb_fb TEXT,
            insulation_open_fb_unit TEXT,
            insulation_open_fc_fc TEXT,
            insulation_open_fc_unit TEXT,
            contact_resistance_fa_fa TEXT,
            contact_resistance_fb_fb TEXT,
            contact_resistance_fc_fc TEXT,
            operations_count INTEGER,
            sf6_n2_fa TEXT,
            h2o_fa TEXT,
            so2_fa TEXT,
            sf6_n2_fb TEXT,
            h2o_fb TEXT,
            so2_fb TEXT,
            sf6_n2_fc TEXT,
            h2o_fc TEXT,
            so2_fc TEXT,
            vidar_fa TEXT,
            vidar_fb TEXT,
            vidar_fc TEXT
        );
        """
    )
    conn.commit()


def test_generate_maintenance_report_smoke(tmp_path):
    db_path = tmp_path / "report.db"
    conn = sqlite3.connect(str(db_path))
    _create_pdf_schema(conn)
    cur = conn.cursor()
    # Insert minimal rows
    cur.execute(
        (
            "INSERT INTO substations (id, name, location, division) "
            "VALUES (1, 'S1', '', '')"
        )
    )
    cur.execute(
        (
            "INSERT INTO elements (id, element_type, name, breaker_category) "
            "VALUES (1, 'type', 'E1', 'SF6')"
        )
    )
    cur.execute(
        (
            "INSERT INTO maintenance "
            "(id, substation_id, date_time, overall_comments, "
            "maintenance_type, user_name) VALUES "
            "(1, 1, '2020-01-01', 'ok', 'type', 'user')"
        )
    )
    cur.execute(
        (
            "INSERT INTO maintenance_elements "
            "(maintenance_id, element_id, element_comments) "
            "VALUES (1, 1, 'ok')"
        )
    )
    conn.commit()

    gen = MaintenanceReportGenerator(conn)

    # Monkeypatch heavy PDF generation to a lightweight writer so the smoke
    # test only validates end-to-end plumbing without requiring full ReportLab.
    def _fake_sf6(output_path, maintenance, element, measurements):
        p = Path(output_path)
        p.write_bytes(b"%PDF-1.4\n%fake pdf\n")
        return str(p)

    gen._generate_sf6_report = _fake_sf6
    out = gen.generate_maintenance_report(1, 1, output_path=str(tmp_path / "out.pdf"))
    assert Path(out).exists()
    assert Path(out).stat().st_size > 0
    conn.close()


def test_mv_sf6_company_template_labels():
    docs_dir = Path(__file__).resolve().parent.parent / "00_Assitive" / "docs"
    candidates = sorted(docs_dir.glob("*SF6.docx"))
    assert candidates
    template_path = candidates[0]

    pytest.importorskip("docx")
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError

    try:
        document = Document(str(template_path))
    except PackageNotFoundError:
        pytest.skip("SF6 template path is not decodable in this runtime environment")
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "ΥΠΟΣΤΑΘΜΟΣ:" in text
    assert "ΕΙΔΟΣ ΣΥΝΤΗΡΗΣΗΣ:" in text
    assert "ΑΝΟΙΓΜΑΤΑ ΑΠΟ ΠΤΩΣΗ:" in text
    assert "ΠΑΡΑΤΗΡΗΣΕΙΣ:" in text
    assert "ΥΠΕΥΘΥΝΟΣ ΣΥΝΕΡΓΕΙΟΥ:" in text
    assert "ΗΜΕΡΟΜΗΝΙΑ:" in text


def test_mv_vacuum_company_template_labels():
    docs_dir = Path(__file__).resolve().parent.parent / "00_Assitive" / "docs"
    candidates = sorted(docs_dir.glob("*KENOY.docx"))
    assert candidates
    template_path = candidates[0]

    pytest.importorskip("docx")
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError

    try:
        document = Document(str(template_path))
    except PackageNotFoundError:
        pytest.skip("Vacuum template path is not decodable in this runtime environment")
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "ΥΠΟΣΤΑΘΜΟΣ:" in text
    assert "ΕΙΔΟΣ ΣΥΝΤΗΡΗΣΗΣ:" in text
    assert "ΑΝΟΙΓΜΑΤΑ ΑΠΟ ΠΤΩΣΗ:" in text
    assert "ΤΥΠΟΣ:" in text
    assert "ΑΡΙΘ.ΚΑΤΑΣΚΕΥΗΣ:" in text
    assert "ΠΑΡΑΤΗΡΗΣΕΙΣ:" in text
    assert "ΥΠΕΥΘΥΝΟΣ" in text
    assert "ΗΜΕΡΟΜΗΝΙΑ:" in text


def test_hv_sf6_company_template_labels():
    docs_dir = Path(__file__).resolve().parent.parent / "00_Assitive" / "docs"
    candidates = sorted(p for p in docs_dir.glob("*150KV*.docx") if "SF6" in p.name)
    assert candidates
    template_path = candidates[0]

    pytest.importorskip("docx")
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError

    try:
        document = Document(str(template_path))
    except PackageNotFoundError:
        pytest.skip("HV SF6 template path is not decodable in this runtime environment")
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "ΥΠΟΣΤΑΘΜΟΣ:" in text
    assert "ΗΜΕΡΟΜΗΝΙΑ ΣΥΝΤΗΡΗΣΕΩΣ:" in text
    assert "ΟΝΟΜΑΣΙΑ ΣΤΟΙΧΕΙΟΥ:" in text
    assert "ΣΤΟΙΧΕΙΑ ΔΙΑΚΟΠΤΗ:" in text
    assert "ΠΑΡΑΤΗΡΗΣΕΙΣ:" in text


def test_hv_oil_company_template_labels():
    docs_dir = Path(__file__).resolve().parent.parent / "00_Assitive" / "docs"
    candidates = sorted(
        p for p in docs_dir.glob("*150KV*.docx") if "SF6" not in p.name.upper()
    )
    assert candidates
    template_path = candidates[0]

    pytest.importorskip("docx")
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError

    try:
        document = Document(str(template_path))
    except PackageNotFoundError:
        pytest.skip("HV oil template path is not decodable in this runtime environment")
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "ΥΠΟΣΤΑΘΜΟΣ:" in text
    assert "ΗΜΕΡΟΜΗΝΙΑ ΣΥΝΤΗΡΗΣΕΩΣ:" in text
    assert "ΟΝΟΜΑΣΙΑ ΣΤΟΙΧΕΙΟΥ:" in text
    assert "ΣΤΟΙΧΕΙΑ ΔΙΑΚΟΠΤΗ:" in text
    assert "ΠΑΡΑΤΗΡΗΣΕΙΣ:" in text


def test_hv_transformer_company_template_labels():
    docs_dir = Path(__file__).resolve().parent.parent / "00_Assitive" / "docs"
    candidates = sorted(p for p in docs_dir.glob("*ΠΥΛΗΣ*150*.docx"))
    assert candidates
    template_path = candidates[0]

    pytest.importorskip("docx")
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError

    try:
        document = Document(str(template_path))
    except PackageNotFoundError:
        pytest.skip(
            "HV transformer template path is not decodable in this runtime environment"
        )
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "ΔΕΛΤΙΟ ΣΥΝΤΗΡΗΣΗΣ ΠΥΛΗΣ" in text
    assert "ΥΠΟΣΤΑΘΜΟΣ:" in text
    assert "ΚΑΤΑΣΚΕΥΑΣΤΗΣ:" in text
    assert "ΑΠΑΡΙΘΜΗΤΗΣ ΣΑΤΥΦ:" in text
    assert "ΠΑΡΑΤΗΡΗΣΕΙΣ" in text


def test_collect_company_report_attachments(tmp_path):
    import sqlite3

    from reports import collect_company_report_attachments

    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE maintenance_report_paths (
            maintenance_id INTEGER,
            element_id INTEGER,
            report_type TEXT,
            report_path TEXT
        )
        """
    )
    first_pdf = tmp_path / "oil_CompanyFormat.pdf"
    second_pdf = tmp_path / "vacuum_CompanyFormat.pdf"
    first_pdf.write_bytes(b"%PDF-1.4\n")
    second_pdf.write_bytes(b"%PDF-1.4\n")
    conn.executemany(
        "INSERT INTO maintenance_report_paths VALUES (?, ?, ?, ?)",
        [
            (10, 1, "pdf_company", str(first_pdf)),
            (10, 2, "pdf_company", str(second_pdf)),
            (10, 3, "pdf", str(tmp_path / "standard.pdf")),
        ],
    )

    attachments = collect_company_report_attachments(conn, 10)

    assert len(attachments) == 2
    assert str(first_pdf) in attachments
    assert str(second_pdf) in attachments

    first_day_attachments = collect_company_report_attachments(
        conn, 10, element_ids=[2]
    )
    assert first_day_attachments == [str(second_pdf)]


def test_company_report_output_path_uses_element_work_date(tmp_path, monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE maintenance (
            id INTEGER PRIMARY KEY,
            substation_id INTEGER,
            date_time TEXT
        );
        CREATE TABLE substations (
            id INTEGER PRIMARY KEY,
            name TEXT
        );
        CREATE TABLE maintenance_elements (
            maintenance_id INTEGER,
            element_id INTEGER,
            work_date TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO substations (id, name) VALUES (?, ?)",
        (1, "SUB1"),
    )
    conn.execute(
        "INSERT INTO maintenance (id, substation_id, date_time) VALUES (?, ?, ?)",
        (101, 1, "2026-12-10 09:00"),
    )
    conn.execute(
        "INSERT INTO maintenance_elements (maintenance_id, element_id, work_date) VALUES (?, ?, ?)",
        (101, 11, "2026-12-16"),
    )
    conn.commit()

    class _App:
        def __init__(self, _conn):
            self.conn = _conn

    monkeypatch.setattr(
        "report_sync.get_or_prompt_report_path",
        lambda *_args, **_kwargs: {
            "path": str(tmp_path / "dummy.pdf"),
            "error": None,
        },
    )

    output_path = reports._company_report_output_path(
        _App(conn),
        maintenance_id=101,
        element_id=11,
        gate_value="ΠΥΛΗ 1",
        element_name="Element 11",
    )
    assert Path(output_path).name.startswith("20261216_")
