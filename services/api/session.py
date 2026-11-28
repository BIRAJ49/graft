"""Short-lived development sessions and signed, scope-bound pagination cursors."""

import base64
from dataclasses import dataclass
from hashlib import sha256
import hmac
import json
import secrets
import time
from uuid import UUID

from pydantic import BaseModel, ValidationError

from domain.commands import Problem, digest, forbidden

COOKIE_NAME = "graft_session"
SESSION_TTL = 3600
CURSOR_TTL = 900
RECENT_AUTH_SECONDS = 900
GRANT_LEVELS = {"read": 1, "review": 2, "manage": 3}


class Claims(BaseModel):
    tenant_id: UUID
    issuer: str
    subject: str
    csrf_token: str
    issued_at: int
    session_id: str | None = None
    generation: int = 0


@dataclass(frozen=True)
class Principal:
    claims: Claims
    role: str
    grants: dict[int, str]

    @property
    def tenant_id(self):
        return self.claims.tenant_id

    @property
    def actor(self):
        return digest([self.claims.issuer, self.claims.subject])

    def has_access(self, repo_id, minimum="read"):
        return GRANT_LEVELS.get(self.grants.get(repo_id), 0) >= GRANT_LEVELS[minimum]

    def require_admin(self, recent=False):
        if self.role != "admin":
            raise forbidden()
        if recent and time.time() - self.claims.issued_at > RECENT_AUTH_SECONDS:
            raise Problem(403, "recent_authentication_required", "Sign in again to change tenant administration.")

    def to_session(self):
        return {
            "tenant_id": str(self.tenant_id),
            "issuer": self.claims.issuer,
            "subject": self.claims.subject,
            "role": self.role,
            "csrf_token": self.claims.csrf_token,
        }


class Tokens:
    def __init__(self, secret, db=None, mode="development"):
        self.db=db
        self.mode=mode
        self.key = secret.encode("utf-8")

    def _signature(self, purpose, encoded):
        return hmac.new(self.key, purpose.encode() + b"." + encoded, sha256).digest()

    def issue(self, purpose, payload, ttl):
        body = dict(payload, expires_at=int(time.time()) + ttl)
        encoded = base64.urlsafe_b64encode(json.dumps(body, separators=(",", ":")).encode()).rstrip(b"=")
        signature = base64.urlsafe_b64encode(self._signature(purpose, encoded)).rstrip(b"=")
        return (encoded + b"." + signature).decode("ascii")

    def open(self, purpose, token):
        encoded, _, signature = token.encode("ascii").partition(b".")
        expected = base64.urlsafe_b64encode(self._signature(purpose, encoded)).rstrip(b"=")
        if not hmac.compare_digest(expected, signature):
            raise ValueError("Invalid token signature")
        payload = json.loads(base64.urlsafe_b64decode(encoded + b"=" * (-len(encoded) % 4)))
        if payload["expires_at"] <= time.time():
            raise ValueError("Expired token")
        return payload

    def new_session(self, tenant_id, issuer, subject):
        if self.db is not None:
            from services.api.identity import create_session
            token=create_session(self.db,self,issuer,subject,tenant_id,self.mode)
            return token,self.authenticate(token)
        claims = Claims(
            tenant_id=tenant_id,
            issuer=issuer,
            subject=subject,
            issued_at=int(time.time()),
            csrf_token=secrets.token_urlsafe(24),
        )
        return self.issue("session", claims.model_dump(mode="json"), SESSION_TTL), claims

    def authenticate(self, token):
        if self.db is not None:
            from services.api.identity import sid_from,session_row,claims
            return claims(session_row(self.db,sid_from(self,token),self.mode))
        try:
            if not token or len(token) > 4096:
                raise ValueError("Session cookie is missing or invalid")
            return Claims.model_validate(self.open("session", token))
        except (ValueError, KeyError, TypeError, ValidationError) as error:
            raise Problem(401, "unauthenticated", "Sign in to continue.") from error

    def page(self, principal, operation, filters, token):
        binding = digest([str(principal.tenant_id), principal.actor, principal.role,
                          sorted(principal.grants.items()), operation, filters])
        try:
            if not token:
                return Page(self, binding, None)
            payload = self.open("cursor", token)
            if payload["binding"] != binding:
                raise ValueError("Cursor scope changed")
            return Page(self, binding, payload["position"])
        except (ValueError, KeyError, TypeError) as error:
            raise Problem(400, "invalid_cursor", "The cursor is expired or has a different scope.", "cursor") from error


@dataclass(frozen=True)
class Page:
    tokens: Tokens
    binding: str
    position: object

    def result(self, items, limit, position):
        result = {"items": items[:limit]}
        if len(items) > limit:
            result["next_cursor"] = self.tokens.issue(
                "cursor", {"binding": self.binding, "position": position(items[limit - 1])}, CURSOR_TTL,
            )
        return result
