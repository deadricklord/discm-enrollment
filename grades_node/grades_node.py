"""
Group: Monolith
Node 4 - Grades Node (gRPC)

Lets students view their past grades and lets faculty upload or update
grade records.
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
import grades_pb2
import grades_pb2_grpc
from backupdb import RedundantDatabase
from config_utils import load_config


# MVC Model: student grade records persistence
class GradesModel:

    def __init__(self, primary_path, replica_path, pool_size=5):
        self.db = RedundantDatabase(primary_path, replica_path, label="GRADES-DB", pool_size=pool_size)
        self.lock = threading.Lock()
        self.init_db()

    def init_db(self):
        schemas = [
            """
            CREATE TABLE IF NOT EXISTS grades (
                student_id TEXT NOT NULL,
                course_code TEXT NOT NULL,
                term TEXT NOT NULL,
                grade TEXT NOT NULL,
                uploaded_by TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (student_id, course_code, term)
            )
            """,
        ]
        self.db.init_schema(schemas)

        # Seed a few past grades so students see history right away
        row = self.db.query_one("SELECT COUNT(*) FROM grades")
        if row and row[0] == 0:
            now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            sample_grades = [
                ("S001", "CS100", "Term 1 2025", "3.5", "prof1", now),
                ("S001", "MATH101", "Term 1 2025", "4.0", "prof1", now),
                ("S001", "ENG101", "Term 2 2025", "3.0", "prof1", now),
                ("S002", "CS100", "Term 1 2025", "4.0", "prof1", now),
                ("S002", "MATH101", "Term 2 2025", "3.5", "prof1", now),
            ]
            self.db.execute_many("""
                INSERT INTO grades (student_id, course_code, term, grade, uploaded_by, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, sample_grades)

    def _rows_to_dicts(self, rows):
        return [
            {
                "student_id": r[0],
                "course_code": r[1],
                "term": r[2],
                "grade": r[3],
                "uploaded_by": r[4],
            }
            for r in rows
        ]

    def get_grades_for_student(self, student_id):
        rows = self.db.query_all("""
            SELECT student_id, course_code, term, grade, uploaded_by
            FROM grades
            WHERE student_id = ?
            ORDER BY term, course_code
        """, (student_id,))
        return self._rows_to_dicts(rows)

    def get_all_grades(self):
        rows = self.db.query_all("""
            SELECT student_id, course_code, term, grade, uploaded_by
            FROM grades
            ORDER BY student_id, term, course_code
        """)
        return self._rows_to_dicts(rows)

    def upsert_grade(self, student_id, course_code, term, grade, uploaded_by):
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.lock:
            self.db.execute_write("""
                INSERT OR REPLACE INTO grades
                    (student_id, course_code, term, grade, uploaded_by, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (student_id, course_code, term, grade, uploaded_by, now))


# MVC Controller: gRPC GradesService
class GradesController(grades_pb2_grpc.GradesServiceServicer):

    def __init__(self, model):
        self.model = model

    def GetGrades(self, request, context):
        user = jwt_utils.verify_grpc_context(context)
        if not user:
            return grades_pb2.GetGradesResponse(
                success=False,
                message="Unauthorized: invalid or expired session token.",
            )

        try:
            if user["role"] == "faculty":
                records = self.model.get_all_grades()
            else:
                records = self.model.get_grades_for_student(user["user_id"])
        except RuntimeError as err:
            print(f"[GRADES] Database error fetching grades: {err}")
            return grades_pb2.GetGradesResponse(
                success=False,
                message="Grades database is currently unavailable.",
            )

        proto_grades = [
            grades_pb2.GradeRecord(
                student_id=g["student_id"],
                course_code=g["course_code"],
                term=g["term"],
                grade=g["grade"],
                uploaded_by=g["uploaded_by"],
            )
            for g in records
        ]

        print(f"[GRADES] Returned {len(proto_grades)} record(s) for {user['username']} ({user['role']})")
        return grades_pb2.GetGradesResponse(
            success=True,
            message="Grades retrieved successfully.",
            grades=proto_grades,
        )

    def UploadGrade(self, request, context):
        user = jwt_utils.verify_grpc_context(context)
        if not user:
            return grades_pb2.UploadGradeResponse(
                success=False,
                message="Unauthorized: invalid or expired session token.",
            )

        if user["role"] != "faculty":
            return grades_pb2.UploadGradeResponse(
                success=False,
                message="Only faculty members can upload grades.",
            )

        student_id = request.student_id.strip().upper()
        course_code = request.course_code.strip().upper()
        term = request.term.strip()
        grade = request.grade.strip()

        if not (student_id and course_code and term and grade):
            return grades_pb2.UploadGradeResponse(
                success=False,
                message="All fields (Student ID, Course Code, Term, Grade) are required.",
            )

        try:
            self.model.upsert_grade(student_id, course_code, term, grade, user["username"])
        except RuntimeError as err:
            print(f"[GRADES] Database error uploading grade: {err}")
            return grades_pb2.UploadGradeResponse(
                success=False,
                message="Grades database is currently unavailable.",
            )

        print(f"[GRADES] Uploaded by {user['username']}: {student_id} | {course_code} ({term}) -> {grade}")
        return grades_pb2.UploadGradeResponse(
            success=True,
            message=f"Saved grade {grade} for {student_id} in {course_code} ({term}).",
        )


if __name__ == "__main__":
    cfg = load_config(SCRIPT_DIR)
    grades_port = int(cfg["GRADES_PORT"])
    primary_path = os.path.join(SCRIPT_DIR, cfg["PRIMARY_DB"])
    replica_path = os.path.join(SCRIPT_DIR, cfg["REPLICA_DB"])
    pool_size = int(cfg.get("POOL_SIZE", 5))

    model = GradesModel(primary_path, replica_path, pool_size=pool_size)
    controller = GradesController(model)

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    grades_pb2_grpc.add_GradesServiceServicer_to_server(controller, server)
    server.add_insecure_port(f"[::]:{grades_port}")
    server.start()

    current_time = datetime.datetime.now().strftime("%I:%M:%S %p")
    print(f"Grades Node running on port {grades_port} at {current_time}")
    print(f"  Primary DB -> {primary_path}")
    print(f"  Replica DB -> {replica_path}")
    print("Seeded sample grades for S001 and S002. Press Ctrl+C to stop.")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down Grades Node...")
        server.stop(0)
        model.db.close()
