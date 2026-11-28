"""Authentication for build and deployment evidence principals."""

import json
import re
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from cryptography.exceptions import InvalidSignature

from adapters import oidc
from domain.commands import Problem

EvidenceRole = Literal["graft_reporter", "graft_attester"]


@dataclass(frozen=True)
class EvidenceIdentity:
    tenant_id: UUID
    issuer: str
    subject: str
    audience: str


def authenticate(config, authorization, kind, resource_id, generation=None):
    scheme, _, token = (authorization or "").partition(" ")
    try:
        if scheme.lower() != "bearer" or len(token) > 32768:
            raise ValueError()
        parts = token.split(".")
        if len(parts) != 3 or any(not re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in parts):
            raise ValueError()
        hint = json.loads(oidc.unb64(parts[1]))
        audiences = hint["aud"] if isinstance(hint["aud"], list) else [hint["aud"]]
        for authority in config.evidence_authorities:
            audience = f"{authority.audience}/{authority.tenant_id}/{kind}/{resource_id}"
            if generation is not None:
                audience += f"/{generation}"
            if hint.get("iss") != authority.issuer or audience not in audiences:
                continue
            subject = oidc.verify(token, authority.jwks, authority.issuer, audience, None)
            if hint["exp"] > hint["iat"] + 900:
                raise ValueError()
            return EvidenceIdentity(authority.tenant_id, authority.issuer, subject, authority.audience)
    except (ValueError, InvalidSignature, KeyError, TypeError, AttributeError, RecursionError):
        pass
    raise Problem(401, "invalid_evidence_identity", "Supply a current evidence token for this resource.")
