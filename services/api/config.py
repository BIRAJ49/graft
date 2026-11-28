"""Runtime configuration for the Week 1 API."""

from os import environ
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, TypeAdapter, model_validator
from sqlalchemy.engine import make_url

from domain.artifacts import sha

ROOT = Path(__file__).resolve().parents[2]


def postgres_url(value):
    url = make_url(value)
    if url.get_backend_name() not in {"postgres", "postgresql"}:
        raise ValueError("Graft requires a PostgreSQL connection URL")
    return url.set(drivername="postgresql+psycopg")


class CloudWardIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    workspace_id: UUID
    user_id: UUID
    tenant_id: UUID
    issuer: str = Field(min_length=1, max_length=512)
    subject: str = Field(min_length=1, max_length=255)


class EvidenceAuthority(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID
    issuer: str = Field(max_length=512)
    audience: str = Field(min_length=1, max_length=128)
    jwks: dict

    @model_validator(mode="after")
    def validate_authority(self):
        url = urlsplit(self.issuer)
        keys = self.jwks.get("keys")
        if (
            url.scheme != "https" or not url.hostname or url.username or url.password
            or url.fragment or url.query or self.audience.endswith("/")
            or not isinstance(keys, list) or not 1 <= len(keys) <= 32
            or any(not isinstance(key, dict) or "d" in key for key in keys)
        ):
            raise ValueError("Configure a pinned HTTPS issuer and bounded public verification keys.")
        return self


PublicKeyHex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class BuilderTrust(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID
    repo_id: int = Field(ge=1, le=9_007_199_254_740_991)
    policy: dict
    public_keys: list[PublicKeyHex] = Field(min_length=1, max_length=16)


class EvidenceSigningKey(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID
    public_key: PublicKeyHex
    status: Literal["active", "retired", "revoked"]

    @property
    def key_id(self):
        return sha(bytes.fromhex(self.public_key))


class Config(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    database_url: SecretStr
    session_secret: SecretStr = Field(min_length=32)
    environment: Literal["development", "production"] = "production"
    preview_evidence_directory: Path | None = None
    identity_mode: Literal["disabled", "development", "oidc"] = "disabled"
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: SecretStr = SecretStr("")
    oidc_authorize_url: str = ""
    oidc_token_url: str = ""
    oidc_jwks_url: str = ""
    public_origin: str = ""
    identity_tenants: list[UUID] = Field(default_factory=list,max_length=1000)
    github_mode: Literal["disabled","recorded","live"] = "disabled"
    github_app_id: int = 0
    github_app_slug: str = ""
    github_private_key: SecretStr = SecretStr("")
    github_webhook_secret: SecretStr = SecretStr("")
    github_account_tenants: dict[int,UUID] = Field(default_factory=dict)
    github_ingress_database_url: SecretStr = SecretStr("")
    release_operator_database_url: SecretStr = SecretStr("")
    release_operator_issuer: str = ""
    release_operator_audience: str = ""
    release_operator_jwks: dict = Field(default_factory=dict)
    release_operator_bindings: dict[str,UUID] = Field(default_factory=dict)
    release_signing_keys: dict[str,str] = Field(default_factory=dict)
    cloudward_read_key: SecretStr = Field(default=SecretStr(""))
    cloudward_identities: list[CloudWardIdentity] = Field(default_factory=list, max_length=1000)
    reporter_database_url: SecretStr = SecretStr("")
    evidence_authorities: list[EvidenceAuthority] = Field(default_factory=list, max_length=100)
    attester_database_url: SecretStr = SecretStr("")
    builder_trust: list[BuilderTrust] = Field(default_factory=list, max_length=1000)
    evidence_signing_keys: list[EvidenceSigningKey] = Field(default_factory=list, max_length=100)
    evidence_export_directory: Path | None = None
    directory_guard_database_url: SecretStr = SecretStr("")
    cell_id: str = Field(default="", max_length=128)

    @model_validator(mode="after")
    def validate_identity_mode(self):
        if self.identity_mode == "development" and self.environment != "development":
            raise ValueError("Development identity requires the development environment")
        postgres_url(self.database_url.get_secret_value())
        if self.identity_mode=="oidc":
            from urllib.parse import urlsplit
            for url in (self.oidc_issuer,self.oidc_authorize_url,self.oidc_token_url,self.oidc_jwks_url,self.public_origin):
                u=urlsplit(url)
                if u.scheme!="https" or not u.hostname or u.username or u.password or u.fragment:
                    raise ValueError("OIDC requires explicitly configured HTTPS URLs")
            if not self.oidc_client_id or not self.identity_tenants or urlsplit(self.public_origin).path not in ("","/") or urlsplit(self.public_origin).query:
                raise ValueError("Configure OIDC client, public origin and tenant routing")
        if self.github_mode=="recorded" and self.environment!="development":
            raise ValueError("Recorded GitHub is development-only")
        if self.github_mode!="disabled":
            if not self.github_ingress_database_url.get_secret_value() or len(self.github_webhook_secret.get_secret_value())<32:
                raise ValueError("Configure separate ingress login and webhook secret")
            postgres_url(self.github_ingress_database_url.get_secret_value())
        if self.github_mode=="live" and self.identity_mode!="oidc":
            raise ValueError("Live GitHub requires enterprise identity")
        if self.github_mode=="live":
            import re
            if not re.fullmatch(r"[A-Za-z0-9_-]+",self.github_app_slug):
                raise ValueError("Invalid GitHub App slug")
        if self.github_mode=="live" and (not self.github_app_id or not self.github_app_slug or not self.github_private_key.get_secret_value() or not self.github_account_tenants or not self.public_origin):
            raise ValueError("Configure GitHub App credentials and account ownership routing")
        key = self.cloudward_read_key.get_secret_value()
        if key and (len(key.encode()) < 32 or key == self.session_secret.get_secret_value()):
            raise ValueError("The CloudWard read key must be independent and at least 32 bytes")
        if self.cloudward_identities and not key:
            raise ValueError("CloudWard identity bindings require a CloudWard read key")
        users = set()
        tenants = {}
        for binding in self.cloudward_identities:
            identity = (binding.workspace_id, binding.user_id)
            if identity in users:
                raise ValueError("A CloudWard user can have only one binding per workspace")
            users.add(identity)
            if tenants.setdefault(binding.workspace_id, binding.tenant_id) != binding.tenant_id:
                raise ValueError("A CloudWard workspace can map to only one Graft tenant")
        for url in (self.reporter_database_url, self.attester_database_url):
            if url.get_secret_value():
                postgres_url(url.get_secret_value())
        authority_scopes = {(a.tenant_id, a.issuer, a.audience) for a in self.evidence_authorities}
        if len(authority_scopes) != len(self.evidence_authorities):
            raise ValueError("Evidence authority scopes must be unique.")
        key_ids = {(key.tenant_id, key.key_id) for key in self.evidence_signing_keys}
        active = [key.tenant_id for key in self.evidence_signing_keys if key.status == "active"]
        if len(key_ids) != len(self.evidence_signing_keys) or len(set(active)) != len(active):
            raise ValueError("Configure unique evidence keys and at most one active key per tenant.")
        directory_url = self.directory_guard_database_url.get_secret_value()
        if bool(directory_url) != bool(self.cell_id):
            raise ValueError("Configure both the independent directory guard URL and cell ID.")
        if directory_url and postgres_url(directory_url).database == postgres_url(self.database_url.get_secret_value()).database:
            raise ValueError("Use a separate directory database name.")
        return self

    @classmethod
    def from_env(cls):
        identities = TypeAdapter(list[CloudWardIdentity], config=ConfigDict(hide_input_in_errors=True))
        return cls(
            database_url=environ.get("GRAFT_DATABASE_URL", ""),
            session_secret=environ.get("GRAFT_SESSION_SECRET", ""),
            environment=environ.get("GRAFT_ENVIRONMENT", "production"),
            preview_evidence_directory=environ.get("GRAFT_PREVIEW_EVIDENCE_DIRECTORY") or None,
            identity_mode=environ.get("GRAFT_IDENTITY_MODE", "disabled"),
            oidc_issuer=environ.get("GRAFT_OIDC_ISSUER",""),
            oidc_client_id=environ.get("GRAFT_OIDC_CLIENT_ID",""),
            oidc_client_secret=environ.get("GRAFT_OIDC_CLIENT_SECRET",""),
            oidc_authorize_url=environ.get("GRAFT_OIDC_AUTHORIZE_URL",""),
            oidc_token_url=environ.get("GRAFT_OIDC_TOKEN_URL",""),
            oidc_jwks_url=environ.get("GRAFT_OIDC_JWKS_URL",""),
            public_origin=environ.get("GRAFT_PUBLIC_ORIGIN",""),
            identity_tenants=TypeAdapter(list[UUID]).validate_json(environ.get("GRAFT_IDENTITY_TENANTS","[]")),
            github_mode=environ.get("GRAFT_GITHUB_MODE","disabled"),
            github_app_id=int(environ.get("GRAFT_GITHUB_APP_ID","0")),
            github_app_slug=environ.get("GRAFT_GITHUB_APP_SLUG",""),
            github_private_key=environ.get("GRAFT_GITHUB_PRIVATE_KEY",""),
            github_webhook_secret=environ.get("GRAFT_GITHUB_WEBHOOK_SECRET",""),
            github_account_tenants=TypeAdapter(dict[int,UUID]).validate_json(environ.get("GRAFT_GITHUB_ACCOUNT_TENANTS","{}")),
            github_ingress_database_url=environ.get("GRAFT_GITHUB_INGRESS_DATABASE_URL",""),
            release_operator_database_url=environ.get("GRAFT_RELEASE_OPERATOR_DATABASE_URL",""),
            release_operator_issuer=environ.get("GRAFT_RELEASE_OPERATOR_ISSUER",""),
            release_operator_audience=environ.get("GRAFT_RELEASE_OPERATOR_AUDIENCE",""),
            release_operator_jwks=TypeAdapter(dict).validate_json(environ.get("GRAFT_RELEASE_OPERATOR_JWKS","{}")),
            release_operator_bindings=TypeAdapter(dict[str,UUID]).validate_json(environ.get("GRAFT_RELEASE_OPERATOR_BINDINGS","{}")),
            release_signing_keys=TypeAdapter(dict[str,str]).validate_json(environ.get("GRAFT_RELEASE_SIGNING_KEYS","{}")),
            cloudward_read_key=environ.get("GRAFT_CLOUDWARD_READ_KEY", ""),
            cloudward_identities=identities.validate_json(
                environ.get("GRAFT_CLOUDWARD_IDENTITIES", "[]")
            ),
            reporter_database_url=environ.get("GRAFT_REPORTER_DATABASE_URL", ""),
            evidence_authorities=TypeAdapter(list[EvidenceAuthority]).validate_json(
                environ.get("GRAFT_EVIDENCE_AUTHORITIES", "[]")
            ),
            attester_database_url=environ.get("GRAFT_ATTESTER_DATABASE_URL", ""),
            builder_trust=TypeAdapter(list[BuilderTrust]).validate_json(environ.get("GRAFT_BUILDER_TRUST", "[]")),
            evidence_signing_keys=TypeAdapter(list[EvidenceSigningKey]).validate_json(
                environ.get("GRAFT_EVIDENCE_SIGNING_KEYS", "[]")
            ),
            evidence_export_directory=environ.get("GRAFT_EVIDENCE_EXPORT_DIRECTORY") or None,
            directory_guard_database_url=environ.get("GRAFT_DIRECTORY_GUARD_DATABASE_URL", ""),
            cell_id=environ.get("GRAFT_CELL_ID", ""),
        )
