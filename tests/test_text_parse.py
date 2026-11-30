from goel.ingest.text_parse import normalize_sex, parse_feet_inches, parse_int_range, parse_mdy_date


def test_normalize_sex_handles_real_world_abbreviations():
    assert normalize_sex("Male") == "male"
    assert normalize_sex("F") == "female"
    assert normalize_sex("M") == "male"
    assert normalize_sex("Unk") == "unknown"  # the Cook County value that first broke this
    assert normalize_sex("U") == "unknown"  # Oregon's "unknown" abbreviation
    assert normalize_sex("X") == "unknown"  # Oregon's non-binary/other code — no matching enum value
    assert normalize_sex(None) == "unknown"
    assert normalize_sex("") == "unknown"


def test_parse_feet_inches():
    assert parse_feet_inches("5'4") == 64
    assert parse_feet_inches("6'0") == 72
    assert parse_feet_inches("5' 11''") == 71  # Oregon's spacier format
    assert parse_feet_inches(None) is None
    assert parse_feet_inches("n/a") is None


def test_parse_int_range():
    assert parse_int_range("45-60") == (45, 60)
    assert parse_int_range("50") == (50, 50)
    assert parse_int_range(None) == (None, None)
    assert parse_int_range("") == (None, None)
    assert parse_int_range("not-a-number") == (None, None)


def test_parse_mdy_date():
    assert parse_mdy_date("09/30/2024") == "2024-09-30"
    assert parse_mdy_date("1/1/1970") == "1970-01-01"
    assert parse_mdy_date(None) is None
    assert parse_mdy_date("") is None
    assert parse_mdy_date("not a date") is None
    assert parse_mdy_date("13/40/2024") is None  # invalid month/day, not a crash
