"""
Group: Monolith
Shared JWT helper so any node can create or verify session tokens on its own.
"""

import datetime
import jwt

# All nodes have to use the same secret key so tokens work across VMs
SECRET_KEY = "distributed-enrollment-secret-key"
ALGORITHM = "HS256"
TOKEN_EXPIRE_HOURS = 2


def create_token(user_id, username, role, session_id):
    # Pack basic user info + a unique session id (jti) into a signed token
    now = datetime.datetime.now(datetime.timezone.utc)
    payload = {
        "user_id": user_id,
        "username": username,
        "role": role,
        "jti": session_id,
        "iat": now,
        "exp": now + datetime.timedelta(hours=TOKEN_EXPIRE_HOURS),
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def verify_token(token):
    # Checks the signature and expiry locally without needing the Auth node online
    if not token:
        return None
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.InvalidTokenError:
        return None


def verify_grpc_context(context):
    # Pulls the Bearer token out of incoming gRPC headers and validates it
    metadata = dict(context.invocation_metadata())
    auth_header = metadata.get("authorization", "")

    if not auth_header.startswith("Bearer "):
        return None

    token = auth_header.split(" ", 1)[1]
    return verify_token(token)
