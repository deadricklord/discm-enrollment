"""
Group: Monolith
Node 5 - Announcements Node (gRPC)

Standalone campus announcements service (Bonus 2). Anyone logged in can
read notices, and faculty can post new ones.
"""

import os
import sys
import time
import datetime
import threading
from concurrent import futures
import grpc

# Let Python find our shared helpers and compiled gRPC stubs
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SHARED_DIR = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "shared"))
sys.path.insert(0, SHARED_DIR)

import jwt_utils
import announcements_pb2
import announcements_pb2_grpc
from backupdb import RedundantDatabase
from config_utils import load_config


# MVC Model: announcements persistence
class AnnouncementsModel:

    def __init__(self, primary_path, replica_path, pool_size=5):
        self.db = RedundantDatabase(primary_path, replica_path, label="ANNOUNCE-DB", pool_size=pool_size)
        self.lock = threading.Lock()
        self.init_db()

    def init_db(self):
        schemas = [
            """
            CREATE TABLE IF NOT EXISTS announcements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                posted_by TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
        ]
        self.db.init_schema(schemas)

        # Seed a couple of starter announcements on first boot
        row = self.db.query_one("SELECT COUNT(*) FROM announcements")
        if row and row[0] == 0:
            now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
            sample_notices = [
                (
                    "Enrollment Portal Now Open",
                    "Students may now browse available courses and enroll online. Slots are first-come, first-served.",
                    "prof1",
                    now,
                ),
                (
                    "Add / Drop Period Reminder",
                    "Please finalize your enlisted courses before Friday at 5:00 PM. Check your Grades tab to verify prerequisites.",
                    "prof1",
                    now,
                ),
            ]
            self.db.execute_many("""
                INSERT INTO announcements (title, body, posted_by, created_at)
                VALUES (?, ?, ?, ?)
            """, sample_notices)

    def get_all_announcements(self):
        rows = self.db.query_all("""
            SELECT id, title, body, posted_by, created_at
            FROM announcements
            ORDER BY id DESC
        """)
        return [
            {
                "id": r[0],
                "title": r[1],
                "body": r[2],
                "posted_by": r[3],
                "created_at": r[4],
            }
            for r in rows
        ]

    def add_announcement(self, title, body, posted_by):
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        with self.lock:
            self.db.execute_write("""
                INSERT INTO announcements (title, body, posted_by, created_at)
                VALUES (?, ?, ?, ?)
            """, (title, body, posted_by, now))


# MVC Controller: gRPC AnnouncementsService
class AnnouncementsController(announcements_pb2_grpc.AnnouncementsServiceServicer):

    def __init__(self, model):
        self.model = model

    def ListAnnouncements(self, request, context):
        user = jwt_utils.verify_grpc_context(context)
        if not user:
            return announcements_pb2.ListAnnouncementsResponse(
                success=False,
                message="Unauthorized: invalid or expired session token.",
            )

        try:
            records = self.model.get_all_announcements()
        except RuntimeError as err:
            print(f"[ANNOUNCE] Database error fetching announcements: {err}")
            return announcements_pb2.ListAnnouncementsResponse(
                success=False,
                message="Announcements database is currently unavailable.",
            )

        proto_items = [
            announcements_pb2.Announcement(
                id=a["id"],
                title=a["title"],
                body=a["body"],
                posted_by=a["posted_by"],
                created_at=a["created_at"],
            )
            for a in records
        ]

        print(f"[ANNOUNCE] Returned {len(proto_items)} notice(s) for {user['username']}")
        return announcements_pb2.ListAnnouncementsResponse(
            success=True,
            message="Announcements retrieved successfully.",
            announcements=proto_items,
        )

    def PostAnnouncement(self, request, context):
        user = jwt_utils.verify_grpc_context(context)
        if not user:
            return announcements_pb2.PostAnnouncementResponse(
                success=False,
                message="Unauthorized: invalid or expired session token.",
            )

        if user["role"] != "faculty":
            return announcements_pb2.PostAnnouncementResponse(
                success=False,
                message="Only faculty members can post announcements.",
            )

        title = request.title.strip()
        body = request.body.strip()

        if not title or not body:
            return announcements_pb2.PostAnnouncementResponse(
                success=False,
                message="Both title and message body are required.",
            )

        try:
            self.model.add_announcement(title, body, user["username"])
        except RuntimeError as err:
            print(f"[ANNOUNCE] Database error posting announcement: {err}")
            return announcements_pb2.PostAnnouncementResponse(
                success=False,
                message="Announcements database is currently unavailable.",
            )

        print(f"[ANNOUNCE] Posted by {user['username']}: '{title}'")
        return announcements_pb2.PostAnnouncementResponse(
            success=True,
            message="Announcement posted successfully.",
        )


if __name__ == "__main__":
    cfg = load_config(SCRIPT_DIR)
    announcements_port = int(cfg["ANNOUNCEMENTS_PORT"])
    primary_path = os.path.join(SCRIPT_DIR, cfg["PRIMARY_DB"])
    replica_path = os.path.join(SCRIPT_DIR, cfg["REPLICA_DB"])
    pool_size = int(cfg.get("POOL_SIZE", 5))

    model = AnnouncementsModel(primary_path, replica_path, pool_size=pool_size)
    controller = AnnouncementsController(model)

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    announcements_pb2_grpc.add_AnnouncementsServiceServicer_to_server(controller, server)
    server.add_insecure_port(f"[::]:{announcements_port}")
    server.start()

    current_time = datetime.datetime.now().strftime("%I:%M:%S %p")
    print(f"Announcements Node running on port {announcements_port} at {current_time}")
    print(f"  Primary DB -> {primary_path}")
    print(f"  Replica DB -> {replica_path}")
    print("Seeded 2 sample announcements. Press Ctrl+C to stop.")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down Announcements Node...")
        server.stop(0)
        model.db.close()
