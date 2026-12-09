"""
Group: Monolith
Node 2 - Auth Node (gRPC)

Handles user login/logout, session logging in SQLite (Primary + Replica),
and issuing JWT tokens so other nodes can verify users on their own.
"""

import os
import sys
import time
import uuid
import hashlib
import datetime
from concurrent import futures
import grpc

# Let Python find our shared helpers and compiled gRPC stubs
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SHARED_DIR = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "shared"))
sys.path.insert(0, SHARED_DIR)

import jwt_utils
import auth_pb2
import auth_pb2_grpc
from backupdb import RedundantDatabase
from config_utils import load_config


def hash_password(password):
    # ponytail: unsalted SHA-256 is enough for this school demo; switch to bcrypt/argon2 for real auth
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


# MVC Model: users & sessions persistence
class AuthModel:

    def __init__(self, primary_path, replica_path, pool_size=5):
        self.db = RedundantDatabase(primary_path, replica_path, label="AUTH-DB", pool_size=pool_size)
        self.init_db()

    def init_db(self):
        schemas = [
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                login_time TEXT NOT NULL,
                logout_time TEXT,
                active INTEGER NOT NULL
            )
            """,
        ]
        self.db.init_schema(schemas)

        # Seed default test accounts if the table is empty
        row = self.db.query_one("SELECT COUNT(*) FROM users")
        if row and row[0] == 0:
            sample_users = [
                ("S001", "student1", hash_password("pass123"), "student"),
                ("S002", "student2", hash_password("pass123"), "student"),
                ("F001", "prof1", hash_password("pass123"), "faculty"),
            ]
            self.db.execute_many(
                "INSERT INTO users (user_id, username, password_hash, role) VALUES (?, ?, ?, ?)",
                sample_users,
            )

    def authenticate(self, username, password):
        pw_hash = hash_password(password)
        row = self.db.query_one(
            "SELECT user_id, username, role FROM users WHERE username = ? AND password_hash = ?",
            (username, pw_hash),
        )
        if row:
            return {"user_id": row[0], "username": row[1], "role": row[2]}
        return None

    def create_session(self, session_id, user_id):
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.db.execute_write(
            "INSERT INTO sessions (session_id, user_id, login_time, active) VALUES (?, ?, ?, 1)",
            (session_id, user_id, now),
        )

    def end_session(self, session_id):
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.db.execute_write(
            "UPDATE sessions SET active = 0, logout_time = ? WHERE session_id = ?",
            (now, session_id),
        )


# MVC Controller: gRPC AuthService
class AuthController(auth_pb2_grpc.AuthServiceServicer):

    def __init__(self, model):
        self.model = model

    def Login(self, request, context):
        try:
            user = self.model.authenticate(request.username, request.password)
        except RuntimeError as err:
            print(f"[AUTH] Database error during login: {err}")
            return auth_pb2.LoginResponse(
                success=False,
                message="Auth database is currently unavailable.",
            )

        if not user:
            print(f"[AUTH] Failed login attempt for '{request.username}'")
            return auth_pb2.LoginResponse(
                success=False,
                message="Invalid username or password.",
            )

        session_id = str(uuid.uuid4())
        try:
            self.model.create_session(session_id, user["user_id"])
        except RuntimeError as err:
            print(f"[AUTH] Failed to persist session: {err}")
            return auth_pb2.LoginResponse(
                success=False,
                message="Auth database is currently unavailable.",
            )

        token = jwt_utils.create_token(
            user_id=user["user_id"],
            username=user["username"],
            role=user["role"],
            session_id=session_id,
        )

        print(f"[AUTH] Login OK: {user['username']} ({user['role']}) | Session: {session_id[:8]}")
        return auth_pb2.LoginResponse(
            success=True,
            message="Login successful.",
            token=token,
            user_id=user["user_id"],
            username=user["username"],
            role=user["role"],
        )

    def Logout(self, request, context):
        payload = jwt_utils.verify_token(request.token)

        if payload and "jti" in payload:
            try:
                self.model.end_session(payload["jti"])
            except RuntimeError as err:
                print(f"[AUTH] Failed to record logout: {err}")
                return auth_pb2.LogoutResponse(
                    success=False,
                    message="Auth database unavailable; logged out locally.",
                )

            print(f"[AUTH] Logout OK: {payload.get('username')} | Session: {payload['jti'][:8]}")
            return auth_pb2.LogoutResponse(
                success=True,
                message="Logged out successfully.",
            )

        return auth_pb2.LogoutResponse(
            success=False,
            message="Invalid or expired session token.",
        )


if __name__ == "__main__":
    cfg = load_config(SCRIPT_DIR)
    auth_port = int(cfg["AUTH_PORT"])
    primary_path = os.path.join(SCRIPT_DIR, cfg["PRIMARY_DB"])
    replica_path = os.path.join(SCRIPT_DIR, cfg["REPLICA_DB"])
    pool_size = int(cfg.get("POOL_SIZE", 5))

    model = AuthModel(primary_path, replica_path, pool_size=pool_size)
    controller = AuthController(model)

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    auth_pb2_grpc.add_AuthServiceServicer_to_server(controller, server)
    server.add_insecure_port(f"[::]:{auth_port}")
    server.start()

    current_time = datetime.datetime.now().strftime("%I:%M:%S %p")
    print(f"Auth Node running on port {auth_port} at {current_time}")
    print(f"  Primary DB -> {primary_path}")
    print(f"  Replica DB -> {replica_path}")
    print("Seeded accounts: student1/pass123, student2/pass123, prof1/pass123")
    print("Press Ctrl+C to stop.")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down Auth Node...")
        server.stop(0)
        model.db.close()
