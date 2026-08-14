from src.build_episodes import classify_boundary

def test_boundaries_and_done():
    assert classify_boundary({"done":True})==(True,"complete_episode")
    assert classify_boundary({"done":True},True,False)==(False,"left_boundary_fragment")
    assert classify_boundary({"done":False},False,True)==(False,"right_boundary_fragment")
    assert classify_boundary({"done":False})==(False,"unknown_completeness")
