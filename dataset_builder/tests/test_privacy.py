from src.privacy import Pseudonymizer,privacy_findings

def test_stability_and_blacklist():
    p=Pseudonymizer(b"x"*32);assert p.make("subject","42")==p.make("subject","42") and "42" not in p.make("subject","42")
    assert privacy_findings(["episode_id","password_hash","phone"])==["password_hash","phone"]

