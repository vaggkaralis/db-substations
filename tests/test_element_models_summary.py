import DBrun


def test_model_category_label_for_element_type():
    assert (
        DBrun._model_category_label_for_element_type(
            "Μετασχηματιστής", "Διακόπτης ΥΤ", "Διακόπτης ΜΤ"
        )
        == "Μετασχηματιστές"
    )
    assert (
        DBrun._model_category_label_for_element_type(
            "Διακόπτης ΥΤ", "Διακόπτης ΥΤ", "Διακόπτης ΜΤ"
        )
        == "Διακόπτες ΥΤ"
    )
    assert (
        DBrun._model_category_label_for_element_type(
            "Διακόπτης ΜΤ", "Διακόπτης ΥΤ", "Διακόπτης ΜΤ"
        )
        == "Διακόπτες ΜΤ"
    )
    assert (
        DBrun._model_category_label_for_element_type(
            "Άλλο", "Διακόπτης ΥΤ", "Διακόπτης ΜΤ"
        )
        == "Λοιπά Στοιχεία"
    )


def test_build_models_summary_lines_contains_counts():
    model_summary = {
        "Μετασχηματιστές": {"TX-100": 2, "TX-200": 1},
        "Διακόπτες ΥΤ": {"HY-1": 3},
        "Διακόπτες ΜΤ": {"Χωρίς Μοντέλο": 1},
    }

    lines = DBrun._build_models_summary_lines(model_summary)

    assert "  - Μετασχηματιστές: 2 μοντέλα / 3 στοιχεία" in lines
    assert "      - TX-100: 2" in lines
    assert "  - Διακόπτες ΥΤ: 1 μοντέλα / 3 στοιχεία" in lines
    assert "  - Διακόπτες ΜΤ: 1 μοντέλα / 1 στοιχεία" in lines
