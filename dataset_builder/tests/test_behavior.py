import json
from src.parse_behavior import parse_behavior

def test_missing_hand_and_unsupported_eye_are_null():
    row,err=parse_behavior(json.dumps({"frameId":2,"time":.02,"eye":{"supported":False,"leftEyeOpenness":0},"head":{"position":[1,2,3],"rotation":[0,0,0,1]},"hand":{"type":"controller","left":{"position":[1,1,1],"rotation":[0,0,0,1]}}}))
    assert not err and row["tracking_type"]=="controller" and row["left_hand_valid"] and not row["right_hand_valid"]
    assert row["left_eye_openness"] is None and not row["eye_tracking_valid"]

def test_hand_tracking():
    row,_=parse_behavior('{"hand":{"type":"hand_tracking","right":{"position":[0,0,0],"rotation":[0,0,0,1]}}}')
    assert row["tracking_type"]=="hand_tracking" and row["right_hand_valid"]

