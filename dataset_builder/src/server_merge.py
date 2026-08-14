"""Server finalize helpers: deterministic merge by episode and source ordering."""

def merge_episode_accumulators(items):
    out = {}
    for task_id, acc in items:
        dst = out.setdefault(task_id, {"parts":[],"done":False,"behavior":0,"environment":0,"mission":0})
        dst["parts"] = sorted(set(dst["parts"] + acc.get("parts", [])))
        dst["done"] |= bool(acc.get("done"))
        for k in ("behavior","environment","mission"): dst[k] += acc.get(k, 0)
    return out

