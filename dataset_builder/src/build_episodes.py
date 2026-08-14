from collections import defaultdict
from datetime import datetime


def new_acc(part):
    return {"parts":[part],"behavior":0,"environment":0,"mission":0,"done":False,"frames":[],"behavior_ok":0,
            "head":False,"left":False,"right":False,"eye":False,"tracking_loss":0,"env_valid":0,"mission_outcomes":[],"mission_scores":[]}


def classify_boundary(acc, missing_left=False, missing_right=False):
    # A DONE marker proves the suffix exists, but cannot recover a prefix omitted by selection.
    if missing_left: return False, "left_boundary_fragment"
    if acc["done"]: return True, "complete_episode"
    if missing_right: return False, "right_boundary_fragment"
    return False, "unknown_completeness"


def task_completion(state, done):
    s=(state or "").lower()
    return "observed_done_marker" if done else ("normalized_by_rule" if s in {"completed","complete","done","finished"} else "unavailable")


def float_or_none(v):
    try:return float(v)
    except (TypeError,ValueError):return None
