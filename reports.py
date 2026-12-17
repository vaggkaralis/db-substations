import importlib
import hashlib
import datetime
import os
import re
import subprocess
import sys
import tempfile
import shutil
import time
import webbrowser

from pdf_reports import generate_sf6_leak_report
from popups import create_popup, show_message_popup
from report_sync import safe_generate_and_store_report
from strings_proxy import STRINGS as S


def normalize_decimal_numeric_text(value, decimal_separator="."):
    text = "" if value is None else str(value).strip()
    if not text:
        return ""

    text = text.replace("\u00a0", " ")
    text = re.sub(r"\s+", "", text)
    if not text:
        return ""

    last_comma = text.rfind(",")
    last_dot = text.rfind(".")

    if last_comma != -1 and last_dot != -1:
        if last_comma > last_dot:
            canonical = text.replace(".", "").replace(",", ".")
        else:
            canonical = text.replace(",", "")
    else:
        canonical = text.replace(",", ".")

    if decimal_separator == ",":
        return canonical.replace(".", ",")
    return canonical


def _compute_sf6_leakage_bands(rows, value_key="leakage"):
    values = [
        row.get(value_key) for row in (rows or []) if row.get(value_key) is not None
    ]
    if not values:
        return {"min": None, "low_max": None, "mid_max": None, "max": None}

    min_value = min(values)
    max_value = max(values)
    if max_value <= min_value:
        return {
            "min": min_value,
            "low_max": min_value,
            "mid_max": min_value,
            "max": max_value,
        }

    step = (max_value - min_value) / 3.0
    return {
        "min": min_value,
        "low_max": min_value + step,
        "mid_max": min_value + (2 * step),
        "max": max_value,
    }


def _classify_sf6_leakage(leakage, bands):
    if leakage is None or not bands or bands.get("min") is None:
        return "none"
    if bands.get("max") == bands.get("min"):
        return "green"
    # Inverted mapping: low -> green, mid -> yellow, high -> red
    if leakage <= bands.get("low_max"):
        return "green"
    if leakage <= bands.get("mid_max"):
        return "yellow"
    return "red"


def _sf6_row_background_rgba(leakage, bands):
    return {
        "red": (1.0, 0.90, 0.90, 1.0),
        "yellow": (1.0, 0.98, 0.86, 1.0),
        "green": (0.90, 1.0, 0.90, 1.0),
        "none": (1.0, 1.0, 1.0, 1.0),
    }[_classify_sf6_leakage(leakage, bands)]


def _format_display_date(app, date_time_value):
    try:
        return app._format_maintenance_date(date_time_value)
    except Exception:
        pass
    return str(date_time_value or "")


def _win_existing_path(path: str | None) -> str | None:
    if not path:
        return None
    try:
        abs_path = os.path.abspath(path)
    except Exception:
        abs_path = str(path)

    if os.path.exists(abs_path):
        return abs_path

    if os.name != "nt":
        return None

    if abs_path.startswith("\\\\?\\"):
        long_path = abs_path
    elif abs_path.startswith("\\\\"):
        long_path = "\\\\?\\UNC\\" + abs_path[2:]
    else:
        long_path = "\\\\?\\" + abs_path

    return long_path if os.path.exists(long_path) else None


def _normalize_open_path(path: str | None) -> str | None:
    if path is None:
        return None
    text = str(path).strip()
    if not text:
        return None
    try:
        text = text.replace("\r", "").replace("\n", os.sep)
    except Exception:
        pass
    try:
        return os.path.normpath(text)
    except Exception:
        return text


def _nearest_existing_folder(path: str | None) -> str | None:
    target = _normalize_open_path(path)
    if not target:
        return None

    existing = _win_existing_path(target)
    if existing:
        return existing if os.path.isdir(existing) else os.path.dirname(existing)

    current = target
    while current:
        parent = os.path.dirname(current.rstrip("\\/"))
        if not parent or parent == current:
            break
        existing_parent = _win_existing_path(parent)
        if existing_parent and os.path.isdir(existing_parent):
            return existing_parent
        current = parent
    return None


def open_folder_or_url(
    path,
    *,
    not_found_message="Ο φάκελος δεν βρέθηκε!",
    error_title="Σφάλμα",
    error_prefix="Αποτυχία ανοίγματος φακέλου ή συνδέσμου:\n",
):
    from popups import show_message_popup

    target = str(path or "").strip()
    if not target:
        show_message_popup(error_title, not_found_message)
        return False

    if target.startswith(("http://", "https://")):
        try:
            webbrowser.open(target)
            return True
        except Exception as exc:
            show_message_popup(error_title, f"{error_prefix}{str(exc)}")
            return False

    existing_folder = _nearest_existing_folder(target)
    if not existing_folder:
        show_message_popup(
            error_title,
            f"{not_found_message}\n{_normalize_open_path(target) or target}",
        )
        return False

    try:
        if sys.platform == "win32":
            os.startfile(existing_folder)
        elif sys.platform == "darwin":
            subprocess.call(["open", existing_folder])
        else:
            subprocess.call(["xdg-open", existing_folder])
        return True
    except Exception as exc:
        show_message_popup(error_title, f"{error_prefix}{str(exc)}")
        return False


def _short_temp_open_copy(path: str, *, existing_path: str | None = None) -> str | None:
    source_path = existing_path or _win_existing_path(path)
    if not source_path:
        return None

    suffix = os.path.splitext(path or source_path)[1]
    digest = hashlib.sha1(
        os.path.abspath(path or source_path).encode("utf-8", errors="ignore")
    ).hexdigest()[:12]
    temp_dir = os.path.join(tempfile.gettempdir(), "dbsub_open")
    os.makedirs(temp_dir, exist_ok=True)
    temp_path = os.path.join(temp_dir, f"open_{digest}{suffix}")
    last_error = None
    for _attempt in range(5):
        try:
            shutil.copy2(source_path, temp_path)
            return temp_path
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.12)
        except OSError as exc:
            last_error = exc
            if os.name == "nt" and getattr(exc, "winerror", None) in {5, 32}:
                time.sleep(0.12)
                continue
            raise
    if last_error is not None:
        raise last_error
    return temp_path


def show_sf6_management_popup(
    app,
    instance=None,
    preselected_year=None,
    preselected_substation=None,
):
    """Show SF6 leakage management report popup (delegated from DBrun)."""
    # Import Kivy widgets lazily to avoid top-level Kivy dependency in tests
    BoxLayout = importlib.import_module("kivy.uix.boxlayout").BoxLayout
    Button = importlib.import_module("kivy.uix.button").Button
    Label = importlib.import_module("kivy.uix.label").Label
    Spinner = importlib.import_module("kivy.uix.spinner").Spinner
    GridLayout = importlib.import_module("kivy.uix.gridlayout").GridLayout
    ScrollView = importlib.import_module("kivy.uix.scrollview").ScrollView
    TextInput = importlib.import_module("kivy.uix.textinput").TextInput
    Widget = importlib.import_module("kivy.uix.widget").Widget
    Color = importlib.import_module("kivy.graphics").Color
    Rectangle = importlib.import_module("kivy.graphics").Rectangle
    IconOnlyButton = importlib.import_module("ui.shared").IconOnlyButton

    c = app.conn.cursor()
    c.execute(
        "SELECT DISTINCT substr(date_time, 1, 4) "
        "FROM maintenance "
        "WHERE date_time IS NOT NULL AND date_time != '' "
        "ORDER BY 1 DESC"
    )
    years = [row[0] for row in c.fetchall() if row[0] and row[0].isdigit()]
    if not years:
        years = [str(__import__("datetime").datetime.now().year)]

    popup = create_popup(
        S["MESSAGES"].get("SF6_MANAGEMENT_TITLE", "Διαχείριση SF6"),
        (0.95, 0.9),
        auto_dismiss=False,
    )
    main_layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    filter_row = BoxLayout(size_hint_y=None, height=40, spacing=10)
    filter_row.add_widget(
        Label(text=S["MESSAGES"].get("YEAR_LABEL", "Έτος:"), size_hint_x=0.15)
    )
    year_spinner = Spinner(
        text=years[0], values=years, size_hint_x=0.25, size_hint_y=None, height=35
    )
    if preselected_year in years:
        year_spinner.text = preselected_year
    filter_row.add_widget(year_spinner)

    show_all_label = S["MESSAGES"].get(
        "SHOW_ALL_SUBSTATIONS", "Προβολή Όλων των Υποσταθμών"
    )
    selected_substation = {
        "name": preselected_substation or show_all_label,
    }

    filter_row.add_widget(
        Label(
            text=S["MESSAGES"].get("SUBSTATION_LABEL", "Υποσταθμός:"), size_hint_x=0.18
        )
    )
    substation_filter_input = TextInput(
        text=selected_substation["name"],
        readonly=True,
        multiline=False,
        size_hint_x=0.25,
    )
    filter_row.add_widget(substation_filter_input)

    substation_picker_btn = Button(
        text=S["MESSAGES"].get("SELECT_PROMPT", "Επιλογή"),
        size_hint_x=0.11,
    )
    filter_row.add_widget(substation_picker_btn)

    reset_filter_btn = Button(
        text=S["BUTTONS"].get("CLEAR", "Καθαρισμός"),
        size_hint_x=0.16,
    )
    filter_row.add_widget(reset_filter_btn)

    main_layout.add_widget(filter_row)

    control_row = BoxLayout(size_hint_y=None, height=40, spacing=10)
    refresh_btn = Button(text=S["MESSAGES"].get("REFRESH", "Ανανέωση"), size_hint_x=0.2)
    control_row.add_widget(refresh_btn)
    print_btn = Button(text=S["MESSAGES"].get("PRINT", "Εκτύπωση"), size_hint_x=0.2)
    control_row.add_widget(print_btn)
    excel_btn = Button(text=S["MESSAGES"].get("EXCEL", "Excel"), size_hint_x=0.2)
    control_row.add_widget(excel_btn)
    main_layout.add_widget(control_row)

    summary_label = Label(text="", size_hint_y=None, height=60)
    summary_label.bind(
        width=lambda inst, val: setattr(inst, "text_size", (val, None)),
        texture_size=lambda inst, val: setattr(inst, "height", val[1] + 10),
    )
    main_layout.add_widget(summary_label)

    scroll = ScrollView(bar_width=10, scroll_type=["bars", "content"])
    table_layout = GridLayout(cols=1, spacing=5, size_hint_y=None, padding=5)
    table_layout.bind(minimum_height=table_layout.setter("height"))
    scroll.add_widget(table_layout)
    main_layout.add_widget(scroll)

    def _apply_background(widget, rgba):
        try:
            with widget.canvas.before:
                widget._sf6_bg_color = Color(*rgba)
                widget._sf6_bg_rect = Rectangle(pos=widget.pos, size=widget.size)

            def _update_bg(_inst, _value):
                if hasattr(widget, "_sf6_bg_rect"):
                    widget._sf6_bg_rect.pos = widget.pos
                    widget._sf6_bg_rect.size = widget.size

            widget.bind(pos=_update_bg, size=_update_bg)
        except Exception:
            pass

    def _make_section_header(title_text, subtitle_text=""):
        header_box = BoxLayout(size_hint_y=None, height=34, padding=(8, 0), spacing=8)
        _apply_background(header_box, (0.89, 0.92, 0.96, 1.0))
        header_box.add_widget(
            Label(
                text=f"[b]{title_text}[/b]",
                markup=True,
                halign="left",
                valign="middle",
                size_hint_x=0.6,
            )
        )
        header_box.add_widget(
            Label(
                text=subtitle_text,
                halign="right",
                valign="middle",
                size_hint_x=0.4,
            )
        )
        return header_box

    def _make_table_header():
        header = BoxLayout(size_hint_y=None, height=34, spacing=6, padding=(6, 0))
        _apply_background(header, (0.84, 0.88, 0.93, 1.0))
        columns = [
            (S["MESSAGES"].get("DATE_LABEL", "Ημερομηνία"), 0.15),
            (S["MESSAGES"].get("ELEMENT_LABEL", "Στοιχείο"), 0.27),
            (S["MESSAGES"].get("LEAKAGE_LABEL", "Διαρροή (kg)"), 0.1),
            (
                S["MESSAGES"].get("SF6_TOTAL_LEAKAGE_HEADER", "Σύνολο Διαρροών (kg)"),
                0.14,
            ),
            ("Μεθοδολογία", 0.15),
            (S["MESSAGES"].get("RESPONSIBLE_LABEL", "Υπεύθυνος"), 0.13),
            ("", 0.06),
        ]
        for text, width in columns:
            header.add_widget(Label(text=text, bold=True, size_hint_x=width))
        return header

    def _open_maintenance_editor(maintenance_id):
        popup.dismiss()
        app.show_maintenance_menu(
            maintenance_id=maintenance_id,
            after_save_callback=lambda: show_sf6_management_popup(
                app,
                preselected_year=year_spinner.text,
                preselected_substation=(
                    None
                    if selected_substation["name"] == show_all_label
                    else selected_substation["name"]
                ),
            ),
        )

    def render_report(year_value: str):
        table_layout.clear_widgets()
        data = app._get_sf6_report_data(year_value)
        available_substations = data.get("available_substations") or []
        selected_name = selected_substation["name"]
        if (
            selected_name != show_all_label
            and selected_name not in available_substations
        ):
            selected_substation["name"] = show_all_label
            selected_name = show_all_label
        substation_filter_input.text = selected_name

        substation_rows = data.get("substation_rows") or {}
        substation_stats = data.get("substation_stats") or {}
        leakage_bands = data.get("leakage_bands") or {}

        if selected_name == show_all_label:
            displayed_groups = [
                (substation, substation_rows.get(substation, []))
                for substation in sorted(substation_rows)
            ]
            total_leakage = data["total_leakage"]
            installed_sf6 = data["installed_sf6"]
            percentage = data["percentage"]
            active_elements = data["active_elements"]
            active_substations = data["active_substations"]
            displayed_rows = [
                row for _substation, rows in displayed_groups for row in rows
            ]
        else:
            displayed_rows = substation_rows.get(selected_name, [])
            displayed_groups = [(selected_name, displayed_rows)]
            selected_stats = substation_stats.get(selected_name, {})
            total_leakage = sum((row.get("leakage") or 0.0) for row in displayed_rows)
            installed_sf6 = selected_stats.get("installed_sf6", 0.0)
            percentage = (total_leakage / installed_sf6 * 100) if installed_sf6 else 0.0
            active_elements = selected_stats.get("active_elements", 0)
            active_substations = 1 if selected_stats else 0

        summary_text = "\n".join(
            [
                (
                    f"Εγκατεστημένο SF6 (ενεργά): {installed_sf6:.2f} kg | "
                    f"Ενεργά στοιχεία SF6: {active_elements} | "
                    f"Υποσταθμοί με SF6: {active_substations}"
                ),
                (
                    f"Έτος: {year_value} | Διαρροές: {total_leakage:.2f} kg | "
                    f"Ποσοστό: {percentage:.2f}%"
                ),
                (f"Φίλτρο Υποσταθμού: {selected_name}"),
            ]
        )
        summary_label.text = summary_text

        if not displayed_rows:
            table_layout.add_widget(
                Label(
                    text=S["MESSAGES"].get(
                        "NO_LEAK_ENTRIES",
                        "Δεν υπάρχουν καταχωρήσεις διαρροών για το έτος.",
                    ),
                    size_hint_y=None,
                    height=30,
                )
            )
            return

        table_layout.add_widget(_make_table_header())

        for substation_name, rows in displayed_groups:
            installed_substation = substation_stats.get(substation_name, {}).get(
                "installed_sf6", 0.0
            )
            subtotal = sum((row.get("leakage") or 0.0) for row in rows)
            table_layout.add_widget(
                _make_section_header(
                    substation_name or "-",
                    f"Διαρροές: {subtotal:.2f} kg | Εγκατεστημένο SF6: {installed_substation:.2f} kg",
                )
            )
            for row in rows:
                leakage = row.get("leakage")
                total_leakage = row.get("element_total_leakage")
                leakage_text = "-" if leakage is None else f"{leakage:.2f}"
                total_leakage_text = (
                    "-" if total_leakage is None else f"{total_leakage:.2f}"
                )
                row_layout = BoxLayout(
                    size_hint_y=None,
                    height=42,
                    spacing=6,
                    padding=(6, 0),
                )
                _apply_background(
                    row_layout,
                    _sf6_row_background_rgba(total_leakage, leakage_bands),
                )
                row_layout.add_widget(
                    Label(
                        text=_format_display_date(app, row.get("date_time")) or "-",
                        size_hint_x=0.15,
                        color=(0, 0, 0, 1),
                    )
                )
                row_layout.add_widget(
                    Label(
                        text=row.get("element") or "-",
                        size_hint_x=0.27,
                        color=(0, 0, 0, 1),
                    )
                )
                row_layout.add_widget(
                    Label(text=leakage_text, size_hint_x=0.1, color=(0, 0, 0, 1))
                )
                row_layout.add_widget(
                    Label(
                        text=total_leakage_text,
                        size_hint_x=0.14,
                        color=(0, 0, 0, 1),
                    )
                )
                row_layout.add_widget(
                    Label(
                        text=row.get("methodology") or "-",
                        size_hint_x=0.15,
                        color=(0, 0, 0, 1),
                    )
                )
                row_layout.add_widget(
                    Label(
                        text=row.get("responsible") or "-",
                        size_hint_x=0.13,
                        color=(0, 0, 0, 1),
                    )
                )
                edit_btn = IconOnlyButton(
                    icon_type="edit",
                    icon_color=getattr(app, "theme", {}).get(
                        "primary", (0.2, 0.6, 1, 1)
                    ),
                    size=(30, 30),
                    tooltip=S["MESSAGES"].get("TOOLTIP_EDIT", "Επεξεργασία"),
                    size_hint_x=0.06,
                )
                edit_btn.bind(
                    on_press=lambda _instance, maintenance_id=row.get("maintenance_id"): (
                        _open_maintenance_editor(maintenance_id)
                    )
                )
                row_layout.add_widget(edit_btn)
                table_layout.add_widget(row_layout)

            table_layout.add_widget(Widget(size_hint_y=None, height=6))

    def _open_substation_picker(*_args):
        chooser_rows = [(-1, show_all_label)] + [
            (index, substation_name)
            for index, substation_name in enumerate(
                data_cache.get("available_substations") or [], start=1
            )
        ]

        def _on_select(substation_name):
            selected_substation["name"] = substation_name or show_all_label
            substation_filter_input.text = selected_substation["name"]
            render_report(year_spinner.text)

        app._show_substation_selection_window_with_callback(
            popup,
            chooser_rows,
            on_select=_on_select,
            title=S["MESSAGES"].get("FILTER_SUBSTATION", "Φίλτρο Υποσταθμού"),
        )

    def _reset_substation_filter(*_args):
        selected_substation["name"] = show_all_label
        substation_filter_input.text = show_all_label
        render_report(year_spinner.text)

    data_cache = {}

    def _refresh_and_cache(*_args):
        data_cache.clear()
        data_cache.update(app._get_sf6_report_data(year_spinner.text))
        render_report(year_spinner.text)

    def handle_print(*_args):
        try:
            pdf_path = generate_sf6_leak_report(app.conn, year_spinner.text)

            def _open_pdf():
                try:
                    if sys.platform == "win32":
                        os.startfile(pdf_path)
                    elif sys.platform == "darwin":
                        subprocess.call(["open", pdf_path])
                    else:
                        subprocess.call(["xdg-open", pdf_path])
                except Exception:
                    # ignore open-errors; show_message_popup already reports success
                    pass

            show_message_popup(
                S["TITLES"]["SUCCESS"],
                S["MESSAGES"]
                .get("PDF_CREATED", "Το PDF δημιουργήθηκε:\n{path}")
                .format(path=pdf_path),
                callback=_open_pdf,
            )
        except Exception as exc:
            show_message_popup(
                S["TITLES"]["ERROR"],
                S["MESSAGES"]
                .get("PDF_CREATE_FAILED", "Αποτυχία δημιουργίας PDF:\n{err}")
                .format(err=str(exc)),
            )

    def handle_excel(*_args):
        try:
            excel_path = app._export_sf6_excel(
                year_spinner.text,
                None
                if selected_substation["name"] == show_all_label
                else selected_substation["name"],
            )

            def _open_excel():
                try:
                    if sys.platform == "win32":
                        os.startfile(excel_path)
                    elif sys.platform == "darwin":
                        subprocess.call(["open", excel_path])
                    else:
                        subprocess.call(["xdg-open", excel_path])
                except Exception:
                    pass

            show_message_popup(
                S["TITLES"]["SUCCESS"],
                S["MESSAGES"]
                .get("EXCEL_CREATED", "Το Excel δημιουργήθηκε:\n{path}")
                .format(path=excel_path),
                callback=_open_excel,
            )
        except Exception as exc:
            show_message_popup(
                S["TITLES"]["ERROR"],
                S["MESSAGES"]
                .get("EXCEL_CREATE_FAILED", "Αποτυχία δημιουργίας Excel:\n{err}")
                .format(err=str(exc)),
            )

    refresh_btn.bind(on_press=_refresh_and_cache)
    year_spinner.bind(text=lambda _s, _t: _refresh_and_cache())
    print_btn.bind(on_press=handle_print)
    excel_btn.bind(on_press=handle_excel)
    substation_picker_btn.bind(on_press=_open_substation_picker)
    reset_filter_btn.bind(on_press=_reset_substation_filter)

    _refresh_and_cache()

    close_btn = Button(text=S["BUTTONS"]["CLOSE"], size_hint_y=None, height=40)
    if hasattr(app, "_dismiss_popup_and_maybe_close_child_window"):
        close_btn.bind(
            on_press=lambda _btn: app._dismiss_popup_and_maybe_close_child_window(popup)
        )
    else:
        close_btn.bind(on_press=popup.dismiss)
    main_layout.add_widget(close_btn)

    popup.content = main_layout
    popup.open()


def generate_pdf_report(app, maintenance_id, element_id, element_name):
    """Generate PDF maintenance report (UI wrapper)."""
    try:
        c = app.conn.cursor()
        c.execute(
            "SELECT gate FROM elements WHERE id=?",
            (element_id,),
        )
        elem_row = c.fetchone()
        gate_value = (
            elem_row[0]
            if elem_row and isinstance(elem_row, (tuple, list))
            else (elem_row["gate"] if elem_row else None)
        )

        def _open_pdf(path: str):
            try:
                if sys.platform == "win32":
                    os.startfile(path)
                elif sys.platform == "darwin":
                    subprocess.call(["open", path])
                else:
                    subprocess.call(["xdg-open", path])
            except Exception:
                pass

        def _show_success(path: str, action_taken: str):
            if action_taken == "replaced":
                msg = (
                    f'Το αρχείο PDF για το στοιχείο "{element_name}"\n'
                    "αντικαταστάθηκε επιτυχώς!\n\n"
                    f"Αποθηκεύτηκε στο:\n{path}"
                )
            elif action_taken == "opened":
                msg = (
                    f'Το αρχείο PDF για το στοιχείο "{element_name}"\n'
                    "υπάρχει ήδη.\n\n"
                    f"Το αρχείο είναι:\n{path}"
                )
            else:
                msg = (
                    f'Το αρχείο PDF για το στοιχείο "{element_name}"\n'
                    "δημιουργήθηκε επιτυχώς!\n\n"
                    f"Αποθηκεύτηκε στο:\n{path}"
                )
            show_message_popup(
                "PDF Έτοιμο",
                msg,
                callback=lambda: _open_pdf(path),
            )

        result = safe_generate_and_store_report(
            app.conn,
            maintenance_id=maintenance_id,
            element_id=element_id,
            gate_value=gate_value,
            db_path=getattr(app, "db_path", None),
        )

        if result.get("action_taken") == "prompt_user" and result.get("path"):
            existing_path = result["path"]

            def _replace_existing():
                replace_result = safe_generate_and_store_report(
                    app.conn,
                    maintenance_id=maintenance_id,
                    element_id=element_id,
                    gate_value=gate_value,
                    db_path=getattr(app, "db_path", None),
                    user_prompted_action="replace",
                )
                if not replace_result.get("success"):
                    show_message_popup(
                        S["TITLES"].get("ERROR", "Σφάλμα"),
                        replace_result.get("message") or "Αποτυχία αντικατάστασης PDF.",
                    )
                    return
                _show_success(
                    replace_result["path"],
                    replace_result.get("action_taken") or "replaced",
                )

            show_confirm(
                S["TITLES"].get("CONFIRM", "Επιβεβαίωση"),
                (
                    f"Το PDF υπάρχει ήδη:\n{existing_path}\n\n"
                    "Θέλετε αντικατάσταση ή άνοιγμα του υπάρχοντος;"
                ),
                yes_callback=_replace_existing,
                yes_text="ΑΝΤΙΚΑΤΑΣΤΑΣΗ",
                no_text="ΑΝΟΙΓΜΑ",
                no_callback=lambda: open_file(existing_path),
                cancel_text=S["BUTTONS"].get("CANCEL", "Ακύρωση"),
            )
            return

        if not result.get("success"):
            show_message_popup(
                S["TITLES"].get("ERROR", "Σφάλμα"),
                result.get("message") or "Αποτυχία δημιουργίας PDF.",
            )
            return

        _show_success(result["path"], result.get("action_taken") or "created")

    except Exception as e:
        show_message_popup(S["TITLES"]["ERROR"], f"Αποτυχία δημιουργίας PDF:\n{str(e)}")


def _is_mv_oil_breaker(app, element_id):
    cursor = app.conn.cursor()
    cursor.execute(
        "SELECT element_type, breaker_category FROM elements WHERE id=?",
        (element_id,),
    )
    row = cursor.fetchone()
    if not row:
        return False
    element_type = row[0] if isinstance(row, (tuple, list)) else row["element_type"]
    breaker_category = (
        row[1] if isinstance(row, (tuple, list)) else row["breaker_category"]
    )
    element_type_lower = str(element_type or "").casefold()
    category_lower = str(breaker_category or "").strip().casefold()
    is_mv = "μτ" in element_type_lower or " mv " in f" {element_type_lower} "
    is_oil = category_lower in {"oil", "ελαίου", "πτωχού ελαίου"}
    return is_mv and is_oil


def _is_mv_sf6_breaker(app, element_id):
    cursor = app.conn.cursor()
    cursor.execute(
        "SELECT element_type, breaker_category FROM elements WHERE id=?",
        (element_id,),
    )
    row = cursor.fetchone()
    if not row:
        return False
    element_type = row[0] if isinstance(row, (tuple, list)) else row["element_type"]
    breaker_category = (
        row[1] if isinstance(row, (tuple, list)) else row["breaker_category"]
    )
    element_type_lower = str(element_type or "").casefold()
    category_lower = str(breaker_category or "").strip().casefold()
    is_mv = "μτ" in element_type_lower or " mv " in f" {element_type_lower} "
    is_sf6 = "sf6" in category_lower
    return is_mv and is_sf6


def _is_mv_vacuum_breaker(app, element_id):
    cursor = app.conn.cursor()
    cursor.execute(
        "SELECT element_type, breaker_category FROM elements WHERE id=?",
        (element_id,),
    )
    row = cursor.fetchone()
    if not row:
        return False
    element_type = row[0] if isinstance(row, (tuple, list)) else row["element_type"]
    breaker_category = (
        row[1] if isinstance(row, (tuple, list)) else row["breaker_category"]
    )
    element_type_lower = str(element_type or "").casefold()
    category_lower = str(breaker_category or "").strip().casefold()
    is_mv = "μτ" in element_type_lower or " mv " in f" {element_type_lower} "
    is_vacuum = category_lower in {"vacuum", "κενού", "κενου"}
    return is_mv and is_vacuum


def _company_report_output_path(
    app,
    maintenance_id,
    element_id,
    gate_value,
    element_name=None,
):
    from report_sync import get_or_prompt_report_path

    path_info = get_or_prompt_report_path(
        app.conn,
        maintenance_id=maintenance_id,
        element_id=element_id,
        gate_value=gate_value,
        db_path=getattr(app, "db_path", None),
    )
    if path_info.get("error"):
        raise RuntimeError(path_info["error"])
    base_path = path_info["path"]
    if not element_name:
        cursor = app.conn.cursor()
        cursor.execute(
            "SELECT name FROM elements WHERE id=?",
            (element_id,),
        )
        row = cursor.fetchone()
        element_name = (
            row[0]
            if row and isinstance(row, (tuple, list))
            else (row["name"] if row else None)
        )

    cursor = app.conn.cursor()
    cursor.execute(
        """
        SELECT COALESCE(NULLIF(me.work_date, ''), m.date_time), s.name
        FROM maintenance m
        LEFT JOIN maintenance_elements me
          ON me.maintenance_id = m.id AND me.element_id = ?
        JOIN substations s ON s.id = m.substation_id
        WHERE m.id=?
        """,
        (element_id, maintenance_id),
    )
    maintenance_row = cursor.fetchone()
    maintenance_date = (
        maintenance_row[0]
        if maintenance_row and isinstance(maintenance_row, (tuple, list))
        else (maintenance_row["date_time"] if maintenance_row else None)
    )
    substation_name = (
        maintenance_row[1]
        if maintenance_row and isinstance(maintenance_row, (tuple, list))
        else (maintenance_row["name"] if maintenance_row else None)
    )

    date_text = str(maintenance_date or "").strip()[:10]
    try:
        date_text = datetime.datetime.strptime(
            date_text,
            "%Y-%m-%d",
        ).strftime("%Y%m%d")
    except Exception:
        date_text = re.sub(r"[^\d]", "", date_text)[:8] or "ΗΜΕΡΟΜΗΝΙΑ"

    def safe_name(value):
        text = str(value or "").strip()
        text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text)
        text = re.sub(r"\s+", " ", text).strip(" .")
        return text or "-"

    output_dir = os.path.dirname(os.path.abspath(base_path))
    file_name = (
        f"{safe_name(date_text)}_{safe_name(substation_name)}_"
        f"{safe_name(element_name)}.pdf"
    )
    return os.path.join(output_dir, file_name)


def collect_company_report_attachments(conn, maintenance_id, element_ids=None):
    """Collect all existing company-format PDF reports for a maintenance."""
    cursor = conn.cursor()
    query = """
        SELECT mrp.report_path
        FROM maintenance_report_paths mrp
        WHERE mrp.maintenance_id = ?
          AND mrp.report_type = 'pdf_company'
    """
    parameters = [maintenance_id]
    normalized_element_ids = list(dict.fromkeys(element_ids or []))
    if normalized_element_ids:
        placeholders = ",".join("?" for _ in normalized_element_ids)
        query += f" AND mrp.element_id IN ({placeholders})"
        parameters.extend(normalized_element_ids)
    query += " ORDER BY mrp.element_id"
    cursor.execute(query, parameters)
    attachment_paths = []
    seen = set()
    for row in cursor.fetchall() or []:
        path = row[0] if isinstance(row, (tuple, list)) else row["report_path"]
        existing_path = _win_existing_path(path)
        if not existing_path:
            continue
        normalized = os.path.normcase(os.path.abspath(existing_path))
        if normalized in seen:
            continue
        if os.path.splitext(existing_path)[1].lower() == ".pdf":
            seen.add(normalized)
            attachment_paths.append(existing_path)
    return attachment_paths


def generate_mv_oil_company_report(
    app,
    maintenance_id,
    element_id,
    element_name,
    *,
    allow_existing=False,
):
    """Generate the official MV 20 kV oil-breaker PDF in company Word layout."""
    try:
        if not _is_mv_oil_breaker(app, element_id):
            show_message_popup(
                S["TITLES"].get("ERROR", "Σφάλμα"),
                "Η εταιρική αναφορά PDF είναι διαθέσιμη προς το παρόν μόνο για διακόπτες ΜΤ λαδιού.",
            )
            return None

        cursor = app.conn.cursor()
        cursor.execute("SELECT gate FROM elements WHERE id=?", (element_id,))
        row = cursor.fetchone()
        gate_value = (
            row[0]
            if row and isinstance(row, (tuple, list))
            else (row["gate"] if row else None)
        )
        output_path = _company_report_output_path(
            app,
            maintenance_id,
            element_id,
            gate_value,
            element_name,
        )

        if os.path.exists(output_path) and not allow_existing:

            def replace_existing():
                generate_mv_oil_company_report(
                    app,
                    maintenance_id,
                    element_id,
                    element_name,
                    allow_existing=True,
                )

            show_confirm(
                S["TITLES"].get("CONFIRM", "Επιβεβαίωση"),
                (
                    f"Η εταιρική αναφορά υπάρχει ήδη:\n{output_path}\n\n"
                    "Θέλετε αντικατάσταση ή άνοιγμα του υπάρχοντος;"
                ),
                yes_callback=replace_existing,
                yes_text="ΑΝΤΙΚΑΤΑΣΤΑΣΗ",
                no_text="ΑΝΟΙΓΜΑ",
                no_callback=lambda: open_file(output_path),
                cancel_text=S["BUTTONS"].get("CANCEL", "ΑΚΥΡΩΣΗ"),
            )
            return output_path

        from pdf_reports import generate_mv_oil_company_report as generate_company_pdf

        template_path = os.path.join(
            os.path.dirname(__file__),
            "00_Assitive",
            "docs",
            "ΔΙΑΚΟΠΤΕΣ 20ΚV ΛΑΔΙΟΥ.docx",
        )
        generated_path = generate_company_pdf(
            app.conn,
            maintenance_id,
            element_id,
            output_path,
            template_path=template_path,
        )

        from onedrive_hybrid_storage import upsert_maintenance_report_path

        upsert_maintenance_report_path(
            app.conn,
            maintenance_id=maintenance_id,
            element_id=element_id,
            report_type="pdf_company",
            report_path=generated_path,
        )
        app.conn.commit()

        show_message_popup(
            "Εταιρική Αναφορά PDF",
            f'Δημιουργήθηκε η εταιρική αναφορά PDF για το στοιχείο "{element_name}".\n\n'
            f"Αποθηκεύτηκε στο:\n{generated_path}",
            callback=lambda: open_file(generated_path),
        )
        return generated_path
    except Exception as exc:
        show_message_popup(
            S["TITLES"].get("ERROR", "Σφάλμα"),
            f"Αποτυχία δημιουργίας εταιρικής αναφοράς PDF:\n{str(exc)}",
        )
        return None


def generate_mv_company_report(
    app,
    maintenance_id,
    element_id,
    element_name,
    *,
    allow_existing=False,
):
    """Generate the appropriate MV company PDF: oil, SF6 or vacuum."""
    try:
        if _is_mv_oil_breaker(app, element_id):
            return generate_mv_oil_company_report(
                app,
                maintenance_id,
                element_id,
                element_name,
                allow_existing=allow_existing,
            )
        is_sf6 = _is_mv_sf6_breaker(app, element_id)
        is_vacuum = _is_mv_vacuum_breaker(app, element_id)
        if not is_sf6 and not is_vacuum:
            show_message_popup(
                S["TITLES"].get("ERROR", "Σφάλμα"),
                "Η εταιρική αναφορά PDF δεν έχει υλοποιηθεί για αυτόν τον τύπο διακόπτη.",
            )
            return None

        cursor = app.conn.cursor()
        cursor.execute("SELECT gate FROM elements WHERE id=?", (element_id,))
        row = cursor.fetchone()
        gate_value = (
            row[0]
            if row and isinstance(row, (tuple, list))
            else (row["gate"] if row else None)
        )
        output_path = _company_report_output_path(
            app,
            maintenance_id,
            element_id,
            gate_value,
            element_name,
        )

        if os.path.exists(output_path) and not allow_existing:

            def replace_existing():
                generate_mv_company_report(
                    app,
                    maintenance_id,
                    element_id,
                    element_name,
                    allow_existing=True,
                )

            show_confirm(
                S["TITLES"].get("CONFIRM", "Επιβεβαίωση"),
                (
                    f"Η εταιρική αναφορά υπάρχει ήδη:\n{output_path}\n\n"
                    "Θέλετε αντικατάσταση ή άνοιγμα του υπάρχοντος;"
                ),
                yes_callback=replace_existing,
                yes_text="ΑΝΤΙΚΑΤΑΣΤΑΣΗ",
                no_text="ΑΝΟΙΓΜΑ",
                no_callback=lambda: open_file(output_path),
                cancel_text=S["BUTTONS"].get("CANCEL", "ΑΚΥΡΩΣΗ"),
            )
            return output_path

        if is_sf6:
            from pdf_reports import (
                generate_mv_sf6_company_report as generate_company_pdf,
            )

            template_path = os.path.join(
                os.path.dirname(__file__),
                "00_Assitive",
                "docs",
                "ΔΙΑΚΟΠΤΕΣ 20ΚV SF6.docx",
            )
        else:
            from pdf_reports import (
                generate_mv_vacuum_company_report as generate_company_pdf,
            )

            template_path = os.path.join(
                os.path.dirname(__file__),
                "00_Assitive",
                "docs",
                "ΔΙΑΚΟΠΤΕΣ 20ΚV KENOY.docx",
            )

        generated_path = generate_company_pdf(
            app.conn,
            maintenance_id,
            element_id,
            output_path,
            template_path=template_path,
        )

        from onedrive_hybrid_storage import upsert_maintenance_report_path

        upsert_maintenance_report_path(
            app.conn,
            maintenance_id=maintenance_id,
            element_id=element_id,
            report_type="pdf_company",
            report_path=generated_path,
        )
        app.conn.commit()
        show_message_popup(
            "Εταιρική Αναφορά PDF",
            f'Δημιουργήθηκε η εταιρική αναφορά PDF για το στοιχείο "{element_name}".\n\n'
            f"Αποθηκεύτηκε στο:\n{generated_path}",
            callback=lambda: open_file(generated_path),
        )
        return generated_path
    except Exception as exc:
        show_message_popup(
            S["TITLES"].get("ERROR", "Σφάλμα"),
            f"Αποτυχία δημιουργίας εταιρικής αναφοράς PDF:\n{str(exc)}",
        )
        return None


def generate_mv_oil_company_reports_for_maintenance(app, maintenance_id):
    """Generate company-format reports for all MV oil breakers in a maintenance."""
    cursor = app.conn.cursor()
    cursor.execute(
        """
        SELECT e.id, e.name
        FROM maintenance_elements me
        JOIN elements e ON e.id = me.element_id
        WHERE me.maintenance_id = ?
        ORDER BY e.gate, e.name
        """,
        (maintenance_id,),
    )
    candidates = [
        (
            row[0] if isinstance(row, (tuple, list)) else row["id"],
            row[1] if isinstance(row, (tuple, list)) else row["name"],
        )
        for row in (cursor.fetchall() or [])
        if _is_mv_oil_breaker(
            app,
            row[0] if isinstance(row, (tuple, list)) else row["id"],
        )
    ]

    if not candidates:
        show_message_popup(
            "Εταιρικές Αναφορές",
            "Δεν υπάρχουν διακόπτες ΜΤ λαδιού σε αυτή τη συντήρηση.",
        )
        return

    generated = 0
    failed = []
    for element_id, element_name in candidates:
        try:
            path = generate_mv_oil_company_report(
                app,
                maintenance_id,
                element_id,
                element_name,
                allow_existing=True,
            )
            if path:
                generated += 1
        except Exception as exc:
            failed.append(f"{element_name}: {exc}")

    message = f"Δημιουργήθηκαν {generated} εταιρικές αναφορές διακοπτών ΜΤ λαδιού."
    if failed:
        message += "\n\nΑποτυχίες:\n" + "\n".join(failed[:10])
    show_message_popup("Εταιρικές Αναφορές", message)


def generate_mv_company_reports_for_maintenance(app, maintenance_id):
    """Generate OIL/SF6/Vacuum MV company reports according to each category."""
    cursor = app.conn.cursor()
    cursor.execute(
        """
        SELECT e.id, e.name
        FROM maintenance_elements me
        JOIN elements e ON e.id = me.element_id
        WHERE me.maintenance_id = ?
        ORDER BY e.gate, e.name
        """,
        (maintenance_id,),
    )
    rows = cursor.fetchall() or []
    candidates = []
    for row in rows:
        element_id = row[0] if isinstance(row, (tuple, list)) else row["id"]
        element_name = row[1] if isinstance(row, (tuple, list)) else row["name"]
        if (
            _is_mv_oil_breaker(app, element_id)
            or _is_mv_sf6_breaker(app, element_id)
            or _is_mv_vacuum_breaker(app, element_id)
        ):
            candidates.append((element_id, element_name))

    if not candidates:
        show_message_popup(
            "Εταιρικές Αναφορές",
            "Δεν υπάρχουν διακόπτες ΜΤ λαδιού, SF6 ή κενού σε αυτή τη συντήρηση.",
        )
        return

    generated = 0
    failed = []
    for element_id, element_name in candidates:
        try:
            path = generate_mv_company_report(
                app,
                maintenance_id,
                element_id,
                element_name,
                allow_existing=True,
            )
            if path:
                generated += 1
        except Exception as exc:
            failed.append(f"{element_name}: {exc}")

    message = f"Δημιουργήθηκαν {generated} εταιρικές αναφορές διακοπτών ΜΤ."
    if failed:
        message += "\n\nΑποτυχίες:\n" + "\n".join(failed[:10])
    show_message_popup("Εταιρικές Αναφορές", message)


def ensure_mv_company_reports_for_maintenance(
    app,
    maintenance_id,
    *,
    force_regenerate=False,
    element_ids=None,
):
    """Generate OIL/SF6/Vacuum company PDFs before email attachment."""
    cursor = app.conn.cursor()
    query = """
        SELECT DISTINCT e.id, e.name, e.gate
        FROM maintenance_elements me
        JOIN elements e ON e.id = me.element_id
        WHERE me.maintenance_id = ?
    """
    parameters = [maintenance_id]
    normalized_element_ids = list(dict.fromkeys(element_ids or []))
    if normalized_element_ids:
        placeholders = ",".join("?" for _ in normalized_element_ids)
        query += f" AND me.element_id IN ({placeholders})"
        parameters.extend(normalized_element_ids)
    cursor.execute(query, parameters)
    candidates = cursor.fetchall() or []
    generated = []
    failed = []

    for row in candidates:
        element_id = row[0] if isinstance(row, (tuple, list)) else row["id"]
        element_name = row[1] if isinstance(row, (tuple, list)) else row["name"]
        gate_value = row[2] if isinstance(row, (tuple, list)) else row["gate"]

        try:
            if not (
                _is_mv_oil_breaker(app, element_id)
                or _is_mv_sf6_breaker(app, element_id)
                or _is_mv_vacuum_breaker(app, element_id)
            ):
                continue

            output_path = _company_report_output_path(
                app,
                maintenance_id,
                element_id,
                gate_value,
                element_name,
            )
            if _win_existing_path(output_path) and not force_regenerate:
                continue
            if force_regenerate:
                existing_output = _win_existing_path(output_path)
                if existing_output:
                    try:
                        os.remove(existing_output)
                    except Exception:
                        pass

            if _is_mv_oil_breaker(app, element_id):
                from pdf_reports import generate_mv_oil_company_report

                template_path = os.path.join(
                    os.path.dirname(__file__),
                    "00_Assitive",
                    "docs",
                    "ΔΙΑΚΟΠΤΕΣ 20ΚV ΛΑΔΙΟΥ.docx",
                )
                generate_pdf = generate_mv_oil_company_report
            elif _is_mv_sf6_breaker(app, element_id):
                from pdf_reports import generate_mv_sf6_company_report

                template_path = os.path.join(
                    os.path.dirname(__file__),
                    "00_Assitive",
                    "docs",
                    "ΔΙΑΚΟΠΤΕΣ 20ΚV SF6.docx",
                )
                generate_pdf = generate_mv_sf6_company_report
            else:
                from pdf_reports import generate_mv_vacuum_company_report

                template_path = os.path.join(
                    os.path.dirname(__file__),
                    "00_Assitive",
                    "docs",
                    "ΔΙΑΚΟΠΤΕΣ 20ΚV KENOY.docx",
                )
                generate_pdf = generate_mv_vacuum_company_report

            generated_path = generate_pdf(
                app.conn,
                maintenance_id,
                element_id,
                output_path,
                template_path=template_path,
            )

            from onedrive_hybrid_storage import upsert_maintenance_report_path

            upsert_maintenance_report_path(
                app.conn,
                maintenance_id=maintenance_id,
                element_id=element_id,
                report_type="pdf_company",
                report_path=generated_path,
            )
            generated.append(generated_path)
        except Exception as exc:
            failed.append(f"{element_name}: {exc}")

    if generated:
        app.conn.commit()
    return {"generated": generated, "failed": failed}


def export_full_db_ui(app, parent_popup=None):
    """Invoke `excel_io.export_full_db` using `app.conn`.

    This keeps the UI wiring for the "Export DB" button in `reports.py`.
    """
    try:
        from excel_io import export_full_db
    except Exception:
        return False

    try:
        if parent_popup:
            parent_popup.dismiss()
    except Exception:
        pass

    return export_full_db(app.conn)


def open_file(
    path,
    *,
    not_found_message="Το αρχείο δεν βρέθηκε!",
    error_title="Σφάλμα",
    error_prefix="Αποτυχία ανοίγματος αρχείου:\n",
):
    """Open a file with the platform default application and handle errors with popups.

    Returns True on success, False on failure.
    """
    import subprocess
    import sys

    from popups import show_message_popup

    existing_path = _win_existing_path(path)
    if not existing_path:
        show_message_popup(error_title, not_found_message)
        return False
    try:
        if sys.platform == "win32":
            open_target = existing_path
            suffix = os.path.splitext(existing_path)[1].lower()
            if suffix == ".pdf" or (
                len(os.path.abspath(existing_path)) >= 220
                and suffix
                in {
                    ".xls",
                    ".xlsx",
                    ".xlsm",
                    ".doc",
                    ".docx",
                    ".ppt",
                    ".pptx",
                }
            ):
                temp_copy = _short_temp_open_copy(path, existing_path=existing_path)
                if temp_copy:
                    open_target = temp_copy
            try:
                os.startfile(open_target)
            except Exception:
                fallback_target = (
                    open_target if open_target != existing_path else existing_path
                )
                os.startfile(fallback_target)
        elif sys.platform == "darwin":
            subprocess.call(["open", existing_path])
        else:
            subprocess.call(["xdg-open", existing_path])
        return True
    except Exception as exc:
        show_message_popup(error_title, f"{error_prefix}{str(exc)}")
        return False


def show_confirm(
    title: str,
    message: str,
    yes_callback=None,
    yes_text="ΝΑΙ",
    no_text="ΟΧΙ",
    yes_color=None,
    size_hint=(0.6, 0.3),
    no_callback=None,
    cancel_text=None,
):
    """Show a standardized confirmation popup and call `yes_callback` when confirmed.

    The callback is called after the popup is dismissed.
    """
    Popup = __import__("kivy.uix.popup", fromlist=["Popup"]).Popup
    BoxLayout = __import__("kivy.uix.boxlayout", fromlist=["BoxLayout"]).BoxLayout
    Label = __import__("kivy.uix.label", fromlist=["Label"]).Label
    Button = __import__("kivy.uix.button", fromlist=["Button"]).Button
    ScrollView = __import__("kivy.uix.scrollview", fromlist=["ScrollView"]).ScrollView

    popup = Popup(title=title, size_hint=size_hint)
    layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    scroll = ScrollView(size_hint_y=0.65, bar_width=10, scroll_type=["bars", "content"])
    warning_label = Label(
        text=message,
        size_hint_y=None,
        halign="left",
        valign="top",
    )

    def _sync_message_size(_instance=None, _value=None):
        try:
            label_width = max(10, scroll.width - 12)
            warning_label.text_size = (label_width, None)
            warning_label.texture_update()
            warning_label.height = max(60, warning_label.texture_size[1] + 8)
        except Exception:
            pass

    scroll.bind(size=_sync_message_size)
    warning_label.bind(texture_size=_sync_message_size)
    _sync_message_size()

    scroll.add_widget(warning_label)
    layout.add_widget(scroll)

    buttons_layout = BoxLayout(size_hint_y=0.3, spacing=10)

    def _on_yes(_instance=None):
        try:
            popup.dismiss()
        except Exception:
            pass
        try:
            if yes_callback:
                yes_callback()
        except Exception:
            pass

    yes_btn = Button(text=yes_text)
    if yes_color:
        try:
            yes_btn.color = yes_color
        except Exception:
            pass
    yes_btn.bind(on_press=lambda x: _on_yes(x))
    buttons_layout.add_widget(yes_btn)

    no_btn = Button(text=no_text)

    def _on_no(_instance=None):
        try:
            popup.dismiss()
        except Exception:
            pass
        try:
            if no_callback:
                no_callback()
        except Exception:
            pass

    no_btn.bind(on_press=lambda x: _on_no(x))
    buttons_layout.add_widget(no_btn)

    if cancel_text:
        cancel_btn = Button(text=cancel_text)
        cancel_btn.bind(on_press=lambda _x: popup.dismiss())
        buttons_layout.add_widget(cancel_btn)

    layout.add_widget(buttons_layout)
    popup.content = layout
    popup.open()
    return popup


def _get_sf6_report_data(app, year: str):
    """Return SF6 report data dictionary for `year` using `app.conn`."""
    c = app.conn.cursor()
    year_prefix = f"{year}%"
    sf6_filter = "me.sf6_leakage_kg IS NOT NULL"

    c.execute(
        f"""
             SELECT m.id, m.date_time, s.id, s.name, e.id, e.name, e.element_type, me.sf6_leakage_kg,
                 me.sf6_leak_methodology, p.name
        FROM maintenance_elements me
        JOIN maintenance m ON me.maintenance_id = m.id
        JOIN elements e ON me.element_id = e.id
        JOIN substations s ON m.substation_id = s.id
        LEFT JOIN people p ON m.responsible_id = p.id
        WHERE e.breaker_category = 'SF6'
          AND m.date_time LIKE ?
                                        AND {sf6_filter}
        ORDER BY m.date_time ASC, m.id ASC, e.id ASC
                """,
        (year_prefix,),
    )
    leak_rows = c.fetchall()

    total_leakage = 0.0
    running_totals_by_element = {}
    rows = []
    for (
        maintenance_id,
        date_time,
        substation_id,
        sub_name,
        element_id,
        elem_name,
        elem_type,
        leakage,
        methodology,
        responsible_name,
    ) in leak_rows:
        leakage_value = leakage or 0.0
        total_leakage += leakage_value
        element_key = (substation_id, element_id)
        running_total = running_totals_by_element.get(element_key, 0.0) + leakage_value
        running_totals_by_element[element_key] = running_total
        rows.append(
            {
                "maintenance_id": maintenance_id,
                "date_time": date_time,
                "substation_id": substation_id,
                "substation": sub_name or "-",
                "element_id": element_id,
                "element": elem_name or "-",
                "element_type": elem_type or "-",
                "leakage": leakage,
                "element_total_leakage": running_total,
                "methodology": methodology or "",
                "responsible": responsible_name or "-",
            }
        )

    substation_rows = {}
    for row in rows:
        substation_rows.setdefault(row["substation"], []).append(row)

    c.execute("""
        SELECT
            COUNT(*),
            SUM(COALESCE(em.sf6_capacity_kg, 0))
        FROM elements e
        LEFT JOIN element_models em ON e.element_model_id = em.id
        WHERE e.operating_status = 'Ενεργή'
          AND e.breaker_category = 'SF6'
          AND e.element_type IN ('Διακόπτης ΥΤ', 'Διακόπτης ΜΤ')
        """)
    counts = c.fetchone()
    total_elements = counts[0] or 0
    installed_sf6 = counts[1] or 0.0

    c.execute("""
        SELECT COUNT(*), COUNT(DISTINCT s.id)
        FROM elements e
        JOIN substations s ON e.substation_id = s.id
        WHERE e.operating_status = 'Ενεργή'
          AND e.breaker_category = 'SF6'
          AND e.element_type IN ('Διακόπτης ΥΤ', 'Διακόπτης ΜΤ')
        """)
    active_counts = c.fetchone()
    active_elements = active_counts[0] or 0
    active_substations = active_counts[1] or 0

    c.execute("""
        SELECT s.name, COUNT(*), SUM(COALESCE(em.sf6_capacity_kg, 0))
        FROM elements e
        JOIN substations s ON e.substation_id = s.id
        LEFT JOIN element_models em ON e.element_model_id = em.id
        WHERE e.operating_status = 'Ενεργή'
          AND e.breaker_category = 'SF6'
          AND e.element_type IN ('Διακόπτης ΥΤ', 'Διακόπτης ΜΤ')
        GROUP BY s.name
        """)
    substation_stats = {
        row[0]: {
            "active_elements": row[1] or 0,
            "installed_sf6": row[2] or 0.0,
        }
        for row in c.fetchall()
    }

    available_substations = sorted(
        {substation for substation in substation_rows}
        | {substation for substation in substation_stats}
    )

    percentage = (total_leakage / installed_sf6 * 100) if installed_sf6 else 0.0

    return {
        "total_leakage": total_leakage,
        "installed_sf6": installed_sf6,
        "percentage": percentage,
        "total_elements": total_elements,
        "active_elements": active_elements,
        "active_substations": active_substations,
        "rows": rows,
        "substation_rows": substation_rows,
        "substation_installed": {
            name: stats.get("installed_sf6", 0.0)
            for name, stats in substation_stats.items()
        },
        "substation_stats": substation_stats,
        "available_substations": available_substations,
        "leakage_bands": _compute_sf6_leakage_bands(
            rows, value_key="element_total_leakage"
        ),
    }


def _resolve_sf6_template_path(year: str):
    base_dir = os.path.dirname(__file__)
    template_candidates = [
        os.path.join(base_dir, f"ΚΣΜΘ ΥΣ SF6 {year}.xlsx"),
        os.path.join(base_dir, "ΚΣΜΘ ΥΣ SF6 2026.xlsx"),
    ]
    for template_path in template_candidates:
        if os.path.exists(template_path):
            return template_path
    return None


def _export_sf6_excel(app, year: str, substation_filter=None):
    try:
        from openpyxl import load_workbook
    except Exception as exc:
        raise RuntimeError(
            "Δεν βρέθηκε το πακέτο openpyxl. Εγκαταστήστε το για εξαγωγή Excel."
        ) from exc

    template_path = _resolve_sf6_template_path(year)
    if not template_path:
        raise RuntimeError(
            f"Δεν βρέθηκε το πρότυπο Excel SF6. Το αρχείο ΚΣΜΘ ΥΣ SF6 {year}.xlsx πρέπει να υπάρχει στον φάκελο της εφαρμογής."
        )

    data = _get_sf6_report_data(app, year)

    c = app.conn.cursor()
    year_prefix = f"{year}%"
    c.execute(
        """
            SELECT m.id, m.date_time, s.id, s.name, e.id, e.name, e.element_type, me.sf6_leakage_kg,
                me.sf6_leak_methodology, p.name
            FROM maintenance_elements me
            JOIN maintenance m ON me.maintenance_id = m.id
            JOIN elements e ON me.element_id = e.id
            JOIN substations s ON m.substation_id = s.id
            LEFT JOIN people p ON m.responsible_id = p.id
            WHERE e.breaker_category = 'SF6'
              AND m.date_time LIKE ?
            ORDER BY m.date_time ASC, m.id ASC, e.id ASC
        """,
        (year_prefix,),
    )
    export_rows = []
    for (
        maintenance_id,
        date_time,
        substation_id,
        sub_name,
        element_id,
        elem_name,
        elem_type,
        leakage,
        methodology,
        responsible_name,
    ) in c.fetchall():
        export_rows.append(
            {
                "maintenance_id": maintenance_id,
                "date_time": date_time,
                "substation_id": substation_id,
                "substation": sub_name or "-",
                "element_id": element_id,
                "element": elem_name or "-",
                "element_type": elem_type or "-",
                "leakage": leakage,
                "methodology": methodology or "",
                "responsible": responsible_name or "-",
            }
        )

    export_substation_rows = {}
    for row in export_rows:
        export_substation_rows.setdefault(row["substation"], []).append(row)

    if substation_filter:
        export_rows = export_substation_rows.get(substation_filter, [])
        export_substation_rows = {substation_filter: export_rows}
        selected_substation_stats = data.get("substation_stats", {}).get(
            substation_filter, {}
        )
        data = {
            **data,
            "rows": export_rows,
            "substation_rows": export_substation_rows,
            "total_leakage": sum((row.get("leakage") or 0.0) for row in export_rows),
            "installed_sf6": selected_substation_stats.get("installed_sf6", 0.0),
            "active_elements": selected_substation_stats.get("active_elements", 0),
            "active_substations": 1 if selected_substation_stats else 0,
        }
        data["percentage"] = (
            (data["total_leakage"] / data["installed_sf6"] * 100)
            if data["installed_sf6"]
            else 0.0
        )
    else:
        data = {**data, "rows": export_rows, "substation_rows": export_substation_rows}

    wb = load_workbook(template_path)

    def _find_footer_row(ws):
        for row_idx in range(3, ws.max_row + 1):
            value = ws.cell(row=row_idx, column=1).value
            if isinstance(value, str) and value.strip().startswith("Σχόλια"):
                return row_idx
        return ws.max_row + 1

    def _first_template_data_row(ws):
        for row_idx in range(3, ws.max_row + 1):
            if ws.cell(row=row_idx, column=1).value == 1:
                return row_idx
        return 3

    template_sheet_map = {ws.title: ws for ws in wb.worksheets}
    for substation, rows in data["substation_rows"].items():
        ws_sub = template_sheet_map.get(substation)
        if ws_sub is None:
            continue

        data_start_row = _first_template_data_row(ws_sub)
        footer_row = _find_footer_row(ws_sub)
        installed_sub = data["substation_installed"].get(substation, 0.0)

        for idx, row in enumerate(rows, start=1):
            target_row = data_start_row + idx - 1
            if target_row >= footer_row:
                break
            leakage = row.get("leakage")
            ws_sub.cell(row=target_row, column=1, value=idx)
            ws_sub.cell(row=target_row, column=2, value="ΔΕΕΔ")
            ws_sub.cell(row=target_row, column=3, value=substation)
            ws_sub.cell(row=target_row, column=4, value="Kg")
            ws_sub.cell(
                row=target_row, column=5, value=row.get("methodology", "") or ""
            )
            ws_sub.cell(row=target_row, column=6, value=f"{installed_sub:.2f}")
            ws_sub.cell(
                row=target_row,
                column=7,
                value="" if leakage is None else f"{leakage:.2f}",
            )
            ws_sub.cell(
                row=target_row,
                column=8,
                value=_format_display_date(app, row.get("date_time")) or "",
            )
            ws_sub.cell(
                row=target_row, column=9, value=row.get("responsible", "-") or "-"
            )
            ws_sub.cell(row=target_row, column=10, value="")

        for row_idx in range(data_start_row + len(rows), footer_row):
            for col_idx in range(1, 11):
                ws_sub.cell(row=row_idx, column=col_idx, value=None)

    reports_dir = os.path.join(os.path.dirname(__file__), "reports")
    os.makedirs(reports_dir, exist_ok=True)
    timestamp = __import__("datetime").datetime.now().strftime("%Y%m%d_%H%M%S")
    output_path = os.path.join(reports_dir, f"SF6_Leakages_{year}_{timestamp}.xlsx")
    wb.save(output_path)
    return output_path


def create_substations_template(base_dir: str) -> tuple[bool, str]:
    """Create substations import template. Returns (success, message/path)."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
    except Exception:
        return False, "openpyxl δεν είναι εγκατεστημένο!"

    try:
        wb = Workbook()
        ws = wb.active
        ws.title = "Substations"

        headers = ["Name", "Location", "Adoption Date"]
        for col, header in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=header)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill(
                start_color="4472C4", end_color="4472C4", fill_type="solid"
            )

        ws.column_dimensions["A"].width = 30
        ws.column_dimensions["B"].width = 50
        ws.column_dimensions["C"].width = 15

        examples = [
            ("Υποσταθμός Α", "https://maps.google.com/?q=example1", "2025-01-15"),
            ("Υποσταθμός Β", "https://maps.google.com/?q=example2", "2025-01-20"),
        ]
        for idx, (name, location, date) in enumerate(examples, 2):
            ws.cell(row=idx, column=1, value=name)
            ws.cell(row=idx, column=2, value=location)
            ws.cell(row=idx, column=3, value=date)

        template_path = os.path.join(base_dir, "substations_import_template.xlsx")
        wb.save(template_path)
        return True, template_path
    except Exception as exc:  # pragma: no cover - UI surface
        return False, f"Σφάλμα: {exc}"


def create_elements_template(base_dir: str) -> tuple[bool, str]:
    """Create elements import template. Returns (success, message/path)."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
    except Exception:
        return False, "openpyxl δεν είναι εγκατεστημένο!"

    try:
        wb = Workbook()
        ws = wb.active
        ws.title = "Elements"

        # Add version info in first row
        ws.cell(row=1, column=1, value="TEMPLATE_VERSION: v2.0")
        ws.cell(row=1, column=1).font = Font(italic=True, color="999999")
        ws.row_dimensions[1].height = 15

        headers = [
            "Substation Name",
            "Element Type",
            "Name",
            "Serial Number",
            "Maintenance Date",
            "Τύπος Διακόπτη",
            "Breaker Role",
            "Operating Status",
            "Gate",
            "Model Name",
            "Model Manufacturer",
            "Model Installation Space",
        ]
        for col, header in enumerate(headers, 1):
            cell = ws.cell(row=2, column=col, value=header)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill(
                start_color="70AD47", end_color="70AD47", fill_type="solid"
            )

        ws.column_dimensions["A"].width = 25
        ws.column_dimensions["B"].width = 25
        ws.column_dimensions["C"].width = 20
        ws.column_dimensions["D"].width = 15
        ws.column_dimensions["E"].width = 15
        ws.column_dimensions["F"].width = 20
        ws.column_dimensions["G"].width = 15
        ws.column_dimensions["H"].width = 20
        ws.column_dimensions["I"].width = 15
        ws.column_dimensions["J"].width = 15
        ws.column_dimensions["K"].width = 20
        ws.column_dimensions["L"].width = 20

        examples = [
            (
                "Υποσταθμός Α",
                "Διακόπτης ΜΤ",
                "Main Breaker",
                "SN-001",
                "2025-01-20",
                "SF6",
                "Κεντρικός",
                "Ενεργή",
                "ΠΥΛΗ 1",
                "SF6-400",
                "ABB",
                "Εσωτερικού",
            ),
            (
                "Υποσταθμός Α",
                "Μετασχηματιστής 150/20KV",
                "Transformer 1",
                "SN-002",
                "2025-01-18",
                "",
                "",
                "Ενεργή",
                "ΠΥΛΗ 1",
                "GEAFOL",
                "Siemens",
                "Εξωτερικού",
            ),
        ]
        for idx, row_data in enumerate(examples, 3):
            for col, value in enumerate(row_data, 1):
                ws.cell(row=idx, column=col, value=value)

        template_path = os.path.join(base_dir, "elements_import_template.xlsx")
        wb.save(template_path)
        return True, template_path
    except Exception as exc:  # pragma: no cover - UI surface
        return False, f"Σφάλμα: {exc}"
