import math


def derive(current, previous):
    current.update({k: None for k in ("head_speed","left_hand_speed","right_hand_speed","head_angular_speed","left_hand_angular_speed","right_hand_angular_speed")})
    current["interhand_distance"] = _dist(current, "left_hand", current, "right_hand") if current.get("left_hand_valid") and current.get("right_hand_valid") else None
    current["tracking_loss_flag"] = not bool(current.get("head_position_x") is not None and current.get("left_hand_valid") and current.get("right_hand_valid"))
    current["delta_time_s"] = None
    if previous and current.get("time_raw") is not None and previous.get("time_raw") is not None:
        dt = current["time_raw"]
        # Captured 'time' appears frame-delta-like in pilot, not absolute time; do not derive velocities.
        current["delta_time_s"] = dt if dt > 0 else None
    return current


def _dist(a, ap, b, bp):
    vals=[]
    for axis in "xyz":
        x,y=a.get(f"{ap}_position_{axis}"),b.get(f"{bp}_position_{axis}")
        if x is None or y is None:return None
        vals.append((x-y)**2)
    return math.sqrt(sum(vals))

