import base64
import hashlib


def preserve_environment(payload):
    try:
        raw = base64.b64decode(payload, validate=True)
        hypothesis = "unknown_binary"
        if raw.startswith(b"\x1f\x8b"): hypothesis = "gzip"
        elif raw.startswith(b"PK\x03\x04"): hypothesis = "zip"
        return {"payload_base64": payload, "payload_sha256": hashlib.sha256(raw).hexdigest(),
                "decoded_byte_length": len(raw), "base64_valid": True,
                "decode_status": "base64_decoded_payload_preserved", "decoder_version": "0.1.0",
                "format_hypothesis": hypothesis, "error_message": None}, raw
    except Exception as e:
        return {"payload_base64": payload, "payload_sha256": hashlib.sha256(payload.encode()).hexdigest(),
                "decoded_byte_length": None, "base64_valid": False, "decode_status": "invalid_base64",
                "decoder_version": "0.1.0", "format_hypothesis": "unknown", "error_message": str(e)[:500]}, None

