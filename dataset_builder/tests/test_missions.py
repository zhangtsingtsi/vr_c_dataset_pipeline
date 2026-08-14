from src.normalize_missions import normalize_mission

def test_multiple_schema_and_non_object():
    a=normalize_mission('{"isSuccess":true,"totalScore":5}',"e","1");b=normalize_mission('[1,2]',"e","2")
    assert a["outcome_class"]=="success" and a["score_raw"]=="5" and a["normalization_status"]=="normalized_by_rule"
    assert b["mission_schema_family"]=="non_object_json_or_text" and b["normalization_status"]=="unavailable"

