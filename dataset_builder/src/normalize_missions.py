import hashlib
import json


def normalize_mission(payload, episode_id, record_id):
    try:
        raw = json.loads(payload)
    except Exception:
        raw = payload
    d = raw if isinstance(raw, dict) else {}
    family = "json_object" if isinstance(raw, dict) else "non_object_json_or_text"
    success = _bool_first(d, "success", "succeeded", "isSuccess")
    timeout = _bool_first(d, "timeout", "timedOut", "isTimeout")
    outcome = "timeout" if timeout else ("success" if success is True else "failure" if success is False else "unknown")
    mission_raw = _first(d, "missionId", "id", "mission_id")
    uid = "mission_" + hashlib.sha256(f"{episode_id}:{record_id}".encode()).hexdigest()[:20]
    score = _first(d, "score", "totalScore", "points")
    events = _first(d, "events", "records", "results")
    return {"mission_uid": uid, "mission_index": None, "mission_id_raw": str(mission_raw) if mission_raw is not None else None,
            "mission_type": _first(d, "type", "missionType", "name"), "goal_text": _first(d, "goal", "goalText"),
            "target_text": _first(d, "target", "targetText"), "target_count": _int(_first(d, "targetCount", "count")),
            "difficulty_raw": str(_first(d, "difficulty", "level")) if _first(d, "difficulty", "level") is not None else None,
            "start_frame_index": _int(_first(d, "startFrame", "startFrameIndex")), "end_frame_index": _int(_first(d, "endFrame", "endFrameIndex")),
            "start_time_raw": _float(_first(d, "startTime", "startedAt")), "end_time_raw": _float(_first(d, "endTime", "endedAt")),
            "duration_s": _float(_first(d, "duration", "durationS")), "success": success, "outcome_class": outcome,
            "score_raw": str(score) if score is not None else None, "score_normalized": None,
            "accuracy": _float(_first(d, "accuracy")), "hit_rate": _float(_first(d, "hitRate")),
            "error_count": _int(_first(d, "errorCount", "errors")), "timeout": timeout,
            "mission_schema_family": family, "normalization_status": "normalized_by_rule" if d else "unavailable",
            "raw_payload_json": json.dumps(raw, ensure_ascii=False, separators=(",", ":")),
            "_events": events if isinstance(events, list) else []}


def _first(d, *keys):
    for k in keys:
        if k in d: return d[k]
    return None


def _bool_first(d, *keys):
    v = _first(d, *keys)
    return v if isinstance(v, bool) else None


def _float(v):
    try: return float(v)
    except (TypeError, ValueError): return None


def _int(v):
    try: return int(v)
    except (TypeError, ValueError): return None
