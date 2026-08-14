from src.server_merge import merge_episode_accumulators

def test_cross_part_merge():
    got=merge_episode_accumulators([("t",{"parts":["0001"],"behavior":2,"done":False}),("t",{"parts":["0002"],"behavior":3,"done":True})])
    assert got["t"]["parts"]==["0001","0002"] and got["t"]["behavior"]==5 and got["t"]["done"]

