import json
import os
import re
import sys
import threading
from datetime import datetime, timedelta

from import_diagnostics import log_import_diagnostic
from popups import launch_app_screen
from strings_proxy import STRINGS as S


def _make_ui_dict(ui):
    # ensure keys exist even if some are None
    keys = (
        "Popup",
        "BoxLayout",
        "Label",
        "Button",
        "TextInput",
        "CheckBox",
        "FileChooserListView",
        "Spinner",
        "ask_open_file",
        "show_message_popup",
        "parse_eml_file",
        "parse_pdf_file",
        "import_maintenance_from_pst_file",
        "export_maintenances_per_substation",
    )
    return {k: ui.get(k) for k in keys}


def _load_due_elements_grouped_by_substation(
    app,
    include_warnings=False,
    warning_window_days=None,
):
    cursor = app.conn.cursor()
    unreg = S["MESSAGES"].get("UNREGISTERED_PLACEHOLDER", "(Μη καταχωρημένο)")
    cursor.execute(
        """
        SELECT
            s.id,
            s.name,
            e.id,
            e.element_type,
            e.name,
            e.serial_number,
            e.maintenance_date,
            e.gate,
            e.manufacturer,
            e.model,
            e.maintenance_cycle,
            em.maintenance_cycle,
            e.operating_status,
            e.hemizygos,
            e.is_main_switch,
            em.breaker_category,
            em.model_name,
            em.manufacturer,
            e.voltage_level,
            e.manufacture_year,
            e.power_mva,
            em.power_mva,
            em.installation_space,
            e.installation_space
        FROM elements e
        JOIN substations s ON s.id = e.substation_id
        LEFT JOIN element_models em ON em.id = e.element_model_id
        WHERE e.operating_status IS NULL OR TRIM(e.operating_status) NOT IN ('Ανενεργή', 'Απόσυρση')
        ORDER BY s.name COLLATE NOCASE ASC, e.name COLLATE NOCASE ASC
        """
    )

    grouped = {}
    now = datetime.now()

    def _parse_due_info(maintenance_date, maintenance_cycle):
        try:
            cycle_years = int(maintenance_cycle or 0)
        except Exception:
            cycle_years = 0
        if cycle_years <= 0:
            return None

        last_maint_text = (maintenance_date or "-").strip() or "-"
        if not maintenance_date or not str(maintenance_date).strip():
            return {
                "status": "expired",
                "last_maint_text": last_maint_text,
                "next_due_text": "Άμεσα (χωρίς τελευταία συντήρηση)",
                "days_until_due": -1,
            }

        try:
            last_maint = datetime.strptime(str(maintenance_date).split()[0], "%Y-%m-%d")
            cycle_days = cycle_years * 365
            next_due = last_maint + timedelta(days=cycle_days)
            next_due_text = next_due.strftime("%Y-%m-%d")
            delta_days = (next_due.date() - now.date()).days
            if next_due <= now:
                status = "expired"
            elif include_warnings:
                cycle_warning_days = max(1, int(cycle_days * 0.2))
                configured_warning_days = None
                try:
                    if warning_window_days is not None:
                        configured_warning_days = int(warning_window_days)
                except Exception:
                    configured_warning_days = None
                effective_warning_days = (
                    configured_warning_days
                    if configured_warning_days is not None
                    and configured_warning_days > 0
                    else cycle_warning_days
                )
                status = "warning" if delta_days <= effective_warning_days else None
            else:
                status = None
            if status is None:
                return None
            return {
                "status": status,
                "last_maint_text": last_maint_text,
                "next_due_text": next_due_text,
                "days_until_due": delta_days,
            }
        except Exception:
            return {
                "status": "expired",
                "last_maint_text": last_maint_text,
                "next_due_text": "Μη έγκυρη ημερομηνία τελευταίας συντήρησης",
                "days_until_due": -1,
            }

    for row in cursor.fetchall() or []:
        (
            substation_id,
            substation_name,
            element_id,
            element_type,
            element_name,
            serial_number,
            maintenance_date,
            gate,
            manufacturer,
            model,
            element_cycle,
            model_cycle,
            operating_status,
            hemizygos,
            is_main_switch,
            breaker_category,
            model_name,
            model_manufacturer,
            voltage_level,
            manufacture_year,
            element_power_mva,
            model_power_mva,
            model_installation_space,
            element_installation_space,
        ) = row

        maintenance_cycle = None
        if element_cycle and int(element_cycle) > 0:
            maintenance_cycle = int(element_cycle)
        elif model_cycle and int(model_cycle) > 0:
            maintenance_cycle = int(model_cycle)

        due_info = _parse_due_info(maintenance_date, maintenance_cycle)
        if due_info is None:
            continue

        resolved_model_name = (
            str(model_name).strip()
            if model_name is not None and str(model_name).strip()
            else (
                str(model).strip() if model is not None and str(model).strip() else "-"
            )
        )
        resolved_manufacturer = (
            str(model_manufacturer).strip()
            if model_manufacturer is not None and str(model_manufacturer).strip()
            else (
                str(manufacturer).strip()
                if manufacturer is not None and str(manufacturer).strip()
                else "-"
            )
        )
        resolved_power_mva = (
            model_power_mva if model_power_mva is not None else element_power_mva
        )
        resolved_installation_space = (
            str(model_installation_space).strip()
            if model_installation_space is not None
            and str(model_installation_space).strip()
            else (
                str(element_installation_space).strip()
                if element_installation_space is not None
                and str(element_installation_space).strip()
                else "-"
            )
        )

        entry = {
            "element_id": element_id,
            "element_type": element_type or "-",
            "element_name": element_name or "-",
            "serial_number": serial_number or "-",
            "gate": gate or unreg,
            "hemizygos": hemizygos or "",
            "is_main_switch": is_main_switch,
            "breaker_category": breaker_category or "",
            "manufacturer": resolved_manufacturer,
            "model": resolved_model_name,
            "voltage_level": voltage_level or "-",
            "manufacture_year": manufacture_year or "-",
            "power_mva": resolved_power_mva,
            "installation_space": resolved_installation_space,
            "maintenance_cycle": maintenance_cycle,
            "maintenance_date": due_info["last_maint_text"],
            "next_due": due_info["next_due_text"],
            "status": due_info["status"],
            "days_until_due": due_info["days_until_due"],
        }

        bucket = grouped.setdefault(
            substation_id,
            {
                "substation_id": substation_id,
                "substation_name": substation_name or f"Υ/Σ {substation_id}",
                "elements": [],
                "expired_count": 0,
                "warning_count": 0,
            },
        )
        bucket["elements"].append(entry)
        if entry["status"] == "expired":
            bucket["expired_count"] += 1
        else:
            bucket["warning_count"] += 1

    def _group_sort_key(group):
        if not group["elements"]:
            return (3, 1_000_000, group["substation_name"].lower())
        expired_count = group["expired_count"]
        warning_count = group["warning_count"]
        nearest_delta = min(
            elem.get("days_until_due", 10_000_000)
            for elem in group["elements"]
            if isinstance(elem, dict)
        )
        return (
            0 if expired_count > 0 else 1,
            -(expired_count or warning_count),
            nearest_delta,
            group["substation_name"].lower(),
        )

    return sorted(grouped.values(), key=_group_sort_key)


def _show_due_substations_popup(app, ui, parent_popup=None, include_warnings=False):
    ui = _make_ui_dict(ui)
    Popup = ui["Popup"]
    BoxLayout = ui["BoxLayout"]
    Label = ui["Label"]
    Button = ui["Button"]
    CheckBox = ui.get("CheckBox")

    from kivy.uix.scrollview import ScrollView

    try:
        from ui.shared import IconOnlyButton as _IconOnlyButton
    except Exception:
        _IconOnlyButton = None

    app_module = sys.modules.get(app.__class__.__module__)
    add_gate_tag_if_missing = (
        getattr(app_module, "add_gate_tag_if_missing", None) if app_module else None
    )
    add_hemizygos_tag_if_missing = (
        getattr(app_module, "add_hemizygos_tag_if_missing", None)
        if app_module
        else None
    )

    def _make_action_btn(icon_type, fallback_text, color):
        if _IconOnlyButton is not None:
            try:
                return _IconOnlyButton(icon_type=icon_type, icon_color=color)
            except Exception:
                pass
        return Button(text=fallback_text)

    due_groups = _load_due_elements_grouped_by_substation(
        app,
        include_warnings=include_warnings,
    )

    def _refresh_popup(show_warnings):
        try:
            popup.dismiss()
        except Exception:
            pass
        _show_due_substations_popup(
            app,
            ui,
            parent_popup=parent_popup,
            include_warnings=show_warnings,
        )

    popup = Popup(
        title=S["MESSAGES"].get(
            "DUE_MAINT_SUBSTATIONS_LABEL", "Υποσταθμοί με ληξιπρόθεσμα στοιχεία"
        ),
        size_hint=(0.86, 0.86),
    )
    popup._dbs_origin_popup = parent_popup

    root = BoxLayout(orientation="vertical", spacing=8, padding=10)

    if CheckBox is not None:
        toggle_row = BoxLayout(
            size_hint_y=None,
            height=42,
            spacing=10,
            padding=(6, 6, 8, 6),
        )
        show_warning_checkbox = CheckBox(
            active=bool(include_warnings),
            size_hint=(None, None),
            size=(28, 28),
        )
        show_warning_checkbox.bind(
            active=lambda _inst, value: _refresh_popup(bool(value))
        )
        toggle_label = Label(
            text="Εμφάνιση υποσταθμών με προειδοποίηση",
            size_hint_x=1.0,
            valign="middle",
            halign="right",
            color=(0.12, 0.12, 0.12, 1.0),
            bold=True,
        )
        toggle_row.add_widget(show_warning_checkbox)
        toggle_row.add_widget(toggle_label)
        root.add_widget(toggle_row)

    total_due_elements = sum(len(group.get("elements", [])) for group in due_groups)
    header_text = (
        f"Βρέθηκαν {len(due_groups)} υποσταθμοί / {total_due_elements} ληξιπρόθεσμα στοιχεία"
        if due_groups
        else "Δεν βρέθηκαν ληξιπρόθεσμα στοιχεία."
    )
    if (
        include_warnings
        and due_groups
        and not any(group.get("expired_count", 0) > 0 for group in due_groups)
    ):
        header_text = f"Βρέθηκαν {len(due_groups)} υποσταθμοί / {total_due_elements} στοιχεία που πλησιάζουν τη λήξη"
    elif include_warnings and due_groups:
        header_text = f"Βρέθηκαν {len(due_groups)} υποσταθμοί / {total_due_elements} ληξιπρόθεσμα/πλησιάζοντα στοιχεία"
    root.add_widget(Label(text=header_text, size_hint_y=None, height=34))

    scroll = ScrollView(bar_width=10, scroll_type=["bars", "content"])
    rows = BoxLayout(orientation="vertical", size_hint_y=None, spacing=6)
    rows.bind(minimum_height=rows.setter("height"))

    if not due_groups:
        rows.add_widget(
            Label(
                text="Όλα τα στοιχεία βρίσκονται εντός κύκλου συντήρησης.",
                size_hint_y=None,
                height=40,
            )
        )
    else:
        gate_palette = [
            (0.16, 0.56, 0.94, 1.00),
            (0.92, 0.34, 0.18, 1.00),
            (0.12, 0.67, 0.36, 1.00),
            (0.50, 0.38, 0.86, 1.00),
            (0.93, 0.68, 0.18, 1.00),
            (0.11, 0.63, 0.70, 1.00),
        ]

        def _fallback_gate_color(gate_name):
            key = str(gate_name or "")
            idx = sum(ord(ch) for ch in key) % len(gate_palette)
            return gate_palette[idx]

        def _element_sort_priority(element):
            elem_type = element.get("element_type")
            elem_name = str(element.get("element_name") or "").lower()
            hemizygos_label = str(element.get("hemizygos") or "").strip()
            is_main_switch = element.get("is_main_switch")
            is_transformer = bool(
                hasattr(app, "_is_transformer") and app._is_transformer(elem_type)
            )

            if not hemizygos_label:
                hemizygos_rank = (2, "")
            else:
                match = re.search(r"(\d+)", hemizygos_label)
                if match:
                    try:
                        rank = int(match.group(1))
                        hemizygos_rank = (rank - 1, hemizygos_label.casefold())
                    except ValueError:
                        hemizygos_rank = (2, hemizygos_label.casefold())
                else:
                    hemizygos_rank = (2, hemizygos_label.casefold())

            if elem_type == getattr(app, "ELEM_BREAKER_YT", ""):
                return (1, hemizygos_rank, elem_name)
            if is_transformer:
                return (2, hemizygos_rank, elem_name)
            if elem_type == "Motor Drive":
                return (3, hemizygos_rank, elem_name)
            if elem_type == getattr(app, "ELEM_BREAKER_MT", "") and is_main_switch == 1:
                return (4, hemizygos_rank, elem_name)
            if elem_type == getattr(app, "ELEM_BREAKER_MT", "") and is_main_switch == 2:
                return (5, hemizygos_rank, elem_name)
            if elem_type == getattr(app, "ELEM_BREAKER_MT", "") and is_main_switch == 0:
                return (6, hemizygos_rank, elem_name)
            if elem_type == getattr(app, "ELEM_BREAKER_MT", "") and is_main_switch == 3:
                return (7, hemizygos_rank, elem_name)
            return (8, hemizygos_rank, elem_name)

        for group in due_groups:
            substation_name = group["substation_name"]
            substation_id = group["substation_id"]
            elements = group["elements"]

            section = BoxLayout(orientation="vertical", size_hint_y=None, spacing=4)
            section.bind(minimum_height=section.setter("height"))

            expanded_state = {"open": False}

            header_btn = Button(
                text=f"[+] {substation_name} ({len(elements)})",
                size_hint_y=None,
                height=42,
            )
            section.add_widget(header_btn)

            details_panel = BoxLayout(
                orientation="vertical",
                size_hint_y=None,
                spacing=2,
                padding=(16, 0, 0, 4),
            )
            details_panel.bind(minimum_height=details_panel.setter("height"))
            details_built = {"done": False}

            def _build_details_once(
                panel=details_panel,
                items=elements,
                sid=substation_id,
                sname=substation_name,
                state=details_built,
            ):
                if state["done"]:
                    return

                gates_dict = {}
                for elem in items:
                    gate_key = elem.get("gate") or S["MESSAGES"].get(
                        "UNREGISTERED_PLACEHOLDER", "(Μη καταχωρημένο)"
                    )
                    gates_dict.setdefault(gate_key, []).append(elem)

                for gate_key in list(gates_dict.keys()):
                    gates_dict[gate_key].sort(key=_element_sort_priority)

                gate_prefix = S["MESSAGES"].get("GATE_PREFIX", "ΠΥΛΗ")
                unreg = S["MESSAGES"].get(
                    "UNREGISTERED_PLACEHOLDER", "(Μη καταχωρημένο)"
                )
                prefixed = [
                    g for g in gates_dict.keys() if str(g).startswith(gate_prefix)
                ]
                non_prefixed = [
                    g
                    for g in gates_dict.keys()
                    if not str(g).startswith(gate_prefix) and g != unreg
                ]
                if hasattr(app, "sort_gate_labels_for_display"):
                    sorted_gates = list(app.sort_gate_labels_for_display(prefixed))
                else:
                    sorted_gates = sorted(prefixed)
                sorted_gates.extend(sorted(non_prefixed))
                if unreg in gates_dict:
                    sorted_gates.append(unreg)

                row_counter = 1
                for gate_name in sorted_gates:
                    gate_elements = gates_dict.get(gate_name) or []
                    gate_header = Label(
                        text=f"{gate_name} ({len(gate_elements)} στοιχεία)",
                        size_hint_y=None,
                        height=30,
                        bold=True,
                        color=(0.2, 0.6, 1, 1),
                    )
                    panel.add_widget(gate_header)

                    for elem in gate_elements:
                        elem_type = elem.get("element_type") or "-"
                        if (
                            hasattr(app, "BREAKER_ELEMENT_TYPES")
                            and elem_type in app.BREAKER_ELEMENT_TYPES
                            and hasattr(app, "_format_elem_type")
                        ):
                            elem_type_display = app._format_elem_type(
                                elem_type, elem.get("is_main_switch")
                            )
                        else:
                            elem_type_display = elem_type

                        breaker_info = (
                            f" | {elem['breaker_category']}"
                            if elem.get("breaker_category")
                            else ""
                        )
                        manufacture_info = (
                            f" | Έτος: {elem['manufacture_year']}"
                            if elem.get("manufacture_year")
                            and elem.get("manufacture_year") != "-"
                            else ""
                        )
                        power_mva = elem.get("power_mva")
                        power_display = f"{power_mva} MVA" if power_mva else "-"

                        elem_text = (
                            f"{row_counter}. [b][size=18]{elem['element_name']}[/size][/b] - "
                            f"{elem_type_display}{breaker_info}\\n"
                            f"   S/N: {elem['serial_number']}{manufacture_info}\\n"
                            f"   Κατ.: {elem['manufacturer']} | Μοντ.: {elem['model']} | "
                            f"Χώρος: {elem['installation_space']} | Τάση: {elem['voltage_level']} | "
                            f"Ισχ.: {power_display}\\n"
                            f"   Κύκλος: {elem['maintenance_cycle']} έτη | "
                            f"Τελ. Συντ.: {elem['maintenance_date']} | "
                            f"[color=ff0000][b]Επόμενη: {elem['next_due']}[/b][/color]"
                        )

                        elem_row = BoxLayout(size_hint_y=None, height=88, spacing=5)

                        tags_layout = BoxLayout(
                            orientation="horizontal",
                            size_hint_x=None,
                            width=(
                                74 if str(elem.get("hemizygos") or "").strip() else 36
                            ),
                            spacing=2,
                        )

                        hemizygos = str(elem.get("hemizygos") or "").strip()
                        if callable(add_gate_tag_if_missing):
                            add_gate_tag_if_missing(tags_layout, gate_name)
                        else:
                            gate_badge = Button(
                                text=str(gate_name),
                                size_hint_y=None,
                                height=36,
                                disabled=True,
                                background_normal="",
                                background_color=_fallback_gate_color(gate_name),
                                color=(1, 1, 1, 1),
                            )
                            tags_layout.add_widget(gate_badge)

                        if hemizygos:
                            if callable(add_hemizygos_tag_if_missing):
                                add_hemizygos_tag_if_missing(tags_layout, hemizygos)
                            else:
                                hemi_badge = Button(
                                    text=hemizygos,
                                    size_hint_y=None,
                                    height=36,
                                    disabled=True,
                                    background_normal="",
                                    background_color=(0.33, 0.45, 0.65, 1),
                                    color=(1, 1, 1, 1),
                                )
                                tags_layout.add_widget(hemi_badge)
                        elem_row.add_widget(tags_layout)

                        elem_label = Label(
                            text=elem_text,
                            markup=True,
                            halign="left",
                            valign="top",
                            size_hint=(0.76, None),
                            height=88,
                        )
                        elem_label.bind(
                            width=lambda inst, val: setattr(
                                inst, "text_size", (val, None)
                            )
                        )
                        elem_row.add_widget(elem_label)

                        elem_type_raw = elem.get("element_type") or ""
                        is_transformer = bool(
                            hasattr(app, "_is_transformer")
                            and app._is_transformer(elem_type_raw)
                        )
                        button_slots = 4 + (1 if is_transformer else 0)
                        slot_size = 1.0 / float(button_slots)
                        btn_box = BoxLayout(
                            size_hint_x=(0.30 if is_transformer else 0.24),
                            spacing=6,
                        )

                        history_btn = _make_action_btn(
                            "maintenance",
                            "Ιστ.",
                            (0.4, 0.6, 0.8, 1),
                        )
                        history_btn.size_hint_x = slot_size
                        history_btn.bind(
                            on_press=lambda _x, eid=elem["element_id"], ename=elem["element_name"], p=popup: (
                                app.show_element_maintenance_history(eid, ename, p)
                                if hasattr(app, "show_element_maintenance_history")
                                else None
                            )
                        )
                        btn_box.add_widget(history_btn)

                        view_btn = _make_action_btn(
                            "eye",
                            "Πρ.",
                            getattr(app, "theme", {}).get(
                                "text", (0.12, 0.12, 0.12, 1)
                            ),
                        )
                        view_btn.size_hint_x = slot_size
                        view_btn.bind(
                            on_press=lambda _x, eid=elem["element_id"]: (
                                app._show_element_quick_view(eid)
                                if hasattr(app, "_show_element_quick_view")
                                else None
                            )
                        )
                        btn_box.add_widget(view_btn)

                        if is_transformer:
                            subelements_btn = _make_action_btn(
                                "subelements",
                                "Υποσ.",
                                getattr(app, "theme", {}).get(
                                    "primary", (0.2, 0.6, 1, 1)
                                ),
                            )
                            subelements_btn.size_hint_x = slot_size
                            subelements_btn.bind(
                                on_press=lambda _x, eid=elem["element_id"], ename=elem["element_name"], p=popup: (
                                    app.show_manage_subelements_popup(
                                        eid, ename, sid, sname, p
                                    )
                                    if hasattr(app, "show_manage_subelements_popup")
                                    else None
                                )
                            )
                            btn_box.add_widget(subelements_btn)

                        edit_btn = _make_action_btn(
                            "edit",
                            "Επ.",
                            getattr(app, "theme", {}).get("primary", (0.2, 0.6, 1, 1)),
                        )
                        edit_btn.size_hint_x = slot_size
                        edit_btn.bind(
                            on_press=lambda _x, eid=elem["element_id"], p=popup: (
                                app.show_edit_element_popup(eid, sid, p, sname)
                                if hasattr(app, "show_edit_element_popup")
                                else None
                            )
                        )
                        btn_box.add_widget(edit_btn)

                        delete_btn = _make_action_btn(
                            "delete",
                            "Δι.",
                            (1, 0.0, 0.0, 1),
                        )
                        delete_btn.size_hint_x = slot_size
                        delete_btn.bind(
                            on_press=lambda _x, eid=elem["element_id"], ename=elem["element_name"], p=popup: (
                                app.confirm_delete_element(eid, ename, sid, p, sname)
                                if hasattr(app, "confirm_delete_element")
                                else None
                            )
                        )
                        btn_box.add_widget(delete_btn)

                        elem_row.add_widget(btn_box)
                        panel.add_widget(elem_row)

                        panel.add_widget(Label(text="", size_hint_y=None, height=1))
                        row_counter += 1

                state["done"] = True

            def _toggle_details(
                _btn,
                panel=details_panel,
                section_layout=section,
                state=expanded_state,
                btn=header_btn,
                name=substation_name,
                count=len(elements),
                build_fn=_build_details_once,
            ):
                state["open"] = not state["open"]
                expanded = state["open"]
                if expanded:
                    build_fn()
                    if panel.parent is None:
                        section_layout.add_widget(panel)
                elif panel.parent is section_layout:
                    section_layout.remove_widget(panel)
                btn.text = f"{'[-]' if expanded else '[+]'} {name} ({count})"

            header_btn.bind(on_release=_toggle_details)
            rows.add_widget(section)

    scroll.add_widget(rows)
    root.add_widget(scroll)

    def _close_due_popup(_instance=None):
        dismiss_and_maybe_close = getattr(
            app, "_dismiss_popup_and_maybe_close_child_window", None
        )
        if callable(dismiss_and_maybe_close):
            dismiss_and_maybe_close(popup, close_child_window=True)
            return
        try:
            popup.dismiss()
        except Exception:
            pass

    close_btn = Button(
        text=S["BUTTONS"].get("CLOSE", "Κλείσιμο"),
        size_hint_y=None,
        height=48,
    )
    close_btn.bind(on_press=_close_due_popup)
    root.add_widget(close_btn)

    popup.content = root
    popup.open()


def show_maintenance_menu_popup(app, ui):
    ui = _make_ui_dict(ui)
    Popup = ui["Popup"]
    BoxLayout = ui["BoxLayout"]
    Label = ui["Label"]
    Button = ui["Button"]

    popup = Popup(
        title=S["MESSAGES"].get("MAINTENANCE_BUTTON", "Συντηρήσεις"),
        size_hint=(0.72, 0.62),
    )
    layout = BoxLayout(orientation="vertical", padding=10, spacing=10)
    layout.add_widget(
        Label(
            text=S["MESSAGES"].get("SELECT_ACTION_PROMPT", "Επιλέξτε ενέργεια:"),
            size_hint_y=None,
            height=40,
        )
    )

    actions = BoxLayout(orientation="vertical", spacing=8)

    def _run_and_close(action):
        try:
            popup.dismiss()
        except Exception:
            pass
        try:
            action()
        except Exception:
            pass

    def _launch_or_fallback(screen_name, fallback_action):
        if getattr(
            app, "_launch_screen_name", None
        ) != screen_name and launch_app_screen(screen_name):
            return
        fallback_action()

    def _start_new_maintenance_with_substation_selection():
        try:
            cursor = app.conn.cursor()
            cursor.execute("SELECT id, name FROM substations ORDER BY name")
            substations = cursor.fetchall() or []
        except Exception:
            substations = []

        if not substations:
            show_message = ui.get("show_message_popup")
            if callable(show_message):
                show_message(
                    S["TITLES"].get("ERROR", "Σφάλμα"),
                    S["MESSAGES"].get("NO_SUBSTATIONS", "Δεν υπάρχουν υποσταθμοί!"),
                )
            return

        substation_by_name = {sub_name: sub_id for sub_id, sub_name in substations}

        def _open_maintenance_for_substation(substation_name):
            substation_id = substation_by_name.get(substation_name)
            if substation_id is None:
                return
            if hasattr(app, "show_maintenance_menu_for_substation"):
                app.show_maintenance_menu_for_substation(
                    substation_id,
                    substation_name,
                    parent_popup=None,
                )
                return
            app.show_maintenance_menu(
                parent_popup=None,
                preselected_substation_name=substation_name,
            )

        if hasattr(app, "_show_substation_selection_window_with_callback"):
            app._show_substation_selection_window_with_callback(
                None,
                substations,
                on_select=_open_maintenance_for_substation,
                title=S["MESSAGES"].get("SELECT_SUBSTATION_BTN", "Επιλογή Υποσταθμού"),
            )
            return

        app.show_maintenance_menu(parent_popup=None)

    buttons = [
        (
            S["MESSAGES"].get("ADD_MAINTENANCE", "Καταχώρηση Συντήρησης"),
            _start_new_maintenance_with_substation_selection,
        ),
        (
            S["MESSAGES"].get(
                "IMPORT_MAINT_FROM_EMAIL", "Εισαγωγή συντήρησης από e-mail"
            ),
            lambda: app._show_import_maintenance_email_dialog(None),
        ),
    ]

    export_fn = ui.get("export_maintenances_per_substation")
    if export_fn:
        buttons.append(
            (
                S["MESSAGES"].get(
                    "EXPORT_MAINTENANCES_EXCEL", "Εξαγωγή Συντηρήσεων (Excel)"
                ),
                lambda: export_fn(app.conn),
            )
        )

    def _open_history_choice():
        history_popup = Popup(
            title=S["MESSAGES"].get("MAINT_HISTORY_LABEL", "Ιστορικό Συντηρήσεων"),
            size_hint=(0.68, 0.52),
        )
        history_layout = BoxLayout(orientation="vertical", padding=10, spacing=10)
        history_layout.add_widget(
            Label(
                text=S["MESSAGES"].get("SELECT_ACTION_PROMPT", "Επιλέξτε ενέργεια:"),
                size_hint_y=None,
                height=40,
            )
        )

        history_actions = BoxLayout(orientation="vertical", spacing=8)

        def _history_action(action):
            try:
                history_popup.dismiss()
            except Exception:
                pass
            action()

        history_buttons = [
            (
                S["MESSAGES"].get("MAINT_HISTORY_LABEL", "Ιστορικό Συντηρήσεων"),
                lambda: app.show_maintenance_history(None),
            ),
            (
                S["MESSAGES"].get("UNDONE_MAINTENANCES_LABEL", "Εκκρεμείς Συντηρήσεις"),
                lambda: _launch_or_fallback(
                    "undone_maintenances",
                    lambda: app.show_undone_maintenances(parent_popup=None),
                ),
            ),
            (
                S["MESSAGES"].get(
                    "LATEST_MAINTENANCES_LABEL", "Τελευταίες 10 Συντηρήσεις"
                ),
                lambda: _launch_or_fallback(
                    "latest_maintenances",
                    lambda: app.show_latest_maintenances(parent_popup=None),
                ),
            ),
        ]

        for label_text, callback in history_buttons:
            action_btn = Button(text=label_text, size_hint_y=None, height=42)
            action_btn.bind(on_press=lambda _btn, cb=callback: _history_action(cb))
            history_actions.add_widget(action_btn)

        history_layout.add_widget(history_actions)
        history_cancel_btn = Button(
            text=S["BUTTONS"]["CANCEL"], size_hint_y=None, height=42
        )
        history_cancel_btn.bind(on_press=history_popup.dismiss)
        history_layout.add_widget(history_cancel_btn)

        history_popup.content = history_layout
        history_popup.open()

    buttons.append(
        (
            S["MESSAGES"].get("MAINT_HISTORY_LABEL", "Ιστορικό Συντηρήσεων"),
            _open_history_choice,
        )
    )
    buttons.append(
        (
            S["MESSAGES"].get("MEASUREMENTS_HISTORY_LABEL", "Ιστορικό Μετρήσεων"),
            lambda: _launch_or_fallback(
                "measurements_history",
                lambda: app.show_measurements_history(parent_popup=None),
            ),
        )
    )

    for label_text, callback in buttons:
        action_btn = Button(text=label_text, size_hint_y=None, height=42)
        action_btn.bind(on_press=lambda _btn, cb=callback: _run_and_close(cb))
        actions.add_widget(action_btn)

    layout.add_widget(actions)

    cancel_btn = Button(text=S["BUTTONS"]["CANCEL"], size_hint_y=None, height=42)
    cancel_btn.bind(on_press=popup.dismiss)
    layout.add_widget(cancel_btn)

    popup.content = layout
    popup.open()


def show_due_substations_popup(app, ui, parent_popup=None, include_warnings=False):
    return _show_due_substations_popup(
        app,
        ui,
        parent_popup=parent_popup,
        include_warnings=include_warnings,
    )


def _show_import_maintenance_email_dialog(app, ui, parent_popup=None):
    ui = _make_ui_dict(ui)
    Popup = ui["Popup"]
    BoxLayout = ui["BoxLayout"]
    Label = ui["Label"]
    Button = ui["Button"]

    popup = Popup(
        title=S["MESSAGES"].get(
            "IMPORT_MAINT_FROM_EMAIL", "Εισαγωγή συντήρησης από e-mail"
        ),
        size_hint=(0.8, 0.35),
    )
    layout = BoxLayout(orientation="vertical", padding=10, spacing=10)
    layout.add_widget(
        Label(
            text=S["MESSAGES"].get("SELECT_ACTION_PROMPT", "Επιλέξτε ενέργεια:"),
            size_hint_y=0.35,
        )
    )

    buttons_row = BoxLayout(orientation="horizontal", spacing=10, size_hint_y=0.35)

    import_eml_btn = Button(
        text=S["MESSAGES"].get("IMPORT_EML_FILE", "Εισαγωγή αρχείου .eml")
    )

    def _on_import_eml(_instance=None):
        popup.dismiss()
        _show_import_maintenance_eml_dialog(app, ui, parent_popup=parent_popup)

    import_eml_btn.bind(on_press=_on_import_eml)
    buttons_row.add_widget(import_eml_btn)

    import_pst_btn = Button(
        text=S["MESSAGES"].get("IMPORT_PST_FILE", "Εισαγωγή αρχείου .pst")
    )

    def _on_import_pst(_instance=None):
        popup.dismiss()
        _show_import_maintenance_pst_dialog(app, ui, parent_popup=parent_popup)

    import_pst_btn.bind(on_press=_on_import_pst)
    buttons_row.add_widget(import_pst_btn)

    import_pdf_btn = Button(
        text=S["MESSAGES"].get("IMPORT_PDF_FILE", "Εισαγωγή αρχείου .pdf")
    )

    def _on_import_pdf(_instance=None):
        popup.dismiss()
        _show_import_maintenance_pdf_dialog(app, ui, parent_popup=parent_popup)

    import_pdf_btn.bind(on_press=_on_import_pdf)
    buttons_row.add_widget(import_pdf_btn)

    layout.add_widget(buttons_row)

    cancel_btn = Button(text=S["BUTTONS"]["CANCEL"], size_hint_y=0.25)
    cancel_btn.bind(on_press=popup.dismiss)
    layout.add_widget(cancel_btn)

    popup.content = layout
    popup.open()


def _show_import_maintenance_eml_dialog(app, ui, parent_popup=None):
    ui = _make_ui_dict(ui)
    ask_open_file = ui["ask_open_file"]
    Popup = ui["Popup"]
    BoxLayout = ui["BoxLayout"]
    Label = ui["Label"]
    TextInput = ui["TextInput"]
    FileChooserListView = ui["FileChooserListView"]
    Button = ui["Button"]
    show_message_popup = ui["show_message_popup"]

    allow_fallback = False
    try:
        fp = ask_open_file(
            title="Select .eml file", filetypes=(("EML files", "*.eml"),)
        )
    except ImportError:
        allow_fallback = True
        fp = None
    except Exception:
        fp = None

    if fp:
        try:
            if parent_popup:
                parent_popup.dismiss()

            app._import_maintenance_from_email_file(fp)
            return
        except Exception:
            import traceback

            traceback.print_exc()
            return

    if not allow_fallback:
        return

    popup = Popup(title="Εισαγωγή Συντήρησης από E-mail", size_hint=(0.9, 0.9))
    layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    path_label = Label(text="Διαδρομή αρχείου (.eml):", size_hint_y=0.1)
    layout.add_widget(path_label)

    path_row = BoxLayout(orientation="horizontal", size_hint_y=0.12, spacing=8)
    path_input = TextInput(hint_text="Διαδρομή αρχείου .emλ", multiline=False)

    def _choose_file_native(_instance=None):
        try:
            fp = ask_open_file(
                title="Select .eml file", filetypes=(("EML files", "*.eml"),)
            )
        except ImportError:
            show_message_popup(
                "Σφάλμα",
                "Δεν είναι δυνατή η εμφάνιση εγγενούς διαλόγου αρχείων. Χρησιμοποιήστε τον επιλεγέα της εφαρμογής.",
            )
            return
        except Exception:
            return

        if fp:
            path_input.text = fp

    choose_btn = Button(text="Επιλογή αρχείου...", size_hint_x=None, width=180)
    choose_btn.bind(on_press=_choose_file_native)

    path_row.add_widget(path_input)
    path_row.add_widget(choose_btn)
    layout.add_widget(path_row)

    layout.add_widget(Label(text="Ή επιλέξτε από τη λίστα:", size_hint_y=0.1))
    chooser = FileChooserListView(filters=["*.eml"], path=os.path.dirname(__file__))
    layout.add_widget(chooser)

    buttons_layout = BoxLayout(size_hint_y=0.12, spacing=10)

    def import_email_file():
        file_path = (
            path_input.text.strip()
            if path_input.text.strip()
            else (chooser.selection[0] if chooser.selection else None)
        )

        if not file_path:
            show_message_popup(
                "Σφάλμα", "Παρακαλώ εισάγετε διαδρομή ή επιλέξτε αρχείο!"
            )
            return

        if not os.path.exists(file_path):
            show_message_popup("Σφάλμα", "Το αρχείο δεν βρέθηκε!")
            return

        if not file_path.lower().endswith(".eml"):
            show_message_popup(S["TITLES"]["ERROR"], S["MESSAGES"]["PLEASE_SELECT_EML"])
            return

        popup.dismiss()
        if parent_popup:
            parent_popup.dismiss()
        app._import_maintenance_from_email_file(file_path)

    import_btn = Button(text="Εισαγωγή")
    import_btn.bind(on_press=lambda x: import_email_file())
    buttons_layout.add_widget(import_btn)

    cancel_btn = Button(text=S["BUTTONS"]["CANCEL"])
    cancel_btn.bind(on_press=popup.dismiss)
    buttons_layout.add_widget(cancel_btn)

    layout.add_widget(buttons_layout)
    popup.content = layout
    popup.open()


def _show_import_maintenance_pst_dialog(app, ui, parent_popup=None):
    ui = _make_ui_dict(ui)
    ask_open_file = ui["ask_open_file"]
    Popup = ui["Popup"]
    BoxLayout = ui["BoxLayout"]
    Label = ui["Label"]
    show_message_popup = ui["show_message_popup"]

    fp = ask_open_file(
        title="Select .pst file",
        filetypes=(("Outlook PST files", "*.pst"),),
    )
    if not fp:
        return

    try:
        if parent_popup:
            parent_popup.dismiss()
    except Exception:
        pass

    # Show progress dialog
    progress_popup = Popup(
        title=S["MESSAGES"].get("IMPORT_PST_FILE", "Εισαγωγή αρχείου .pst"),
        size_hint=(0.8, 0.5),
    )
    progress_layout = BoxLayout(orientation="vertical", padding=15, spacing=15)

    status_label = Label(
        text="Ανάγνωση αρχείου .pst...\nΠαρακαλώ περιμένετε...",
        size_hint_y=0.5,
        markup=True,
    )
    progress_layout.add_widget(status_label)

    # Will be added dynamically when email processing starts
    progress_bar = None
    progress_label = None
    progress_bar_container = None

    progress_popup.content = progress_layout
    progress_popup.open()

    # Import in background thread
    def _do_import():
        import time

        # Give the dialog time to render before starting the heavy operation
        time.sleep(0.5)

        try:
            from import_pst_file import import_maintenance_from_pst
            from kivy.clock import Clock

            def progress_callback(
                current=None, imported=None, failed=None, status=None
            ):
                """Update progress dialog - called from background thread."""
                try:
                    # If status message provided, display it (for loading phase)
                    if status:
                        # During loading, only update status label
                        Clock.schedule_once(
                            lambda dt, s=status: setattr(status_label, "text", s),
                            0,
                        )
                    else:
                        # Email processing phase - show real progress
                        msg = f"E-mail {current} | Επιτυχείς: {imported} | Αποτυχίες: {failed}"
                        Clock.schedule_once(
                            lambda dt, m=msg: setattr(status_label, "text", m),
                            0,
                        )

                        # Add progress bar on first email (lazy initialization)
                        if progress_bar_container is None:

                            def add_progress_bar():
                                nonlocal \
                                    progress_bar, \
                                    progress_label, \
                                    progress_bar_container
                                if progress_bar_container is None:
                                    try:
                                        from kivy.garden.progressbar import ProgressBar

                                        progress_bar = ProgressBar(
                                            max=100, value=0, size_hint_y=0.3
                                        )
                                        progress_layout.add_widget(progress_bar)
                                        progress_bar_container = True  # Mark as added
                                    except Exception:
                                        progress_label = Label(
                                            text="0%", size_hint_y=0.3
                                        )
                                        progress_layout.add_widget(progress_label)
                                        progress_bar_container = True

                            Clock.schedule_once(lambda dt: add_progress_bar(), 0)

                        # Update progress bar
                        pct = min(100, (current / max(1, current + 5)) * 100)
                        if progress_bar:
                            Clock.schedule_once(
                                lambda dt, p=pct: setattr(progress_bar, "value", p),
                                0,
                            )
                        elif progress_label:
                            pct_text = f"{int(pct)}%"
                            Clock.schedule_once(
                                lambda dt, t=pct_text: setattr(
                                    progress_label, "text", t
                                ),
                                0,
                            )
                except Exception:
                    pass

            summary = import_maintenance_from_pst(
                fp, db_path=app.db_path, progress_callback=progress_callback
            )

            # Schedule UI update on main thread
            def show_results(_dt):
                try:
                    progress_popup.dismiss()
                except Exception:
                    pass

                imported = summary.get("imported", 0)
                failed = summary.get("failed", 0)
                skipped = summary.get("skipped", 0)
                scanned = summary.get("scanned", 0)
                failures = summary.get("failures", [])

                message_lines = [
                    "✓ Ολοκληρώθηκε η εισαγωγή από αρχείο .pst.",
                    f"Συνολικά e-mail: {scanned}",
                    f"Επιτυχείς εισαγωγές: {imported}",
                    f"Αποτυχίες: {failed}",
                    f"Παραλείψεις: {skipped}",
                ]

                if failures:
                    message_lines.append("")
                    message_lines.append("Πρώτες αποτυχίες:")
                    for item in failures[:5]:
                        message_lines.append(f"- {item}")

                show_message_popup("Εισαγωγή .pst", "\n".join(message_lines))

            Clock.schedule_once(show_results, 0)

        except Exception as exc:
            from kivy.clock import Clock

            # Capture error message now, before the callback is scheduled
            error_msg = str(exc)

            def show_error(_dt):
                try:
                    progress_popup.dismiss()
                except Exception:
                    pass
                show_message_popup("Σφάλμα", f"Αποτυχία εισαγωγής .pst:\n{error_msg}")

            Clock.schedule_once(show_error, 0)

    thread = threading.Thread(target=_do_import, daemon=True)
    thread.start()


def _import_maintenance_from_email_file(app, ui, file_path):
    parse_eml_file = ui.get("parse_eml_file")
    show_message_popup = ui.get("show_message_popup")
    try:
        payload = parse_eml_file(file_path)
    except Exception as exc:
        show_message_popup("Σφάλμα", f"Αποτυχία ανάγνωσης .emλ:\n{str(exc)}")
        return

    app._open_maintenance_from_email_payload(payload)


def _show_import_maintenance_pdf_dialog(app, ui, parent_popup=None):
    ui = _make_ui_dict(ui)
    ask_open_file = ui["ask_open_file"]
    Popup = ui["Popup"]
    BoxLayout = ui["BoxLayout"]
    Label = ui["Label"]
    TextInput = ui["TextInput"]
    FileChooserListView = ui["FileChooserListView"]
    Button = ui["Button"]
    show_message_popup = ui["show_message_popup"]

    allow_fallback = False
    try:
        fp = ask_open_file(
            title="Select .pdf file", filetypes=(("PDF files", "*.pdf"),)
        )
    except ImportError:
        allow_fallback = True
        fp = None
    except Exception:
        return

    if fp:
        try:
            if parent_popup:
                parent_popup.dismiss()
        except Exception:
            pass
        app._import_maintenance_from_pdf_file(fp)
        return

    # User cancelled the native picker; treat as no-op.
    if not allow_fallback:
        return

    popup = Popup(title="Εισαγωγή Συντήρησης από PDF", size_hint=(0.9, 0.9))
    layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    path_label = Label(text="Διαδρομή αρχείου (.pdf):", size_hint_y=0.1)
    layout.add_widget(path_label)

    path_row = BoxLayout(orientation="horizontal", size_hint_y=0.12, spacing=8)
    path_input = TextInput(hint_text="Διαδρομή αρχείου .pdf", multiline=False)

    def _choose_file_native(_instance=None):
        try:
            selected = ask_open_file(
                title="Select .pdf file", filetypes=(("PDF files", "*.pdf"),)
            )
        except ImportError:
            show_message_popup(
                "Σφάλμα",
                "Δεν είναι δυνατή η εμφάνιση εγγενούς διαλόγου αρχείων. Χρησιμοποιήστε τον επιλεγέα της εφαρμογής.",
            )
            return
        except Exception:
            return

        if selected:
            path_input.text = selected

    choose_btn = Button(text="Επιλογή αρχείου...", size_hint_x=None, width=180)
    choose_btn.bind(on_press=_choose_file_native)

    path_row.add_widget(path_input)
    path_row.add_widget(choose_btn)
    layout.add_widget(path_row)

    layout.add_widget(Label(text="Ή επιλέξτε από τη λίστα:", size_hint_y=0.1))
    chooser = FileChooserListView(filters=["*.pdf"], path=os.path.dirname(__file__))
    layout.add_widget(chooser)

    buttons_layout = BoxLayout(size_hint_y=0.12, spacing=10)

    def import_pdf_file():
        file_path = (
            path_input.text.strip()
            if path_input.text.strip()
            else (chooser.selection[0] if chooser.selection else None)
        )

        if not file_path:
            show_message_popup(
                "Σφάλμα", "Παρακαλώ εισάγετε διαδρομή ή επιλέξτε αρχείο!"
            )
            return

        if not os.path.exists(file_path):
            show_message_popup("Σφάλμα", "Το αρχείο δεν βρέθηκε!")
            return

        if not file_path.lower().endswith(".pdf"):
            show_message_popup("Σφάλμα", "Παρακαλώ επιλέξτε αρχείο PDF.")
            return

        popup.dismiss()
        if parent_popup:
            try:
                parent_popup.dismiss()
            except Exception:
                pass
        app._import_maintenance_from_pdf_file(file_path)

    import_btn = Button(text="Εισαγωγή")
    import_btn.bind(on_press=lambda _x: import_pdf_file())
    buttons_layout.add_widget(import_btn)

    cancel_btn = Button(text=S["BUTTONS"]["CANCEL"])
    cancel_btn.bind(on_press=popup.dismiss)
    buttons_layout.add_widget(cancel_btn)

    layout.add_widget(buttons_layout)
    popup.content = layout
    popup.open()


def _import_maintenance_from_pdf_file(app, ui, file_path):
    parse_pdf_file = ui.get("parse_pdf_file")
    show_message_popup = ui.get("show_message_popup")
    try:
        payload = parse_pdf_file(file_path)
    except Exception as exc:
        show_message_popup("Σφάλμα", f"Αποτυχία ανάγνωσης .pdf:\n{str(exc)}")
        return

    app._open_maintenance_from_email_payload(payload)


def _get_previous_maintenance_defaults(app, substation_id: int, date_time_value: str):
    c = app.conn.cursor()
    c.execute(
        """
            SELECT id, maintenance_type, overall_comments, responsible_id
            FROM maintenance
            WHERE substation_id = ? AND date_time < ?
            ORDER BY date_time DESC
            LIMIT 1
            """,
        (substation_id, date_time_value),
    )
    row = c.fetchone()
    if not row:
        return {}

    maintenance_id, maint_type, comments, responsible_id = row

    c.execute(
        "SELECT person_id, role FROM maintenance_people WHERE maintenance_id=?",
        (maintenance_id,),
    )
    people_rows = c.fetchall()
    crew_ids = {pid for pid, role in people_rows if role == "crew"}
    if not responsible_id:
        for pid, role in people_rows:
            if role == "responsible":
                responsible_id = pid
                break

    c.execute(
        "SELECT element_id FROM maintenance_elements WHERE maintenance_id=?",
        (maintenance_id,),
    )
    element_ids = {row[0] for row in c.fetchall()}

    return {
        "maintenance_type": maint_type,
        "overall_comments": comments,
        "responsible_id": responsible_id,
        "crew_ids": crew_ids,
        "element_ids": element_ids,
    }


def _extract_calendar_date(date_time_value: str) -> str:
    text = str(date_time_value or "").strip()
    if not text:
        return ""
    for fmt in (
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
    ):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except Exception:
            continue
    return text[:10] if len(text) >= 10 else ""


def _format_email_comment_date_label(
    received_at: str, fallback_date_time: str = ""
) -> str:
    for candidate in (received_at, fallback_date_time):
        text = str(candidate or "").strip()
        if not text:
            continue
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return f"{dt.day}/{dt.month}/{dt.year}"
        except Exception:
            pass
        date_only = _extract_calendar_date(text)
        if date_only:
            try:
                dt = datetime.strptime(date_only, "%Y-%m-%d")
                return f"{dt.day}/{dt.month}/{dt.year}"
            except Exception:
                continue
    return ""


def _date_diff_days(start_date: str, end_date: str):
    if not start_date or not end_date:
        return None
    try:
        start_dt = datetime.strptime(start_date, "%Y-%m-%d")
        end_dt = datetime.strptime(end_date, "%Y-%m-%d")
    except Exception:
        return None
    return (end_dt.date() - start_dt.date()).days


def _normalize_email_reference_tokens(value) -> set[str]:
    tokens = set()
    values = value if isinstance(value, (list, tuple, set)) else [value]
    for raw_value in values:
        text = str(raw_value or "").strip()
        if not text:
            continue
        angle_tokens = re.findall(r"<[^>]+>", text)
        if angle_tokens:
            tokens.update(
                token.strip().lower() for token in angle_tokens if token.strip()
            )
            continue
        for token in re.split(r"[\s,;]+", text):
            normalized = token.strip().strip("<>").lower()
            if normalized:
                tokens.add(f"<{normalized}>")
    return tokens


def _normalize_email_thread_text(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"^\s*(?:re|fw|fwd)\s*:\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b", " ", text)
    text = re.sub(r"\b\d{4}[./-]\d{1,2}[./-]\d{1,2}\b", " ", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def _extract_email_import_metadata(payload):
    payload = payload or {}
    headers = payload.get("headers") or {}
    received_at = str(payload.get("received_at") or "").strip()
    received_dates = []
    calendar_date = _extract_calendar_date(received_at)
    if calendar_date:
        received_dates.append(calendar_date)
    subject_root = _normalize_email_thread_text(payload.get("subject") or "")
    thread_topic = _normalize_email_thread_text(headers.get("thread_topic") or "")
    metadata = {
        "message_ids": sorted(
            _normalize_email_reference_tokens(
                [headers.get("message_id"), payload.get("message_id")]
            )
        ),
        "reference_ids": sorted(
            _normalize_email_reference_tokens(
                [
                    headers.get("references"),
                    headers.get("in_reply_to"),
                    payload.get("references"),
                    payload.get("in_reply_to"),
                ]
            )
        ),
        "received_at_values": [received_at] if received_at else [],
        "received_dates": received_dates,
        "subject_roots": [subject_root] if subject_root else [],
        "thread_topics": [thread_topic] if thread_topic else [],
    }
    provided_metadata = payload.get("email_import_metadata") or {}
    if isinstance(provided_metadata, dict):
        metadata["message_ids"] = sorted(
            _normalize_email_reference_tokens(
                metadata.get("message_ids")
                + list(provided_metadata.get("message_ids") or [])
            )
        )
        metadata["reference_ids"] = sorted(
            _normalize_email_reference_tokens(
                metadata.get("reference_ids")
                + list(provided_metadata.get("reference_ids") or [])
            )
        )
        metadata["received_at_values"] = sorted(
            {
                str(value or "").strip()
                for value in (metadata.get("received_at_values") or [])
                + list(provided_metadata.get("received_at_values") or [])
                if str(value or "").strip()
            }
        )
        metadata["received_dates"] = sorted(
            {
                str(value or "").strip()
                for value in (metadata.get("received_dates") or [])
                + list(provided_metadata.get("received_dates") or [])
                if str(value or "").strip()
            }
        )
        metadata["subject_roots"] = sorted(
            {
                _normalize_email_thread_text(value)
                for value in (metadata.get("subject_roots") or [])
                + list(provided_metadata.get("subject_roots") or [])
                if _normalize_email_thread_text(value)
            }
        )
        metadata["thread_topics"] = sorted(
            {
                _normalize_email_thread_text(value)
                for value in (metadata.get("thread_topics") or [])
                + list(provided_metadata.get("thread_topics") or [])
                if _normalize_email_thread_text(value)
            }
        )
    return metadata


def _normalize_stored_email_import_metadata(metadata, fallback_date_time=""):
    metadata = metadata if isinstance(metadata, dict) else {}
    normalized = {
        "message_ids": sorted(
            _normalize_email_reference_tokens(metadata.get("message_ids") or [])
        ),
        "reference_ids": sorted(
            _normalize_email_reference_tokens(metadata.get("reference_ids") or [])
        ),
        "received_at_values": sorted(
            {
                str(value or "").strip()
                for value in (metadata.get("received_at_values") or [])
                if str(value or "").strip()
            }
        ),
        "received_dates": sorted(
            {
                str(value or "").strip()
                for value in (metadata.get("received_dates") or [])
                if str(value or "").strip()
            }
        ),
        "subject_roots": sorted(
            {
                _normalize_email_thread_text(value)
                for value in (metadata.get("subject_roots") or [])
                if _normalize_email_thread_text(value)
            }
        ),
        "thread_topics": sorted(
            {
                _normalize_email_thread_text(value)
                for value in (metadata.get("thread_topics") or [])
                if _normalize_email_thread_text(value)
            }
        ),
    }
    fallback_date = _extract_calendar_date(fallback_date_time)
    if fallback_date and fallback_date not in normalized["received_dates"]:
        normalized["received_dates"].append(fallback_date)
    return normalized


def _load_stored_email_import_metadata(raw_data_json, fallback_date_time=""):
    if not raw_data_json:
        return _normalize_stored_email_import_metadata({}, fallback_date_time)
    try:
        payload = json.loads(raw_data_json)
    except Exception:
        payload = {}
    metadata = payload.get("email_import") if isinstance(payload, dict) else {}
    return _normalize_stored_email_import_metadata(metadata, fallback_date_time)


def _get_maintenance_completion_state(raw_data_json, has_pending_tasks_row: bool):
    if has_pending_tasks_row:
        return False
    if not raw_data_json:
        return None
    try:
        payload = json.loads(raw_data_json)
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    workflow = (
        payload.get("workflow") if isinstance(payload.get("workflow"), dict) else {}
    )
    stage_key = str(workflow.get("current_stage") or "").strip().lower()
    if not stage_key:
        return None
    return stage_key == "completed"


def _score_open_maintenance_match(
    incoming_metadata,
    candidate_metadata,
    incoming_date,
    candidate_date,
):
    incoming_message_ids = set(incoming_metadata.get("message_ids") or [])
    incoming_reference_ids = set(incoming_metadata.get("reference_ids") or [])
    candidate_message_ids = set(candidate_metadata.get("message_ids") or [])
    candidate_reference_ids = set(candidate_metadata.get("reference_ids") or [])
    incoming_subjects = set(incoming_metadata.get("subject_roots") or [])
    candidate_subjects = set(candidate_metadata.get("subject_roots") or [])
    incoming_topics = set(incoming_metadata.get("thread_topics") or [])
    candidate_topics = set(candidate_metadata.get("thread_topics") or [])

    same_thread = bool(
        (incoming_message_ids and incoming_message_ids & candidate_reference_ids)
        or (incoming_reference_ids and incoming_reference_ids & candidate_message_ids)
        or (incoming_reference_ids and incoming_reference_ids & candidate_reference_ids)
        or (incoming_subjects and incoming_subjects & candidate_subjects)
        or (incoming_topics and incoming_topics & candidate_topics)
        or (incoming_subjects and incoming_subjects & candidate_topics)
        or (incoming_topics and incoming_topics & candidate_subjects)
    )

    candidate_anchor_date = max(
        candidate_metadata.get("received_dates") or [candidate_date or ""]
    )
    effective_gap = _date_diff_days(
        candidate_anchor_date or candidate_date, incoming_date
    )
    within_ongoing_window = effective_gap is not None and 0 <= effective_gap <= 10

    if same_thread:
        return {
            "score": 100 - min(max(effective_gap or 0, 0), 20),
            "same_thread": True,
            "within_ongoing_window": within_ongoing_window,
            "effective_gap": effective_gap,
        }
    if within_ongoing_window:
        return {
            "score": 50 - max(effective_gap or 0, 0),
            "same_thread": False,
            "within_ongoing_window": True,
            "effective_gap": effective_gap,
        }
    return None


def _resolve_candidate_isolation_request_id(
    app,
    substation_id: int,
    maintenance_date_time: str,
    stored_isolation_request_id=None,
    isolation_matcher=None,
):
    if stored_isolation_request_id:
        return stored_isolation_request_id
    if not callable(isolation_matcher):
        return None
    try:
        return isolation_matcher(app.conn, substation_id, maintenance_date_time)
    except Exception:
        return None


def _find_matching_open_maintenance_candidate(
    app,
    substation_id: int,
    date_time_value: str,
    payload=None,
    incoming_isolation_request_id=None,
    incoming_element_ids=None,
    isolation_matcher=None,
):
    incoming_date = _extract_calendar_date(date_time_value)
    if not substation_id or not incoming_date:
        return None

    incoming_metadata = _extract_email_import_metadata(payload or {})

    c = app.conn.cursor()
    c.execute(
        """
        SELECT
            m.id,
            m.date_time,
            m.data_json,
            t.maintenance_id IS NOT NULL,
            m.isolation_request_id
        FROM maintenance m
        LEFT JOIN maintenance_pending_tasks t ON t.maintenance_id = m.id
        WHERE m.substation_id = ?
        ORDER BY m.date_time DESC, m.id DESC
        """,
        (substation_id,),
    )

    best_reuse_candidate = None
    best_reuse_score = None
    best_prompt_candidate = None
    best_prompt_score = None
    incoming_element_ids_set = {
        int(elem_id) for elem_id in (incoming_element_ids or []) if elem_id is not None
    }

    candidate_element_ids_map = {}

    def _get_candidate_element_ids(maintenance_id):
        if maintenance_id in candidate_element_ids_map:
            return candidate_element_ids_map[maintenance_id]
        c2 = app.conn.cursor()
        c2.execute(
            "SELECT element_id FROM maintenance_elements WHERE maintenance_id=?",
            (maintenance_id,),
        )
        element_ids = {
            int(row[0]) for row in (c2.fetchall() or []) if row and row[0] is not None
        }
        candidate_element_ids_map[maintenance_id] = element_ids
        return element_ids

    for (
        maintenance_id,
        maintenance_date_time,
        raw_data_json,
        has_pending_tasks_row,
        stored_isolation_request_id,
    ) in c.fetchall() or []:
        is_completed = _get_maintenance_completion_state(
            raw_data_json, bool(has_pending_tasks_row)
        )
        if is_completed is True:
            continue
        candidate_date = _extract_calendar_date(maintenance_date_time)
        candidate_metadata = _load_stored_email_import_metadata(
            raw_data_json, maintenance_date_time
        )
        match_info = _score_open_maintenance_match(
            incoming_metadata,
            candidate_metadata,
            incoming_date,
            candidate_date,
        )
        if match_info is None:
            continue

        candidate_isolation_request_id = _resolve_candidate_isolation_request_id(
            app,
            substation_id,
            maintenance_date_time,
            stored_isolation_request_id=stored_isolation_request_id,
            isolation_matcher=isolation_matcher,
        )
        if (
            incoming_isolation_request_id
            and candidate_isolation_request_id
            and candidate_isolation_request_id != incoming_isolation_request_id
        ):
            continue

        adjusted_score = match_info["score"]
        if is_completed is not False:
            adjusted_score -= 5

        candidate_element_ids = _get_candidate_element_ids(maintenance_id)
        overlapping_element_ids = incoming_element_ids_set & candidate_element_ids
        has_disjoint_detected_elements = bool(
            incoming_element_ids_set
            and candidate_element_ids
            and not overlapping_element_ids
        )

        isolation_is_ambiguous = bool(
            incoming_isolation_request_id and not candidate_isolation_request_id
        )

        if overlapping_element_ids:
            adjusted_score += min(len(overlapping_element_ids), 3)

        candidate = {
            "maintenance_id": maintenance_id,
            "maintenance_date_time": maintenance_date_time,
            "candidate_isolation_request_id": candidate_isolation_request_id,
            "incoming_isolation_request_id": incoming_isolation_request_id,
            "same_thread": bool(match_info.get("same_thread")),
            "within_ongoing_window": bool(match_info.get("within_ongoing_window")),
            "effective_gap": match_info.get("effective_gap"),
            "candidate_element_ids": sorted(candidate_element_ids),
            "incoming_element_ids": sorted(incoming_element_ids_set),
            "overlap_element_ids": sorted(overlapping_element_ids),
            "has_disjoint_detected_elements": has_disjoint_detected_elements,
            "isolation_is_ambiguous": isolation_is_ambiguous,
        }

        can_auto_reuse = bool(
            match_info.get("same_thread")
            or (
                incoming_isolation_request_id
                and candidate_isolation_request_id == incoming_isolation_request_id
            )
        )

        # Allow safe automatic reuse for immediate day-to-day continuation
        # imports even when explicit thread headers are missing.
        effective_gap = match_info.get("effective_gap")
        is_next_day_continuation = (
            isinstance(effective_gap, int)
            and 0 <= effective_gap <= 1
            and bool(match_info.get("within_ongoing_window"))
        )
        has_element_alignment = bool(overlapping_element_ids) or (
            not incoming_element_ids_set or not candidate_element_ids
        )
        if (
            not can_auto_reuse
            and is_completed is False
            and is_next_day_continuation
            and has_element_alignment
        ):
            can_auto_reuse = True

        if has_disjoint_detected_elements or isolation_is_ambiguous:
            can_auto_reuse = False

        candidate["decision"] = "reuse" if can_auto_reuse else "prompt"

        if candidate["decision"] == "reuse":
            if best_reuse_score is None or adjusted_score > best_reuse_score:
                best_reuse_score = adjusted_score
                best_reuse_candidate = candidate
            continue

        if best_prompt_score is None or adjusted_score > best_prompt_score:
            best_prompt_score = adjusted_score
            best_prompt_candidate = candidate

    return best_reuse_candidate or best_prompt_candidate


def _show_existing_maintenance_import_choice_popup(
    ui,
    *,
    substation_name: str,
    match_candidate,
    on_link_existing,
    on_create_new,
):
    ui = _make_ui_dict(ui)
    Popup = ui.get("Popup")
    BoxLayout = ui.get("BoxLayout")
    Label = ui.get("Label")
    Button = ui.get("Button")
    if not Popup or not BoxLayout or not Label or not Button:
        return False

    maintenance_date = str(match_candidate.get("maintenance_date_time") or "").strip()
    gap_days = match_candidate.get("effective_gap")
    gap_label = f"Απόσταση: {gap_days} ημέρες." if isinstance(gap_days, int) else ""
    incoming_iso = match_candidate.get("incoming_isolation_request_id")
    candidate_iso = match_candidate.get("candidate_isolation_request_id")
    overlap_count = len(match_candidate.get("overlap_element_ids") or [])
    disjoint_elements = bool(match_candidate.get("has_disjoint_detected_elements"))
    iso_ambiguous = bool(match_candidate.get("isolation_is_ambiguous"))

    context_lines = []
    if incoming_iso or candidate_iso:
        context_lines.append(
            f"Απομόνωση εισαγωγής: #{incoming_iso or '-'} | Απομόνωση υπάρχουσας: #{candidate_iso or '-'}"
        )
    if disjoint_elements:
        context_lines.append(
            "Τα ανιχνευμένα στοιχεία του νέου e-mail δεν ταυτίζονται με τα στοιχεία της υπάρχουσας συντήρησης."
        )
    elif overlap_count:
        context_lines.append(
            f"Κοινά ανιχνευμένα στοιχεία με υπάρχουσα συντήρηση: {overlap_count}."
        )
    if iso_ambiguous:
        context_lines.append(
            "Η νέα συντήρηση έχει απομόνωση, αλλά η υπάρχουσα δεν έχει σαφή αντιστοίχιση απομόνωσης."
        )

    context_text = "\n".join(context_lines)
    if context_text:
        context_text = f"\n\n{context_text}"

    message = (
        "Βρέθηκε πρόσφατη ανοιχτή συντήρηση για τον ίδιο υποσταθμό.\n\n"
        f"Υποσταθμός: {substation_name}\n"
        f"Υπάρχουσα συντήρηση: {maintenance_date or '-'}\n"
        f"{gap_label}"
        f"{context_text}\n\n"
        "Αν πρόκειται για συνέχεια της ίδιας εργασίας, συνδέστε το e-mail στην υπάρχουσα συντήρηση. "
        "Αν πρόκειται για νέα περίπτωση, δημιουργήστε νέα συντήρηση."
    ).strip()

    popup = Popup(title="Επιλογή Συντήρησης", size_hint=(0.78, 0.42))
    layout = BoxLayout(orientation="vertical", padding=12, spacing=10)
    layout.add_widget(Label(text=message))

    buttons = BoxLayout(size_hint_y=None, height=48, spacing=8)
    existing_btn = Button(text="Σύνδεση σε υπάρχουσα")
    new_btn = Button(text="Νέα συντήρηση")
    cancel_btn = Button(text="Ακύρωση")
    buttons.add_widget(existing_btn)
    buttons.add_widget(new_btn)
    buttons.add_widget(cancel_btn)
    layout.add_widget(buttons)
    popup.content = layout

    def _run_and_close(callback):
        def _inner(_instance=None):
            popup.dismiss()
            callback()

        return _inner

    existing_btn.bind(on_press=_run_and_close(on_link_existing))
    new_btn.bind(on_press=_run_and_close(on_create_new))
    cancel_btn.bind(on_press=lambda _instance=None: popup.dismiss())
    popup.open()
    return True


def _find_pdf_existing_maintenance_match(app, substation_id, payload):
    if payload.get("_source_import_type") != "pdf":
        return None

    month_hint = str(payload.get("_maintenance_month_hint") or "").strip()
    refs = payload.get("_maintenance_element_refs") or []
    if not month_hint or not refs:
        return None

    normalized_refs = {
        str(ref).strip().upper().replace(" ", "").replace("-", "").replace("/", "")
        for ref in refs
    }
    if not normalized_refs:
        return None

    c = app.conn.cursor()
    c.execute(
        """
        SELECT DISTINCT m.id
        FROM maintenance m
        JOIN maintenance_elements me ON me.maintenance_id = m.id
        JOIN elements e ON e.id = me.element_id
        WHERE m.substation_id = ?
          AND substr(COALESCE(m.date_time, ''), 1, 7) = ?
        """,
        (substation_id, month_hint),
    )
    maintenance_ids = [int(row[0]) for row in (c.fetchall() or [])]
    matching_ids = set()
    for maintenance_id in maintenance_ids:
        c.execute(
            "SELECT e.name FROM maintenance_elements me JOIN elements e ON e.id = me.element_id WHERE me.maintenance_id=?",
            (maintenance_id,),
        )
        for (element_name,) in c.fetchall() or []:
            digits = "".join(
                ch for ch in re.findall(r"\d+", str(element_name or "")) if ch
            )
            if not digits:
                continue
            if any(digits == ref for ref in normalized_refs) or any(
                digits.endswith(ref) for ref in normalized_refs
            ):
                matching_ids.add(maintenance_id)

    if len(matching_ids) == 1:
        maintenance_id = next(iter(matching_ids))
        c.execute(
            "SELECT date_time FROM maintenance WHERE id=?",
            (maintenance_id,),
        )
        row = c.fetchone()
        return {
            "maintenance_id": maintenance_id,
            "decision": "reuse",
            "date_time": str(row[0] if row else "") or "",
        }
    return None


def open_maintenance_from_email_payload(
    app,
    ui,
    payload,
    forced_substation=None,
    after_save_callback=None,
    after_cancel_callback=None,
):
    # this mirrors the logic previously on SubstationApp but keeps UI/API via app
    subject = payload.get("subject", "")
    body = payload.get("body", "")
    sender_name = payload.get("sender_name", "")
    sender_email = payload.get("sender_email", "")
    received_at = payload.get("received_at", "")
    attachment_paths = payload.get("attachment_paths", []) or []
    allow_matching_with_forced_substation = bool(
        payload.get("_allow_matching_with_forced_substation")
    )
    manual_substation_selection = bool(
        payload.get("_manual_substation_selection")
        or (forced_substation and not allow_matching_with_forced_substation)
    )
    force_new_from_startup_review = bool(
        payload.get("_startup_review_force_new_maintenance")
    )
    force_bypass_matching = bool(payload.get("_force_bypass_matching"))

    try:
        from maintenance_email_importer import (
            _find_elements_in_body,
            _find_people_in_body,
            _match_person_by_sender,
            find_matching_isolation_request_id,
            infer_maintenance_type_from_subject,
            infer_substation_from_email,
        )
    except Exception:
        _find_elements_in_body = None
        _find_people_in_body = None
        _match_person_by_sender = None
        infer_maintenance_type_from_subject = None
        infer_substation_from_email = None
        find_matching_isolation_request_id = None

    c = app.conn.cursor()
    c.execute("SELECT id, name FROM substations ORDER BY name")
    substations = c.fetchall()
    from popups import show_message_popup

    if not substations:
        show_message_popup(S["TITLES"]["ERROR"], S["MESSAGES"]["NO_SUBSTATIONS"])
        return

    date_time_value = ""
    if received_at:
        try:
            dt = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
            date_time_value = dt.strftime("%Y-%m-%d %H:%M")
        except Exception:
            date_time_value = ""
    if not date_time_value:
        date_time_value = datetime.now().strftime("%Y-%m-%d %H:%M")

    substation = None
    if forced_substation:
        for sub_id, sub_name in substations:
            if sub_name == forced_substation:
                substation = (sub_id, sub_name)
                break
    if not substation and callable(infer_substation_from_email):
        inferred = infer_substation_from_email(
            app.conn,
            subject=subject,
            body=body,
            date_time_value=date_time_value,
            received_at=received_at,
        )
        if inferred:
            substation = (inferred["id"], inferred["name"])
    if not substation:
        substation = app._find_substation_in_text(subject, substations)
    if not substation:
        substation = app._find_substation_in_text(body, substations)
    if not substation:
        app._prompt_substation_selection(substations, payload)
        return

    substation_id, substation_name = substation

    target_maintenance_id = payload.get("_target_maintenance_id")
    pdf_existing_match = _find_pdf_existing_maintenance_match(
        app,
        substation_id,
        payload,
    )
    if target_maintenance_id:
        try:
            target_maintenance_id = int(target_maintenance_id)
        except Exception:
            target_maintenance_id = None
    if target_maintenance_id:
        c.execute(
            "SELECT date_time FROM maintenance WHERE id=? AND substation_id=?",
            (target_maintenance_id, substation_id),
        )
        target_row = c.fetchone()
        if target_row:
            pdf_existing_match = {
                "maintenance_id": target_maintenance_id,
                "decision": "reuse",
                "date_time": str(target_row[0] or "") or "",
            }
    if pdf_existing_match:
        open_maintenance_match = pdf_existing_match
    else:
        open_maintenance_match = None

    c.execute("SELECT COUNT(*) FROM elements WHERE substation_id=?", (substation_id,))
    if c.fetchone()[0] == 0:
        app._prompt_add_elements_then_continue(substation_id, substation_name, payload)
        return

    c.execute(
        "SELECT id, name, role FROM people WHERE active=1 ORDER BY COALESCE(surname, name) COLLATE NOCASE"
    )
    people = c.fetchall()
    if not people:
        show_message_popup(
            "Σφάλμα",
            "Δεν υπάρχουν καταχωρημένα άτομα. Παρακαλώ προσθέστε προσωπικό.",
        )
        return

    responsible_id = None
    if callable(_match_person_by_sender):
        person = _match_person_by_sender(app.conn, sender_email, sender_name)
        responsible_id = person["id"] if person else None
    if responsible_id is None:
        responsible_id = app._match_person_by_sender(sender_name, people)

    crew_ids = set()
    if callable(_find_people_in_body):
        crew_ids = _find_people_in_body(
            app.conn,
            body,
            exclude_ids={responsible_id} if responsible_id else set(),
        )
    else:
        crew_ids = app._find_people_in_body(
            body, people, exclude_ids={responsible_id} if responsible_id else set()
        )

    people_name_by_id = {pid: name for pid, name, _role in people}
    log_import_diagnostic(
        "email_ui_people_detected",
        sender_name=sender_name or "",
        subject=subject or "",
        substation_id=substation_id,
        substation_name=substation_name,
        body_length=len(body or ""),
        detected_responsible_id=responsible_id,
        detected_responsible_name=people_name_by_id.get(responsible_id),
        detected_crew_ids=sorted(crew_ids),
        detected_crew_names=[people_name_by_id.get(pid) for pid in sorted(crew_ids)],
    )

    if callable(_find_elements_in_body):
        element_ids = _find_elements_in_body(app.conn, body, substation_id)
    else:
        element_ids = app._find_elements_in_body(body, substation_id)
    incomplete_elements = set(element_ids)

    default_maintenance_type = S.get("MESSAGES", {}).get(
        "MAINT_TYPE_DEFAULT", "Επαναληπτική συντήρηση"
    )
    if callable(infer_maintenance_type_from_subject):
        default_maintenance_type = infer_maintenance_type_from_subject(
            subject, default_maintenance_type
        )

    linked_isolation_request_id = None
    if callable(find_matching_isolation_request_id):
        linked_isolation_request_id = find_matching_isolation_request_id(
            app.conn, substation_id, date_time_value
        )

    prefill = {
        "substation_id": substation_id,
        "substation_name": substation_name,
        "maintenance_type": default_maintenance_type,
        "date_time": date_time_value,
        "overall_comments": body,
        "responsible_id": responsible_id,
        "crew_ids": crew_ids,
        "element_ids": element_ids,
        "incomplete_elements": incomplete_elements,
        "attachment_paths": attachment_paths,
        "linked_isolation_request_id": linked_isolation_request_id,
        "_diag_origin": "email_ui_prefill",
        "_diag_detected_responsible_id": responsible_id,
        "_diag_detected_crew_ids": sorted(crew_ids),
        "_diag_sender_name": sender_name or "",
        "_diag_subject": subject or "",
        "_email_comment_label": _format_email_comment_date_label(
            received_at,
            date_time_value,
        ),
        "_email_comment_preformatted": bool(payload.get("_email_comment_preformatted")),
        "_source_import_type": payload.get("_source_import_type"),
        "_target_maintenance_id": (
            int(target_maintenance_id) if target_maintenance_id else None
        ),
        "_copy_pdf_to_all_maintenance_folders": bool(
            payload.get("_source_import_type") == "pdf" and target_maintenance_id
        ),
        "pending_tasks_text": "Ανοιχτή Συντήρηση",
        "_manual_substation_selection": bool(manual_substation_selection),
        "_force_new_from_email_import": bool(
            manual_substation_selection or force_new_from_startup_review
        ),
    }

    prev = _get_previous_maintenance_defaults(app, substation_id, date_time_value)
    if prev:
        if not prefill["responsible_id"] and prev.get("responsible_id"):
            prefill["responsible_id"] = prev.get("responsible_id")
        # Don't use previous crew - only include explicitly mentioned crew from email body
        # if not prefill["crew_ids"] and prev.get("crew_ids"):
        #     prefill["crew_ids"] = prev.get("crew_ids")
        if not prefill["maintenance_type"] and prev.get("maintenance_type"):
            prefill["maintenance_type"] = prev.get("maintenance_type")
        # Never copy previous maintenance free-text comments into a new
        # email-import maintenance. If the incoming email body is empty,
        # keep comments empty instead of reusing last week's text.

    email_import_metadata = _extract_email_import_metadata(payload)

    if pdf_existing_match is None:
        open_maintenance_match = _find_matching_open_maintenance_candidate(
            app,
            substation_id,
            date_time_value,
            payload=payload,
            incoming_isolation_request_id=linked_isolation_request_id,
            incoming_element_ids=element_ids,
            isolation_matcher=find_matching_isolation_request_id,
        )

    def _open_existing_maintenance(_instance=None):
        existing_prefill = {
            **prefill,
            "email_import_metadata": email_import_metadata,
            "_wizard_stage": "elements",
        }
        app.show_maintenance_menu(
            preselected_substation_name=substation_name,
            parent_popup=None,
            maintenance_id=open_maintenance_match.get("maintenance_id"),
            after_save_callback=after_save_callback,
            after_cancel_callback=after_cancel_callback,
            prefill_data=existing_prefill,
        )

    def _open_new_maintenance(_instance=None):
        if not prefill["responsible_id"]:
            app._prompt_responsible_selection(people, prefill)
            return
        app.show_maintenance_menu(
            preselected_substation_name=substation_name,
            parent_popup=None,
            maintenance_id=None,
            after_save_callback=after_save_callback,
            after_cancel_callback=after_cancel_callback,
            prefill_data={
                **prefill,
                "email_import_metadata": email_import_metadata,
            },
        )

    if force_bypass_matching:
        _open_new_maintenance()
        return

    # Manual/forced substation choice must always start a new maintenance entry.
    # This prevents accidental linking to a previous open maintenance when
    # substation auto-detection failed and the user selected manually.
    if manual_substation_selection or force_new_from_startup_review:
        _open_new_maintenance()
        return

    if open_maintenance_match:
        decision = open_maintenance_match.get("decision")
        if decision == "reuse":
            _open_existing_maintenance()
            return

        prompt_handler = getattr(
            app, "_prompt_existing_maintenance_import_choice", None
        )
        if callable(prompt_handler):
            prompt_handler(
                match_candidate=open_maintenance_match,
                prefill_data={
                    **prefill,
                    "email_import_metadata": email_import_metadata,
                },
                open_existing=_open_existing_maintenance,
                open_new=_open_new_maintenance,
            )
            return

        popup_shown = _show_existing_maintenance_import_choice_popup(
            ui,
            substation_name=substation_name,
            match_candidate=open_maintenance_match,
            on_link_existing=_open_existing_maintenance,
            on_create_new=_open_new_maintenance,
        )
        if popup_shown:
            return

        # In manual/forced substation flows, never silently fall back to linking
        # last week's maintenance if the choice popup cannot be shown.
        if manual_substation_selection:
            _open_new_maintenance()
            return

        _open_existing_maintenance()
        return

    _open_new_maintenance()
