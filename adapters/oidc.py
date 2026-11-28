"""Pinned-endpoint OIDC code exchange and RS256 ID token verification."""
import base64
import hashlib
import ipaddress
import json
import socket
import time
import http.client
import ssl
from urllib.parse import urlencode,urlsplit
from cryptography.hazmat.primitives.asymmetric import rsa,padding
from cryptography.hazmat.primitives import hashes

def b64(data): return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
def unb64(value): return base64.urlsafe_b64decode(value+"="*(-len(value)%4))
def challenge(verifier): return b64(hashlib.sha256(verifier.encode()).digest())

class PinnedHTTPS(http.client.HTTPSConnection):
    """Connect to the validated address while retaining hostname TLS verification."""
    def __init__(self,host,port,address):
        super().__init__(host,port,timeout=15,context=ssl.create_default_context())
        self.address=address

    def connect(self):
        raw=socket.create_connection((self.address,self.port),self.timeout)
        try:
            self.sock=self._context.wrap_socket(raw,server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def http_json(url,*,data=None,headers=None):
    u=urlsplit(url)
    if u.scheme!="https" or not u.hostname or u.username or u.password or u.fragment:
        raise ValueError("Untrusted endpoint")
    addresses=list(dict.fromkeys(a[4][0] for a in socket.getaddrinfo(u.hostname,u.port or 443,type=socket.SOCK_STREAM)))
    if not addresses or not all(ipaddress.ip_address(a).is_global for a in addresses):
        raise ValueError("Non-public endpoint")
    # Do not resolve the name again, follow redirects or use ambient proxies.
    # A production deployment additionally needs restricted network egress.
    conn=PinnedHTTPS(u.hostname,u.port or 443,addresses[0])
    try:
        conn.request("POST" if data is not None else "GET",(u.path or "/")+("?" + u.query if u.query else ""),body=data,headers=headers or {})
        response=conn.getresponse()
        if not 200<=response.status<300:
            raise ValueError("Provider request rejected")
        raw=response.read(8*1024*1024+1)
        if len(raw)>8*1024*1024: raise ValueError("Provider response too large")
        return json.loads(raw)
    finally:
        conn.close()


def verify(token,jwks,issuer,audience,nonce,now=None,require_auth_time=False):
    now=int(time.time()) if now is None else now
    if len(token)>32768: raise ValueError("Oversized ID token")
    a,b,c=token.split(".")
    header=json.loads(unb64(a)); claims=json.loads(unb64(b))
    if header.get("alg")!="RS256" or header.get("crit") or not isinstance(header.get("kid"),str): raise ValueError("Unsupported JWT")
    keys=[k for k in jwks["keys"] if k.get("kid")==header["kid"] and k.get("kty")=="RSA" and k.get("use","sig")=="sig" and k.get("alg","RS256")=="RS256"]
    if len(keys)!=1: raise ValueError("Unknown signing key")
    k=keys[0]; pub=rsa.RSAPublicNumbers(int.from_bytes(unb64(k["e"]),"big"),int.from_bytes(unb64(k["n"]),"big")).public_key()
    if pub.key_size<2048: raise ValueError("Weak signing key")
    pub.verify(unb64(c),(a+"."+b).encode(),padding.PKCS1v15(),hashes.SHA256())
    aud=claims.get("aud")
    audiences=[aud] if isinstance(aud,str) else aud
    if claims.get("iss")!=issuer or not isinstance(audiences,list) or audience not in audiences or (len(audiences)>1 and claims.get("azp")!=audience) or ("azp" in claims and claims["azp"]!=audience) or claims.get("nonce")!=nonce:
        raise ValueError("ID token binding mismatch")
    if any(type(claims.get(k)) is not int for k in ("exp","iat")) or claims["exp"]<=now or claims["iat"]>now+60 or claims["iat"]<now-600 or claims.get("nbf",now)>now+60:
        raise ValueError("Expired or invalid ID token")
    sub=claims.get("sub")
    if not isinstance(sub,str) or not sub or len(sub)>255: raise ValueError("Invalid subject")
    if require_auth_time and (type(claims.get("auth_time")) is not int or not now-900<=claims["auth_time"]<=now+60):
        raise ValueError("Recent authentication required")
    return (sub, min(now,claims["auth_time"])) if require_auth_time else sub

def sign(claims,key,kid="recorded"):
    a=b64(json.dumps({"alg":"RS256","kid":kid,"typ":"JWT"}).encode()); b=b64(json.dumps(claims).encode())
    return a+"."+b+"."+b64(key.sign((a+"."+b).encode(),padding.PKCS1v15(),hashes.SHA256()))

def jwks(key):
    n=key.public_key().public_numbers()
    return {"keys":[{"kid":"recorded","kty":"RSA","alg":"RS256","n":b64(n.n.to_bytes((n.n.bit_length()+7)//8,"big")),"e":b64(n.e.to_bytes((n.e.bit_length()+7)//8,"big"))}]}

def exchange(config,code,verifier,nonce):
    body={"grant_type":"authorization_code","code":code,"redirect_uri":config.public_origin.rstrip("/")+"/v1/auth/callback","client_id":config.oidc_client_id,"code_verifier":verifier}
    if config.oidc_client_secret.get_secret_value(): body["client_secret"]=config.oidc_client_secret.get_secret_value()
    response=http_json(config.oidc_token_url,data=urlencode(body).encode(),headers={"Content-Type":"application/x-www-form-urlencoded"})
    return verify(response["id_token"],http_json(config.oidc_jwks_url),config.oidc_issuer,config.oidc_client_id,nonce,require_auth_time=True)
