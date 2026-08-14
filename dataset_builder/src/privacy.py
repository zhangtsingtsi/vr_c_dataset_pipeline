import hashlib
import hmac
from pathlib import Path
from typing import Optional, Union

FORBIDDEN = {
    "name", "username", "phone", "id_card", "birth_date", "wechat", "session_key",
    "password", "password_hash", "ip", "avatar", "bed_number", "hospital_number",
    "login", "auth", "sn", "link", "created_by_id", "updated_by_id", "deleted_by_id",
}


class Pseudonymizer:
    def __init__(self, salt: bytes):
        if len(salt) < 16:
            raise ValueError("project salt must contain at least 16 bytes")
        self.salt = salt

    @classmethod
    def from_file(cls, path: Union[str, Path]):
        return cls(Path(path).read_bytes().strip())

    def make(self, prefix: str, raw_id) -> Optional[str]:
        if raw_id in (None, ""):
            return None
        digest = hmac.new(self.salt, str(raw_id).encode(), hashlib.sha256).hexdigest()[:20]
        return f"{prefix}_{digest}"


def privacy_findings(columns):
    findings = []
    for col in columns:
        low = col.lower()
        if low in FORBIDDEN or any(token in low for token in ("password", "session_key", "wechat", "phone", "ip_address")):
            findings.append(col)
    return findings
