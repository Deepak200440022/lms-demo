"""Security primitives: password hashing, JWT issuing/verification, internal auth."""
import time
import bcrypt
import jwt
from fastapi import Header, HTTPException, Request

from . import config

ALG = "HS256"


# ---------- passwords ----------

def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except Exception:
        return False


# ---------- JWT ----------

def issue_access(user: dict) -> str:
    now = int(time.time())
    payload = {
        "sub": str(user["id"]),
        "email": user["email"],
        "name": user.get("full_name", ""),
        "lang": user.get("default_lang", "en"),
        "typ": "access",
        "iat": now,
        "exp": now + config.ACCESS_TOKEN_TTL,
        "jti": f"{user['id']}.{now}.{user['email']}",
    }
    return jwt.encode(payload, config.JWT_SECRET, algorithm=ALG)


def issue_refresh(user_id: int) -> str:
    import secrets
    now = int(time.time())
    # random nonce: two tokens for the same user in the same second must
    # never collide (unique token_hash in the DB)
    payload = {"sub": str(user_id), "typ": "refresh", "iat": now,
               "exp": now + config.REFRESH_TOKEN_TTL,
               "jti": f"r.{user_id}.{now}.{secrets.token_hex(8)}"}
    return jwt.encode(payload, config.JWT_SECRET, algorithm=ALG)


def decode_token(token: str, typ: str = "access") -> dict:
    try:
        payload = jwt.decode(token, config.JWT_SECRET, algorithms=[ALG])
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(401, "invalid token")
    if payload.get("typ") != typ:
        raise HTTPException(401, "wrong token type")
    return payload


def current_user(request: Request) -> dict:
    """FastAPI dependency: extract+verify the caller from the Authorization header."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    payload = decode_token(auth[7:], "access")
    return {"id": int(payload["sub"]), "email": payload.get("email", ""),
            "name": payload.get("name", ""), "lang": payload.get("lang", "en")}


def require_internal(x_internal_token: str = Header(default="")) -> None:
    """FastAPI dependency: service-to-service calls must carry the shared token."""
    if not config.INTERNAL_SERVICE_TOKEN or x_internal_token != config.INTERNAL_SERVICE_TOKEN:
        raise HTTPException(403, "forbidden")


def hmac_sign(data: str) -> str:
    import hmac as _hmac
    import hashlib
    return _hmac.new(config.HMAC_SECRET.encode(), data.encode(), hashlib.sha256).hexdigest()


def hmac_verify(data: str, sig: str) -> bool:
    import hmac as _hmac
    return _hmac.compare_digest(hmac_sign(data), sig or "")