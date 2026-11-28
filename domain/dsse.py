"""DSSE encoding for a bounded Ed25519 envelope."""

import base64

from domain.artifacts import sha


def pae(payload_type, payload):
    mime = payload_type.encode("utf-8")
    return b" ".join((b"DSSEv1", str(len(mime)).encode(), mime, str(len(payload)).encode(), payload))


def sign(payload_type, payload, key):
    return {
        "payloadType": payload_type,
        "payload": base64.b64encode(payload).decode("ascii"),
        "signatures": [{
            "keyid": sha(key.public_key().public_bytes_raw()),
            "sig": base64.b64encode(key.sign(pae(payload_type, payload))).decode("ascii"),
        }],
    }


def verify(envelope, payload_type, public_key):
    if envelope["payloadType"] != payload_type or len(envelope["signatures"]) != 1:
        raise ValueError("Unsupported signing envelope")
    signature = envelope["signatures"][0]
    if signature["keyid"] != sha(public_key.public_bytes_raw()):
        raise ValueError("Signing key does not match the envelope")
    payload = base64.b64decode(envelope["payload"], validate=True)
    public_key.verify(base64.b64decode(signature["sig"], validate=True), pae(payload_type, payload))
    return payload
