from datetime import datetime

import DBrun


def test_default_element_work_date_keeps_existing_saved_date():
    app = object.__new__(DBrun.SubstationApp)
    work_date = app._default_element_work_date(
        maintenance_id=3192,
        element_id=11,
        existing_elements_data={11: {"work_date": "2026-12-15"}},
        prefill_data={},
        maintenance_datetime_text="2026-12-15 09:00",
    )
    assert work_date == "2026-12-15"


def test_default_element_work_date_uses_today_for_new_element_in_existing_maintenance():
    app = object.__new__(DBrun.SubstationApp)
    work_date = app._default_element_work_date(
        maintenance_id=3192,
        element_id=12,
        existing_elements_data={11: {"work_date": "2026-12-15"}},
        prefill_data={},
        maintenance_datetime_text="2026-12-15 09:00",
    )
    assert work_date == datetime.now().strftime("%Y-%m-%d")


def test_default_element_work_date_uses_prefill_for_new_maintenance():
    app = object.__new__(DBrun.SubstationApp)
    work_date = app._default_element_work_date(
        maintenance_id=None,
        element_id=13,
        existing_elements_data={},
        prefill_data={"date_time": "2026-12-16 08:15"},
        maintenance_datetime_text="2026-12-15 09:00",
    )
    assert work_date == "2026-12-16"
