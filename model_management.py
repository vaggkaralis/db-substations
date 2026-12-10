"""
Model Management UI Functions for Element Models
"""

import json
import os
import shutil
import unicodedata
import webbrowser
from datetime import date
from functools import lru_cache

from breaker_model_utils import infer_breaker_model_values
from popups import ask_open_file, show_message_popup
from strings_proxy import STRINGS as S
from ui.shared import IconOnlyButton

# Canonical breaker element names
ELEM_BREAKER_YT = S.get("MESSAGES", {}).get("ELEMENT_BREAKER_YT", "Διακόπτης ΥΤ")
ELEM_BREAKER_MT = S.get("MESSAGES", {}).get("ELEMENT_BREAKER_MT", "Διακόπτης ΜΤ")

TRANSFORMER_CATEGORY_TOKEN = "150/20"
MOTOR_DRIVE_CATEGORY = "Motor Drive"
ALL_BREAKERS_TOKEN = "__ALL_BREAKERS__"

TRANSFORMER_MODEL_FIELD_DEFS = [
    {
        "key": "connection_group",
        "label_key": "MODEL_CONNECTION_GROUP_LABEL",
        "hint_key": "MODEL_CONNECTION_GROUP_HINT",
        "default_label": "Ομάδα Συνδεσμολογίας:",
        "default_hint": "π.χ. Dyn1",
        "numeric": False,
    },
    {
        "key": "rated_voltage_hv_lv",
        "label_key": "MODEL_RATED_VOLTAGE_HV_LV_LABEL",
        "hint_key": "MODEL_RATED_VOLTAGE_HV_LV_HINT",
        "default_label": "Ονομ. Τάση ΥΤ/ΜΤ:",
        "default_hint": "π.χ. 150/20 kV",
        "numeric": False,
    },
    {
        "key": "mounting",
        "label_key": "MODEL_MOUNTING_LABEL",
        "hint_key": "MODEL_MOUNTING_HINT",
        "default_label": "Τρόπος Εγκατάστασης:",
        "default_hint": "π.χ. Outdoor",
        "numeric": False,
    },
    {
        "key": "specification",
        "label_key": "MODEL_SPECIFICATION_LABEL",
        "hint_key": "MODEL_SPECIFICATION_HINT",
        "default_label": "Προδιαγραφή:",
        "default_hint": "π.χ. IEC 60076",
        "numeric": False,
    },
    {
        "key": "bil_hv_lv_kv",
        "label_key": "MODEL_BIL_HV_LV_KV_LABEL",
        "hint_key": "MODEL_BIL_HV_LV_KV_HINT",
        "default_label": "BIL ΥΤ/ΜΤ (kV):",
        "default_hint": "π.χ. 750/150",
        "numeric": False,
    },
    {
        "key": "total_weight_kg",
        "label_key": "MODEL_TOTAL_WEIGHT_KG_LABEL",
        "hint_key": "MODEL_TOTAL_WEIGHT_KG_HINT",
        "default_label": "Συνολικό Βάρος (kg):",
        "default_hint": "π.χ. 69800",
        "numeric": True,
    },
    {
        "key": "oil_weight_kg",
        "label_key": "MODEL_OIL_WEIGHT_KG_LABEL",
        "hint_key": "MODEL_OIL_WEIGHT_KG_HINT",
        "default_label": "Βάρος Ελαίου (kg):",
        "default_hint": "π.χ. 25990",
        "numeric": True,
    },
]


def _safe_int(value):
    try:
        return int(str(value).strip())
    except Exception:
        return None


def _dismiss_popup_and_close_child(app_instance, popup, close_child_window=True):
    delegated_helper = getattr(
        app_instance, "_dismiss_popup_and_maybe_close_child_window", None
    )
    if callable(delegated_helper):
        try:
            delegated_helper(popup, close_child_window=close_child_window)
            return
        except Exception:
            pass

    try:
        from kivy.clock import Clock

        Clock.schedule_once(lambda *_: popup.dismiss(), 0)
    except Exception:
        try:
            popup.dismiss()
        except Exception:
            pass

    # When model management is opened as a dedicated child app window,
    # closing its main popup should close that child window too.
    if close_child_window and getattr(app_instance, "_launch_screen_name", None):
        try:
            app_instance._allow_exit_without_sync_prompt = True
        except Exception:
            pass
        try:
            from kivy.clock import Clock

            Clock.schedule_once(lambda *_: app_instance.stop(), 0)
        except Exception:
            try:
                app_instance.stop()
            except Exception:
                pass


def _count_active_model_usage(cursor, model_id):
    """Return how many active elements/subelements use this model."""
    cursor.execute(
        """
        SELECT COUNT(*)
        FROM elements
        WHERE element_model_id = ?
          AND COALESCE(TRIM(operating_status), '') NOT IN ('Ανενεργή', 'Απόσυρση')
        """,
        (model_id,),
    )
    return cursor.fetchone()[0] or 0


def _canonical_transformer_filter_label():
    return "Μετασχηματιστής 150/20KV"


def _is_transformer_filter_value(value):
    text = str(value or "").strip().casefold()
    return any(
        token in text
        for token in (
            TRANSFORMER_CATEGORY_TOKEN.casefold(),
            "transform",
            "transofr",
            "μετασχη",
        )
    )


def _normalize_element_type_filter_value(value):
    text = str(value or "").strip()
    if _is_transformer_filter_value(text):
        return _canonical_transformer_filter_label()
    return text


def _normalize_breaker_category_value(value):
    text = unicodedata.normalize("NFKD", str(value or "")).casefold()
    text = "".join(ch for ch in text if ch.isalnum())
    return text


def _is_sf6_breaker_category(value):
    normalized = _normalize_breaker_category_value(value)
    return normalized.startswith("sf6") or normalized == "hexafluoride"


def _is_oil_breaker_category(value):
    normalized = _normalize_breaker_category_value(value)
    return normalized in {
        "ελαίου",
        "ελαιου",
        "πτωχουελαίου",
        "πτωχουελαιου",
        "πτωχούελαίου",
        "πτωχούελαιου",
        "oil",
        "lowoil",
        "minimumoil",
    }


def _match_breaker_category_option(raw_value, options):
    if not raw_value:
        return ""
    normalized_raw = _normalize_breaker_category_value(raw_value)
    if not normalized_raw:
        return ""
    for option in list(options or []):
        if _normalize_breaker_category_value(option) == normalized_raw:
            return option
    return ""


def _get_breaker_category_options_for_selection(app_instance, selected_element_type):
    def _fallback_breaker_categories_for_type(element_type):
        if element_type == ELEM_BREAKER_MT:
            return list(
                getattr(
                    app_instance,
                    "BREAKER_CATEGORIES_MV",
                    [
                        "SF6",
                        "Πτωχού Ελαίου",
                        "Ελαίου",
                        "Κενού",
                    ],
                )
            )
        if element_type == ELEM_BREAKER_YT:
            return list(
                getattr(
                    app_instance,
                    "BREAKER_CATEGORIES_HV",
                    [
                        "SF6",
                        "Ελαίου",
                    ],
                )
            )
        return list(
            getattr(
                app_instance,
                "BREAKER_CATEGORIES_ALL",
                [
                    "SF6",
                    "Πτωχού Ελαίου",
                    "Ελαίου",
                    "Κενού",
                ],
            )
        )

    normalized_type = _normalize_element_type_filter_value(selected_element_type)
    getter = getattr(app_instance, "_get_breaker_categories_for_element_type", None)
    if normalized_type == S["MESSAGES"].get("ALL_BREAKERS_OPTION", "Όλοι οι Διακόπτες"):
        values = []
        for group in (
            list(getattr(app_instance, "BREAKER_CATEGORIES_ALL", [])),
            list(_fallback_breaker_categories_for_type(ELEM_BREAKER_MT)),
            list(_fallback_breaker_categories_for_type(ELEM_BREAKER_YT)),
        ):
            for item in group:
                if item and item not in values:
                    values.append(item)
        return values
    if normalized_type == ELEM_BREAKER_MT:
        if callable(getter):
            return list(getter(ELEM_BREAKER_MT))
        return _fallback_breaker_categories_for_type(ELEM_BREAKER_MT)
    if normalized_type == ELEM_BREAKER_YT:
        if callable(getter):
            return list(getter(ELEM_BREAKER_YT))
        return _fallback_breaker_categories_for_type(ELEM_BREAKER_YT)
    return _fallback_breaker_categories_for_type(ELEM_BREAKER_MT)


def _is_breaker_element_category(value):
    raw_text = str(value or "").strip()
    if raw_text in {ELEM_BREAKER_MT, ELEM_BREAKER_YT}:
        return True

    norm = _normalized_token_text(raw_text)
    if not norm:
        return False

    has_breaker_token = (
        "διακοπτ" in norm
        or "breaker" in norm
        or "circuit breaker" in norm
        or "cb" == norm
    )
    has_mv_hv_token = (
        "μτ" in norm
        or "υτ" in norm
        or "mv" in norm
        or "hv" in norm
        or "medium voltage" in norm
        or "high voltage" in norm
    )
    return has_breaker_token and has_mv_hv_token


def _filter_models_by_section_selection(
    all_models_subset,
    selected_category,
    selected_breaker_category,
    all_option,
):
    section_models = list(all_models_subset or [])
    if selected_category and selected_category != all_option:
        section_models = [m for m in section_models if m[1] == selected_category]

    if (
        selected_breaker_category
        and selected_breaker_category != all_option
        and _is_breaker_element_category(selected_category)
    ):
        normalized_breaker = _normalize_breaker_category_value(
            selected_breaker_category
        )
        section_models = [
            m
            for m in section_models
            if _normalize_breaker_category_value(m[6]) == normalized_breaker
        ]
    return section_models
    return section_models


def _get_breaker_role_options():
    return [
        S["MESSAGES"].get("ALL_OPTION", "(Όλα)"),
        S["MESSAGES"].get("BREAKER_LABEL_CENTRAL", "Κεντρικός"),
        S["MESSAGES"].get("BREAKER_LABEL_LINE", "Γραμμής"),
        S["MESSAGES"].get("BREAKER_LABEL_INTERCON", "Διασυνδετικός"),
        S["MESSAGES"].get("BREAKER_LABEL_CAPACITOR", "Διακόπτης Πυκνωτών"),
    ]


def _build_distance_filter_values(max_distance_km):
    all_label = S["MESSAGES"].get("ALL_OPTION", "(Όλα)")
    values = [all_label]
    try:
        max_distance_km = float(max_distance_km or 0)
    except Exception:
        max_distance_km = 0.0
    if max_distance_km <= 0:
        return values
    step_max = int(((max_distance_km + 49.999) // 50) * 50)
    for limit in range(50, step_max + 1, 50):
        values.append(f"{limit} km")
    return values


def _parse_distance_filter_value(value):
    text = str(value or "").strip()
    if not text or text == S["MESSAGES"].get("ALL_OPTION", "(Όλα)"):
        return None
    digits = "".join(ch for ch in text if ch.isdigit())
    return int(digits) if digits else None


def _element_type_filter_options(app_instance, conn):
    c = conn.cursor()
    c.execute(
        "SELECT DISTINCT element_type FROM elements WHERE TRIM(COALESCE(element_type, '')) != '' ORDER BY element_type"
    )
    available = [
        _normalize_element_type_filter_value(row[0])
        for row in (c.fetchall() or [])
        if row and row[0]
    ]
    ordered = [S["MESSAGES"].get("ALL_OPTION", "(Όλα)")]
    ordered.append(S["MESSAGES"].get("ALL_BREAKERS_OPTION", "Όλοι οι Διακόπτες"))
    for element_type in [
        _normalize_element_type_filter_value(value)
        for value in getattr(app_instance, "ELEMENT_TYPES", [])
    ]:
        if element_type in available and element_type not in ordered:
            ordered.append(element_type)
    for element_type in available:
        if element_type not in ordered:
            ordered.append(element_type)
    return ordered


def _breaker_role_match_sql(selected_role, elem_breaker_mt, elem_breaker_yt):
    if not selected_role or selected_role == S["MESSAGES"].get("ALL_OPTION", "(Όλα)"):
        return "", []

    if selected_role == S["MESSAGES"].get("BREAKER_LABEL_CENTRAL", "Κεντρικός"):
        return (
            " AND ((e.element_type = ?) OR (e.element_type = ? AND COALESCE(e.is_main_switch, 0) = 1))",
            [elem_breaker_yt, elem_breaker_mt],
        )
    if selected_role == S["MESSAGES"].get("BREAKER_LABEL_INTERCON", "Διασυνδετικός"):
        return (
            " AND e.element_type = ? AND COALESCE(e.is_main_switch, 0) = 2",
            [elem_breaker_mt],
        )
    if selected_role == S["MESSAGES"].get(
        "BREAKER_LABEL_CAPACITOR", "Διακόπτης Πυκνωτών"
    ):
        return (
            " AND e.element_type = ? AND COALESCE(e.is_main_switch, 0) = 3",
            [elem_breaker_mt],
        )
    return (
        " AND e.element_type = ? AND COALESCE(e.is_main_switch, 0) = 0",
        [elem_breaker_mt],
    )


def search_elements(
    app_instance,
    *,
    name_query=None,
    substation_id=None,
    element_type_filter=None,
    breaker_category_filter=None,
    breaker_role_filter=None,
    year_relation=None,
    reference_year=None,
    distance_relation=None,
    distance_limit_km=None,
    sort_direction="distance_desc",
    include_inactive=False,
):
    c = app_instance.conn.cursor()
    c.execute("PRAGMA table_info(substations)")
    substation_columns = {row[1] for row in (c.fetchall() or [])}
    distance_expr = (
        "s.base_distance_km" if "base_distance_km" in substation_columns else "NULL"
    )

    sql = f"""
        SELECT
            e.id,
            e.element_type,
            e.name,
            e.serial_number,
            e.maintenance_date,
            e.manufacturer,
            e.installation_space,
            e.operating_status,
            e.maintenance_cycle,
            e.breaker_category,
            e.manufacture_year,
            s.name AS substation_name,
            s.id AS substation_id,
            {distance_expr} AS base_distance_km,
            COALESCE(e.is_main_switch, 0) AS is_main_switch
        FROM elements e
        JOIN substations s ON e.substation_id = s.id
        WHERE 1=1
    """
    params = []

    all_option = S["MESSAGES"].get("ALL_OPTION", "(Όλα)")
    all_breakers_label = S["MESSAGES"].get("ALL_BREAKERS_OPTION", "Όλοι οι Διακόπτες")
    name_query = str(name_query or "").strip()
    if name_query:
        sql += " AND LOWER(COALESCE(e.name, '')) LIKE LOWER(?)"
        params.append(f"%{name_query}%")
    if substation_id is not None:
        try:
            substation_id = int(substation_id)
        except (TypeError, ValueError):
            substation_id = None
    if substation_id is not None:
        sql += " AND e.substation_id = ?"
        params.append(substation_id)
    if not include_inactive:
        sql += " AND COALESCE(TRIM(e.operating_status), '') NOT IN ('Ανενεργή', 'Απόσυρση')"
    if element_type_filter and element_type_filter != all_option:
        normalized_type_filter = _normalize_element_type_filter_value(
            element_type_filter
        )
        if normalized_type_filter == all_breakers_label:
            sql += " AND e.element_type IN (?, ?)"
            params.extend([ELEM_BREAKER_MT, ELEM_BREAKER_YT])
        elif _is_transformer_filter_value(normalized_type_filter):
            sql += (
                " AND (e.element_type = ? OR e.element_type LIKE ? OR "
                "LOWER(COALESCE(e.element_type, '')) LIKE ? OR "
                "LOWER(COALESCE(e.element_type, '')) LIKE ? )"
            )
            params.extend(
                [
                    _canonical_transformer_filter_label(),
                    "%150/20%",
                    "%transform%",
                    "%transofr%",
                ]
            )
        else:
            sql += " AND e.element_type = ?"
            params.append(normalized_type_filter)

    if breaker_category_filter and breaker_category_filter != all_option:
        sql += " AND TRIM(COALESCE(e.breaker_category, '')) = ?"
        params.append(str(breaker_category_filter).strip())

    role_sql, role_params = _breaker_role_match_sql(
        breaker_role_filter,
        ELEM_BREAKER_MT,
        ELEM_BREAKER_YT,
    )
    sql += role_sql
    params.extend(role_params)

    year_value = _safe_int(reference_year)
    if year_relation and year_relation != all_option and year_value is not None:
        year_expr = "CASE WHEN TRIM(COALESCE(e.manufacture_year, '')) GLOB '[0-9][0-9][0-9][0-9]' THEN CAST(TRIM(e.manufacture_year) AS INTEGER) END"
        if year_relation == S["MESSAGES"].get(
            "OLDER_THAN_YEAR_LABEL", "Παλαιότερα από"
        ):
            sql += f" AND {year_expr} IS NOT NULL AND {year_expr} < ?"
        else:
            sql += f" AND {year_expr} IS NOT NULL AND {year_expr} >= ?"
        params.append(year_value)

    if distance_limit_km is not None:
        sql += " AND s.base_distance_km IS NOT NULL"
        if distance_relation == S["MESSAGES"].get(
            "DISTANCE_GREATER_THAN_LABEL", "Μεγαλύτερη από"
        ):
            sql += " AND s.base_distance_km >= ?"
        else:
            sql += " AND s.base_distance_km <= ?"
        params.append(float(distance_limit_km))

    if sort_direction == "distance_asc":
        sql += " ORDER BY CASE WHEN s.base_distance_km IS NULL THEN 1 ELSE 0 END, s.base_distance_km ASC, s.name ASC, e.name ASC"
    elif sort_direction == "substation_asc":
        sql += " ORDER BY s.name ASC, e.name ASC"
    else:
        sql += " ORDER BY CASE WHEN s.base_distance_km IS NULL THEN 1 ELSE 0 END, s.base_distance_km DESC, s.name ASC, e.name ASC"

    c.execute(sql, params)
    return c.fetchall() or []


def _age_bucket_labels():
    return ["0-10", "11-20", "21-30", "31+"]


def _age_bucket_for_year(manufacture_year, current_year=None):
    year_value = _safe_int(manufacture_year)
    if year_value is None:
        return None
    current_year = current_year or date.today().year
    age = max(0, int(current_year) - year_value)
    if age <= 10:
        return "0-10"
    if age <= 20:
        return "11-20"
    if age <= 30:
        return "21-30"
    return "31+"


def _increment_count(target, key, amount=1):
    if not key:
        return
    target[key] = int(target.get(key, 0) or 0) + amount


def _normalize_manufacturer_key(value):
    text = unicodedata.normalize("NFKD", str(value or "")).strip().casefold()
    text = "".join(ch for ch in text if ch.isalnum())
    return text


def _normalize_manufacturer_registry_key(value):
    text = _normalize_manufacturer_key(value)
    # Handle common Greek/Latin lookalikes so visually identical names collapse.
    confusable_map = str.maketrans(
        {
            "α": "a",
            "β": "b",
            "γ": "g",
            "δ": "d",
            "ε": "e",
            "η": "h",
            "ι": "i",
            "κ": "k",
            "μ": "m",
            "ν": "n",
            "ο": "o",
            "ρ": "p",
            "τ": "t",
            "υ": "y",
            "χ": "x",
            "ω": "w",
        }
    )
    return text.translate(confusable_map)


def _manufacturer_logo_basename(manufacturer):
    aliases = {
        "siemens": "siemens",
        "abb": "abb",
        "schneider": "schneider",
        "schneiderelectric": "schneider",
        "ge": "ge",
        "generalelectric": "ge",
        "hitachi": "hitachi",
        "hitachienergy": "hitachi",
        "alstom": "alstom",
        "areva": "areva",
        "mitsubishi": "mitsubishi",
        "eaton": "eaton",
    }
    normalized = _normalize_manufacturer_registry_key(manufacturer)
    if not normalized:
        return ""
    return aliases.get(normalized, normalized)


def _canonical_manufacturer_display(manufacturer):
    text = " ".join(str(manufacturer or "").split())
    if not text:
        return ""
    key = _manufacturer_logo_basename(text)
    display_aliases = {
        "abb": "ABB",
        "siemens": "SIEMENS",
        "schneider": "Schneider",
        "ge": "GE",
        "hitachi": "Hitachi",
        "alstom": "Alstom",
        "areva": "Areva",
        "mitsubishi": "Mitsubishi",
        "eaton": "Eaton",
    }
    return display_aliases.get(key, text)


def _deduplicate_manufacturer_list(manufacturers):
    grouped = {}
    for raw_name in list(manufacturers or []):
        candidate = " ".join(str(raw_name or "").split())
        if not candidate:
            continue
        key = _manufacturer_logo_basename(
            candidate
        ) or _normalize_manufacturer_registry_key(candidate)
        if not key:
            continue
        canonical = _canonical_manufacturer_display(candidate)
        existing = grouped.get(key)
        if not existing:
            grouped[key] = canonical
            continue
        # Prefer shorter and upper-case stable forms (e.g. ABB over Abb).
        existing_score = (len(existing), 0 if existing == existing.upper() else 1)
        candidate_score = (len(canonical), 0 if canonical == canonical.upper() else 1)
        if candidate_score < existing_score:
            grouped[key] = canonical
    return sorted(grouped.values(), key=lambda item: item.casefold())


@lru_cache(maxsize=256)
def _resolve_builtin_manufacturer_logo_path(manufacturer):
    base_name = _manufacturer_logo_basename(manufacturer)
    if not base_name:
        return ""

    base_dir = os.path.dirname(__file__)
    search_dirs = [
        os.path.join(base_dir, "res", "manufacturer_logos"),
        os.path.join(base_dir, "res", "icons", "manufacturer_logos"),
        os.path.join(base_dir, "res", "logos"),
        os.path.join(base_dir, "res", "icons"),
    ]
    exts = (".png", ".jpg", ".jpeg", ".webp")

    for folder in search_dirs:
        for ext in exts:
            candidate = os.path.join(folder, f"{base_name}{ext}")
            if os.path.isfile(candidate):
                return candidate
    return ""


def _get_custom_manufacturer_logo_dir(app_instance=None):
    app_data_dir = ""
    try:
        app_data_dir = str(getattr(app_instance, "user_data_dir", "") or "").strip()
    except Exception:
        app_data_dir = ""

    if not app_data_dir:
        try:
            from config_manager import APP_DATA_DIR as _APP_DATA_DIR

            app_data_dir = str(_APP_DATA_DIR or "").strip()
        except Exception:
            app_data_dir = ""

    if not app_data_dir:
        app_data_dir = os.path.join(os.path.dirname(__file__), "user_data")

    return os.path.join(app_data_dir, "manufacturer_logos")


def _resolve_manufacturer_logo_path(manufacturer, app_instance=None):
    base_name = _manufacturer_logo_basename(manufacturer)
    if not base_name:
        return ""

    custom_dir = _get_custom_manufacturer_logo_dir(app_instance)
    return _resolve_custom_manufacturer_logo_path(
        base_name, custom_dir
    ) or _resolve_builtin_manufacturer_logo_path(manufacturer)


@lru_cache(maxsize=512)
def _resolve_custom_manufacturer_logo_path(base_name, custom_dir):
    if not base_name or not custom_dir:
        return ""
    exts = (".png", ".jpg", ".jpeg", ".webp")
    for ext in exts:
        custom_candidate = os.path.join(custom_dir, f"{base_name}{ext}")
        if os.path.isfile(custom_candidate):
            return custom_candidate
    return ""


def _manufacturer_initials(manufacturer):
    words = [part for part in str(manufacturer or "").replace("/", " ").split() if part]
    if not words:
        return "?"
    if len(words) == 1:
        cleaned = "".join(ch for ch in words[0] if ch.isalnum())
        return (cleaned[:3] or "?").upper()
    return (words[0][:1] + words[1][:1]).upper()


def _manufacturer_fallback_style(manufacturer):
    style_map = {
        "abb": {"label": "ABB", "bg": (0.85, 0.08, 0.10, 1), "fg": (1, 1, 1, 1)},
        "siemens": {
            "label": "SIE",
            "bg": (0.00, 0.60, 0.62, 1),
            "fg": (1, 1, 1, 1),
        },
        "ge": {"label": "GE", "bg": (0.00, 0.37, 0.67, 1), "fg": (1, 1, 1, 1)},
        "schneider": {
            "label": "SE",
            "bg": (0.00, 0.62, 0.38, 1),
            "fg": (1, 1, 1, 1),
        },
        "hitachi": {
            "label": "HT",
            "bg": (0.60, 0.00, 0.10, 1),
            "fg": (1, 1, 1, 1),
        },
        "alstom": {
            "label": "ALS",
            "bg": (0.09, 0.32, 0.72, 1),
            "fg": (1, 1, 1, 1),
        },
        "areva": {
            "label": "ARV",
            "bg": (0.97, 0.48, 0.07, 1),
            "fg": (1, 1, 1, 1),
        },
        "mitsubishi": {
            "label": "MHI",
            "bg": (0.83, 0.09, 0.16, 1),
            "fg": (1, 1, 1, 1),
        },
        "eaton": {
            "label": "EAT",
            "bg": (0.00, 0.28, 0.62, 1),
            "fg": (1, 1, 1, 1),
        },
    }
    key = _manufacturer_logo_basename(manufacturer)
    if key in style_map:
        return style_map[key]

    fallback_label = _manufacturer_initials(manufacturer)
    base_colors = [
        (0.16, 0.48, 0.72, 1),
        (0.87, 0.44, 0.20, 1),
        (0.28, 0.65, 0.33, 1),
        (0.70, 0.24, 0.30, 1),
        (0.55, 0.43, 0.75, 1),
        (0.36, 0.52, 0.58, 1),
    ]
    norm = _normalize_manufacturer_key(manufacturer)
    color = (
        base_colors[sum(ord(ch) for ch in norm) % len(base_colors)]
        if norm
        else base_colors[0]
    )
    return {"label": fallback_label, "bg": color, "fg": (1, 1, 1, 1)}


def _build_manufacturer_logo_widget(manufacturer, size=(34, 20), app_instance=None):
    from kivy.graphics import Color, Line, RoundedRectangle
    from kivy.uix.image import Image
    from kivy.uix.label import Label

    logo_path = _resolve_manufacturer_logo_path(manufacturer, app_instance)
    if logo_path:
        image = Image(source=logo_path, size_hint=(None, None), size=size)
        if hasattr(image, "fit_mode"):
            image.fit_mode = "contain"
        return image

    style = _manufacturer_fallback_style(manufacturer)
    badge = Label(
        text=f"[b]{style['label']}[/b]",
        markup=True,
        size_hint=(None, None),
        size=size,
        halign="center",
        valign="middle",
        color=style["fg"],
        font_size="11sp",
    )
    badge.bind(size=lambda inst, val: setattr(inst, "text_size", val))
    badge_pos = getattr(badge, "pos", (0, 0))
    badge_size = getattr(badge, "size", size)

    with badge.canvas.before:
        badge._bg_color = Color(*style["bg"])
        badge._bg_rect = RoundedRectangle(pos=badge_pos, size=badge_size, radius=[4])
        badge._border_color = Color(1, 1, 1, 0.55)
        badge._border = Line(rounded_rectangle=(0, 0, 0, 0, 4), width=1.0)

    def _sync_badge_bg(*_args):
        current_pos = getattr(badge, "pos", (0, 0))
        current_size = getattr(badge, "size", size)
        badge._bg_rect.pos = current_pos
        badge._bg_rect.size = current_size
        badge._border.rounded_rectangle = (*current_pos, *current_size, 4)

    badge.bind(pos=_sync_badge_bg, size=_sync_badge_bg)
    _sync_badge_bg()
    return badge


def _build_color_tag(text, bg_rgba, *, fg_rgba=(1, 1, 1, 1), size=(54, 22)):
    from kivy.graphics import Color, RoundedRectangle
    from kivy.uix.label import Label

    label = Label(
        text=f"[b]{text}[/b]",
        markup=True,
        size_hint=(None, None),
        size=size,
        halign="center",
        valign="middle",
        color=fg_rgba,
        font_size="12sp",
    )
    label_pos = getattr(label, "pos", (0, 0))
    label_size = getattr(label, "size", size)

    with label.canvas.before:
        label._tag_bg = Color(*bg_rgba)
        label._tag_rect = RoundedRectangle(pos=label_pos, size=label_size, radius=[6])

    def _sync(_instance, _value):
        current_pos = getattr(label, "pos", (0, 0))
        current_size = getattr(label, "size", size)
        label._tag_rect.pos = current_pos
        label._tag_rect.size = current_size
        label.text_size = current_size

    label.bind(pos=_sync, size=_sync)
    return label


def _normalized_token_text(value):
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.strip().lower()


def _element_type_tag_for_category(category):
    raw_text = str(category or "").strip()
    norm = _normalized_token_text(raw_text)
    if raw_text == ELEM_BREAKER_YT:
        return ("HVCB", (0.13, 0.34, 0.79, 1))
    if raw_text == ELEM_BREAKER_MT:
        return ("MVCB", (0.00, 0.60, 0.50, 1))
    if raw_text == MOTOR_DRIVE_CATEGORY or ("motor" in norm and "drive" in norm):
        return ("MD", (0.56, 0.34, 0.78, 1))
    if "μετασχ" in norm:
        return ("PT", (0.73, 0.40, 0.11, 1))
    if "πυκνω" in norm:
        return ("CAP", (0.58, 0.36, 0.76, 1))
    compact = "".join(ch for ch in raw_text if ch.isalnum())
    return ((compact[:3] or "GEN").upper(), (0.40, 0.43, 0.49, 1))


def _breaker_type_tag(breaker_category):
    norm = _normalized_token_text(breaker_category)
    if not norm:
        return ("N/A", (0.44, 0.44, 0.44, 1))
    compact = "".join(ch for ch in norm if ch.isalnum())
    if compact.startswith("sf6") or compact == "hexafluoride":
        return ("SF6", (0.00, 0.49, 0.86, 1))
    if "κεν" in norm or "vac" in norm:
        return ("VAC", (0.17, 0.62, 0.24, 1))
    if ("πτωχ" in norm and "ελαι" in norm) or "pooroil" in compact:
        return ("POIL", (0.78, 0.29, 0.14, 1))
    if "ελαι" in norm or "oil" in norm:
        return ("OIL", (0.85, 0.44, 0.10, 1))
    if "air" in norm or "αερ" in norm:
        return ("AIR", (0.37, 0.44, 0.53, 1))
    label = "".join(ch for ch in str(breaker_category or "").upper() if ch.isalnum())
    return ((label[:5] or "BRK"), (0.32, 0.49, 0.67, 1))


def _subelement_type_tag(subelement_type):
    text = str(subelement_type or "").strip()
    if not text:
        return ("SUB", (0.42, 0.42, 0.42, 1))
    norm = _normalized_token_text(text)
    if "motor" in norm and "drive" in norm:
        return ("MD", (0.56, 0.34, 0.78, 1))
    words = [part for part in text.replace("-", " ").replace("_", " ").split() if part]
    if len(words) >= 2:
        label = f"{words[0][:1]}{words[1][:1]}".upper()
    else:
        compact = "".join(ch for ch in text if ch.isalnum())
        label = (compact[:3] or "SUB").upper()
    palette = [
        (0.52, 0.35, 0.72, 1),
        (0.20, 0.53, 0.72, 1),
        (0.70, 0.39, 0.22, 1),
        (0.30, 0.58, 0.36, 1),
    ]
    seed = sum(ord(ch) for ch in text.casefold()) if text else 0
    return (label, palette[seed % len(palette)])


def _installation_location_tag(installation_space):
    norm = _normalized_token_text(installation_space)
    if not norm:
        return ("N/A", (0.45, 0.45, 0.45, 1))
    compact = "".join(ch for ch in norm if ch.isalnum())

    indoor_tokens = (
        "indoor",
        "indoors",
        "inside",
        "indoorequipment",
        "internal",
        "κλειστ",
        "εσωτερ",
        "εντος",
        "εντοσ",
    )
    outdoor_tokens = (
        "outdoor",
        "outdoors",
        "outdor",
        "outdoorequipment",
        "outside",
        "external",
        "exterior",
        "υπαιθρ",
        "εξωτερ",
        "ανοιχτ",
        "εκτος",
        "εκτοσ",
    )

    if any(token in norm or token in compact for token in indoor_tokens):
        return ("IN", (0.27, 0.44, 0.79, 1))
    if any(token in norm or token in compact for token in outdoor_tokens):
        return ("OUT", (0.16, 0.58, 0.36, 1))
    return ("N/A", (0.45, 0.45, 0.45, 1))


def _build_model_context_tags(
    category,
    breaker_category=None,
    *,
    installation_space=None,
    manufacturer=None,
    app_instance=None,
):
    from kivy.uix.boxlayout import BoxLayout

    tags_box = BoxLayout(size_hint_x=0.30, spacing=4)
    if manufacturer is not None:
        tags_box.add_widget(
            _build_manufacturer_logo_widget(
                manufacturer,
                size=(32, 20),
                app_instance=app_instance,
            )
        )
    elem_label, elem_bg = _element_type_tag_for_category(category)
    tags_box.add_widget(_build_color_tag(elem_label, elem_bg, size=(52, 22)))

    if category in (ELEM_BREAKER_MT, ELEM_BREAKER_YT):
        breaker_label, breaker_bg = _breaker_type_tag(breaker_category)
        tags_box.add_widget(_build_color_tag(breaker_label, breaker_bg, size=(52, 22)))

    location_label, location_bg = _installation_location_tag(installation_space)
    tags_box.add_widget(_build_color_tag(location_label, location_bg, size=(52, 22)))
    return tags_box


def _build_subelement_context_tags(
    subelement_type,
    *,
    installation_space=None,
    manufacturer=None,
    app_instance=None,
):
    from kivy.uix.boxlayout import BoxLayout

    tags_box = BoxLayout(size_hint_x=0.28, spacing=4)
    if manufacturer is not None:
        tags_box.add_widget(
            _build_manufacturer_logo_widget(
                manufacturer,
                size=(32, 20),
                app_instance=app_instance,
            )
        )
    sub_label, sub_bg = _subelement_type_tag(subelement_type)
    tags_box.add_widget(_build_color_tag(sub_label, sub_bg, size=(56, 22)))
    location_label, location_bg = _installation_location_tag(installation_space)
    tags_box.add_widget(_build_color_tag(location_label, location_bg, size=(52, 22)))
    return tags_box


def _copy_custom_manufacturer_logo(app_instance, manufacturer, source_path):
    source = str(source_path or "").strip()
    if not source or not os.path.isfile(source):
        raise ValueError("Το αρχείο λογοτύπου δεν βρέθηκε.")

    base_name = _manufacturer_logo_basename(manufacturer)
    if not base_name:
        raise ValueError("Επιλέξτε έγκυρο κατασκευαστή.")

    ext = os.path.splitext(source)[1].lower()
    if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise ValueError("Υποστηρίζονται μόνο PNG, JPG, JPEG, WEBP.")

    target_dir = _get_custom_manufacturer_logo_dir(app_instance)
    os.makedirs(target_dir, exist_ok=True)
    for old_ext in (".png", ".jpg", ".jpeg", ".webp"):
        old_path = os.path.join(target_dir, f"{base_name}{old_ext}")
        if os.path.isfile(old_path):
            try:
                os.remove(old_path)
            except Exception:
                pass

    target_path = os.path.join(target_dir, f"{base_name}{ext}")
    shutil.copy2(source, target_path)
    return target_path


def _remove_custom_manufacturer_logo(app_instance, manufacturer):
    base_name = _manufacturer_logo_basename(manufacturer)
    if not base_name:
        return False
    target_dir = _get_custom_manufacturer_logo_dir(app_instance)
    removed = False
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        candidate = os.path.join(target_dir, f"{base_name}{ext}")
        if os.path.isfile(candidate):
            try:
                os.remove(candidate)
                removed = True
            except Exception:
                pass
    return removed


def _sorted_count_items(counts):
    return sorted(
        [(label, value) for label, value in (counts or {}).items() if value],
        key=lambda item: (-item[1], str(item[0]).casefold()),
    )


def _filtered_elements_for_statistics(
    app_instance,
    *,
    include_inactive=False,
    distance_relation=None,
    distance_limit_km=None,
    element_scope=None,
):
    c = app_instance.conn.cursor()
    sql = """
        SELECT
            e.id,
            e.element_type,
            e.breaker_category,
            e.manufacture_year,
            e.operating_status,
            s.base_distance_km,
            e.parent_element_id,
            e.element_model_id,
            em.model_name,
            COALESCE(em.manufacturer, e.manufacturer, '-') AS model_manufacturer,
            COALESCE(em.element_category, e.element_type) AS model_category
        FROM elements e
        JOIN substations s ON e.substation_id = s.id
        LEFT JOIN element_models em ON e.element_model_id = em.id
        WHERE 1=1
    """
    params = []
    all_option = S["MESSAGES"].get("ALL_OPTION", "(Όλα)")
    all_breakers_label = S["MESSAGES"].get("ALL_BREAKERS_OPTION", "Όλοι οι Διακόπτες")

    if not include_inactive:
        sql += " AND COALESCE(TRIM(e.operating_status), '') NOT IN ('Ανενεργή', 'Απόσυρση')"

    normalized_scope = _normalize_element_type_filter_value(element_scope)
    if normalized_scope and normalized_scope != all_option:
        if normalized_scope == all_breakers_label:
            sql += " AND e.element_type IN (?, ?)"
            params.extend([ELEM_BREAKER_MT, ELEM_BREAKER_YT])
        elif _is_transformer_filter_value(normalized_scope):
            sql += (
                " AND (e.element_type = ? OR e.element_type LIKE ? OR "
                "LOWER(COALESCE(e.element_type, '')) LIKE ? OR "
                "LOWER(COALESCE(e.element_type, '')) LIKE ? )"
            )
            params.extend(
                [
                    _canonical_transformer_filter_label(),
                    "%150/20%",
                    "%transform%",
                    "%transofr%",
                ]
            )
        else:
            sql += " AND e.element_type = ?"
            params.append(normalized_scope)

    if distance_limit_km is not None:
        sql += " AND s.base_distance_km IS NOT NULL"
        if distance_relation == S["MESSAGES"].get(
            "DISTANCE_GREATER_THAN_LABEL", "Μεγαλύτερη από"
        ):
            sql += " AND s.base_distance_km >= ?"
        else:
            sql += " AND s.base_distance_km <= ?"
        params.append(float(distance_limit_km))

    sql += " ORDER BY e.element_type ASC, e.name ASC"
    c.execute(sql, params)
    return c.fetchall() or []


def get_model_management_statistics(
    app_instance,
    *,
    include_inactive=False,
    distance_relation=None,
    distance_limit_km=None,
    element_scope=None,
    top_n_models=None,
):
    rows = _filtered_elements_for_statistics(
        app_instance,
        include_inactive=include_inactive,
        distance_relation=distance_relation,
        distance_limit_km=distance_limit_km,
        element_scope=element_scope,
    )

    hv_breaker_types = {}
    mv_breaker_types = {}
    transformer_ages = {label: 0 for label in _age_bucket_labels()}
    hv_breaker_ages = {label: 0 for label in _age_bucket_labels()}
    mv_breaker_ages = {label: 0 for label in _age_bucket_labels()}
    manufacturer_elements_by_category = {}
    model_usage_by_category = {}
    elements_by_category = {}
    pending_motor_drive_rows = []
    active_transformer_ids = set()

    for (
        _elem_id,
        element_type,
        breaker_category,
        manufacture_year,
        _operating_status,
        _base_distance_km,
        parent_element_id,
        element_model_id,
        model_name,
        model_manufacturer,
        model_category,
    ) in rows:
        if element_type == ELEM_BREAKER_YT:
            _increment_count(
                hv_breaker_types,
                breaker_category or S["MESSAGES"].get("OTHER_LABEL", "Άλλο"),
            )
            age_bucket = _age_bucket_for_year(manufacture_year)
            if age_bucket:
                hv_breaker_ages[age_bucket] += 1
        elif element_type == ELEM_BREAKER_MT:
            _increment_count(
                mv_breaker_types,
                breaker_category or S["MESSAGES"].get("OTHER_LABEL", "Άλλο"),
            )
            age_bucket = _age_bucket_for_year(manufacture_year)
            if age_bucket:
                mv_breaker_ages[age_bucket] += 1

        if _is_transformer_filter_value(element_type):
            elem_id_int = _safe_int(_elem_id)
            if elem_id_int is not None:
                active_transformer_ids.add(elem_id_int)
            age_bucket = _age_bucket_for_year(manufacture_year)
            if age_bucket:
                transformer_ages[age_bucket] += 1

        category_key = _normalize_element_type_filter_value(
            model_category or element_type
        )
        if category_key == MOTOR_DRIVE_CATEGORY:
            pending_motor_drive_rows.append(
                {
                    "element_id": _safe_int(_elem_id),
                    "parent_element_id": _safe_int(parent_element_id),
                    "model_name": model_name,
                    "manufacturer": model_manufacturer,
                }
            )
            continue

        _increment_count(elements_by_category, category_key)

        category_manufacturers = manufacturer_elements_by_category.setdefault(
            category_key, {}
        )
        canonical_manufacturer = (
            _canonical_manufacturer_display(model_manufacturer or "-") or "-"
        )
        _increment_count(category_manufacturers, canonical_manufacturer)

        if model_name:
            category_usage = model_usage_by_category.setdefault(category_key, {})
            _increment_count(category_usage, model_name)

    if pending_motor_drive_rows:
        seen_parents = set()
        category_key = MOTOR_DRIVE_CATEGORY
        category_manufacturers = manufacturer_elements_by_category.setdefault(
            category_key, {}
        )
        category_usage = model_usage_by_category.setdefault(category_key, {})

        for row in pending_motor_drive_rows:
            parent_id = row.get("parent_element_id")
            if parent_id is None:
                # Keep stats aligned with transformer fleet: ignore unlinked MD rows.
                continue
            if parent_id not in active_transformer_ids:
                continue
            if parent_id in seen_parents:
                continue
            seen_parents.add(parent_id)

            _increment_count(elements_by_category, category_key)
            canonical_manufacturer = (
                _canonical_manufacturer_display(row.get("manufacturer") or "-") or "-"
            )
            _increment_count(category_manufacturers, canonical_manufacturer)
            if row.get("model_name"):
                _increment_count(category_usage, row["model_name"])

    most_used_models = {}
    for category, counts in model_usage_by_category.items():
        sorted_items = _sorted_count_items(counts)
        if not sorted_items:
            continue
        if top_n_models is None:
            most_used_models[category] = sorted_items
        else:
            most_used_models[category] = sorted_items[: max(1, int(top_n_models))]

    return {
        "rows_count": len(rows),
        "pies": {
            "types_hv_breakers": _sorted_count_items(hv_breaker_types),
            "types_mv_breakers": _sorted_count_items(mv_breaker_types),
            "age_transformers": _sorted_count_items(transformer_ages),
            "age_hv_breakers": _sorted_count_items(hv_breaker_ages),
            "age_mv_breakers": _sorted_count_items(mv_breaker_ages),
        },
        "bars": {
            "manufacturer_count_models": {
                category: _sorted_count_items(counts)
                for category, counts in manufacturer_elements_by_category.items()
                if _sorted_count_items(counts)
            },
            "most_used_models_per_category": most_used_models,
        },
        "totals": {
            "elements_by_category": elements_by_category,
        },
    }


def show_model_statistics_popup(app_instance, parent_popup=None):
    from kivy.graphics import Color, Ellipse, Line, Rectangle
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.checkbox import CheckBox
    from kivy.uix.gridlayout import GridLayout
    from kivy.uix.label import Label
    from kivy.uix.popup import Popup
    from kivy.uix.scrollview import ScrollView
    from kivy.uix.spinner import Spinner
    from kivy.uix.widget import Widget

    popup = Popup(
        title=S["MESSAGES"].get("MODEL_STATS_TITLE", "Στατιστικά Στοιχείων"),
        size_hint=(0.97, 0.94),
    )
    main_layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    c = app_instance.conn.cursor()
    c.execute("SELECT MAX(base_distance_km) FROM substations")
    max_distance = (c.fetchone() or [None])[0]
    all_option = S["MESSAGES"].get("ALL_OPTION", "(Όλα)")

    filter_row = GridLayout(cols=2, spacing=8, size_hint_y=None)
    filter_row.bind(minimum_height=filter_row.setter("height"))
    filter_row.add_widget(
        Label(
            text=S["MESSAGES"].get("FILTER_TYPE_LABEL", "Τύπος Στοιχείου:"),
            size_hint_y=None,
            height=30,
        )
    )
    scope_spinner = Spinner(
        text=all_option,
        values=_element_type_filter_options(app_instance, app_instance.conn),
        size_hint_y=None,
        height=36,
    )
    filter_row.add_widget(scope_spinner)

    filter_row.add_widget(
        Label(
            text=S["MESSAGES"].get("DISTANCE_FILTER_LABEL", "Απόσταση από βάση:"),
            size_hint_y=None,
            height=30,
        )
    )
    distance_box = BoxLayout(size_hint_y=None, height=36, spacing=6)
    distance_relation_spinner = Spinner(
        text=all_option,
        values=[
            all_option,
            S["MESSAGES"].get("DISTANCE_SMALLER_THAN_LABEL", "Μικρότερη από"),
            S["MESSAGES"].get("DISTANCE_GREATER_THAN_LABEL", "Μεγαλύτερη από"),
        ],
        size_hint_x=0.48,
    )
    distance_spinner = Spinner(
        text=all_option,
        values=_build_distance_filter_values(max_distance),
        size_hint_x=0.52,
    )
    distance_box.add_widget(distance_relation_spinner)
    distance_box.add_widget(distance_spinner)
    filter_row.add_widget(distance_box)

    filter_row.add_widget(
        Label(
            text=S["MESSAGES"].get("SHOW_INACTIVE_ELEMENTS", "Εμφάνιση ανενεργών"),
            size_hint_y=None,
            height=30,
        )
    )
    inactive_box = BoxLayout(size_hint_y=None, height=36, spacing=6)
    include_inactive_checkbox = CheckBox(
        active=False, size_hint=(None, None), size=(28, 28)
    )
    inactive_box.add_widget(include_inactive_checkbox)
    inactive_box.add_widget(
        Label(
            text=S["MESSAGES"].get(
                "INACTIVE_RESULTS_NOTE", "Προβολή και ανενεργών στοιχείων"
            ),
            halign="left",
            valign="middle",
        )
    )
    filter_row.add_widget(inactive_box)

    main_layout.add_widget(filter_row)

    header_row = BoxLayout(size_hint_y=None, height=42, spacing=8)
    summary_label = Label(text="", size_hint_x=0.7, halign="left", valign="middle")
    summary_label.bind(size=lambda inst, val: setattr(inst, "text_size", val))
    apply_btn = Button(
        text=S["MESSAGES"].get("APPLY_FILTERS_BUTTON", "Εφαρμογή"), size_hint_x=0.15
    )
    reset_btn = Button(text=S["BUTTONS"].get("CLEAR", "Καθαρισμός"), size_hint_x=0.15)
    header_row.add_widget(summary_label)
    header_row.add_widget(apply_btn)
    header_row.add_widget(reset_btn)
    main_layout.add_widget(header_row)

    scroll = ScrollView(bar_width=10, scroll_type=["bars", "content"])
    charts_grid = GridLayout(cols=1, spacing=10, size_hint_y=None, padding=5)
    charts_grid.bind(minimum_height=charts_grid.setter("height"))
    scroll.add_widget(charts_grid)
    main_layout.add_widget(scroll)

    palette = [
        (0.16, 0.48, 0.72, 1),
        (0.87, 0.44, 0.20, 1),
        (0.28, 0.65, 0.33, 1),
        (0.70, 0.24, 0.30, 1),
        (0.55, 0.43, 0.75, 1),
        (0.86, 0.72, 0.20, 1),
    ]

    def _color_box(color_rgba, height=16, width=16):
        widget = Widget(size_hint=(None, None), size=(width, height))

        def _redraw(*_args):
            widget.canvas.clear()
            with widget.canvas:
                Color(*color_rgba)
                Rectangle(pos=widget.pos, size=widget.size)

        widget.bind(pos=_redraw, size=_redraw)
        _redraw()
        return widget

    def _make_pie_chart_section(title, items):
        if not items:
            return None
        section_total = sum(value for _label, value in items)
        container = BoxLayout(
            orientation="vertical", size_hint_y=None, spacing=6, padding=4
        )
        container.bind(minimum_height=container.setter("height"))
        container.add_widget(
            Label(
                text=f"[b]{title} (#{section_total})[/b]",
                markup=True,
                size_hint_y=None,
                height=28,
                halign="left",
                valign="middle",
            )
        )

        legend = GridLayout(
            cols=2,
            spacing=(6, 4),
            size_hint=(None, None),
            padding=(0, 0, 0, 4),
        )
        legend.bind(minimum_width=legend.setter("width"))
        legend.bind(minimum_height=legend.setter("height"))
        legend.pos_hint = {"center_x": 0.5}
        container.add_widget(legend)

        body = BoxLayout(size_hint_y=None, height=260, spacing=10)
        chart_widget = Widget(size_hint_x=1.0)

        total = sum(value for _label, value in items) or 1

        def _format_percentage(value):
            percentage = (float(value) / float(total)) * 100.0
            if abs(percentage - round(percentage)) < 0.0001:
                return f"{round(percentage)}%"
            return f"{percentage:.1f}%"

        def _draw_chart(*_args):
            import math

            from kivy.core.text import Label as CoreLabel

            def _prepare_text_block(lines):
                textures = []
                max_width = 0.0
                total_height = 0.0
                spacing = 2.0

                for text_line, font_size in lines:
                    core = CoreLabel(
                        text=str(text_line),
                        font_size=font_size,
                        color=(0.05, 0.05, 0.05, 1),
                    )
                    core.refresh()
                    texture = core.texture
                    if texture is None:
                        continue
                    width, height = texture.size
                    textures.append((texture, width, height))
                    max_width = max(max_width, width)
                    total_height += height

                if not textures:
                    return None

                total_height += spacing * max(0, len(textures) - 1)
                return {
                    "textures": textures,
                    "width": max_width,
                    "height": total_height,
                    "spacing": spacing,
                }

            def _clamp(value, minimum, maximum):
                return max(minimum, min(maximum, value))

            def _draw_label_block(x_pos, y_pos, prepared_block, align="left"):
                if not prepared_block:
                    return None

                max_width = prepared_block["width"]
                total_height = prepared_block["height"]
                bg_pos = (
                    x_pos - 4.0 if align == "left" else x_pos - max_width - 4.0,
                    y_pos - total_height / 2.0 - 3.0,
                )
                bg_size = (max_width + 8.0, total_height + 6.0)

                Color(1, 1, 1, 0.9)
                Rectangle(pos=bg_pos, size=bg_size)

                current_y = y_pos + total_height / 2.0
                for texture, width, height in prepared_block["textures"]:
                    current_y -= height
                    Color(0.05, 0.05, 0.05, 1)
                    if align == "left":
                        text_x = x_pos
                    else:
                        text_x = x_pos - width
                    Rectangle(
                        texture=texture,
                        pos=(text_x, current_y),
                        size=(width, height),
                    )
                    current_y -= prepared_block["spacing"]

                return (bg_pos[0], bg_pos[1], bg_size[0], bg_size[1])

            chart_widget.canvas.clear()
            with chart_widget.canvas:
                size = max(20.0, min(chart_widget.width, chart_widget.height) - 20.0)
                radius = size / 2.0
                center_x = chart_widget.x + chart_widget.width / 2.0
                center_y = chart_widget.y + chart_widget.height / 2.0
                start = 0.0
                label_candidates = []
                max_label_width = 0.0
                for index, (label, value) in enumerate(items):
                    angle = 360.0 * (float(value) / float(total))
                    slice_color = palette[index % len(palette)]
                    Color(*slice_color)
                    Ellipse(
                        pos=(center_x - radius, center_y - radius),
                        size=(size, size),
                        angle_start=start,
                        angle_end=start + angle,
                    )

                    share = float(value) / float(total)
                    percentage_text = _format_percentage(value)
                    prepared_block = _prepare_text_block(
                        [(label, 10), (f"{value} ({percentage_text})", 11)]
                    )
                    if prepared_block and share > 0.0:
                        max_label_width = max(
                            max_label_width, prepared_block["width"] + 8.0
                        )
                        mid_angle = start + angle / 2.0
                        # Kivy/Ellipse pie slices use a clockwise visual angle
                        # with 0 degrees at the top of the widget.  Use the
                        # same coordinate convention for the callout anchors;
                        # otherwise labels can be assigned to a side opposite
                        # the actual slice.
                        visual_angle = math.radians(mid_angle)
                        anchor_radius = radius * 0.95
                        anchor_x = center_x + math.sin(visual_angle) * anchor_radius
                        anchor_y = center_y + math.cos(visual_angle) * anchor_radius
                        direction = 1.0 if anchor_x >= center_x else -1.0
                        label_width = prepared_block["width"] + 8.0
                        label_height = prepared_block["height"] + 6.0
                        label_candidates.append(
                            {
                                "direction": direction,
                                "anchor": (anchor_x, anchor_y),
                                "label_width": label_width,
                                "label_height": label_height,
                                "desired_y": anchor_y,
                                "block": prepared_block,
                                "color": slice_color,
                            }
                        )
                    start += angle

                label_top = chart_widget.y + 10.0
                label_bottom = chart_widget.y + chart_widget.height - 10.0
                side_groups = {1.0: [], -1.0: []}
                for candidate in label_candidates:
                    side_groups[candidate["direction"]].append(candidate)

                for direction, candidates in side_groups.items():
                    if not candidates:
                        continue

                    candidates.sort(key=lambda entry: entry["desired_y"])
                    gap = 8.0
                    label_positions = []
                    for candidate in candidates:
                        half_height = candidate["label_height"] / 2.0
                        y_pos = _clamp(
                            candidate["desired_y"],
                            label_top + half_height,
                            label_bottom - half_height,
                        )
                        label_positions.append([candidate, y_pos])

                    for idx in range(1, len(label_positions)):
                        prev_candidate, prev_y = label_positions[idx - 1]
                        candidate, y_pos = label_positions[idx]
                        min_y = (
                            prev_y
                            + prev_candidate["label_height"] / 2.0
                            + candidate["label_height"] / 2.0
                            + gap
                        )
                        if y_pos < min_y:
                            label_positions[idx][1] = min_y

                    if label_positions:
                        last_candidate, last_y = label_positions[-1]
                        max_last_y = label_bottom - last_candidate["label_height"] / 2.0
                        if last_y > max_last_y:
                            label_positions[-1][1] = max_last_y

                    for idx in range(len(label_positions) - 2, -1, -1):
                        candidate, y_pos = label_positions[idx]
                        next_candidate, next_y = label_positions[idx + 1]
                        max_y = (
                            next_y
                            - next_candidate["label_height"] / 2.0
                            - candidate["label_height"] / 2.0
                            - gap
                        )
                        if y_pos > max_y:
                            label_positions[idx][1] = max_y

                    for idx in range(len(label_positions)):
                        candidate, y_pos = label_positions[idx]
                        half_height = candidate["label_height"] / 2.0
                        label_positions[idx][1] = _clamp(
                            y_pos,
                            label_top + half_height,
                            label_bottom - half_height,
                        )

                    side_gap = 48.0
                    safe_pad = 8.0
                    preferred = center_x + direction * (radius + side_gap)
                    if direction > 0:
                        label_x = _clamp(
                            preferred,
                            chart_widget.x + safe_pad,
                            chart_widget.x
                            + chart_widget.width
                            - safe_pad
                            - max_label_width,
                        )
                    else:
                        label_x = _clamp(
                            preferred,
                            chart_widget.x + safe_pad + max_label_width,
                            chart_widget.x + chart_widget.width - safe_pad,
                        )

                    elbow_x = center_x + direction * (radius + 14.0)

                    for candidate, y_pos in label_positions:
                        anchor_x, anchor_y = candidate["anchor"]
                        label_edge_x = label_x - 4.0 if direction > 0 else label_x + 4.0
                        min_tail = 22.0
                        if direction > 0:
                            line_mid_x = min(elbow_x, label_edge_x - min_tail)
                        else:
                            line_mid_x = max(elbow_x, label_edge_x + min_tail)
                        line_color = candidate["color"]
                        Color(
                            line_color[0] * 0.75,
                            line_color[1] * 0.75,
                            line_color[2] * 0.75,
                            1,
                        )
                        Line(
                            points=[
                                anchor_x,
                                anchor_y,
                                line_mid_x,
                                y_pos,
                                label_edge_x,
                                y_pos,
                            ],
                            width=1.0,
                        )
                        _draw_label_block(
                            label_x,
                            y_pos,
                            candidate["block"],
                            align="left" if direction > 0 else "right",
                        )
                Color(0.1, 0.1, 0.1, 1)
                Line(circle=(center_x, center_y, radius), width=1.2)

        chart_widget.bind(pos=_draw_chart, size=_draw_chart)
        _draw_chart()

        for index, (label, value) in enumerate(items):
            legend.add_widget(_color_box(palette[index % len(palette)]))
            legend.add_widget(
                Label(
                    text=f"{label}: {value} ({_format_percentage(value)})",
                    size_hint_x=None,
                    width=240,
                    halign="left",
                    valign="middle",
                    text_size=(240, None),
                )
            )

        body.add_widget(chart_widget)
        container.add_widget(body)
        return container

    def _make_bar_chart_section(
        title, items, *, show_manufacturer_logo=False, title_total=None
    ):
        if not items:
            return None
        section_total = int(
            title_total
            if title_total is not None
            else sum(value for _label, value in items)
        )
        container = BoxLayout(
            orientation="vertical", size_hint_y=None, spacing=6, padding=4
        )
        container.bind(minimum_height=container.setter("height"))
        container.add_widget(
            Label(
                text=f"[b]{title} (#{section_total})[/b]",
                markup=True,
                size_hint_y=None,
                height=28,
                halign="left",
                valign="middle",
            )
        )

        max_value = max(value for _label, value in items) or 1
        for index, (label, value) in enumerate(items):
            row = BoxLayout(size_hint_y=None, height=26, spacing=6)
            left_box = BoxLayout(size_hint_x=0.35, spacing=3)
            if show_manufacturer_logo:
                left_box.add_widget(
                    _build_manufacturer_logo_widget(
                        label,
                        size=(34, 20),
                        app_instance=app_instance,
                    )
                )
                left_box.add_widget(
                    Label(
                        text=label,
                        size_hint_x=1,
                        halign="left",
                        valign="middle",
                    )
                )
            else:
                left_box.add_widget(
                    Label(text=label, size_hint_x=1, halign="left", valign="middle")
                )
            row.add_widget(left_box)
            bar_widget = Widget(size_hint_x=0.55)

            def _draw_bar(
                widget=bar_widget, item_value=value, color=palette[index % len(palette)]
            ):
                def _redraw(*_args):
                    widget.canvas.clear()
                    with widget.canvas:
                        Color(0.90, 0.90, 0.90, 1)
                        Rectangle(pos=widget.pos, size=widget.size)
                        Color(*color)
                        width = widget.width * (float(item_value) / float(max_value))
                        Rectangle(pos=widget.pos, size=(width, widget.height))

                widget.bind(pos=_redraw, size=_redraw)
                _redraw()

            _draw_bar()
            row.add_widget(bar_widget)
            row.add_widget(
                Label(
                    text=str(value), size_hint_x=0.10, halign="right", valign="middle"
                )
            )
            container.add_widget(row)
        return container

    def _render_statistics(stats_payload=None):
        charts_grid.clear_widgets()
        stats_payload = stats_payload or {"rows_count": 0, "pies": {}, "bars": {}}
        summary_label.text = (
            f"Στοιχεία στο σύνολο: {stats_payload.get('rows_count', 0)}"
        )

        pie_titles = [
            ("types_hv_breakers", "Τύποι Διακοπτών ΥΤ"),
            ("types_mv_breakers", "Τύποι Διακοπτών ΜΤ"),
            ("age_transformers", "Ηλικία Μετασχηματιστών"),
            ("age_hv_breakers", "Ηλικία Διακοπτών ΥΤ"),
            ("age_mv_breakers", "Ηλικία Διακοπτών ΜΤ"),
        ]
        for key, title in pie_titles:
            section = _make_pie_chart_section(
                title, (stats_payload.get("pies") or {}).get(key) or []
            )
            if section is not None:
                charts_grid.add_widget(section)

        category_totals = (stats_payload.get("totals") or {}).get(
            "elements_by_category"
        ) or {}
        for category, items in (
            (stats_payload.get("bars") or {}).get("manufacturer_count_models") or {}
        ).items():
            manufacturer_section = _make_bar_chart_section(
                f"Κατασκευαστές Στοιχείων - {category}",
                items,
                show_manufacturer_logo=True,
                title_total=category_totals.get(category),
            )
            if manufacturer_section is not None:
                charts_grid.add_widget(manufacturer_section)

        for category, items in (
            (stats_payload.get("bars") or {}).get("most_used_models_per_category") or {}
        ).items():
            section = _make_bar_chart_section(
                f"Πιο χρησιμοποιημένα μοντέλα - {category}",
                items,
                title_total=category_totals.get(category),
            )
            if section is not None:
                charts_grid.add_widget(section)

        if not charts_grid.children:
            charts_grid.add_widget(
                Label(
                    text=S["MESSAGES"].get(
                        "NO_STATS_RESULTS",
                        "Δεν υπάρχουν δεδομένα για τα επιλεγμένα φίλτρα.",
                    ),
                    size_hint_y=None,
                    height=40,
                )
            )

    def _apply_filters(*_args):
        distance_limit = _parse_distance_filter_value(distance_spinner.text)
        if distance_relation_spinner.text != all_option and distance_limit is None:
            show_message_popup(
                S["TITLES"].get("ERROR", "Σφάλμα"),
                S["MESSAGES"].get(
                    "DISTANCE_FILTER_REQUIRED", "Επιλέξτε όριο απόστασης."
                ),
            )
            return

        stats_payload = get_model_management_statistics(
            app_instance,
            include_inactive=bool(include_inactive_checkbox.active),
            distance_relation=distance_relation_spinner.text,
            distance_limit_km=distance_limit,
            element_scope=scope_spinner.text,
        )
        _render_statistics(stats_payload)

    def _reset_filters(*_args):
        scope_spinner.text = all_option
        distance_relation_spinner.text = all_option
        distance_spinner.text = all_option
        include_inactive_checkbox.active = False
        _apply_filters()

    apply_btn.bind(on_press=_apply_filters)
    reset_btn.bind(on_press=_reset_filters)

    close_btn = Button(
        text=S["BUTTONS"].get("CLOSE", "Κλείσιμο"), size_hint_y=None, height=42
    )
    close_btn.bind(on_press=popup.dismiss)
    main_layout.add_widget(close_btn)

    popup.content = main_layout
    _apply_filters()
    popup.open()


def _get_saved_element_search_filters(app_instance, parent_popup=None):
    candidates = []

    if parent_popup is not None:
        saved_filters = getattr(parent_popup, "_dbs_element_search_filters", {})
        if isinstance(saved_filters, dict):
            candidates.append(saved_filters)

    if app_instance is not None:
        saved_filters = getattr(app_instance, "_dbs_element_search_filters", {})
        if isinstance(saved_filters, dict):
            candidates.append(saved_filters)

    for candidate in candidates:
        if candidate:
            return dict(candidate)
    return {}


def _store_saved_element_search_filters(app_instance, parent_popup, filters):
    saved_filters = dict(filters or {})
    if app_instance is not None:
        app_instance._dbs_element_search_filters = saved_filters
    if parent_popup is not None:
        parent_popup._dbs_element_search_filters = saved_filters


def _get_saved_model_management_filters(app_instance, parent_popup=None):
    candidates = []

    if parent_popup is not None:
        saved_filters = getattr(parent_popup, "_dbs_model_management_filters", {})
        if isinstance(saved_filters, dict):
            candidates.append(saved_filters)

    if app_instance is not None:
        saved_filters = getattr(app_instance, "_dbs_model_management_filters", {})
        if isinstance(saved_filters, dict):
            candidates.append(saved_filters)

    for candidate in candidates:
        if candidate:
            return dict(candidate)
    return {}


def _store_saved_model_management_filters(app_instance, parent_popup, filters):
    saved_filters = dict(filters or {})
    if app_instance is not None:
        app_instance._dbs_model_management_filters = saved_filters
    if parent_popup is not None:
        parent_popup._dbs_model_management_filters = saved_filters


def show_element_search_popup(app_instance, parent_popup=None):
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.gridlayout import GridLayout
    from kivy.uix.label import Label
    from kivy.uix.popup import Popup
    from kivy.uix.scrollview import ScrollView
    from kivy.uix.spinner import Spinner
    from kivy.uix.textinput import TextInput
    from kivy.uix.checkbox import CheckBox

    popup = Popup(
        title=S["MESSAGES"].get("ELEMENT_SEARCH_TITLE", "Αναζήτηση Στοιχείων"),
        size_hint=(0.96, 0.92),
    )
    main_layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    c = app_instance.conn.cursor()
    c.execute("SELECT MAX(base_distance_km) FROM substations")
    max_distance = (c.fetchone() or [None])[0]
    all_option = S["MESSAGES"].get("ALL_OPTION", "(Όλα)")
    all_breakers_label = S["MESSAGES"].get("ALL_BREAKERS_OPTION", "Όλοι οι Διακόπτες")

    filter_grid = GridLayout(cols=2, spacing=8, size_hint_y=None, padding=4)
    filter_grid.bind(minimum_height=filter_grid.setter("height"))

    filter_grid.add_widget(
        Label(
            text=S["MESSAGES"].get("ELEMENT_NAME_FILTER_LABEL", "Όνομα Στοιχείου:"),
            size_hint_y=None,
            height=32,
        )
    )
    name_input = TextInput(
        hint_text=S["MESSAGES"].get("ELEMENT_NAME_FILTER_HINT", "Πληκτρολογήστε όνομα"),
        multiline=False,
        size_hint_y=None,
        height=36,
    )
    filter_grid.add_widget(name_input)

    filter_grid.add_widget(
        Label(
            text=S["MESSAGES"].get("FILTER_SUBSTATION", "Υποσταθμός:"),
            size_hint_y=None,
            height=32,
        )
    )
    substation_box = BoxLayout(size_hint_y=None, height=36, spacing=6)
    selected_substation = {
        "id": None,
        "name": all_option,
    }
    selected_substation_label = Label(
        text=all_option,
        size_hint_x=0.72,
        halign="left",
        valign="middle",
    )
    selected_substation_label.bind(
        size=lambda inst, val: setattr(inst, "text_size", val)
    )
    substation_box.add_widget(selected_substation_label)
    select_substation_btn = Button(
        text=S["MESSAGES"].get("SELECT_SUBSTATION_BTN", "Επιλογή"),
        size_hint_x=0.28,
    )
    substation_box.add_widget(select_substation_btn)
    filter_grid.add_widget(substation_box)

    c.execute("SELECT id, name FROM substations ORDER BY name ASC")
    substations = [(row[0], row[1] or "-") for row in (c.fetchall() or [])]

    def _on_substation_selected(substation_name):
        for substation_id, name in substations:
            if name == substation_name:
                selected_substation["id"] = substation_id
                selected_substation["name"] = name
                selected_substation_label.text = name
                break

    select_substation_btn.bind(
        on_press=lambda *_args: (
            app_instance._show_substation_selection_window_with_callback(
                popup,
                substations,
                _on_substation_selected,
                title=S["MESSAGES"].get("FILTER_SUBSTATION", "Επιλογή Υποσταθμού"),
            )
        )
    )

    filter_grid.add_widget(
        Label(
            text=S["MESSAGES"].get("FILTER_TYPE_LABEL", "Τύπος Στοιχείου:"),
            size_hint_y=None,
            height=32,
        )
    )
    element_type_spinner = Spinner(
        text=all_option,
        values=_element_type_filter_options(app_instance, app_instance.conn),
        size_hint_y=None,
        height=36,
    )
    filter_grid.add_widget(element_type_spinner)

    filter_grid.add_widget(
        Label(
            text=S["MESSAGES"].get("BREAKER_CATEGORY_LABEL", "Κατηγορία Διακόπτη:"),
            size_hint_y=None,
            height=32,
        )
    )
    breaker_category_spinner = Spinner(
        text=all_option,
        values=[all_option] + list(getattr(app_instance, "BREAKER_CATEGORIES_ALL", [])),
        size_hint_y=None,
        height=36,
        disabled=True,
    )
    filter_grid.add_widget(breaker_category_spinner)

    filter_grid.add_widget(
        Label(
            text=S["MESSAGES"].get("BREAKER_ROLE_FILTER_LABEL", "Τύπος Διακόπτη:"),
            size_hint_y=None,
            height=32,
        )
    )
    breaker_role_spinner = Spinner(
        text=all_option,
        values=_get_breaker_role_options(),
        size_hint_y=None,
        height=36,
        disabled=True,
    )
    filter_grid.add_widget(breaker_role_spinner)

    filter_grid.add_widget(
        Label(
            text=S["MESSAGES"].get("ELEMENT_YEAR_FILTER_LABEL", "Έτος κατασκευής:"),
            size_hint_y=None,
            height=32,
        )
    )
    year_box = BoxLayout(size_hint_y=None, height=36, spacing=6)
    year_relation_spinner = Spinner(
        text=all_option,
        values=[
            all_option,
            S["MESSAGES"].get("OLDER_THAN_YEAR_LABEL", "Παλαιότερα από"),
            S["MESSAGES"].get("YOUNGER_THAN_YEAR_LABEL", "Νεότερα ή ίσα με"),
        ],
        size_hint_x=0.62,
    )
    year_input = TextInput(hint_text="YYYY", multiline=False, size_hint_x=0.38)
    year_box.add_widget(year_relation_spinner)
    year_box.add_widget(year_input)
    filter_grid.add_widget(year_box)

    filter_grid.add_widget(
        Label(
            text=S["MESSAGES"].get("DISTANCE_FILTER_LABEL", "Απόσταση από βάση:"),
            size_hint_y=None,
            height=32,
        )
    )
    distance_box = BoxLayout(size_hint_y=None, height=36, spacing=6)
    distance_relation_spinner = Spinner(
        text=all_option,
        values=[
            all_option,
            S["MESSAGES"].get("DISTANCE_SMALLER_THAN_LABEL", "Μικρότερη από"),
            S["MESSAGES"].get("DISTANCE_GREATER_THAN_LABEL", "Μεγαλύτερη από"),
        ],
        size_hint_x=0.48,
    )
    distance_spinner = Spinner(
        text=all_option,
        values=_build_distance_filter_values(max_distance),
        size_hint_x=0.52,
    )
    distance_box.add_widget(distance_relation_spinner)
    distance_box.add_widget(distance_spinner)
    filter_grid.add_widget(distance_box)

    filter_grid.add_widget(
        Label(
            text=S["MESSAGES"].get("SORT_RESULTS_LABEL", "Ταξινόμηση:"),
            size_hint_y=None,
            height=32,
        )
    )
    sort_spinner = Spinner(
        text=S["MESSAGES"].get("SORT_DISTANCE_DESC", "Μακρινότερα -> Κοντινότερα"),
        values=[
            S["MESSAGES"].get("SORT_DISTANCE_DESC", "Μακρινότερα -> Κοντινότερα"),
            S["MESSAGES"].get("SORT_DISTANCE_ASC", "Κοντινότερα -> Μακρινότερα"),
            S["MESSAGES"].get("SORT_SUBSTATION_ASC", "Υποσταθμός Α-Ω"),
        ],
        size_hint_y=None,
        height=36,
    )
    filter_grid.add_widget(sort_spinner)

    filter_grid.add_widget(
        Label(
            text=S["MESSAGES"].get("SHOW_INACTIVE_ELEMENTS", "Εμφάνιση ανενεργών"),
            size_hint_y=None,
            height=32,
        )
    )
    inactive_box = BoxLayout(size_hint_y=None, height=36, spacing=6)
    include_inactive_checkbox = CheckBox(
        active=False, size_hint=(None, None), size=(28, 28)
    )
    inactive_box.add_widget(include_inactive_checkbox)
    inactive_box.add_widget(
        Label(
            text=S["MESSAGES"].get(
                "INACTIVE_RESULTS_NOTE", "Προβολή και ανενεργών στοιχείων"
            ),
            halign="left",
            valign="middle",
        )
    )
    filter_grid.add_widget(inactive_box)

    main_layout.add_widget(filter_grid)

    saved_filters = _get_saved_element_search_filters(app_instance, parent_popup)
    if (
        saved_filters.get("element_type")
        and saved_filters["element_type"] in element_type_spinner.values
    ):
        element_type_spinner.text = saved_filters["element_type"]
    if (
        saved_filters.get("breaker_category")
        and saved_filters["breaker_category"] in breaker_category_spinner.values
    ):
        breaker_category_spinner.text = saved_filters["breaker_category"]
    if (
        saved_filters.get("breaker_role")
        and saved_filters["breaker_role"] in breaker_role_spinner.values
    ):
        breaker_role_spinner.text = saved_filters["breaker_role"]
    if (
        saved_filters.get("year_relation")
        and saved_filters["year_relation"] in year_relation_spinner.values
    ):
        year_relation_spinner.text = saved_filters["year_relation"]
    if saved_filters.get("year_value"):
        year_input.text = saved_filters["year_value"]
    if (
        saved_filters.get("distance_relation")
        and saved_filters["distance_relation"] in distance_relation_spinner.values
    ):
        distance_relation_spinner.text = saved_filters["distance_relation"]
    if (
        saved_filters.get("distance_value")
        and saved_filters["distance_value"] in distance_spinner.values
    ):
        distance_spinner.text = saved_filters["distance_value"]
    if (
        saved_filters.get("sort_order")
        and saved_filters["sort_order"] in sort_spinner.values
    ):
        sort_spinner.text = saved_filters["sort_order"]
    if saved_filters.get("include_inactive"):
        include_inactive_checkbox.active = saved_filters["include_inactive"]
    if saved_filters.get("name_query"):
        name_input.text = saved_filters["name_query"]
    saved_substation_id = saved_filters.get("substation_id")
    saved_substation_name = saved_filters.get("substation_name")
    if saved_substation_id is not None and saved_substation_name:
        selected_substation["id"] = saved_substation_id
        selected_substation["name"] = saved_substation_name
        selected_substation_label.text = saved_substation_name

    action_row = BoxLayout(size_hint_y=None, height=42, spacing=8)
    results_summary = Label(text="", size_hint_x=0.68, halign="left", valign="middle")
    results_summary.bind(size=lambda inst, val: setattr(inst, "text_size", val))
    search_btn = Button(
        text=S["MESSAGES"].get("SEARCH_BUTTON", "Αναζήτηση"), size_hint_x=0.16
    )
    reset_btn = Button(text=S["BUTTONS"].get("CLEAR", "Καθαρισμός"), size_hint_x=0.16)
    action_row.add_widget(results_summary)
    action_row.add_widget(search_btn)
    action_row.add_widget(reset_btn)
    main_layout.add_widget(action_row)

    scroll = ScrollView(bar_width=10, scroll_type=["bars", "content"])
    results_grid = GridLayout(cols=1, spacing=5, size_hint_y=None, padding=5)
    results_grid.bind(minimum_height=results_grid.setter("height"))
    scroll.add_widget(results_grid)
    main_layout.add_widget(scroll)

    def _refresh_breaker_filters(*_args):
        selected_type = element_type_spinner.text
        breaker_enabled = selected_type in {
            all_breakers_label,
            ELEM_BREAKER_MT,
            ELEM_BREAKER_YT,
        }
        breaker_category_spinner.disabled = not breaker_enabled
        breaker_role_spinner.disabled = not breaker_enabled
        if not breaker_enabled:
            breaker_category_spinner.text = all_option
            breaker_role_spinner.text = all_option
            return
        categories = _get_breaker_category_options_for_selection(
            app_instance, selected_type
        )
        breaker_category_spinner.values = [all_option] + list(categories)
        if (
            not breaker_category_spinner.text
            or breaker_category_spinner.text not in breaker_category_spinner.values
        ):
            breaker_category_spinner.text = all_option

        if selected_type in {ELEM_BREAKER_MT, ELEM_BREAKER_YT}:
            breaker_role_spinner.disabled = False
        else:
            breaker_role_spinner.disabled = False

    def _add_element_result(elem_data, is_inactive=False):
        (
            _elem_id,
            elem_type,
            elem_name,
            serial_number,
            maintenance_date,
            manufacturer,
            installation_space,
            operating_status,
            maintenance_cycle,
            breaker_category,
            manufacture_year,
            _substation_name,
            _substation_id,
            _base_distance_km,
            is_main_switch,
        ) = elem_data

        elem_box = BoxLayout(
            orientation="vertical",
            size_hint_y=None,
            height=88,
            spacing=4,
            padding=(12, 0, 0, 0),
        )

        status_text = " [color=ff0000][b]ΑΝΕΝΕΡΓΟ[/b][/color]" if is_inactive else ""
        display_type = app_instance._format_elem_type(elem_type, is_main_switch)
        title_text = f"[b][size=16]{elem_name}[/size][/b] - {display_type}{status_text}"
        if breaker_category:
            title_text += f" | {breaker_category}"
        title_label = Label(
            text=title_text,
            markup=True,
            size_hint_y=None,
            height=24,
            halign="left",
            valign="middle",
        )
        title_label.bind(size=title_label.setter("text_size"))
        elem_box.add_widget(title_label)

        info_bits = [f"S/N: {serial_number or '-'}"]
        if manufacture_year:
            info_bits.append(f"Έτος: {manufacture_year}")
        info_label = Label(
            text=" | ".join(info_bits),
            size_hint_y=None,
            height=20,
            halign="left",
            valign="middle",
        )
        info_label.bind(size=info_label.setter("text_size"))
        elem_box.add_widget(info_label)

        details_label = Label(
            text=(
                f"Κατ.: {manufacturer or '-'} | Χώρος: {installation_space or '-'} | "
                f"Κατάστ.: {operating_status or '-'} | Κύκλος: {maintenance_cycle or '-'} | "
                f"Τελ. Συντ.: {maintenance_date or '-'}"
            ),
            size_hint_y=None,
            height=20,
            halign="left",
            valign="middle",
        )
        details_label.bind(size=details_label.setter("text_size"))
        elem_box.add_widget(details_label)
        results_grid.add_widget(elem_box)

    def _render_results(result_rows, search_executed=True):
        results_grid.clear_widgets()
        if not result_rows:
            message = (
                S["MESSAGES"].get(
                    "SEARCH_PROMPT", "Ορίστε φίλτρα και πατήστε Αναζήτηση."
                )
                if not search_executed
                else S["MESSAGES"].get(
                    "NO_SEARCH_RESULTS", "Δεν βρέθηκαν στοιχεία με αυτά τα φίλτρα."
                )
            )
            results_summary.text = message
            results_grid.add_widget(Label(text=message, size_hint_y=None, height=40))
            return

        groups = {}
        order = []
        for row in result_rows:
            substation_name = row[11]
            substation_id = row[12]
            base_distance_km = row[13]
            operating_status = (row[7] or "").strip()
            is_inactive = operating_status in {"Ανενεργή", "Απόσυρση"}
            if substation_name not in groups:
                groups[substation_name] = {
                    "id": substation_id,
                    "distance": base_distance_km,
                    "active": [],
                    "inactive": [],
                }
                order.append(substation_name)
            groups[substation_name]["inactive" if is_inactive else "active"].append(row)

        results_summary.text = (
            f"{len(result_rows)} στοιχεία σε {len(groups)} υποσταθμούς"
        )

        for substation_name in order:
            group = groups[substation_name]
            total_count = len(group["active"]) + len(group["inactive"])
            distance_text = (
                f"{float(group['distance']):.1f} km"
                if group.get("distance") not in (None, "")
                else "-"
            )

            header_row = BoxLayout(size_hint_y=None, height=40, spacing=10)
            header_label = Label(
                text=f"[b][size=18]{substation_name} ({total_count}) | {distance_text}[/size][/b]",
                markup=True,
                size_hint_x=0.75,
                halign="left",
                valign="middle",
            )
            header_label.bind(size=header_label.setter("text_size"))
            header_row.add_widget(header_label)

            jump_btn = Button(
                text=S["MESSAGES"].get("GO_TO_SUBSTATION", "Μετάβαση στον Υποσταθμό"),
                size_hint_x=0.25,
            )
            jump_btn.bind(
                on_press=lambda _x, sname=substation_name, p=popup: (
                    _capture_filter_state(),
                    jump_to_substation(app_instance, sname, p),
                )
            )
            header_row.add_widget(jump_btn)
            results_grid.add_widget(header_row)

            for row in group["active"]:
                _add_element_result(row, False)
            if group["inactive"]:
                inactive_label = Label(
                    text=f"[b][color=ff0000]Ανενεργά ({len(group['inactive'])})[/color][/b]",
                    markup=True,
                    size_hint_y=None,
                    height=28,
                    halign="left",
                    valign="middle",
                )
                inactive_label.bind(size=inactive_label.setter("text_size"))
                results_grid.add_widget(inactive_label)
                for row in group["inactive"]:
                    _add_element_result(row, True)

    def _run_search(*_args):
        year_value = _safe_int(year_input.text)
        if year_relation_spinner.text != all_option and year_value is None:
            show_message_popup(
                S["TITLES"].get("ERROR", "Σφάλμα"),
                S["MESSAGES"].get("ELEMENT_MANUFACTURE_YEAR_HINT", "YYYY"),
            )
            return

        distance_limit = _parse_distance_filter_value(distance_spinner.text)
        if distance_relation_spinner.text != all_option and distance_limit is None:
            show_message_popup(
                S["TITLES"].get("ERROR", "Σφάλμα"),
                S["MESSAGES"].get(
                    "DISTANCE_FILTER_REQUIRED", "Επιλέξτε όριο απόστασης."
                ),
            )
            return

        has_meaningful_filter = any(
            [
                bool(name_input.text.strip()),
                selected_substation["id"] is not None,
                element_type_spinner.text != all_option,
                breaker_category_spinner.text != all_option,
                breaker_role_spinner.text != all_option,
                year_relation_spinner.text != all_option and year_value is not None,
                distance_relation_spinner.text != all_option
                and distance_limit is not None,
                include_inactive_checkbox.active,
            ]
        )
        if not has_meaningful_filter:
            show_message_popup(
                S["TITLES"].get("ERROR", "Σφάλμα"),
                S["MESSAGES"].get(
                    "ELEMENT_SEARCH_FILTER_REQUIRED",
                    "Επιλέξτε τουλάχιστον ένα φίλτρο πριν την αναζήτηση.",
                ),
            )
            return

        sort_map = {
            S["MESSAGES"].get(
                "SORT_DISTANCE_DESC", "Μακρινότερα -> Κοντινότερα"
            ): "distance_desc",
            S["MESSAGES"].get(
                "SORT_DISTANCE_ASC", "Κοντινότερα -> Μακρινότερα"
            ): "distance_asc",
            S["MESSAGES"].get(
                "SORT_SUBSTATION_ASC", "Υποσταθμός Α-Ω"
            ): "substation_asc",
        }
        rows = search_elements(
            app_instance,
            name_query=name_input.text,
            substation_id=selected_substation["id"],
            element_type_filter=element_type_spinner.text,
            breaker_category_filter=breaker_category_spinner.text,
            breaker_role_filter=breaker_role_spinner.text,
            year_relation=year_relation_spinner.text,
            reference_year=year_value,
            distance_relation=distance_relation_spinner.text,
            distance_limit_km=distance_limit,
            sort_direction=sort_map.get(sort_spinner.text, "distance_desc"),
            include_inactive=bool(include_inactive_checkbox.active),
        )
        _render_results(rows, search_executed=True)

    def _reset_filters(*_args):
        name_input.text = ""
        selected_substation.update({"id": None, "name": all_option})
        selected_substation_label.text = all_option
        element_type_spinner.text = all_option
        breaker_category_spinner.text = all_option
        breaker_role_spinner.text = all_option
        year_relation_spinner.text = all_option
        year_input.text = ""
        distance_relation_spinner.text = all_option
        distance_spinner.text = all_option
        include_inactive_checkbox.active = False
        sort_spinner.text = S["MESSAGES"].get(
            "SORT_DISTANCE_DESC", "Μακρινότερα -> Κοντινότερα"
        )
        _refresh_breaker_filters()
        _render_results([], search_executed=False)

    element_type_spinner.bind(text=lambda *_args: _refresh_breaker_filters())
    search_btn.bind(
        on_press=lambda *_args: _run_with_optional_loading(
            app_instance,
            _run_search,
            S["MESSAGES"].get("LOADING_DATA", "Φόρτωση δεδομένων..."),
        )
    )
    reset_btn.bind(on_press=_reset_filters)

    def _capture_filter_state():
        """Capture current filter state for persistence across popup reopenings."""
        filters = {
            "name_query": name_input.text,
            "substation_id": selected_substation["id"],
            "substation_name": selected_substation["name"],
            "element_type": element_type_spinner.text,
            "breaker_category": breaker_category_spinner.text,
            "breaker_role": breaker_role_spinner.text,
            "year_relation": year_relation_spinner.text,
            "year_value": year_input.text,
            "distance_relation": distance_relation_spinner.text,
            "distance_value": distance_spinner.text,
            "sort_order": sort_spinner.text,
            "include_inactive": include_inactive_checkbox.active,
        }
        _store_saved_element_search_filters(app_instance, parent_popup, filters)

    def _close_with_state_capture():
        """Capture state before closing"""
        _capture_filter_state()
        popup.dismiss()

    close_btn = Button(
        text=S["BUTTONS"].get("CLOSE", "Κλείσιμο"), size_hint_y=None, height=42
    )
    close_btn.bind(on_press=lambda *_: _close_with_state_capture())
    main_layout.add_widget(close_btn)

    popup.content = main_layout

    # Bind dismiss callback to capture state even if popup is dismissed through other means
    popup.bind(on_dismiss=lambda *args: _capture_filter_state())

    _refresh_breaker_filters()
    saved_filters = _get_saved_element_search_filters(app_instance, parent_popup)
    if saved_filters:
        _run_search()
    else:
        _render_results([], search_executed=False)
    popup.open()


HV_BREAKER_MODEL_FIELD_DEFS = [
    {
        "key": "rated_normal_current_a",
        "label_key": "MODEL_RATED_NORMAL_CURRENT_A_LABEL",
        "hint_key": "MODEL_RATED_NORMAL_CURRENT_A_HINT",
        "default_label": "Ονομ. Ρεύμα (A):",
        "default_hint": "π.χ. 1250",
        "numeric": True,
    },
    {
        "key": "rated_short_circuit_breaking_current_ka",
        "label_key": "MODEL_RATED_SHORT_CIRCUIT_BREAKING_CURRENT_KA_LABEL",
        "hint_key": "MODEL_RATED_SHORT_CIRCUIT_BREAKING_CURRENT_KA_HINT",
        "default_label": "Ρεύμα Διακοπής Βραχ. Κυκλ. (kA):",
        "default_hint": "π.χ. 40",
        "numeric": True,
    },
    {
        "key": "short_circuit_duration_s",
        "label_key": "MODEL_SHORT_CIRCUIT_DURATION_S_LABEL",
        "hint_key": "MODEL_SHORT_CIRCUIT_DURATION_S_HINT",
        "default_label": "Διάρκεια Βραχ. Κυκλ. (s):",
        "default_hint": "π.χ. 3",
        "numeric": True,
    },
    {
        "key": "making_capacity_ka",
        "label_key": "MODEL_MAKING_CAPACITY_KA_LABEL",
        "hint_key": "MODEL_MAKING_CAPACITY_KA_HINT",
        "default_label": "Ικανότητα Ζεύξης (kA):",
        "default_hint": "π.χ. 100",
        "numeric": True,
    },
    {
        "key": "sf6_pressure_rated_bar",
        "label_key": "MODEL_SF6_PRESSURE_RATED_BAR_LABEL",
        "hint_key": "MODEL_SF6_PRESSURE_RATED_BAR_HINT",
        "default_label": "Ονομ. Πίεση SF6 (bar):",
        "default_hint": "π.χ. 6.0",
        "numeric": True,
    },
    {
        "key": "total_weight_kg",
        "label_key": "MODEL_TOTAL_WEIGHT_KG_LABEL",
        "hint_key": "MODEL_TOTAL_WEIGHT_KG_HINT",
        "default_label": "Συνολικό Βάρος (kg):",
        "default_hint": "π.χ. 1320",
        "numeric": True,
    },
    {
        "key": "oil_capacity_l",
        "label_key": "MODEL_OIL_CAPACITY_L_LABEL",
        "hint_key": "MODEL_OIL_CAPACITY_L_HINT",
        "default_label": "Χωρητικότητα Ελαίου (L):",
        "default_hint": "π.χ. 180",
        "numeric": True,
    },
    {
        "key": "drive_mechanism",
        "label_key": "MODEL_DRIVE_MECHANISM_LABEL",
        "hint_key": "MODEL_DRIVE_MECHANISM_HINT",
        "default_label": "Μηχανισμός Κίνησης:",
        "default_hint": "π.χ. FK 3-1",
        "numeric": False,
    },
]

MV_BREAKER_MODEL_FIELD_DEFS = [
    {
        "key": "rated_normal_current_a",
        "label_key": "MODEL_RATED_NORMAL_CURRENT_A_LABEL",
        "hint_key": "MODEL_RATED_NORMAL_CURRENT_A_HINT",
        "default_label": "Ονομ. Ρεύμα (A):",
        "default_hint": "π.χ. 1250",
        "numeric": True,
    },
    {
        "key": "rated_short_circuit_breaking_current_ka",
        "label_key": "MODEL_RATED_SHORT_CIRCUIT_BREAKING_CURRENT_KA_LABEL",
        "hint_key": "MODEL_RATED_SHORT_CIRCUIT_BREAKING_CURRENT_KA_HINT",
        "default_label": "Ρεύμα Διακοπής Βραχ. Κυκλ. (kA):",
        "default_hint": "π.χ. 25",
        "numeric": True,
    },
    {
        "key": "short_circuit_duration_s",
        "label_key": "MODEL_SHORT_CIRCUIT_DURATION_S_LABEL",
        "hint_key": "MODEL_SHORT_CIRCUIT_DURATION_S_HINT",
        "default_label": "Διάρκεια Βραχ. Κυκλ. (s):",
        "default_hint": "π.χ. 3",
        "numeric": True,
    },
    {
        "key": "rated_short_circuit_making_current_ka",
        "label_key": "MODEL_RATED_SHORT_CIRCUIT_MAKING_CURRENT_KA_LABEL",
        "hint_key": "MODEL_RATED_SHORT_CIRCUIT_MAKING_CURRENT_KA_HINT",
        "default_label": "Ρεύμα Ζεύξης Βραχ. Κυκλ. (kA):",
        "default_hint": "π.χ. 40",
        "numeric": True,
    },
    {
        "key": "cubicle",
        "label_key": "MODEL_CUBICLE_LABEL",
        "hint_key": "MODEL_CUBICLE_HINT",
        "default_label": "Κυψέλη:",
        "default_hint": "π.χ. 23",
        "numeric": False,
    },
    {
        "key": "total_weight_kg",
        "label_key": "MODEL_TOTAL_WEIGHT_KG_LABEL",
        "hint_key": "MODEL_TOTAL_WEIGHT_KG_HINT",
        "default_label": "Συνολικό Βάρος (kg):",
        "default_hint": "π.χ. 55",
        "numeric": True,
    },
    {
        "key": "oil_capacity_l",
        "label_key": "MODEL_OIL_CAPACITY_L_LABEL",
        "hint_key": "MODEL_OIL_CAPACITY_L_HINT",
        "default_label": "Χωρητικότητα Ελαίου (L):",
        "default_hint": "π.χ. 180",
        "numeric": True,
    },
]

MOTOR_DRIVE_MODEL_FIELD_DEFS = [
    {
        "key": "drive_mechanism",
        "label_key": "MODEL_DRIVE_MECHANISM_LABEL",
        "hint_key": "MODEL_DRIVE_MECHANISM_HINT",
        "default_label": "Μηχανισμός Κίνησης:",
        "default_hint": "π.χ. RS9-I-400-150/N-10 19 3W",
        "numeric": False,
    }
]


def _is_transformer_model_category(category):
    return TRANSFORMER_CATEGORY_TOKEN in str(category or "")


def _get_model_extra_field_defs(category, breaker_category=None):
    if category == ELEM_BREAKER_YT:
        fields = list(HV_BREAKER_MODEL_FIELD_DEFS)
        if not _is_oil_breaker_category(breaker_category):
            fields = [field for field in fields if field["key"] != "oil_capacity_l"]
        return fields
    if category == ELEM_BREAKER_MT:
        fields = list(MV_BREAKER_MODEL_FIELD_DEFS)
        if not _is_oil_breaker_category(breaker_category):
            fields = [field for field in fields if field["key"] != "oil_capacity_l"]
        return fields
    if category == MOTOR_DRIVE_CATEGORY:
        return MOTOR_DRIVE_MODEL_FIELD_DEFS
    if _is_transformer_model_category(category):
        return TRANSFORMER_MODEL_FIELD_DEFS
    return []


def _label_for_field(field_def):
    return S.get("MESSAGES", {}).get(field_def["label_key"], field_def["default_label"])


def _hint_for_field(field_def):
    return S.get("MESSAGES", {}).get(field_def["hint_key"], field_def["default_hint"])


def _numeric_error_for_field(field_def):
    field_name = _label_for_field(field_def).rstrip(":")
    return (
        S.get("MESSAGES", {})
        .get("MODEL_FIELD_NUM_FMT", "Field {field} must be a number!")
        .format(field=field_name)
    )


def _apply_breaker_model_defaults(category, model_name, extra_values, power_val):
    if category not in {ELEM_BREAKER_YT, ELEM_BREAKER_MT}:
        return extra_values, power_val

    effective_current, calculated_power = infer_breaker_model_values(
        category,
        model_name,
        extra_values.get("rated_normal_current_a"),
    )
    if effective_current is not None:
        extra_values["rated_normal_current_a"] = effective_current
    if calculated_power is not None:
        power_val = calculated_power
    return extra_values, power_val


def _build_model_extra_inputs(
    container, category, input_map, initial_values=None, breaker_category=None
):
    from kivy.uix.label import Label
    from kivy.uix.textinput import TextInput

    initial_values = initial_values or {}
    container.clear_widgets()
    input_map.clear()

    for field_def in _get_model_extra_field_defs(category, breaker_category):
        container.add_widget(
            Label(text=_label_for_field(field_def), size_hint_y=None, height=30)
        )
        raw_value = initial_values.get(field_def["key"])
        container_input = TextInput(
            text="" if raw_value is None else str(raw_value),
            hint_text=_hint_for_field(field_def),
            size_hint_y=None,
            height=40,
            multiline=False,
        )
        input_map[field_def["key"]] = container_input
        container.add_widget(container_input)


def _collect_model_extra_values(category, input_map, breaker_category=None):
    values = {}
    for field_def in _get_model_extra_field_defs(category, breaker_category):
        widget = input_map.get(field_def["key"])
        raw_text = (widget.text if widget else "").strip()
        if not raw_text:
            values[field_def["key"]] = None
            continue
        if field_def["numeric"]:
            try:
                values[field_def["key"]] = float(raw_text.replace(",", "."))
            except ValueError as exc:
                raise ValueError(_numeric_error_for_field(field_def)) from exc
        else:
            values[field_def["key"]] = raw_text
    return values


def _coerce_bool_flag(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in {"", "0", "false", "no", "off", "none", "null"}:
            return False
        if cleaned in {"1", "true", "yes", "on"}:
            return True
        try:
            return float(cleaned) != 0.0
        except ValueError:
            return cleaned not in {"", "none", "null"}
    return bool(value)


def _normalize_sf6_measurement_payload_for_multi_valve(payload, has_multiple_valves):
    if not isinstance(payload, dict):
        return payload

    flattened = dict(payload)
    for nested_key in ("extra_measurements", "measurements"):
        nested = flattened.get(nested_key)
        if isinstance(nested, dict):
            flattened = {**nested, **flattened}
    payload = flattened

    def _is_missing(value):
        return value is None or (isinstance(value, str) and value.strip() == "")

    def _use_first_non_missing(primary, fallback):
        if not _is_missing(primary):
            return primary
        return fallback

    normalized = dict(payload)
    phase_values = normalized.get("sf6_pressure_gauge_values")
    if not isinstance(phase_values, dict):
        phase_values = {}

    for phase_key in ("phase_a", "phase_b", "phase_c"):
        value = normalized.get(f"sf6_pressure_gauge_value_{phase_key}")
        if not _is_missing(value) and _is_missing(phase_values.get(phase_key)):
            phase_values[phase_key] = value

    legacy_value = normalized.get("sf6_pressure_gauge_value")
    any_phase_value = any(
        not _is_missing(phase_values.get(key))
        for key in ("phase_a", "phase_b", "phase_c")
    )

    if not _is_missing(legacy_value) and not any_phase_value:
        phase_values = {
            "phase_a": legacy_value,
            "phase_b": legacy_value,
            "phase_c": legacy_value,
        }
        any_phase_value = True

    selected = next(
        (
            phase_values.get(key)
            for key in ("phase_a", "phase_b", "phase_c")
            if not _is_missing(phase_values.get(key))
        ),
        None,
    )
    if _is_missing(selected) and not _is_missing(legacy_value):
        selected = legacy_value

    if not _is_missing(selected):
        baseline = _use_first_non_missing(phase_values.get("phase_a"), selected)
        if not has_multiple_valves:
            phase_values = {
                "phase_a": baseline,
                "phase_b": baseline,
                "phase_c": baseline,
            }
        else:
            for phase_key in ("phase_a", "phase_b", "phase_c"):
                if _is_missing(phase_values.get(phase_key)):
                    phase_values[phase_key] = baseline
        normalized["sf6_pressure_gauge_values"] = {
            key: phase_values.get(key) for key in ("phase_a", "phase_b", "phase_c")
        }
        normalized["sf6_pressure_gauge_value"] = _use_first_non_missing(
            normalized["sf6_pressure_gauge_values"].get("phase_a"), baseline
        )
        for phase_key in ("phase_a", "phase_b", "phase_c"):
            if not _is_missing(normalized["sf6_pressure_gauge_values"].get(phase_key)):
                normalized[f"sf6_pressure_gauge_value_{phase_key}"] = normalized[
                    "sf6_pressure_gauge_values"
                ][phase_key]

    return normalized


def _sync_sf6_model_maintenance_data(conn, model_id, has_multiple_valves):
    try:
        conn.execute(
            "SELECT e.id FROM elements e WHERE e.element_model_id=?",
            (model_id,),
        )
        element_ids = [row[0] for row in conn.fetchall()]
        if not element_ids:
            return

        placeholders = ",".join("?" for _ in element_ids)
        conn.execute(
            f"SELECT id, data_json FROM maintenance_elements WHERE element_id IN ({placeholders})",
            element_ids,
        )
        for maintenance_id, raw_data_json in conn.fetchall():
            if not raw_data_json:
                continue
            try:
                payload = json.loads(raw_data_json)
            except Exception:
                continue
            updated_payload = _normalize_sf6_measurement_payload_for_multi_valve(
                payload, has_multiple_valves
            )
            if updated_payload != payload:
                conn.execute(
                    "UPDATE maintenance_elements SET data_json=? WHERE id=?",
                    (json.dumps(updated_payload, ensure_ascii=False), maintenance_id),
                )
        conn.commit()
    except Exception:
        return


def _is_subelement_category(app_instance, category):
    """Return True when a model category belongs to the subelement family."""
    if not category:
        return False
    return category in list(getattr(app_instance, "TRANSFORMER_SUBELEMENT_TYPES", []))


def _run_with_optional_loading(app_instance, work_fn, message=None):
    """Use app loading popup helper when available; otherwise run immediately."""
    run_with_loading = getattr(app_instance, "_run_with_loading", None)
    if callable(run_with_loading):
        run_with_loading(work_fn, message)
        return
    work_fn()


def _fetch_active_usage_counts(cursor, model_ids):
    """Return {model_id: active_usage_count} for the given model ids."""
    if not model_ids:
        return {}
    placeholders = ",".join(["?"] * len(model_ids))
    cursor.execute(
        f"""
        SELECT element_model_id, COUNT(*)
        FROM elements
        WHERE element_model_id IN ({placeholders})
          AND COALESCE(TRIM(operating_status), '') NOT IN ('Ανενεργή', 'Απόσυρση')
        GROUP BY element_model_id
        """,
        model_ids,
    )
    return {row[0]: int(row[1] or 0) for row in (cursor.fetchall() or [])}


def _fetch_thessaloniki_cycle_mismatch_model_ids(cursor, model_ids):
    """Return model ids with Thessaloniki elements whose cycle differs from model cycle."""
    if not model_ids:
        return set()
    placeholders = ",".join(["?"] * len(model_ids))
    cursor.execute(
        f"""
        SELECT DISTINCT e.element_model_id
        FROM elements e
        JOIN substations s ON e.substation_id = s.id
        JOIN element_models em ON em.id = e.element_model_id
        WHERE e.element_model_id IN ({placeholders})
          AND s.is_thessaloniki = 1
          AND COALESCE(e.maintenance_cycle, -999) != COALESCE(em.maintenance_cycle, -999)
        """,
        model_ids,
    )
    return {row[0] for row in (cursor.fetchall() or []) if row and row[0] is not None}


def _fetch_dominant_element_power_by_model(cursor, model_ids):
    """Return most frequent non-null element power_mva per model id."""
    if not model_ids:
        return {}
    placeholders = ",".join(["?"] * len(model_ids))
    cursor.execute(
        f"""
        SELECT element_model_id, power_mva, COUNT(*) AS cnt
        FROM elements
        WHERE element_model_id IN ({placeholders})
          AND power_mva IS NOT NULL
        GROUP BY element_model_id, power_mva
        ORDER BY element_model_id ASC, cnt DESC, power_mva DESC
        """,
        model_ids,
    )
    dominant = {}
    for model_id, power_mva, _count in cursor.fetchall() or []:
        if model_id not in dominant:
            dominant[model_id] = power_mva
    return dominant


def _get_post_save_model_management_callback(app_instance, category, parent_popup=None):
    """Return to the relevant models screen while preserving the last filter state."""
    if _is_subelement_category(app_instance, category):
        return lambda: show_subelement_management_popup(app_instance, parent_popup)

    def _return_to_parent_or_models():
        # Models management keeps its own filter state; restore that screen
        # instead of the unrelated element-search popup.
        show_models_management(app_instance)

    return _return_to_parent_or_models


def _show_manufacturer_logo_manager_popup(
    app_instance, parent_popup=None, on_updated=None
):
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.label import Label
    from kivy.uix.popup import Popup
    from kivy.uix.spinner import Spinner

    popup = Popup(
        title="Λογότυπα Κατασκευαστών",
        size_hint=(0.78, 0.56),
    )
    layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    c = app_instance.conn.cursor()
    c.execute(
        """
        SELECT DISTINCT TRIM(COALESCE(manufacturer, '')) AS m
        FROM element_models
        WHERE TRIM(COALESCE(manufacturer, '')) != ''
        ORDER BY m
        """
    )
    model_manufacturers = [row[0] for row in (c.fetchall() or []) if row and row[0]]

    c.execute(
        """
        SELECT DISTINCT TRIM(COALESCE(manufacturer, '')) AS m
        FROM elements
        WHERE TRIM(COALESCE(manufacturer, '')) != ''
        ORDER BY m
        """
    )
    element_manufacturers = [row[0] for row in (c.fetchall() or []) if row and row[0]]

    manufacturers = _deduplicate_manufacturer_list(
        model_manufacturers + element_manufacturers
    )
    if not manufacturers:
        manufacturers = ["SIEMENS", "ABB", "GE"]

    row = BoxLayout(size_hint_y=None, height=40, spacing=8)
    row.add_widget(Label(text="Κατασκευαστής:", size_hint_x=0.30))
    manufacturer_spinner = Spinner(
        text=manufacturers[0],
        values=manufacturers,
        size_hint_x=0.70,
    )
    row.add_widget(manufacturer_spinner)
    layout.add_widget(row)

    preview_row = BoxLayout(size_hint_y=None, height=42, spacing=8)
    logo_holder = BoxLayout(size_hint=(None, None), size=(48, 28))
    preview_row.add_widget(logo_holder)
    source_label = Label(text="", halign="left", valign="middle")
    source_label.bind(size=lambda inst, val: setattr(inst, "text_size", val))
    preview_row.add_widget(source_label)
    layout.add_widget(preview_row)

    def _refresh_preview(*_args):
        manufacturer = manufacturer_spinner.text
        logo_holder.clear_widgets()
        logo_holder.add_widget(
            _build_manufacturer_logo_widget(
                manufacturer,
                size=(44, 24),
                app_instance=app_instance,
            )
        )
        resolved = _resolve_manufacturer_logo_path(manufacturer, app_instance)
        custom_dir = os.path.abspath(_get_custom_manufacturer_logo_dir(app_instance))
        if resolved and os.path.abspath(resolved).startswith(custom_dir):
            source_label.text = f"Πηγή: custom ({os.path.basename(resolved)})"
        elif resolved:
            source_label.text = f"Πηγή: app ({os.path.basename(resolved)})"
        else:
            source_label.text = "Πηγή: badge fallback"

    manufacturer_spinner.bind(text=_refresh_preview)

    buttons_row = BoxLayout(size_hint_y=None, height=42, spacing=8)

    def _import_logo(_instance=None):
        selected_manufacturer = manufacturer_spinner.text
        selected_file = ask_open_file(
            title=f"Λογότυπο για {selected_manufacturer}",
            filetypes=(
                ("Image files", "*.png *.jpg *.jpeg *.webp"),
                ("All files", "*.*"),
            ),
        )
        if not selected_file:
            return
        try:
            output_path = _copy_custom_manufacturer_logo(
                app_instance,
                selected_manufacturer,
                selected_file,
            )
            _resolve_builtin_manufacturer_logo_path.cache_clear()
            _resolve_custom_manufacturer_logo_path.cache_clear()
            _refresh_preview()
            if callable(on_updated):
                on_updated()
            show_message_popup(
                "Επιτυχία",
                f"Αποθηκεύτηκε λογότυπο:\n{output_path}",
            )
        except Exception as exc:
            show_message_popup("Σφάλμα", str(exc))

    import_btn = Button(text="Εισαγωγή/Αντικατάσταση")
    import_btn.bind(on_press=_import_logo)
    buttons_row.add_widget(import_btn)

    def _remove_logo(_instance=None):
        selected_manufacturer = manufacturer_spinner.text
        removed = _remove_custom_manufacturer_logo(app_instance, selected_manufacturer)
        _resolve_builtin_manufacturer_logo_path.cache_clear()
        _resolve_custom_manufacturer_logo_path.cache_clear()
        _refresh_preview()
        if callable(on_updated):
            on_updated()
        if removed:
            show_message_popup("Επιτυχία", "Το custom λογότυπο αφαιρέθηκε.")
        else:
            show_message_popup("Ενημέρωση", "Δεν βρέθηκε custom λογότυπο.")

    remove_btn = Button(text="Αφαίρεση custom")
    remove_btn.bind(on_press=_remove_logo)
    buttons_row.add_widget(remove_btn)

    def _open_custom_folder(_instance=None):
        folder = _get_custom_manufacturer_logo_dir(app_instance)
        os.makedirs(folder, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(folder)
            elif os.name == "posix":
                webbrowser.open(folder)
        except Exception:
            pass

    open_folder_btn = Button(text="Άνοιγμα φακέλου")
    open_folder_btn.bind(on_press=_open_custom_folder)
    buttons_row.add_widget(open_folder_btn)

    layout.add_widget(buttons_row)

    tip = Label(
        text=(
            "Το όνομα του λογοτύπου χαρτογραφείται αυτόματα ανά κατασκευαστή. "
            "Τα custom λογότυπα έχουν προτεραιότητα σε όλα τα lists/statistics."
        ),
        size_hint_y=None,
        height=54,
        halign="left",
        valign="top",
    )
    tip.bind(size=lambda inst, val: setattr(inst, "text_size", val))
    layout.add_widget(tip)

    close_btn = Button(
        text=S["BUTTONS"].get("CLOSE", "Κλείσιμο"), size_hint_y=None, height=42
    )
    close_btn.bind(on_press=popup.dismiss)
    layout.add_widget(close_btn)

    popup.content = layout
    _refresh_preview()
    popup.open()


def show_models_management(app_instance):
    """Show model management interface"""

    def _open_popup():
        _show_models_management_popup(app_instance)

    _run_with_optional_loading(
        app_instance,
        _open_popup,
        S["MESSAGES"].get("LOADING_MODELS", "Φόρτωση μοντέλων..."),
    )


def _show_models_management_popup(app_instance):
    """Build and open the model management popup."""
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.gridlayout import GridLayout
    from kivy.uix.label import Label
    from kivy.uix.popup import Popup
    from kivy.uix.scrollview import ScrollView
    from kivy.uix.spinner import Spinner

    c = app_instance.conn.cursor()
    subelement_types = list(
        dict.fromkeys(
            list(getattr(app_instance, "SUBELEMENT_TYPES", []) or [])
            + list(getattr(app_instance, "TRANSFORMER_SUBELEMENT_TYPES", []) or [])
        )
    )
    if subelement_types:
        placeholders = ",".join(["?"] * len(subelement_types))
        c.execute(
            f"""
            SELECT id, element_category, model_name, manufacturer, maintenance_cycle,
                   installation_space, breaker_category, manual_pdf, power_mva,
                   onedrive_manual_link
            FROM element_models
            WHERE element_category NOT IN ({placeholders})
            ORDER BY element_category, model_name
            """,
            subelement_types,
        )
    else:
        c.execute(
            "SELECT id, element_category, model_name, manufacturer, maintenance_cycle, "
            "installation_space, breaker_category, manual_pdf, power_mva, "
            "onedrive_manual_link FROM element_models "
            "ORDER BY element_category, model_name"
        )
    models = c.fetchall() or []
    model_ids = [row[0] for row in models]
    usage_counts_by_model = _fetch_active_usage_counts(c, model_ids)
    thess_mismatch_model_ids = _fetch_thessaloniki_cycle_mismatch_model_ids(
        c, model_ids
    )
    dominant_power_by_model = _fetch_dominant_element_power_by_model(c, model_ids)

    popup = Popup(
        title=S["TITLES"].get("MODELS_MANAGEMENT", "Διαχείριση Τύπων Στοιχείων"),
        size_hint=(0.95, 0.9),
    )
    main_layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    action_row = BoxLayout(size_hint_y=None, height=44, spacing=8)
    element_types = [
        cat
        for cat in getattr(app_instance, "MODEL_CATEGORIES", app_instance.ELEMENT_TYPES)
        if cat not in subelement_types
    ]

    add_element_model_btn = Button(
        text=S["MESSAGES"].get(
            "ADD_ELEMENT_MODEL_BTN", "+ Προσθήκη Μοντέλου Στοιχείου"
        ),
        size_hint_x=0.20,
    )
    add_element_model_btn.bind(
        on_press=lambda x: show_add_model_popup(
            app_instance,
            popup,
            category=(element_types[0] if element_types else None),
        )
    )
    action_row.add_widget(add_element_model_btn)

    add_subelement_model_btn = Button(
        text=S["MESSAGES"].get("MANAGE_SUBELEMENTS_BTN", "Διαχείριση Υποστοιχείων"),
        size_hint_x=0.20,
    )
    add_subelement_model_btn.bind(
        on_press=lambda _x: show_subelement_management_popup(app_instance, popup)
    )
    action_row.add_widget(add_subelement_model_btn)

    search_btn = Button(
        text=S["MESSAGES"].get("SEARCH_ELEMENTS_BUTTON", "Αναζήτηση Στοιχείων"),
        size_hint_x=0.20,
    )
    search_btn.bind(on_press=lambda _x: show_element_search_popup(app_instance, popup))
    action_row.add_widget(search_btn)

    stats_btn = Button(
        text=S["MESSAGES"].get("MODEL_STATS_BUTTON", "Στατιστικά"),
        size_hint_x=0.20,
    )
    stats_btn.bind(on_press=lambda _x: show_model_statistics_popup(app_instance, popup))
    action_row.add_widget(stats_btn)

    logos_btn = Button(
        text="Λογότυπα Κατασκευαστών",
        size_hint_x=0.20,
    )
    logos_btn.bind(
        on_press=lambda _x: _show_manufacturer_logo_manager_popup(
            app_instance,
            popup,
            on_updated=render_models,
        )
    )
    action_row.add_widget(logos_btn)
    main_layout.add_widget(action_row)

    info_label = Label(
        text=S["MESSAGES"].get(
            "MODELS_FAMILY_HINT",
            "Τα μοντέλα στοιχείων και τα υποστοιχεία διαχειρίζονται σε ξεχωριστές ροές.",
        ),
        size_hint_y=None,
        height=30,
    )
    main_layout.add_widget(info_label)

    # Models list
    scroll = ScrollView(bar_width=10, scroll_type=["bars", "content"])
    grid = GridLayout(cols=1, spacing=5, size_hint_y=None, padding=5)
    grid.bind(minimum_height=grid.setter("height"))
    saved_model_filters = _get_saved_model_management_filters(app_instance, popup)

    def _persist_model_filters(
        family_key, section_filter_spinner, breaker_filter_spinner
    ):
        state = _get_saved_model_management_filters(app_instance, popup)
        state[family_key] = {
            "category": section_filter_spinner.text,
            "breaker_category": breaker_filter_spinner.text,
        }
        _store_saved_model_management_filters(app_instance, popup, state)

    def render_models(selected_category=None):
        grid.clear_widgets()
        all_option = S["MESSAGES"].get("ALL_OPTION", "(Όλα)")
        manual_exists_cache = {}

        def _has_local_manual(path):
            if not path:
                return False
            cached = manual_exists_cache.get(path)
            if cached is not None:
                return cached
            exists = os.path.exists(path)
            manual_exists_cache[path] = exists
            return exists

        models_by_family = {
            "elements": [m for m in models if m[1] not in subelement_types],
            "subelements": [m for m in models if m[1] in subelement_types],
        }

        def _render_cards(target_grid, filtered_models, section_categories):
            from collections import OrderedDict

            if not filtered_models:
                target_grid.add_widget(
                    Label(
                        text=S["MESSAGES"].get("NO_MODELS", "No models"),
                        size_hint_y=None,
                        height=40,
                    )
                )
                return

            categories = OrderedDict((cat, []) for cat in section_categories)
            for model in filtered_models:
                category = model[1]
                if category not in categories:
                    categories[category] = []
                categories[category].append(model)

            for category_name, category_models in categories.items():
                if not category_models:
                    continue

                category_label = Label(
                    text=f"[b][size=20]{category_name}[/size][/b] ({len(category_models)})",
                    size_hint_y=None,
                    height=40,
                    bold=True,
                    markup=True,
                )
                target_grid.add_widget(category_label)

                if category_name in [ELEM_BREAKER_MT, ELEM_BREAKER_YT]:
                    breaker_groups = OrderedDict()
                    breaker_order = (
                        app_instance._get_breaker_categories_for_element_type(
                            category_name
                        )
                    )
                    for breaker_type in breaker_order:
                        breaker_groups[breaker_type] = []
                    breaker_groups[S["MESSAGES"].get("OTHER_LABEL", "Άλλο")] = []

                    for model in category_models:
                        breaker_cat = model[6]
                        assigned = False
                        if breaker_cat:
                            bval = str(breaker_cat).strip()
                            for key in list(breaker_groups.keys()):
                                try:
                                    if key and bval.lower() == str(key).lower():
                                        breaker_groups[key].append(model)
                                        assigned = True
                                        break
                                except Exception:
                                    continue
                            if not assigned:

                                def _norm(s):
                                    return "".join(
                                        ch for ch in str(s).lower() if ch.isalnum()
                                    )

                                nb = _norm(bval)
                                for key in list(breaker_groups.keys()):
                                    try:
                                        if key and nb == _norm(key):
                                            breaker_groups[key].append(model)
                                            assigned = True
                                            break
                                    except Exception:
                                        continue
                        if not assigned:
                            breaker_groups[
                                S["MESSAGES"].get("OTHER_LABEL", "Άλλο")
                            ].append(model)

                    for breaker_type, breaker_models in breaker_groups.items():
                        if not breaker_models:
                            continue
                        target_grid.add_widget(
                            Label(
                                text=f"  [b]{breaker_type}[/b] ({len(breaker_models)})",
                                size_hint_y=None,
                                height=35,
                                markup=True,
                                color=(0.3, 0.7, 1, 1),
                            )
                        )
                        for (
                            model_id,
                            category,
                            model_name,
                            manufacturer,
                            cycle,
                            space,
                            breaker_cat,
                            manual_pdf,
                            power_mva,
                            onedrive_manual_link,
                        ) in breaker_models:
                            model_box = BoxLayout(
                                size_hint_y=None,
                                height=80,
                                spacing=5,
                                orientation="vertical",
                            )
                            header = BoxLayout(size_hint_y=None, height=30, spacing=5)
                            usage_count = int(
                                usage_counts_by_model.get(model_id, 0) or 0
                            )
                            header.add_widget(
                                _build_model_context_tags(
                                    category,
                                    breaker_cat,
                                    installation_space=space,
                                    manufacturer=manufacturer,
                                    app_instance=app_instance,
                                )
                            )
                            model_label_box = BoxLayout(size_hint_x=0.28, spacing=3)
                            model_label_box.add_widget(
                                Label(
                                    text=f"{model_name} ({usage_count})",
                                    bold=True,
                                    size_hint_x=1,
                                    halign="left",
                                    valign="middle",
                                    shorten=True,
                                    shorten_from="right",
                                )
                            )
                            header.add_widget(model_label_box)
                            btn_box = BoxLayout(size_hint_x=0.42, spacing=5)
                            list_btn = Button(
                                text=S["BUTTONS"]["LIST"], size_hint_x=0.25
                            )
                            list_btn.bind(
                                on_press=lambda _x, mid=model_id, mname=model_name: (
                                    show_model_usages(app_instance, mid, mname)
                                )
                            )
                            btn_box.add_widget(list_btn)
                            manual_label = (
                                S["MESSAGES"].get("MANUAL_LABEL", "Manual")
                                if _has_local_manual(manual_pdf) or onedrive_manual_link
                                else S["MESSAGES"].get("ADD_MANUAL", "Προσθήκη Manual")
                            )
                            manual_btn = Button(text=manual_label, size_hint_x=0.25)
                            manual_btn.bind(
                                on_press=lambda _x, mid=model_id, path=manual_pdf, link=onedrive_manual_link, p=popup: (
                                    _handle_manual_pdf(app_instance, mid, path, link, p)
                                )
                            )
                            btn_box.add_widget(manual_btn)
                            edit_btn = IconOnlyButton(
                                icon_type="edit",
                                icon_color=(0.2, 0.6, 1, 1),
                                size=(45, 45),
                            )
                            edit_btn.bind(
                                on_press=lambda _x, mid=model_id: show_edit_model_popup(
                                    app_instance, mid, popup
                                )
                            )
                            btn_box.add_widget(edit_btn)
                            delete_btn = IconOnlyButton(
                                icon_type="delete",
                                icon_color=(1, 0.0, 0.0, 1),
                                size=(40, 40),
                            )
                            delete_btn.bind(
                                on_press=lambda _x, mid=model_id: delete_model(
                                    app_instance, mid, popup
                                )
                            )
                            btn_box.add_widget(delete_btn)
                            header.add_widget(btn_box)
                            model_box.add_widget(header)

                            thess_star = model_id in thess_mismatch_model_ids

                            cycle_display = f"{cycle}" if cycle is not None else "-"
                            if thess_star:
                                cycle_display = f"{cycle_display}*"
                            display_power = (
                                power_mva
                                if power_mva is not None
                                else dominant_power_by_model.get(model_id)
                            )
                            display_power_str = (
                                f"{display_power} MVA"
                                if display_power is not None
                                else "-"
                            )
                            details_text = f"    Κατασκευαστής: {manufacturer or '-'} | Κύκλος: {cycle_display} έτη | Χώρος: {space or '-'} | Ισχ.: {display_power_str}"
                            model_box.add_widget(
                                Label(text=details_text, size_hint_y=None, height=30)
                            )
                            target_grid.add_widget(model_box)

                    target_grid.add_widget(Label(text="", size_hint_y=None, height=20))
                else:
                    for (
                        model_id,
                        category,
                        model_name,
                        manufacturer,
                        cycle,
                        space,
                        breaker_cat,
                        manual_pdf,
                        power_mva,
                        onedrive_manual_link,
                    ) in category_models:
                        model_box = BoxLayout(
                            size_hint_y=None,
                            height=80,
                            spacing=5,
                            orientation="vertical",
                        )
                        header = BoxLayout(size_hint_y=None, height=30, spacing=5)
                        usage_count = int(usage_counts_by_model.get(model_id, 0) or 0)
                        header.add_widget(
                            _build_model_context_tags(
                                category,
                                breaker_cat,
                                installation_space=space,
                                manufacturer=manufacturer,
                                app_instance=app_instance,
                            )
                        )
                        model_label_box = BoxLayout(size_hint_x=0.20, spacing=3)
                        model_label_box.add_widget(
                            Label(
                                text=f"{model_name} ({usage_count})",
                                bold=True,
                                size_hint_x=1,
                                halign="left",
                                valign="middle",
                                shorten=True,
                                shorten_from="right",
                            )
                        )
                        header.add_widget(model_label_box)
                        header_power = (
                            power_mva
                            if power_mva is not None
                            else dominant_power_by_model.get(model_id)
                        )
                        header.add_widget(
                            Label(
                                text=f"Ισχ.: {header_power if header_power is not None else '-'} MVA"
                                if header_power is not None
                                else "Ισχ.: -",
                                size_hint_x=0.10,
                            )
                        )
                        btn_box = BoxLayout(size_hint_x=0.40, spacing=5)
                        list_btn = Button(text=S["BUTTONS"]["LIST"], size_hint_x=0.25)
                        list_btn.bind(
                            on_press=lambda _x, mid=model_id, mname=model_name: (
                                show_model_usages(app_instance, mid, mname)
                            )
                        )
                        btn_box.add_widget(list_btn)
                        manual_label = (
                            S["MESSAGES"].get("MANUAL_LABEL", "Manual")
                            if _has_local_manual(manual_pdf) or onedrive_manual_link
                            else S["MESSAGES"].get("ADD_MANUAL", "Προσθήκη Manual")
                        )
                        manual_btn = Button(text=manual_label, size_hint_x=0.25)
                        manual_btn.bind(
                            on_press=lambda _x, mid=model_id, path=manual_pdf, link=onedrive_manual_link, p=popup: (
                                _handle_manual_pdf(app_instance, mid, path, link, p)
                            )
                        )
                        btn_box.add_widget(manual_btn)
                        edit_btn = IconOnlyButton(
                            icon_type="edit", icon_color=(0.2, 0.6, 1, 1), size=(45, 45)
                        )
                        edit_btn.bind(
                            on_press=lambda _x, mid=model_id: show_edit_model_popup(
                                app_instance, mid, popup
                            )
                        )
                        btn_box.add_widget(edit_btn)
                        delete_btn = IconOnlyButton(
                            icon_type="delete",
                            icon_color=(1, 0.0, 0.0, 1),
                            size=(40, 40),
                        )
                        delete_btn.bind(
                            on_press=lambda _x, mid=model_id: delete_model(
                                app_instance, mid, popup
                            )
                        )
                        btn_box.add_widget(delete_btn)
                        header.add_widget(btn_box)
                        model_box.add_widget(header)
                        thess_star = model_id in thess_mismatch_model_ids
                        cycle_display = f"{cycle}" if cycle is not None else "-"
                        if thess_star:
                            cycle_display = f"{cycle_display}*"
                        power_info = (
                            f" | Ονομαστική Ισχύς: {power_mva} MVA"
                            if power_mva is not None
                            else ""
                        )
                        details_text = f"Κατασκευαστής: {manufacturer or '-'} | Κύκλος: {cycle_display} έτη | Χώρος: {space or '-'}{power_info}"
                        if breaker_cat:
                            details_text += f" | Κατηγορία: {breaker_cat}"
                        model_box.add_widget(
                            Label(text=details_text, size_hint_y=None, height=30)
                        )
                        target_grid.add_widget(model_box)

            if not filtered_models:
                target_grid.add_widget(
                    Label(
                        text=S["MESSAGES"].get("NO_MODELS", "No models"),
                        size_hint_y=None,
                        height=40,
                    )
                )

        def render_section(
            section_title,
            all_models_subset,
            allowed_categories,
            add_prefill_category,
            family_key,
        ):
            section_box = BoxLayout(orientation="vertical", size_hint_y=None, spacing=6)
            section_box.bind(minimum_height=section_box.setter("height"))

            section_header = BoxLayout(size_hint_y=None, height=36, spacing=8)
            section_header.add_widget(
                Label(text=f"[b]{section_title}[/b]", markup=True, size_hint_x=0.62)
            )
            add_btn = Button(
                text=S["BUTTONS"].get("ADD_MODEL", "+ Προσθήκη Νέου Μοντέλου"),
                size_hint_x=0.38,
            )
            add_btn.bind(
                on_press=lambda _x: show_add_model_popup(
                    app_instance, popup, category=add_prefill_category
                )
            )
            section_header.add_widget(add_btn)
            section_box.add_widget(section_header)

            section_filter_row = BoxLayout(size_hint_y=None, height=40, spacing=10)
            section_filter_row.add_widget(
                Label(
                    text=S["MESSAGES"].get("FILTER_TYPE_LABEL", "Φίλτρο Τύπου:"),
                    size_hint_x=0.25,
                )
            )
            section_filter_values = [all_option] + [cat for cat in allowed_categories]
            section_filter_spinner = Spinner(
                text=all_option,
                values=section_filter_values,
                size_hint_x=0.30,
            )
            section_filter_row.add_widget(section_filter_spinner)

            breaker_filter_label = Label(
                text=S["MESSAGES"].get("BREAKER_CATEGORY_LABEL", "Κατηγορία Διακόπτη:"),
                size_hint_x=0.0,
                opacity=0,
            )
            section_filter_row.add_widget(breaker_filter_label)
            breaker_filter_spinner = Spinner(
                text=all_option,
                values=[all_option],
                size_hint_x=0.0,
                opacity=0,
                disabled=True,
            )
            section_filter_row.add_widget(breaker_filter_spinner)
            section_box.add_widget(section_filter_row)

            section_grid = GridLayout(cols=1, spacing=5, size_hint_y=None, padding=5)
            section_grid.bind(minimum_height=section_grid.setter("height"))
            section_box.add_widget(section_grid)

            def _configure_breaker_filter(selected_category):
                is_breaker_category = _is_breaker_element_category(selected_category)
                if is_breaker_category:
                    breaker_filter_label.size_hint_x = 0.23
                    breaker_filter_label.opacity = 1
                    breaker_filter_spinner.size_hint_x = 0.22
                    breaker_filter_spinner.opacity = 1
                    breaker_filter_spinner.disabled = False
                    breaker_options = list(
                        app_instance._get_breaker_categories_for_element_type(
                            selected_category
                        )
                        or []
                    )
                    for model in all_models_subset:
                        if model[1] != selected_category:
                            continue
                        breaker_category = str(model[6] or "").strip()
                        if not breaker_category:
                            continue
                        if _match_breaker_category_option(
                            breaker_category, breaker_options
                        ):
                            continue
                        breaker_options.append(breaker_category)
                    values = [all_option] + breaker_options
                    current = _match_breaker_category_option(
                        breaker_filter_spinner.text, values
                    )
                    breaker_filter_spinner.values = values
                    breaker_filter_spinner.text = current or all_option
                else:
                    breaker_filter_label.size_hint_x = 0.0
                    breaker_filter_label.opacity = 0
                    breaker_filter_spinner.size_hint_x = 0.0
                    breaker_filter_spinner.opacity = 0
                    breaker_filter_spinner.disabled = True
                    breaker_filter_spinner.values = [all_option]
                    breaker_filter_spinner.text = all_option

            def _render_selected():
                section_grid.clear_widgets()
                section_models = _filter_models_by_section_selection(
                    all_models_subset,
                    section_filter_spinner.text,
                    breaker_filter_spinner.text,
                    all_option,
                )
                _render_cards(section_grid, section_models, allowed_categories)

            section_filter_spinner.bind(
                text=lambda _spinner, text: (
                    _configure_breaker_filter(text),
                    _persist_model_filters(
                        family_key, section_filter_spinner, breaker_filter_spinner
                    ),
                    _render_selected(),
                )
            )
            breaker_filter_spinner.bind(
                text=lambda *_args: (
                    _persist_model_filters(
                        family_key, section_filter_spinner, breaker_filter_spinner
                    ),
                    _render_selected(),
                )
            )
            default_filter = all_option
            # Large datasets render much faster when a single category is shown first.
            if len(all_models_subset) > 120 and allowed_categories:
                default_filter = allowed_categories[0]

            saved_family_state = saved_model_filters.get(family_key, {})
            saved_category = saved_family_state.get("category")
            if saved_category in section_filter_values:
                section_filter_spinner.text = saved_category
            else:
                section_filter_spinner.text = default_filter
            _configure_breaker_filter(section_filter_spinner.text)
            saved_breaker = saved_family_state.get("breaker_category")
            if saved_breaker in breaker_filter_spinner.values:
                breaker_filter_spinner.text = saved_breaker
            else:
                breaker_filter_spinner.text = all_option
            _persist_model_filters(
                family_key, section_filter_spinner, breaker_filter_spinner
            )
            _render_selected()
            return section_box

        elements_section = render_section(
            S["MESSAGES"].get("ELEMENT_MODELS_SECTION", "Μοντέλα Στοιχείων"),
            models_by_family["elements"],
            element_types,
            (element_types[0] if element_types else None),
            "elements",
        )
        grid.add_widget(elements_section)

        if not models:
            grid.add_widget(
                Label(
                    text=S["MESSAGES"].get("NO_MODELS", "No models"),
                    size_hint_y=None,
                    height=40,
                )
            )

    render_models()

    scroll.add_widget(grid)
    main_layout.add_widget(scroll)

    # Close button
    close_btn = Button(text=S["BUTTONS"]["CLOSE"], size_hint_y=0.1)
    close_btn.bind(
        on_press=lambda *_: _dismiss_popup_and_close_child(app_instance, popup)
    )
    main_layout.add_widget(close_btn)

    popup.content = main_layout
    popup.open()


def show_subelement_management_popup(app_instance, parent_popup=None):
    """Show a dedicated management popup for subelement models."""

    def _open_popup():
        _show_subelement_management_popup_internal(app_instance, parent_popup)

    _run_with_optional_loading(
        app_instance,
        _open_popup,
        S["MESSAGES"].get(
            "LOADING_SUBELEMENT_MODELS", "Φόρτωση μοντέλων υποστοιχείων..."
        ),
    )


def _show_subelement_management_popup_internal(app_instance, parent_popup=None):
    """Build and open the dedicated popup for subelement models."""
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.gridlayout import GridLayout
    from kivy.uix.label import Label
    from kivy.uix.popup import Popup
    from kivy.uix.scrollview import ScrollView

    c = app_instance.conn.cursor()
    subelement_types = list(getattr(app_instance, "TRANSFORMER_SUBELEMENT_TYPES", []))
    if not subelement_types:
        show_message_popup(
            S["TITLES"].get("ERROR", "Σφάλμα"),
            S["MESSAGES"].get(
                "NO_SUBELEMENT_TYPES",
                "Δεν έχουν οριστεί τύποι υποστοιχείων.",
            ),
        )
        return

    placeholders = ",".join(["?"] * len(subelement_types))
    c.execute(
        f"""
        SELECT id, element_category, model_name, manufacturer, maintenance_cycle,
               installation_space, breaker_category, manual_pdf, power_mva, onedrive_manual_link
        FROM element_models
        WHERE element_category IN ({placeholders})
        ORDER BY element_category, model_name
        """,
        subelement_types,
    )
    models = c.fetchall() or []
    model_ids = [row[0] for row in models]
    prefetched_usage_counts_by_model = _fetch_active_usage_counts(c, model_ids)
    models_by_type = {}
    for model_row in models:
        models_by_type.setdefault(model_row[1], []).append(model_row)

    def _parent_families_for(subelement_type):
        helper = getattr(app_instance, "_get_subelement_parent_families", None)
        if callable(helper):
            try:
                families = list(helper(subelement_type) or [])
                if families:
                    return families
            except Exception:
                pass
        return [S["MESSAGES"].get("TRANSFORMER_FAMILY_LABEL", "Μετασχηματιστής")]

    family_groups = {}
    for subelement_type in subelement_types:
        for family_name in _parent_families_for(subelement_type):
            family_groups.setdefault(family_name, []).append(subelement_type)
    if not family_groups:
        family_groups[
            S["MESSAGES"].get("TRANSFORMER_FAMILY_LABEL", "Μετασχηματιστής")
        ] = list(subelement_types)

    popup = Popup(
        title=S["MESSAGES"].get(
            "SUBELEMENT_MANAGEMENT_TITLE", "Διαχείριση Υποστοιχείων"
        ),
        size_hint=(0.95, 0.92),
    )
    main_layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    header = BoxLayout(size_hint_y=None, height=46, spacing=8)
    header.add_widget(
        Label(
            text=S["MESSAGES"].get(
                "SUBELEMENT_MANAGEMENT_HINT",
                "Τα υποστοιχεία ανήκουν σε γονικές οικογένειες και διαχειρίζονται ξεχωριστά.",
            ),
            size_hint_x=0.72,
        )
    )
    add_btn = Button(
        text=S["MESSAGES"].get(
            "ADD_SUBELEMENT_MODEL_BTN", "+ Προσθήκη Μοντέλου Υποστοιχείου"
        ),
        size_hint_x=0.28,
    )
    add_btn.bind(
        on_press=lambda _x: show_add_model_popup(
            app_instance,
            popup,
            category=subelement_types[0],
        )
    )
    header.add_widget(add_btn)
    main_layout.add_widget(header)

    summary = Label(
        text=S["MESSAGES"].get(
            "SUBELEMENT_PARENT_FAMILIES_LABEL",
            "Γονικές οικογένειες",
        ),
        size_hint_y=None,
        height=30,
        bold=True,
    )
    main_layout.add_widget(summary)

    scroll = ScrollView(bar_width=10, scroll_type=["bars", "content"])
    grid = GridLayout(cols=1, spacing=8, size_hint_y=None, padding=5)
    grid.bind(minimum_height=grid.setter("height"))

    for family_name, family_types in family_groups.items():
        family_box = BoxLayout(
            orientation="vertical",
            size_hint_y=None,
            spacing=8,
            padding=8,
        )
        family_box.bind(minimum_height=family_box.setter("height"))

        family_header = BoxLayout(size_hint_y=None, height=38, spacing=8)
        family_header.add_widget(
            Label(
                text=f"[b]{family_name}[/b] | Τύποι: {len(family_types)}",
                markup=True,
                size_hint_x=0.62,
            )
        )
        family_add_btn = Button(
            text=S["MESSAGES"].get(
                "ADD_SUBELEMENT_MODEL_BTN", "+ Προσθήκη Μοντέλου Υποστοιχείου"
            ),
            size_hint_x=0.38,
        )

        def _open_add_for_family(_x, p=popup, types_for_family=tuple(family_types)):
            show_add_model_popup(
                app_instance,
                p,
                category=(types_for_family[0] if types_for_family else None),
            )

        family_add_btn.bind(on_press=_open_add_for_family)
        family_header.add_widget(family_add_btn)
        family_box.add_widget(family_header)

        family_hint = Label(
            text=f"{S['MESSAGES'].get('SUBELEMENT_PARENT_FAMILIES_LABEL', 'Γονικές οικογένειες')}: {family_name}",
            size_hint_y=None,
            height=28,
        )
        family_box.add_widget(family_hint)

        for subelement_type in family_types:
            type_models = list(models_by_type.get(subelement_type, []))
            usage_counts_by_model = {}
            type_usage_total = 0
            for model_row in type_models:
                model_id = model_row[0]
                model_usage_count = int(
                    prefetched_usage_counts_by_model.get(model_id, 0) or 0
                )
                usage_counts_by_model[model_id] = model_usage_count
                type_usage_total += model_usage_count

            type_box = BoxLayout(
                orientation="vertical",
                size_hint_y=None,
                spacing=6,
                padding=8,
            )
            type_box.bind(minimum_height=type_box.setter("height"))

            top_row = BoxLayout(size_hint_y=None, height=34, spacing=8)
            top_row.add_widget(
                Label(
                    text=(
                        f"[b]{subelement_type}[/b] | "
                        f"Μοντέλα: {len(type_models)} | Σε χρήση: {type_usage_total}"
                    ),
                    markup=True,
                    size_hint_x=0.58,
                )
            )
            top_row.add_widget(
                Label(
                    text=f"{S['MESSAGES'].get('SUBELEMENT_PARENT_FAMILIES_LABEL', 'Γονικές οικογένειες')}: {family_name}",
                    size_hint_x=0.42,
                )
            )
            type_box.add_widget(top_row)

            if not type_models:
                type_box.add_widget(
                    Label(
                        text=S["MESSAGES"].get(
                            "NO_MODELS_FOR_SUBELEMENT",
                            "Δεν υπάρχουν καταχωρημένα μοντέλα για αυτόν τον τύπο.",
                        ),
                        size_hint_y=None,
                        height=32,
                    ),
                )
                family_box.add_widget(type_box)
                continue

            for (
                model_id,
                category,
                model_name,
                manufacturer,
                cycle,
                space,
                breaker_cat,
                manual_pdf,
                power_mva,
                onedrive_manual_link,
            ) in type_models:
                model_box = BoxLayout(
                    size_hint_y=None, height=92, spacing=5, orientation="vertical"
                )
                header_row = BoxLayout(size_hint_y=None, height=30, spacing=5)
                usage_count = usage_counts_by_model.get(model_id, 0)
                header_row.add_widget(
                    _build_subelement_context_tags(
                        category,
                        installation_space=space,
                        manufacturer=manufacturer,
                        app_instance=app_instance,
                    )
                )
                model_label_box = BoxLayout(size_hint_x=0.28, spacing=3)
                model_label_box.add_widget(
                    Label(
                        text=f"{model_name} (σε χρήση: {usage_count})",
                        bold=True,
                        size_hint_x=1,
                        halign="left",
                        valign="middle",
                        shorten=True,
                        shorten_from="right",
                    )
                )
                header_row.add_widget(model_label_box)
                header_row.add_widget(
                    Label(
                        text=f"Γονέας: {family_name}",
                        size_hint_x=0.08,
                    )
                )
                btn_box = BoxLayout(size_hint_x=0.36, spacing=4)
                list_btn = Button(text=S["BUTTONS"]["LIST"], size_hint_x=0.25)
                list_btn.bind(
                    on_press=lambda _x, mid=model_id, mname=model_name: (
                        show_model_usages(app_instance, mid, mname)
                    )
                )
                btn_box.add_widget(list_btn)
                manual_label = (
                    S["MESSAGES"].get("MANUAL_LABEL", "Manual")
                    if (manual_pdf and os.path.exists(manual_pdf))
                    or onedrive_manual_link
                    else S["MESSAGES"].get("ADD_MANUAL", "Προσθήκη Manual")
                )
                manual_btn = Button(text=manual_label, size_hint_x=0.25)
                manual_btn.bind(
                    on_press=lambda _x, mid=model_id, path=manual_pdf, link=onedrive_manual_link, p=popup: (
                        _handle_manual_pdf(app_instance, mid, path, link, p)
                    )
                )
                btn_box.add_widget(manual_btn)
                edit_btn = IconOnlyButton(
                    icon_type="edit",
                    icon_color=(0.2, 0.6, 1, 1),
                    size=(45, 45),
                )
                edit_btn.bind(
                    on_press=lambda _x, mid=model_id: show_edit_model_popup(
                        app_instance, mid, popup
                    )
                )
                btn_box.add_widget(edit_btn)
                delete_btn = IconOnlyButton(
                    icon_type="delete",
                    icon_color=(1, 0.0, 0.0, 1),
                    size=(40, 40),
                )
                delete_btn.bind(
                    on_press=lambda _x, mid=model_id: delete_model(
                        app_instance, mid, popup
                    )
                )
                btn_box.add_widget(delete_btn)
                header_row.add_widget(btn_box)
                model_box.add_widget(header_row)

                details_text = (
                    f"Κατασκευαστής: {manufacturer or '-'} | Κύκλος: {cycle if cycle is not None else '-'} έτη"
                    f" | Χώρος: {space or '-'}"
                )
                if power_mva is not None:
                    details_text += f" | Ισχ.: {power_mva} MVA"
                if breaker_cat:
                    details_text += f" | Κατηγορία: {breaker_cat}"
                model_box.add_widget(
                    Label(text=details_text, size_hint_y=None, height=32)
                )
                type_box.add_widget(model_box)

            family_box.add_widget(type_box)

        grid.add_widget(family_box)

    scroll.add_widget(grid)
    main_layout.add_widget(scroll)

    bottom_actions = BoxLayout(size_hint_y=None, height=44, spacing=8)

    if parent_popup is not None:
        back_btn = Button(text=S["BUTTONS"].get("BACK", "Πίσω"))
        back_btn.bind(
            on_press=lambda *_: _dismiss_popup_and_close_child(
                app_instance,
                popup,
                close_child_window=False,
            )
        )
        bottom_actions.add_widget(back_btn)

    close_btn = Button(text=S["BUTTONS"]["CLOSE"])
    close_btn.bind(
        on_press=lambda *_: _dismiss_popup_and_close_child(
            app_instance,
            popup,
            close_child_window=(parent_popup is None),
        )
    )
    bottom_actions.add_widget(close_btn)
    main_layout.add_widget(bottom_actions)

    popup.content = main_layout
    popup.open()


def show_add_model_popup(app_instance, parent_popup=None, category=None, callback=None):
    """Show add new model popup

    Args:
        app_instance: The app instance with conn and ELEMENT_TYPES
        parent_popup: Parent popup to dismiss after save (optional)
        category: Pre-selected category (optional)
        callback: Function to call after successful save (optional)
    """
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.label import Label
    from kivy.uix.popup import Popup
    from kivy.uix.scrollview import ScrollView
    from kivy.uix.spinner import Spinner
    from kivy.uix.textinput import TextInput

    subelement_types = list(getattr(app_instance, "TRANSFORMER_SUBELEMENT_TYPES", []))
    element_types = [
        cat
        for cat in getattr(app_instance, "MODEL_CATEGORIES", app_instance.ELEMENT_TYPES)
        if cat not in subelement_types
    ]
    is_subelement_family = category in subelement_types
    popup_title = (
        S["MESSAGES"].get("ADD_SUBELEMENT_TITLE", "Προσθήκη Υποστοιχείου")
        if is_subelement_family
        else S["MESSAGES"].get("ADD_MODEL_TITLE", "Προσθήκη Νέου Μοντέλου")
    )
    popup = Popup(
        title=popup_title,
        size_hint=(0.8, 0.8),
    )
    main_layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    scroll = ScrollView(bar_width=10, scroll_type=["bars", "content"])
    layout = BoxLayout(orientation="vertical", size_hint_y=None, padding=5, spacing=8)
    layout.bind(minimum_height=layout.setter("height"))

    # Category
    layout.add_widget(
        Label(
            text=(
                "Κατηγορία Υποστοιχείου:"
                if is_subelement_family
                else "Κατηγορία Στοιχείου:"
            ),
            size_hint_y=None,
            height=30,
        )
    )
    category_spinner = Spinner(
        text=(
            category
            if category
            and category
            in (subelement_types if is_subelement_family else element_types)
            else (
                subelement_types[0]
                if is_subelement_family and subelement_types
                else element_types[0]
                if element_types
                else category
            )
        ),
        values=(subelement_types if is_subelement_family else element_types),
        size_hint_y=None,
        height=40,
    )
    layout.add_widget(category_spinner)

    # Model name
    layout.add_widget(Label(text="Όνομα Μοντέλου:", size_hint_y=None, height=30))
    model_name_input = TextInput(
        hint_text="Όνομα Μοντέλου", size_hint_y=None, height=40, multiline=False
    )
    layout.add_widget(model_name_input)

    # Breaker category (conditional - placed early for better UX)
    breaker_label = Label(text="Κατηγορία Διακόπτη:", size_hint_y=None, height=30)
    initial_breaker_categories = app_instance._get_breaker_categories_for_element_type(
        category_spinner.text
    )
    breaker_spinner = Spinner(
        text=initial_breaker_categories[0] if initial_breaker_categories else "SF6",
        values=initial_breaker_categories,
        size_hint_y=None,
        height=40,
    )

    # SF6 capacity (kg) - only for SF6 breaker models
    sf6_capacity_label = Label(
        text="Χωρητικότητα SF6 (kg):", size_hint_y=None, height=30
    )
    sf6_capacity_input = TextInput(
        hint_text="kg", size_hint_y=None, height=40, multiline=False
    )
    sf6_multiple_valves_label = Label(
        text="Διακόπτης με πολλαπλά βαλβίδια SF6:", size_hint_y=None, height=30
    )
    from kivy.uix.checkbox import CheckBox

    sf6_multiple_valves_checkbox = CheckBox(active=False)
    sf6_multiple_valves_checkbox.size_hint = (None, None)
    sf6_multiple_valves_checkbox.size = (28, 28)
    sf6_multiple_valves_checkbox.color = (0, 0, 0, 1)
    sf6_multiple_valves_row = BoxLayout(
        orientation="horizontal",
        size_hint_y=None,
        height=36,
        spacing=10,
        padding=(0, 0, 0, 0),
    )
    sf6_multiple_valves_row.add_widget(sf6_multiple_valves_label)
    sf6_multiple_valves_row.add_widget(sf6_multiple_valves_checkbox)

    # Manufacturer
    layout.add_widget(Label(text="Κατασκευαστής:", size_hint_y=None, height=30))
    manufacturer_input = TextInput(
        hint_text="Κατασκευαστής", size_hint_y=None, height=40, multiline=False
    )
    layout.add_widget(manufacturer_input)

    # Rated power (MVA)
    layout.add_widget(
        Label(text="Ονομαστική Ισχύς (MVA):", size_hint_y=None, height=30)
    )
    power_input = TextInput(
        hint_text="MVA", size_hint_y=None, height=40, multiline=False
    )
    layout.add_widget(power_input)

    # Maintenance cycle
    layout.add_widget(
        Label(text="Κύκλος Συντήρησης (έτη):", size_hint_y=None, height=30)
    )
    cycle_input = TextInput(
        hint_text="Αριθμός ετών", size_hint_y=None, height=40, multiline=False
    )
    layout.add_widget(cycle_input)

    # Installation space
    layout.add_widget(Label(text="Χώρος Εγκατάστασης:", size_hint_y=None, height=30))
    space_spinner = Spinner(
        text="Εξωτερικός",
        values=["Εσωτερικός", "Εξωτερικός"],
        size_hint_y=None,
        height=40,
    )
    layout.add_widget(space_spinner)

    extra_fields_box = BoxLayout(
        orientation="vertical", size_hint_y=None, padding=0, spacing=8
    )
    extra_fields_box.bind(minimum_height=extra_fields_box.setter("height"))
    layout.add_widget(extra_fields_box)
    extra_field_inputs = {}

    def on_category_change(spinner, text):
        # Remove breaker fields if they exist
        if breaker_label in layout.children:
            layout.remove_widget(breaker_label)
            layout.remove_widget(breaker_spinner)
        if sf6_capacity_label in layout.children:
            layout.remove_widget(sf6_capacity_label)
            layout.remove_widget(sf6_capacity_input)
        if sf6_multiple_valves_row in layout.children:
            layout.remove_widget(sf6_multiple_valves_row)

        # Add them back only if circuit breaker is selected
        if text in [ELEM_BREAKER_MT, ELEM_BREAKER_YT]:
            breaker_categories = app_instance._get_breaker_categories_for_element_type(
                text
            )
            breaker_spinner.values = breaker_categories
            if breaker_spinner.text not in breaker_categories:
                breaker_spinner.text = (
                    breaker_categories[0] if breaker_categories else "SF6"
                )
            idx = layout.children.index(model_name_input)
            layout.add_widget(breaker_spinner, index=idx)
            layout.add_widget(breaker_label, index=idx + 1)
            if _is_sf6_breaker_category(breaker_spinner.text):
                layout.add_widget(sf6_capacity_input, index=idx)
                layout.add_widget(sf6_capacity_label, index=idx + 1)
                layout.add_widget(sf6_multiple_valves_row, index=idx + 2)

        _build_model_extra_inputs(
            extra_fields_box,
            text,
            extra_field_inputs,
            breaker_category=breaker_spinner.text,
        )

    def on_breaker_category_change(_spinner, _text):
        if sf6_capacity_label in layout.children:
            layout.remove_widget(sf6_capacity_label)
            layout.remove_widget(sf6_capacity_input)
        if sf6_multiple_valves_row in layout.children:
            layout.remove_widget(sf6_multiple_valves_row)
        if category_spinner.text in [
            ELEM_BREAKER_MT,
            ELEM_BREAKER_YT,
        ] and _is_sf6_breaker_category(breaker_spinner.text):
            idx = layout.children.index(model_name_input)
            layout.add_widget(sf6_capacity_input, index=idx)
            layout.add_widget(sf6_capacity_label, index=idx + 1)
            layout.add_widget(sf6_multiple_valves_row, index=idx + 2)
        _build_model_extra_inputs(
            extra_fields_box,
            category_spinner.text,
            extra_field_inputs,
            breaker_category=breaker_spinner.text,
        )

    category_spinner.bind(text=on_category_change)
    breaker_spinner.bind(text=on_breaker_category_change)
    on_category_change(category_spinner, category_spinner.text)

    scroll.add_widget(layout)
    main_layout.add_widget(scroll)

    # Buttons
    buttons_layout = BoxLayout(size_hint_y=0.15, spacing=10)

    def save_model():
        if not model_name_input.text.strip():
            show_message_popup(
                S["TITLES"]["ERROR"], S["MESSAGES"]["MODEL_NAME_REQUIRED"]
            )
            return

        try:
            cycle = int(cycle_input.text) if cycle_input.text.strip() else 0
        except ValueError:
            show_message_popup(
                S["TITLES"]["ERROR"], S["MESSAGES"]["MODEL_SERVICE_CYCLE_NUM"]
            )
            return

        # parse rated power
        power_val = None
        if power_input.text.strip():
            try:
                power_val = float(power_input.text.strip())
            except ValueError:
                show_message_popup(
                    S["TITLES"]["ERROR"], S["MESSAGES"]["MODEL_POWER_NUM"]
                )
                return

        breaker_cat = (
            breaker_spinner.text
            if category_spinner.text in [ELEM_BREAKER_MT, ELEM_BREAKER_YT]
            else ""
        )

        try:
            extra_values = _collect_model_extra_values(
                category_spinner.text, extra_field_inputs
            )
        except ValueError as exc:
            show_message_popup(S["TITLES"]["ERROR"], str(exc))
            return

        extra_values, power_val = _apply_breaker_model_defaults(
            category_spinner.text,
            model_name_input.text.strip(),
            extra_values,
            power_val,
        )

        sf6_capacity_val = None
        sf6_multiple_valves_val = _coerce_bool_flag(
            getattr(sf6_multiple_valves_checkbox, "active", False)
        )
        if _is_sf6_breaker_category(breaker_cat):
            if not sf6_capacity_input.text.strip():
                show_message_popup(
                    "Σφάλμα",
                    "Η χωρητικότητα SF6 (kg) είναι υποχρεωτική για μοντέλα SF6!",
                )
                return
            try:
                sf6_capacity_val = float(sf6_capacity_input.text.strip())
            except ValueError:
                show_message_popup(
                    "Σφάλμα", "Η χωρητικότητα SF6 πρέπει να είναι αριθμός!"
                )
                return

        c = app_instance.conn.cursor()
        try:
            c.execute(
                "INSERT INTO element_models (element_category, model_name, manufacturer, maintenance_cycle, installation_space, breaker_category, sf6_capacity_kg, power_mva, connection_group, rated_voltage_hv_lv, mounting, specification, bil_hv_lv_kv, total_weight_kg, oil_weight_kg, oil_capacity_l, rated_normal_current_a, rated_short_circuit_breaking_current_ka, short_circuit_duration_s, making_capacity_ka, sf6_pressure_rated_bar, sf6_multiple_valves, drive_mechanism, rated_short_circuit_making_current_ka, cubicle, onedrive_manual_link) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    category_spinner.text,
                    model_name_input.text.strip(),
                    manufacturer_input.text.strip(),
                    cycle,
                    space_spinner.text,
                    breaker_cat,
                    sf6_capacity_val,
                    power_val,
                    extra_values.get("connection_group"),
                    extra_values.get("rated_voltage_hv_lv"),
                    extra_values.get("mounting"),
                    extra_values.get("specification"),
                    extra_values.get("bil_hv_lv_kv"),
                    extra_values.get("total_weight_kg"),
                    extra_values.get("oil_weight_kg"),
                    extra_values.get("oil_capacity_l"),
                    extra_values.get("rated_normal_current_a"),
                    extra_values.get("rated_short_circuit_breaking_current_ka"),
                    extra_values.get("short_circuit_duration_s"),
                    extra_values.get("making_capacity_ka"),
                    extra_values.get("sf6_pressure_rated_bar"),
                    int(sf6_multiple_valves_val),
                    extra_values.get("drive_mechanism"),
                    extra_values.get("rated_short_circuit_making_current_ka"),
                    extra_values.get("cubicle"),
                    None,
                ),
            )
            app_instance.conn.commit()
            model_id = c.lastrowid
            app_instance._append_change_log(
                "insert",
                "element_models",
                {
                    "id": model_id,
                    "element_category": category_spinner.text,
                    "model_name": model_name_input.text.strip(),
                    "manufacturer": manufacturer_input.text.strip(),
                    "maintenance_cycle": cycle,
                    "installation_space": space_spinner.text,
                    "breaker_category": breaker_cat,
                    "sf6_capacity_kg": sf6_capacity_val,
                    "power_mva": power_val,
                    "connection_group": extra_values.get("connection_group"),
                    "rated_voltage_hv_lv": extra_values.get("rated_voltage_hv_lv"),
                    "mounting": extra_values.get("mounting"),
                    "specification": extra_values.get("specification"),
                    "bil_hv_lv_kv": extra_values.get("bil_hv_lv_kv"),
                    "total_weight_kg": extra_values.get("total_weight_kg"),
                    "oil_weight_kg": extra_values.get("oil_weight_kg"),
                    "oil_capacity_l": extra_values.get("oil_capacity_l"),
                    "rated_normal_current_a": extra_values.get(
                        "rated_normal_current_a"
                    ),
                    "rated_short_circuit_breaking_current_ka": extra_values.get(
                        "rated_short_circuit_breaking_current_ka"
                    ),
                    "short_circuit_duration_s": extra_values.get(
                        "short_circuit_duration_s"
                    ),
                    "making_capacity_ka": extra_values.get("making_capacity_ka"),
                    "sf6_pressure_rated_bar": extra_values.get(
                        "sf6_pressure_rated_bar"
                    ),
                    "sf6_multiple_valves": int(sf6_multiple_valves_val),
                    "drive_mechanism": extra_values.get("drive_mechanism"),
                    "rated_short_circuit_making_current_ka": extra_values.get(
                        "rated_short_circuit_making_current_ka"
                    ),
                    "cubicle": extra_values.get("cubicle"),
                    "onedrive_manual_link": None,
                },
            )
            popup.dismiss()

            # Handle different callback scenarios
            if callback:
                show_message_popup(
                    "Επιτυχία", "Το μοντέλο προστέθηκε!", callback=callback
                )
            elif parent_popup:
                parent_popup.dismiss()
                show_message_popup(
                    "Επιτυχία",
                    "Το μοντέλο προστέθηκε!",
                    callback=_get_post_save_model_management_callback(
                        app_instance, category_spinner.text, parent_popup
                    ),
                )
            else:
                show_message_popup(S["TITLES"]["SUCCESS"], S["MESSAGES"]["MODEL_ADDED"])
        except Exception as e:
            show_message_popup(
                S["TITLES"]["ERROR"], f"Σφάλμα κατά την αποθήκευση: {str(e)}"
            )

    save_btn = Button(text=S["BUTTONS"]["SAVE"])
    save_btn.bind(on_press=lambda x: save_model())
    buttons_layout.add_widget(save_btn)

    cancel_btn = Button(text=S["BUTTONS"]["CANCEL"])
    cancel_btn.bind(on_press=popup.dismiss)
    buttons_layout.add_widget(cancel_btn)

    main_layout.add_widget(buttons_layout)
    popup.content = main_layout
    popup.open()


def show_edit_model_popup(app_instance, model_id, parent_popup):
    """Show edit model popup"""
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.label import Label
    from kivy.uix.popup import Popup
    from kivy.uix.scrollview import ScrollView
    from kivy.uix.spinner import Spinner
    from kivy.uix.textinput import TextInput

    c = app_instance.conn.cursor()
    c.execute(
        "SELECT element_category, model_name, manufacturer, maintenance_cycle, installation_space, breaker_category, sf6_capacity_kg, power_mva, onedrive_manual_link, connection_group, rated_voltage_hv_lv, mounting, specification, bil_hv_lv_kv, total_weight_kg, oil_weight_kg, oil_capacity_l, rated_normal_current_a, rated_short_circuit_breaking_current_ka, short_circuit_duration_s, making_capacity_ka, sf6_pressure_rated_bar, sf6_multiple_valves, drive_mechanism, rated_short_circuit_making_current_ka, cubicle FROM element_models WHERE id=?",
        (model_id,),
    )
    model = c.fetchone()

    if not model:
        show_message_popup(S["TITLES"]["ERROR"], S["MESSAGES"]["MODEL_NOT_FOUND"])
        return

    (
        category,
        model_name,
        manufacturer,
        cycle,
        space,
        breaker_cat,
        sf6_capacity,
        power_mva,
        onedrive_manual_link,
        connection_group,
        rated_voltage_hv_lv,
        mounting,
        specification,
        bil_hv_lv_kv,
        total_weight_kg,
        oil_weight_kg,
        oil_capacity_l,
        rated_normal_current_a,
        rated_short_circuit_breaking_current_ka,
        short_circuit_duration_s,
        making_capacity_ka,
        sf6_pressure_rated_bar,
        sf6_multiple_valves,
        drive_mechanism,
        rated_short_circuit_making_current_ka,
        cubicle,
    ) = model

    subelement_types = list(getattr(app_instance, "TRANSFORMER_SUBELEMENT_TYPES", []))
    element_types = [
        cat
        for cat in getattr(app_instance, "MODEL_CATEGORIES", app_instance.ELEMENT_TYPES)
        if cat not in subelement_types
    ]
    is_subelement_family = category in subelement_types
    popup_title = (
        f"{S['MESSAGES'].get('EDIT_SUBELEMENT_MODEL_TITLE', 'Επεξεργασία Μοντέλου Υποστοιχείου')}: {model_name}"
        if is_subelement_family
        else f"Επεξεργασία: {model_name}"
    )
    popup = Popup(title=popup_title, size_hint=(0.8, 0.8))
    main_layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    scroll = ScrollView(bar_width=10, scroll_type=["bars", "content"])
    layout = BoxLayout(orientation="vertical", size_hint_y=None, padding=5, spacing=8)
    layout.bind(minimum_height=layout.setter("height"))

    # Category
    layout.add_widget(
        Label(
            text=(
                "Κατηγορία Υποστοιχείου:"
                if is_subelement_family
                else "Κατηγορία Στοιχείου:"
            ),
            size_hint_y=None,
            height=30,
        )
    )
    category_spinner = Spinner(
        text=category,
        values=(subelement_types if is_subelement_family else element_types),
        size_hint_y=None,
        height=40,
    )
    layout.add_widget(category_spinner)

    # Model name
    layout.add_widget(Label(text="Όνομα Μοντέλου:", size_hint_y=None, height=30))
    model_name_input = TextInput(
        text=model_name, size_hint_y=None, height=40, multiline=False
    )
    layout.add_widget(model_name_input)

    # Manufacturer
    layout.add_widget(Label(text="Κατασκευαστής:", size_hint_y=None, height=30))
    manufacturer_input = TextInput(
        text=manufacturer or "", size_hint_y=None, height=40, multiline=False
    )
    layout.add_widget(manufacturer_input)

    # Rated power (MVA)
    layout.add_widget(
        Label(text="Ονομαστική Ισχύς (MVA):", size_hint_y=None, height=30)
    )
    power_input = TextInput(
        text=str(power_mva) if power_mva is not None else "",
        size_hint_y=None,
        height=40,
        multiline=False,
    )
    layout.add_widget(power_input)

    # Maintenance cycle
    layout.add_widget(
        Label(text="Κύκλος Συντήρησης (έτη):", size_hint_y=None, height=30)
    )
    cycle_input = TextInput(
        text=str(cycle), size_hint_y=None, height=40, multiline=False
    )
    layout.add_widget(cycle_input)

    # Installation space
    layout.add_widget(Label(text="Χώρος Εγκατάστασης:", size_hint_y=None, height=30))
    space_spinner = Spinner(
        text=space or "Εξωτερικός",
        values=["Εσωτερικός", "Εξωτερικός"],
        size_hint_y=None,
        height=40,
    )
    layout.add_widget(space_spinner)

    extra_fields_box = BoxLayout(
        orientation="vertical", size_hint_y=None, padding=0, spacing=8
    )
    extra_fields_box.bind(minimum_height=extra_fields_box.setter("height"))
    layout.add_widget(extra_fields_box)
    extra_field_inputs = {}
    model_extra_values = {
        "connection_group": connection_group,
        "rated_voltage_hv_lv": rated_voltage_hv_lv,
        "mounting": mounting,
        "specification": specification,
        "bil_hv_lv_kv": bil_hv_lv_kv,
        "total_weight_kg": total_weight_kg,
        "oil_weight_kg": oil_weight_kg,
        "oil_capacity_l": oil_capacity_l,
        "rated_normal_current_a": rated_normal_current_a,
        "rated_short_circuit_breaking_current_ka": rated_short_circuit_breaking_current_ka,
        "short_circuit_duration_s": short_circuit_duration_s,
        "making_capacity_ka": making_capacity_ka,
        "sf6_pressure_rated_bar": sf6_pressure_rated_bar,
        "sf6_multiple_valves": _coerce_bool_flag(sf6_multiple_valves),
        "drive_mechanism": drive_mechanism,
        "rated_short_circuit_making_current_ka": rated_short_circuit_making_current_ka,
        "cubicle": cubicle,
    }

    breaker_label = Label(text="Κατηγορία Διακόπτη:", size_hint_y=None, height=30)
    breaker_spinner = Spinner(text="SF6", values=["SF6"], size_hint_y=None, height=40)
    sf6_capacity_label = Label(
        text="Χωρητικότητα SF6 (kg):", size_hint_y=None, height=30
    )
    sf6_capacity_input = TextInput(
        text=str(sf6_capacity) if sf6_capacity is not None else "",
        size_hint_y=None,
        height=40,
        multiline=False,
    )
    sf6_multiple_valves_label = Label(
        text="Διακόπτης με πολλαπλά βαλβίδια SF6:", size_hint_y=None, height=30
    )
    from kivy.uix.checkbox import CheckBox

    sf6_multiple_valves_checkbox = CheckBox(
        active=_coerce_bool_flag(sf6_multiple_valves)
    )
    sf6_multiple_valves_checkbox.size_hint = (None, None)
    sf6_multiple_valves_checkbox.size = (28, 28)
    sf6_multiple_valves_checkbox.color = (0, 0, 0, 1)
    sf6_multiple_valves_row = BoxLayout(
        orientation="horizontal",
        size_hint_y=None,
        height=36,
        spacing=10,
        padding=(0, 0, 0, 0),
    )
    sf6_multiple_valves_row.add_widget(sf6_multiple_valves_label)
    sf6_multiple_valves_row.add_widget(sf6_multiple_valves_checkbox)

    def _sync_category_fields(selected_category):
        for widget in [
            sf6_capacity_label,
            sf6_capacity_input,
            sf6_multiple_valves_row,
            breaker_label,
            breaker_spinner,
        ]:
            if widget in layout.children:
                layout.remove_widget(widget)

        if selected_category in [ELEM_BREAKER_MT, ELEM_BREAKER_YT]:
            breaker_categories = app_instance._get_breaker_categories_for_element_type(
                selected_category
            )
            breaker_spinner.values = breaker_categories
            matched_breaker_cat = _match_breaker_category_option(
                breaker_cat,
                breaker_categories,
            )
            if matched_breaker_cat:
                breaker_spinner.text = matched_breaker_cat
            elif breaker_spinner.text not in breaker_categories:
                breaker_spinner.text = (
                    breaker_categories[0] if breaker_categories else "SF6"
                )

            insert_at = layout.children.index(extra_fields_box)
            layout.add_widget(breaker_spinner, index=insert_at)
            layout.add_widget(breaker_label, index=insert_at + 1)
            if _is_sf6_breaker_category(breaker_spinner.text):
                layout.add_widget(sf6_capacity_input, index=insert_at)
                layout.add_widget(sf6_capacity_label, index=insert_at + 1)
                layout.add_widget(sf6_multiple_valves_row, index=insert_at + 2)

        _build_model_extra_inputs(
            extra_fields_box,
            selected_category,
            extra_field_inputs,
            model_extra_values,
            breaker_category=breaker_spinner.text,
        )

    def _on_category_change(_spinner, text):
        _sync_category_fields(text)

    def _on_breaker_change(_spinner, text):
        if sf6_capacity_label in layout.children:
            layout.remove_widget(sf6_capacity_label)
            layout.remove_widget(sf6_capacity_input)
        if sf6_multiple_valves_row in layout.children:
            layout.remove_widget(sf6_multiple_valves_row)
        if category_spinner.text in [
            ELEM_BREAKER_MT,
            ELEM_BREAKER_YT,
        ] and _is_sf6_breaker_category(text):
            insert_at = layout.children.index(extra_fields_box)
            layout.add_widget(sf6_capacity_input, index=insert_at)
            layout.add_widget(sf6_capacity_label, index=insert_at + 1)
            layout.add_widget(sf6_multiple_valves_row, index=insert_at + 2)

    category_spinner.bind(text=_on_category_change)
    breaker_spinner.bind(text=_on_breaker_change)
    _sync_category_fields(category_spinner.text)

    scroll.add_widget(layout)
    main_layout.add_widget(scroll)

    # Buttons
    buttons_layout = BoxLayout(size_hint_y=0.15, spacing=10)

    def save_changes():
        if not model_name_input.text.strip():
            show_message_popup(
                S["TITLES"]["ERROR"], "Το όνομα μοντέλου είναι υποχρεωτικό!"
            )
            return

        try:
            cycle_val = int(cycle_input.text) if cycle_input.text.strip() else 0
        except ValueError:
            show_message_popup(
                S["TITLES"]["ERROR"], "Ο κύκλος συντήρησης πρέπει να είναι αριθμός!"
            )
            return

        # parse rated power
        power_val = None
        if power_input.text.strip():
            try:
                power_val = float(power_input.text.strip())
            except ValueError:
                show_message_popup(
                    S["TITLES"]["ERROR"], "Η ονομαστική ισχύς πρέπει να είναι αριθμός!"
                )
                return

        selected_category = category_spinner.text
        breaker_cat_val = (
            breaker_spinner.text
            if selected_category in [ELEM_BREAKER_MT, ELEM_BREAKER_YT]
            else ""
        )

        try:
            extra_values = _collect_model_extra_values(
                selected_category,
                extra_field_inputs,
                breaker_category=breaker_spinner.text,
            )
        except ValueError as exc:
            show_message_popup(S["TITLES"]["ERROR"], str(exc))
            return

        extra_values, power_val = _apply_breaker_model_defaults(
            selected_category,
            model_name_input.text.strip(),
            extra_values,
            power_val,
        )

        sf6_capacity_val = None
        sf6_multiple_valves_val = _coerce_bool_flag(
            getattr(sf6_multiple_valves_checkbox, "active", False)
        )
        if selected_category in [
            ELEM_BREAKER_MT,
            ELEM_BREAKER_YT,
        ] and _is_sf6_breaker_category(breaker_cat_val):
            if not sf6_capacity_input or not sf6_capacity_input.text.strip():
                show_message_popup(
                    "Σφάλμα",
                    "Η χωρητικότητα SF6 (kg) είναι υποχρεωτική για μοντέλα SF6!",
                )
                return
            try:
                sf6_capacity_val = float(sf6_capacity_input.text.strip())
            except ValueError:
                show_message_popup(
                    "Σφάλμα", "Η χωρητικότητα SF6 πρέπει να είναι αριθμός!"
                )
                return

        c = app_instance.conn.cursor()

        # Update the model
        c.execute(
            "UPDATE element_models SET element_category=?, model_name=?, manufacturer=?, maintenance_cycle=?, installation_space=?, breaker_category=?, sf6_capacity_kg=?, power_mva=?, onedrive_manual_link=?, connection_group=?, rated_voltage_hv_lv=?, mounting=?, specification=?, bil_hv_lv_kv=?, total_weight_kg=?, oil_weight_kg=?, oil_capacity_l=?, rated_normal_current_a=?, rated_short_circuit_breaking_current_ka=?, short_circuit_duration_s=?, making_capacity_ka=?, sf6_pressure_rated_bar=?, sf6_multiple_valves=?, drive_mechanism=?, rated_short_circuit_making_current_ka=?, cubicle=? WHERE id=?",
            (
                selected_category,
                model_name_input.text.strip(),
                manufacturer_input.text.strip(),
                cycle_val,
                space_spinner.text,
                breaker_cat_val,
                sf6_capacity_val,
                power_val,
                onedrive_manual_link,
                extra_values.get("connection_group"),
                extra_values.get("rated_voltage_hv_lv"),
                extra_values.get("mounting"),
                extra_values.get("specification"),
                extra_values.get("bil_hv_lv_kv"),
                extra_values.get("total_weight_kg"),
                extra_values.get("oil_weight_kg"),
                extra_values.get("oil_capacity_l"),
                extra_values.get("rated_normal_current_a"),
                extra_values.get("rated_short_circuit_breaking_current_ka"),
                extra_values.get("short_circuit_duration_s"),
                extra_values.get("making_capacity_ka"),
                extra_values.get("sf6_pressure_rated_bar"),
                int(sf6_multiple_valves_val),
                extra_values.get("drive_mechanism"),
                extra_values.get("rated_short_circuit_making_current_ka"),
                extra_values.get("cubicle"),
                model_id,
            ),
        )

        # Update all linked elements with the new model name
        new_model_display = model_name_input.text.strip()

        c.execute(
            "UPDATE elements SET model=?, manufacturer=?, maintenance_cycle=?, installation_space=?, power_mva=? WHERE element_model_id=?",
            (
                new_model_display,
                manufacturer_input.text.strip(),
                cycle_val,
                space_spinner.text,
                power_val,
                model_id,
            ),
        )

        app_instance.conn.commit()
        _sync_sf6_model_maintenance_data(
            app_instance.conn, model_id, bool(sf6_multiple_valves_val)
        )
        app_instance._append_change_log(
            "update",
            "element_models",
            {
                "id": model_id,
                "element_category": selected_category,
                "model_name": model_name_input.text.strip(),
                "manufacturer": manufacturer_input.text.strip(),
                "maintenance_cycle": cycle_val,
                "installation_space": space_spinner.text,
                "breaker_category": breaker_cat_val,
                "sf6_capacity_kg": sf6_capacity_val,
                "power_mva": power_val,
                "connection_group": extra_values.get("connection_group"),
                "rated_voltage_hv_lv": extra_values.get("rated_voltage_hv_lv"),
                "mounting": extra_values.get("mounting"),
                "specification": extra_values.get("specification"),
                "bil_hv_lv_kv": extra_values.get("bil_hv_lv_kv"),
                "total_weight_kg": extra_values.get("total_weight_kg"),
                "oil_weight_kg": extra_values.get("oil_weight_kg"),
                "oil_capacity_l": extra_values.get("oil_capacity_l"),
                "rated_normal_current_a": extra_values.get("rated_normal_current_a"),
                "rated_short_circuit_breaking_current_ka": extra_values.get(
                    "rated_short_circuit_breaking_current_ka"
                ),
                "short_circuit_duration_s": extra_values.get(
                    "short_circuit_duration_s"
                ),
                "making_capacity_ka": extra_values.get("making_capacity_ka"),
                "sf6_pressure_rated_bar": extra_values.get("sf6_pressure_rated_bar"),
                "sf6_multiple_valves": int(sf6_multiple_valves_val),
                "drive_mechanism": extra_values.get("drive_mechanism"),
                "rated_short_circuit_making_current_ka": extra_values.get(
                    "rated_short_circuit_making_current_ka"
                ),
                "cubicle": extra_values.get("cubicle"),
                "onedrive_manual_link": onedrive_manual_link,
            },
        )
        popup.dismiss()
        if parent_popup:
            parent_popup.dismiss()
        show_message_popup(
            "Επιτυχία",
            "Το μοντέλο και όλα τα συνδεδεμένα στοιχεία ενημερώθηκαν!",
            callback=_get_post_save_model_management_callback(
                app_instance, selected_category, parent_popup
            ),
        )

    save_btn = Button(text="Αποθήκευση")
    save_btn.bind(on_press=lambda x: save_changes())
    buttons_layout.add_widget(save_btn)

    cancel_btn = Button(text=S["BUTTONS"].get("CANCEL", "Ακύρωση"))
    cancel_btn.bind(on_press=popup.dismiss)
    buttons_layout.add_widget(cancel_btn)

    main_layout.add_widget(buttons_layout)
    popup.content = main_layout
    popup.open()


def _handle_manual_pdf(
    app_instance, model_id, manual_pdf, onedrive_manual_link=None, parent_popup=None
):
    has_local = bool(manual_pdf and os.path.exists(manual_pdf))
    has_link = bool(onedrive_manual_link and _is_web_url(onedrive_manual_link))

    if has_local or has_link:
        _show_manual_actions_popup(
            app_instance,
            model_id,
            manual_pdf,
            onedrive_manual_link,
            parent_popup,
        )
        return

    _select_manual_pdf(app_instance, model_id, parent_popup)


def _show_manual_actions_popup(
    app_instance, model_id, manual_pdf, onedrive_manual_link, parent_popup=None
):
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.label import Label
    from kivy.uix.popup import Popup

    has_local = bool(manual_pdf and os.path.exists(manual_pdf))
    has_link = bool(onedrive_manual_link and _is_web_url(onedrive_manual_link))

    popup = Popup(title="Manual Επιλογές", size_hint=(0.75, 0.45))
    layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    status_parts = []
    status_parts.append("Τοπικό: διαθέσιμο" if has_local else "Τοπικό: μη διαθέσιμο")
    status_parts.append("OneDrive: διαθέσιμο" if has_link else "OneDrive: μη διαθέσιμο")
    layout.add_widget(Label(text=" | ".join(status_parts), size_hint_y=0.25))

    buttons_row_1 = BoxLayout(size_hint_y=0.25, spacing=10)
    open_local_btn = Button(text="Άνοιγμα Τοπικού")
    open_local_btn.disabled = not has_local
    open_local_btn.bind(
        on_press=lambda _x: (popup.dismiss(), _open_manual_pdf(manual_pdf))
    )
    buttons_row_1.add_widget(open_local_btn)

    open_link_btn = Button(text="Άνοιγμα OneDrive")
    open_link_btn.disabled = not has_link
    open_link_btn.bind(
        on_press=lambda _x: (popup.dismiss(), _open_manual_link(onedrive_manual_link))
    )
    buttons_row_1.add_widget(open_link_btn)
    layout.add_widget(buttons_row_1)

    buttons_row_2 = BoxLayout(size_hint_y=0.25, spacing=10)
    replace_btn = Button(text="Αλλαγή / Αντικατάσταση")
    replace_btn.bind(
        on_press=lambda _x: (
            popup.dismiss(),
            _select_manual_pdf(app_instance, model_id, parent_popup),
        )
    )
    buttons_row_2.add_widget(replace_btn)

    close_btn = Button(text=S["BUTTONS"].get("CANCEL", "Ακύρωση"))
    close_btn.bind(on_press=popup.dismiss)
    buttons_row_2.add_widget(close_btn)
    layout.add_widget(buttons_row_2)

    popup.content = layout
    popup.open()


def _is_web_url(value):
    v = (value or "").strip().lower()
    return v.startswith("http://") or v.startswith("https://")


def _open_manual_link(url):
    link = (url or "").strip()
    if not _is_web_url(link):
        show_message_popup("Σφάλμα", "Μη έγκυρος σύνδεσμος OneDrive!")
        return False
    try:
        return webbrowser.open(link)
    except Exception as e:
        show_message_popup("Σφάλμα", f"Αποτυχία ανοίγματος συνδέσμου:\n{e}")
        return False


def _open_manual_pdf(pdf_path):
    """Open a model's manual (can be a file or folder)."""
    from reports import open_file as _open

    if not pdf_path or not os.path.exists(pdf_path):
        from popups import show_message_popup

        show_message_popup("Σφάλμα", "Το εγχειρίδιο δεν βρέθηκε!")
        return False

    # Works for both files and folders
    return _open(
        pdf_path,
        not_found_message="Το εγχειρίδιο δεν βρέθηκε!",
        error_prefix="Αποτυχία ανοίγματος εγχειριδίου:\n",
    )


def _select_manual_pdf(app_instance, model_id, parent_popup=None):
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.label import Label
    from kivy.uix.popup import Popup
    from kivy.uix.textinput import TextInput

    c = app_instance.conn.cursor()
    c.execute(
        "SELECT manual_pdf, onedrive_manual_link FROM element_models WHERE id=?",
        (model_id,),
    )
    row = c.fetchone() or (None, None)
    current_manual_pdf, current_onedrive_link = row

    popup = Popup(title="Επιλογή Manual (PDF/Φάκελος ή OneDrive)", size_hint=(0.9, 0.7))
    layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    path_label = Label(text="Τοπική διαδρομή PDF ή φακέλου:", size_hint_y=0.12)
    layout.add_widget(path_label)

    path_input = TextInput(
        text=current_manual_pdf or "",
        hint_text="C:\\...\\manual.pdf ή C:\\...\\folder",
        size_hint_y=0.12,
        multiline=False,
    )
    layout.add_widget(path_input)

    browse_btn = Button(text="Αναζήτηση Τοπικού Manual", size_hint_y=0.12)
    layout.add_widget(browse_btn)

    layout.add_widget(Label(text="Σύνδεσμος OneDrive (προαιρετικό):", size_hint_y=0.12))
    link_input = TextInput(
        text=current_onedrive_link or "",
        hint_text="https://...",
        size_hint_y=0.12,
        multiline=False,
    )
    layout.add_widget(link_input)

    buttons_layout = BoxLayout(size_hint_y=0.14, spacing=10)

    def browse_local_manual():
        try:
            fp = ask_open_file(
                title="Select Manual PDF", filetypes=(("PDF files", "*.pdf"),)
            )
        except Exception:
            fp = None
        if fp:
            path_input.text = fp

    browse_btn.bind(on_press=lambda _x: browse_local_manual())

    def save_file():
        file_path = path_input.text.strip() or None
        link_val = link_input.text.strip() or None

        if not file_path and not link_val:
            show_message_popup(
                "Σφάλμα", "Συμπληρώστε τοπικό manual ή σύνδεσμο OneDrive!"
            )
            return

        if file_path:
            if not os.path.exists(file_path):
                show_message_popup(
                    S["TITLES"]["ERROR"], "Το αρχείο/φάκελος δεν βρέθηκε!"
                )
                return

            # Accept either a PDF file or a directory
            if not os.path.isdir(file_path) and not file_path.lower().endswith(".pdf"):
                show_message_popup(
                    S["TITLES"]["ERROR"], "Παρακαλώ επιλέξτε αρχείο PDF ή φάκελο!"
                )
                return

        if link_val and not _is_web_url(link_val):
            show_message_popup(
                "Σφάλμα", "Ο σύνδεσμος πρέπει να ξεκινά με http:// ή https://"
            )
            return

        c = app_instance.conn.cursor()
        c.execute(
            "UPDATE element_models SET manual_pdf=?, onedrive_manual_link=? WHERE id=?",
            (file_path, link_val, model_id),
        )
        app_instance.conn.commit()
        app_instance._append_change_log(
            "update",
            "element_models",
            {
                "id": model_id,
                "manual_pdf": file_path,
                "onedrive_manual_link": link_val,
            },
        )
        popup.dismiss()

        if parent_popup:
            parent_popup.dismiss()
        show_models_management(app_instance)

    save_btn = Button(text="Αποθήκευση")
    save_btn.bind(on_press=lambda x: save_file())
    buttons_layout.add_widget(save_btn)

    cancel_btn = Button(text=S["BUTTONS"].get("CANCEL", "Ακύρωση"))
    cancel_btn.bind(on_press=popup.dismiss)
    buttons_layout.add_widget(cancel_btn)

    layout.add_widget(buttons_layout)
    popup.content = layout
    popup.open()


def delete_model(app_instance, model_id, parent_popup):
    """Delete a model"""

    c = app_instance.conn.cursor()

    # Check if model is in use
    count = _count_active_model_usage(c, model_id)

    if count > 0:
        show_message_popup(
            "Σφάλμα",
            f"Το μοντέλο χρησιμοποιείται σε {count} στοιχεία και δεν μπορεί να διαγραφεί!",
        )
        return

    c.execute(
        "SELECT element_category FROM element_models WHERE id=?",
        (model_id,),
    )
    model_row = c.fetchone()
    model_category = model_row[0] if model_row else None

    from reports import show_confirm

    def confirm():
        c.execute("DELETE FROM element_models WHERE id=?", (model_id,))
        app_instance.conn.commit()
        if parent_popup and hasattr(parent_popup, "dismiss"):
            parent_popup.dismiss()
        from popups import show_message_popup

        show_message_popup(
            S["TITLES"]["SUCCESS"],
            S["MESSAGES"]["MODEL_DELETED"],
            callback=_get_post_save_model_management_callback(
                app_instance, model_category, parent_popup
            ),
        )

    show_confirm(
        "Επιβεβαίωση Διαγραφής",
        "Είστε σίγουροι ότι θέλετε να διαγράψετε\nαυτό το μοντέλο;",
        yes_callback=confirm,
        yes_color=(1, 0, 0, 1),
    )


def jump_to_substation(app_instance, substation_name, current_popup):
    """Jump to substation elements view and close current popup"""
    current_popup.dismiss()
    # Call the display function from app_instance
    app_instance._display_substations(substation_name)


def show_model_usages(app_instance, model_id, model_name):
    """Show list of substations and elements using this model"""
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.gridlayout import GridLayout
    from kivy.uix.label import Label
    from kivy.uix.popup import Popup
    from kivy.uix.scrollview import ScrollView
    from kivy.uix.spinner import Spinner

    c = app_instance.conn.cursor()

    try:
        c.execute("SELECT element_category FROM element_models WHERE id=?", (model_id,))
        model_row = c.fetchone()
        model_category = model_row[0] if model_row else None
    except Exception:
        model_category = None

    is_transformer_model = _is_transformer_model_category(model_category)

    # Get all elements using this model with full details
    c.execute(
        """
        SELECT e.id, e.element_type, e.name, e.serial_number, e.maintenance_date, 
               e.manufacturer, e.installation_space, e.operating_status, e.maintenance_cycle, 
               e.breaker_category, e.manufacture_year,
               s.name as substation_name, s.id as substation_id
        FROM elements e
        JOIN substations s ON e.substation_id = s.id
        WHERE e.element_model_id = ?
        ORDER BY s.name, e.element_type, e.name
    """,
        (model_id,),
    )

    usages = c.fetchall()

    if usages and is_transformer_model:
        parent_ids = [row[0] for row in usages]
        children_by_parent = {}
        child_type_order = []
        if parent_ids:
            placeholders = ",".join(["?"] * len(parent_ids))
            c.execute(
                f"""
                SELECT
                    c.id,
                    c.parent_element_id,
                    c.element_type,
                    c.name,
                    c.serial_number,
                    c.maintenance_date,
                    c.manufacturer,
                    c.installation_space,
                    c.operating_status,
                    c.maintenance_cycle,
                    c.manufacture_year,
                    c.element_model_id,
                    COALESCE(cm.model_name, ''),
                    COALESCE(cm.manufacturer, ''),
                    p.name,
                    s.name
                FROM elements c
                JOIN elements p ON p.id = c.parent_element_id
                JOIN substations s ON s.id = p.substation_id
                LEFT JOIN element_models cm ON cm.id = c.element_model_id
                WHERE p.id IN ({placeholders})
                ORDER BY s.name, p.name, c.element_type, c.name
                """,
                parent_ids,
            )
            for child_row in c.fetchall() or []:
                child_parent_id = child_row[1]
                children_by_parent.setdefault(child_parent_id, []).append(child_row)
                child_type = child_row[2]
                if child_type and child_type not in child_type_order:
                    child_type_order.append(child_type)

        popup = Popup(title=f"Χρήση Μοντέλου: {model_name}", size_hint=(0.95, 0.9))
        main_layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

        filter_row = None
        child_filter_spinner = None
        if child_type_order:
            filter_row = BoxLayout(size_hint_y=None, height=40, spacing=10)
            filter_row.add_widget(
                Label(
                    text="Φίλτρο Υποστοιχείου:",
                    size_hint_x=0.32,
                )
            )
            child_filter_spinner = Spinner(
                text=S["MESSAGES"].get("ALL_OPTION", "(Όλα)"),
                values=[S["MESSAGES"].get("ALL_OPTION", "(Όλα)")] + child_type_order,
                size_hint_x=0.68,
            )
            filter_row.add_widget(child_filter_spinner)
            main_layout.add_widget(filter_row)

        info_label = Label(
            text=f"Το μοντέλο χρησιμοποιείται σε {len(usages)} μετασχηματιστές:",
            size_hint_y=None,
            height=35,
            bold=True,
        )
        main_layout.add_widget(info_label)

        scroll = ScrollView(bar_width=10, scroll_type=["bars", "content"])
        grid = GridLayout(cols=1, spacing=5, size_hint_y=None, padding=5)
        grid.bind(minimum_height=grid.setter("height"))

        try:
            c.execute("SELECT power_mva FROM element_models WHERE id=?", (model_id,))
            _row = c.fetchone()
            model_power_val = _row[0] if _row and _row[0] is not None else None
        except Exception:
            model_power_val = None

        def _display_child(child_row):
            (
                child_id,
                parent_id,
                child_type,
                child_name,
                serial_number,
                maintenance_date,
                manufacturer,
                installation_space,
                operating_status,
                maintenance_cycle,
                manufacture_year,
                child_model_id,
                child_model_name,
                child_model_manufacturer,
                parent_name,
                substation_name,
            ) = child_row
            details_text = (
                f"    {child_type}: {child_name}"
                f" | Μοντέλο: {child_model_name or '-'}"
                f" | Κατ.: {child_model_manufacturer or manufacturer or '-'}"
                f" | S/N: {serial_number or '-'}"
                f" | Κατάστ.: {operating_status or '-'}"
                f" | Τελ. Συντ.: {maintenance_date or '-'}"
            )
            if manufacture_year:
                details_text += f" | Έτος: {manufacture_year}"
            return Label(text=details_text, size_hint_y=None, height=24)

        def render_transformer_usages(selected_child_type):
            grid.clear_widgets()
            show_all = selected_child_type == S["MESSAGES"].get("ALL_OPTION", "(Όλα)")

            substation_groups = {}
            substation_order = []
            for elem_data in usages:
                substation_name = elem_data[11]
                substation_id = elem_data[12]
                operating_status = elem_data[7]
                status_val = operating_status.strip() if operating_status else ""
                is_inactive = status_val in {"Ανενεργή", "Απόσυρση"}
                if substation_name not in substation_groups:
                    substation_groups[substation_name] = {
                        "id": substation_id,
                        "active": [],
                        "inactive": [],
                    }
                    substation_order.append(substation_name)
                parent_entry = {
                    "row": elem_data,
                    "children": children_by_parent.get(elem_data[0], []),
                }
                if is_inactive:
                    substation_groups[substation_name]["inactive"].append(parent_entry)
                else:
                    substation_groups[substation_name]["active"].append(parent_entry)

            any_rendered = False
            for substation_name in substation_order:
                group = substation_groups[substation_name]
                substation_id = group["id"]
                active_elements = group["active"]
                inactive_elements = group["inactive"]

                rendered_active = []
                rendered_inactive = []

                def _matches_child_filter(children):
                    if show_all:
                        return True
                    for child in children:
                        if child[2] == selected_child_type:
                            return True
                    return False

                for entry in active_elements:
                    if _matches_child_filter(entry["children"]):
                        rendered_active.append(entry)
                for entry in inactive_elements:
                    if _matches_child_filter(entry["children"]):
                        rendered_inactive.append(entry)

                if not rendered_active and not rendered_inactive:
                    continue

                any_rendered = True
                total_count = len(rendered_active) + len(rendered_inactive)
                inactive_count = len(rendered_inactive)
                count_text = f" ({total_count}/{inactive_count})"

                substation_header_layout = BoxLayout(
                    size_hint_y=None, height=40, spacing=10
                )
                substation_header = Label(
                    text=f"[b][size=18]{substation_name}{count_text}[/size][/b]",
                    size_hint_x=0.6,
                    markup=True,
                    halign="left",
                    valign="middle",
                )
                substation_header.bind(size=substation_header.setter("text_size"))
                substation_header_layout.add_widget(substation_header)

                try:
                    c.execute(
                        "SELECT is_thessaloniki FROM substations WHERE id=?",
                        (substation_id,),
                    )
                    row = c.fetchone()
                    is_th = bool(row[0]) if row and row[0] else False
                except Exception:
                    is_th = False

                if is_th:
                    th_label = Button(
                        text=S["MESSAGES"].get(
                            "SUBSTATION_IS_THESSALONIKI", "Υ/Σ Θεσσαλονίκης"
                        ),
                        size_hint_x=0.2,
                        background_color=(1, 0, 0, 1),
                        color=(1, 1, 1, 1),
                        background_normal="",
                        background_down="",
                    )
                    th_label.bind(on_press=lambda *a: None)
                    substation_header_layout.add_widget(th_label)

                jump_btn = Button(text="Μετάβαση στον Υποσταθμό", size_hint_x=0.2)
                jump_btn.bind(
                    on_press=lambda x, sname=substation_name, p=popup: (
                        jump_to_substation(app_instance, sname, p)
                    )
                )
                substation_header_layout.add_widget(jump_btn)
                grid.add_widget(substation_header_layout)

                def _render_parent_entry(entry):
                    parent_row = entry["row"]
                    children = entry["children"]
                    (
                        elem_id,
                        elem_type,
                        elem_name,
                        serial_number,
                        maintenance_date,
                        manufacturer,
                        installation_space,
                        operating_status,
                        maintenance_cycle,
                        breaker_category,
                        manufacture_year,
                        _substation_name,
                        _substation_id,
                    ) = parent_row

                    parent_box = BoxLayout(
                        size_hint_y=None,
                        height=120 + (len(children) * 24 if children else 0),
                        spacing=5,
                        orientation="vertical",
                    )

                    breaker_info = f" | {breaker_category}" if breaker_category else ""
                    status_label = str(operating_status or "").strip()
                    if status_label == "Απόσυρση":
                        inactive_marker = " [color=ff8c00][b]ΑΠΟΣΥΡΣΗ[/b][/color]"
                    elif status_label == "Ανενεργή":
                        inactive_marker = " [color=ff0000][b]ΑΝΕΝΕΡΓΟ[/b][/color]"
                    else:
                        inactive_marker = ""
                    name_text = (
                        f"[b][size=16]{elem_name}[/size][/b] - {elem_type}"
                        f"{breaker_info}{inactive_marker}"
                    )
                    name_label = Label(
                        text=name_text,
                        size_hint_y=None,
                        height=25,
                        markup=True,
                        halign="left",
                        valign="middle",
                    )
                    name_label.bind(size=name_label.setter("text_size"))
                    parent_box.add_widget(name_label)

                    manufacture_info = (
                        f" | Έτος: {manufacture_year}" if manufacture_year else ""
                    )
                    sn_text = f"S/N: {serial_number or '-'}{manufacture_info}"
                    sn_label = Label(
                        text=sn_text,
                        size_hint_y=None,
                        height=20,
                        halign="left",
                        valign="middle",
                    )
                    sn_label.bind(size=sn_label.setter("text_size"))
                    parent_box.add_widget(sn_label)

                    display_power_str = (
                        f"{model_power_val} MVA" if model_power_val is not None else "-"
                    )
                    status_display = str(operating_status or "").strip() or "Ενεργή"
                    if status_display == "Απόσυρση":
                        status_display = "Απόσυρση"
                    elif status_display == "Ανενεργή":
                        status_display = "Ανενεργή"
                    details_text = (
                        f"Κατ.: {manufacturer or '-'} | Χώρος: {installation_space or '-'} | "
                        f"Κατάστ.: {status_display} | Ισχ.: {display_power_str}"
                    )
                    details_label = Label(
                        text=details_text,
                        size_hint_y=None,
                        height=20,
                        halign="left",
                        valign="middle",
                    )
                    details_label.bind(size=details_label.setter("text_size"))
                    parent_box.add_widget(details_label)

                    maint_text = f"Κύκλος: {maintenance_cycle or '-'} | Τελ. Συντ.: {maintenance_date or '-'}"
                    maint_label = Label(
                        text=maint_text,
                        size_hint_y=None,
                        height=20,
                        halign="left",
                        valign="middle",
                    )
                    maint_label.bind(size=maint_label.setter("text_size"))
                    parent_box.add_widget(maint_label)

                    displayed_children = [
                        child
                        for child in children
                        if show_all or child[2] == selected_child_type
                    ]
                    if displayed_children:
                        child_header = Label(
                            text="[b]Υποστοιχεία[/b]",
                            size_hint_y=None,
                            height=22,
                            markup=True,
                            halign="left",
                            valign="middle",
                        )
                        child_header.bind(size=child_header.setter("text_size"))
                        parent_box.add_widget(child_header)
                        for child in displayed_children:
                            parent_box.add_widget(_display_child(child))

                    grid.add_widget(parent_box)

                for entry in rendered_active:
                    _render_parent_entry(entry)

                if rendered_inactive:
                    inactive_label = Label(
                        text=f"[b][color=ff0000]Ανενεργά ({len(rendered_inactive)})[/color][/b]",
                        size_hint_y=None,
                        height=30,
                        markup=True,
                        halign="left",
                        valign="middle",
                    )
                    inactive_label.bind(size=inactive_label.setter("text_size"))
                    grid.add_widget(inactive_label)
                    for entry in rendered_inactive:
                        _render_parent_entry(entry)

            if not any_rendered:
                grid.add_widget(
                    Label(
                        text=(
                            "Δεν βρέθηκαν υποστοιχεία για το επιλεγμένο φίλτρο."
                            if not show_all
                            else S["MESSAGES"].get(
                                "MODEL_NOT_USED",
                                "Το μοντέλο δεν χρησιμοποιείται από κανένα στοιχείο.",
                            )
                        ),
                        size_hint_y=0.7,
                    )
                )

        if child_filter_spinner is not None:
            child_filter_spinner.bind(
                text=lambda _spinner, text: render_transformer_usages(text)
            )
            render_transformer_usages(child_filter_spinner.text)
        else:
            render_transformer_usages(S["MESSAGES"].get("ALL_OPTION", "(Όλα)"))

        scroll.add_widget(grid)
        main_layout.add_widget(scroll)

        close_btn = Button(text="Κλείσιμο", size_hint_y=0.1)
        close_btn.bind(on_press=popup.dismiss)
        main_layout.add_widget(close_btn)

        popup.content = main_layout
        popup.open()
        return

    popup = Popup(title=f"Χρήση Μοντέλου: {model_name}", size_hint=(0.95, 0.9))
    main_layout = BoxLayout(orientation="vertical", padding=10, spacing=10)

    if usages:
        # Header info
        info_label = Label(
            text=f"Το μοντέλο χρησιμοποιείται σε {len(usages)} στοιχεία:",
            size_hint_y=None,
            height=35,
            bold=True,
        )
        main_layout.add_widget(info_label)

        # Scrollable list
        scroll = ScrollView(bar_width=10, scroll_type=["bars", "content"])
        grid = GridLayout(cols=1, spacing=5, size_hint_y=None, padding=5)
        grid.bind(minimum_height=grid.setter("height"))

        # Fetch model rated power once
        try:
            c.execute("SELECT power_mva FROM element_models WHERE id=?", (model_id,))
            _row = c.fetchone()
            model_power_val = _row[0] if _row and _row[0] is not None else None
        except Exception:
            model_power_val = None

        # Group elements by substation and status
        substation_groups = {}
        substation_order = []
        for elem_data in usages:
            operating_status = elem_data[7]
            substation_name = elem_data[11]
            substation_id = elem_data[12]
            status_val = operating_status.strip() if operating_status else ""
            is_inactive = status_val in {"Ανενεργή", "Απόσυρση"}
            if substation_name not in substation_groups:
                substation_groups[substation_name] = {
                    "id": substation_id,
                    "active": [],
                    "inactive": [],
                }
                substation_order.append(substation_name)
            if is_inactive:
                substation_groups[substation_name]["inactive"].append(elem_data)
            else:
                substation_groups[substation_name]["active"].append(elem_data)

        def add_element_box(elem_data, is_inactive):
            (
                elem_id,
                elem_type,
                elem_name,
                serial_number,
                maintenance_date,
                manufacturer,
                installation_space,
                operating_status,
                maintenance_cycle,
                breaker_category,
                manufacture_year,
                substation_name,
                substation_id,
            ) = elem_data

            # Element details box
            elem_box = BoxLayout(
                size_hint_y=None,
                height=90,
                spacing=5,
                orientation="vertical",
                padding=(10, 0, 0, 0),
            )

            # Element name and type (bold, larger)
            breaker_info = f" | {breaker_category}" if breaker_category else ""
            inactive_marker = (
                " [color=ff0000][b]ΑΝΕΝΕΡΓΟ[/b][/color]" if is_inactive else ""
            )
            name_text = f"[b][size=16]{elem_name}[/size][/b] - {elem_type}{breaker_info}{inactive_marker}"
            name_label = Label(
                text=name_text,
                size_hint_y=None,
                height=25,
                markup=True,
                halign="left",
                valign="middle",
            )
            name_label.bind(size=name_label.setter("text_size"))
            elem_box.add_widget(name_label)

            # Serial number and manufacture year
            manufacture_info = (
                f" | Έτος: {manufacture_year}" if manufacture_year else ""
            )
            sn_text = f"S/N: {serial_number or '-'}{manufacture_info}"
            sn_label = Label(
                text=sn_text,
                size_hint_y=None,
                height=20,
                halign="left",
                valign="middle",
            )
            sn_label.bind(size=sn_label.setter("text_size"))
            elem_box.add_widget(sn_label)

            # Manufacturer, installation space, operating status, model power (format like substation details)
            display_power_str = (
                f"{model_power_val} MVA" if model_power_val is not None else "-"
            )
            status_display = str(operating_status or "").strip() or "Ενεργή"
            if status_display not in {"Ενεργή", "Ανενεργή", "Απόσυρση"}:
                status_display = status_display or "Ενεργή"
            details_text = (
                f"Κατ.: {manufacturer or '-'} | Χώρος: {installation_space or '-'} | "
                f"Κατάστ.: {status_display} | Ισχ.: {display_power_str}"
            )
            details_label = Label(
                text=details_text,
                size_hint_y=None,
                height=20,
                halign="left",
                valign="middle",
            )
            details_label.bind(size=details_label.setter("text_size"))
            elem_box.add_widget(details_label)

            # Maintenance info
            maint_text = f"Κύκλος: {maintenance_cycle or '-'} | Τελ. Συντ.: {maintenance_date or '-'}"
            maint_label = Label(
                text=maint_text,
                size_hint_y=None,
                height=20,
                halign="left",
                valign="middle",
            )
            maint_label.bind(size=maint_label.setter("text_size"))
            elem_box.add_widget(maint_label)

            grid.add_widget(elem_box)

        for substation_name in substation_order:
            group = substation_groups[substation_name]
            substation_id = group["id"]
            active_elements = group["active"]
            inactive_elements = group["inactive"]
            active_count = len(active_elements)
            inactive_count = len(inactive_elements)
            total_count = active_count + inactive_count

            # Substation header
            count_text = f" ({total_count}/{inactive_count})"

            # Create a layout for substation header with button
            substation_header_layout = BoxLayout(
                size_hint_y=None, height=40, spacing=10
            )

            substation_header = Label(
                text=f"[b][size=18]{substation_name}{count_text}[/size][/b]",
                size_hint_x=0.6,
                markup=True,
                halign="left",
                valign="middle",
            )
            substation_header.bind(size=substation_header.setter("text_size"))
            substation_header_layout.add_widget(substation_header)

            # If substation is Thessaloniki, show a red filled label next to the name
            try:
                c.execute(
                    "SELECT is_thessaloniki FROM substations WHERE id=?",
                    (substation_id,),
                )
                row = c.fetchone()
                is_th = bool(row[0]) if row and row[0] else False
            except Exception:
                is_th = False

            if is_th:
                th_label = Button(
                    text=S["MESSAGES"].get(
                        "SUBSTATION_IS_THESSALONIKI", "Υ/Σ Θεσσαλονίκης"
                    ),
                    size_hint_x=0.2,
                    background_color=(1, 0, 0, 1),
                    color=(1, 1, 1, 1),
                    background_normal="",
                    background_down="",
                )
                # keep as a visual tag (no-op) but not disabled so text color remains bright
                th_label.bind(on_press=lambda *a: None)
                substation_header_layout.add_widget(th_label)

            # Add button to jump to substation elements view
            jump_btn = Button(text="Μετάβαση στον Υποσταθμό", size_hint_x=0.2)
            jump_btn.bind(
                on_press=lambda x, sname=substation_name, p=popup: jump_to_substation(
                    app_instance, sname, p
                )
            )
            substation_header_layout.add_widget(jump_btn)

            grid.add_widget(substation_header_layout)

            for elem_data in active_elements:
                add_element_box(elem_data, False)

            if inactive_elements:
                inactive_label = Label(
                    text=f"[b][color=ff0000]Ανενεργά ({inactive_count})[/color][/b]",
                    size_hint_y=None,
                    height=30,
                    markup=True,
                    halign="left",
                    valign="middle",
                )
                inactive_label.bind(size=inactive_label.setter("text_size"))
                grid.add_widget(inactive_label)

                for elem_data in inactive_elements:
                    add_element_box(elem_data, True)

        scroll.add_widget(grid)
        main_layout.add_widget(scroll)
    else:
        # No usages found
        no_usage_label = Label(text=S["MESSAGES"]["MODEL_NOT_USED"], size_hint_y=0.7)
        main_layout.add_widget(no_usage_label)

    # Close button
    close_btn = Button(text="Κλείσιμο", size_hint_y=0.1)
    close_btn.bind(on_press=popup.dismiss)
    main_layout.add_widget(close_btn)

    popup.content = main_layout
    popup.open()
