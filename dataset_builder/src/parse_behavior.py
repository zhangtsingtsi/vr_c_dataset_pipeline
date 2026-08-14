import json


def _xyz(obj):
    if not isinstance(obj, (list, tuple)) or len(obj) < 3: return (None, None, None)
    return tuple(float(x) if x is not None else None for x in obj[:3])


def _quat(obj):
    if not isinstance(obj, (list, tuple)) or len(obj) < 4: return (None, None, None, None)
    return tuple(float(x) if x is not None else None for x in obj[:4])


def parse_behavior(payload):
    try:
        d = json.loads(payload)
        if not isinstance(d, dict): raise TypeError("behavior JSON is not an object")
        eye, head, hand = d.get("eye") or {}, d.get("head") or {}, d.get("hand") or {}
        left, right = hand.get("left") or {}, hand.get("right") or {}
        hp, hq = _xyz(head.get("position")), _quat(head.get("rotation"))
        lp, lq = _xyz(left.get("position")), _quat(left.get("rotation"))
        rp, rq = _xyz(right.get("position")), _quat(right.get("rotation"))
        supported = bool(eye.get("supported", False))
        return {"frame_id": _int(d.get("frameId")), "time_raw": _float(d.get("time")),
                "tracking_type": hand.get("type"),
                "head_position_x": hp[0], "head_position_y": hp[1], "head_position_z": hp[2],
                "head_rotation_qx": hq[0], "head_rotation_qy": hq[1], "head_rotation_qz": hq[2], "head_rotation_qw": hq[3],
                "left_hand_valid": bool(left), "left_hand_position_x": lp[0], "left_hand_position_y": lp[1], "left_hand_position_z": lp[2],
                "left_hand_rotation_qx": lq[0], "left_hand_rotation_qy": lq[1], "left_hand_rotation_qz": lq[2], "left_hand_rotation_qw": lq[3],
                "right_hand_valid": bool(right), "right_hand_position_x": rp[0], "right_hand_position_y": rp[1], "right_hand_position_z": rp[2],
                "right_hand_rotation_qx": rq[0], "right_hand_rotation_qy": rq[1], "right_hand_rotation_qz": rq[2], "right_hand_rotation_qw": rq[3],
                "eye_tracking_supported": supported, "eye_tracking_valid": supported and eye.get("leftEyeOpenness") is not None,
                "left_eye_openness": _float(eye.get("leftEyeOpenness")) if supported else None,
                "right_eye_openness": _float(eye.get("rightEyeOpenness")) if supported else None,
                "parse_status": "parsed"}, None
    except Exception as e:
        return {"parse_status": "error"}, f"{type(e).__name__}: {e}"


def _float(x):
    try: return float(x)
    except (TypeError, ValueError): return None


def _int(x):
    try: return int(x)
    except (TypeError, ValueError): return None

