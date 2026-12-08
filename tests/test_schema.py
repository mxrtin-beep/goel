from datetime import date

from goel.match.pipeline import find_candidates
from goel.schema import (
    CaseEvent,
    PersonRecord,
    PhysicalDescription,
    RecordType,
    Sex,
    record_from_dict,
    record_to_dict,
)


def test_record_to_dict_and_back_is_lossless():
    original = PersonRecord(
        source="src",
        source_case_id="1",
        record_type=RecordType.UNCLAIMED,
        physical=PhysicalDescription(
            sex=Sex.FEMALE, age_min=40, age_max=50, height_in_min=60, height_in_max=64,
            weight_lb_min=110, weight_lb_max=130, race_ethnicity="Black",
            hair_color="black", eye_color="brown", distinctive_features=["tattoo"],
        ),
        event=CaseEvent(
            event_date=date(2010, 5, 1), event_date_is_estimate=True,
            location_text="somewhere", state="CA", county="LA", lat=1.0, lon=2.0,
        ),
        name="Jane Doe",
        narrative="story",
        photo_urls=["https://example.org/p.jpg"],
        source_url="https://example.org/1",
    )
    assert record_from_dict(record_to_dict(original)) == original


def test_record_to_dict_handles_all_none_fields():
    original = PersonRecord(
        source="src", source_case_id="1", record_type=RecordType.MISSING,
        physical=PhysicalDescription(), event=CaseEvent(),
    )
    assert record_from_dict(record_to_dict(original)) == original


def test_unclaimed_is_excluded_from_the_matching_pipeline():
    # Unclaimed persons already have a known identity — matching them
    # against missing persons doesn't make sense (see RecordType.UNCLAIMED).
    missing = PersonRecord(
        source="src", source_case_id="1", record_type=RecordType.MISSING,
        physical=PhysicalDescription(sex=Sex.MALE), event=CaseEvent(),
    )
    unclaimed = PersonRecord(
        source="src", source_case_id="2", record_type=RecordType.UNCLAIMED,
        physical=PhysicalDescription(sex=Sex.MALE), event=CaseEvent(), name="John Smith",
    )
    assert find_candidates([missing, unclaimed], min_score=0.0) == []
