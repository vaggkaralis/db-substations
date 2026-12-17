import DBrun


def test_extract_coordinates_from_google_maps_query_url():
    coords, link = DBrun._extract_coordinates_and_map_link(
        "https://www.google.com/maps?q=40.6401,22.9444"
    )
    assert coords == "40.6401, 22.9444"
    assert link == "https://www.google.com/maps?q=40.6401,22.9444"


def test_extract_coordinates_from_google_maps_path_url():
    coords, link = DBrun._extract_coordinates_and_map_link(
        "https://www.google.com/maps/place/Some+Place/@40.6273,22.9482,15z"
    )
    assert coords == "40.6273, 22.9482"
    assert link.startswith("https://www.google.com/maps/place/")


def test_extract_coordinates_from_plain_lat_lon_text():
    coords, link = DBrun._extract_coordinates_and_map_link("40.6401, 22.9444")
    assert coords == "40.6401, 22.9444"
    assert link == "https://www.google.com/maps/search/?api=1&query=40.640100,22.944400"
