"""
Group: Monolith
Node 3 - Courses & Enrollment Node (gRPC)

Serves the course list and handles student enrollment with slot-limit
and duplicate-enrollment checks.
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
import courses_pb2
import courses_pb2_grpc
from backupdb import RedundantDatabase
from config_utils import load_config


# MVC Model: courses & enrollments persistence
class CoursesModel:

    def __init__(self, primary_path, replica_path, pool_size=5):
        self.db = RedundantDatabase(primary_path, replica_path, label="COURSES-DB", pool_size=pool_size)
        # ponytail: single lock for enrollments; switch to per-course locks if enrollment traffic spikes
        self.lock = threading.Lock()
        self.init_db()

    def init_db(self):
        schemas = [
            """
            CREATE TABLE IF NOT EXISTS courses (
                code TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                max_slots INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS enrollments (
                student_id TEXT NOT NULL,
                course_code TEXT NOT NULL,
                enrolled_at TEXT NOT NULL,
                PRIMARY KEY (student_id, course_code)
            )
            """,
        ]
        self.db.init_schema(schemas)

        # Seed sample courses once so we have something to test right away
        row = self.db.query_one("SELECT COUNT(*) FROM courses")
        if row and row[0] == 0:
            sample_courses = [
                ("CS101", "Introduction to Computer Science", 30),
                ("CS102", "Data Structures and Algorithms", 25),
                ("CS103", "Operating Systems", 20),
                ("CS104", "Distributed Systems", 2),
                ("CS105", "Machine Learning Lab", 1),
            ]
            self.db.execute_many(
                "INSERT INTO courses (code, title, max_slots) VALUES (?, ?, ?)",
                sample_courses,
            )

            # Put student2 in CS104 and CS105 so CS105 starts full for slot-limit testing
            now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            sample_enrollments = [
                ("S002", "CS104", now),
                ("S002", "CS105", now),
            ]
            self.db.execute_many(
                "INSERT INTO enrollments (student_id, course_code, enrolled_at) VALUES (?, ?, ?)",
                sample_enrollments,
            )

    def get_courses_for_user(self, student_id):
        rows = self.db.query_all("""
            SELECT
                c.code,
                c.title,
                c.max_slots,
                (SELECT COUNT(*) FROM enrollments e WHERE e.course_code = c.code) AS enrolled_count,
                EXISTS(
                    SELECT 1 FROM enrollments e
                    WHERE e.course_code = c.code AND e.student_id = ?
                ) AS is_enrolled
            FROM courses c
            ORDER BY c.code
        """, (student_id,))

        return [
            {
                "code": row[0],
                "title": row[1],
                "max_slots": row[2],
                "enrolled_count": row[3],
                "is_enrolled": bool(row[4]),
            }
            for row in rows
        ]

    def enroll_student(self, student_id, course_code):
        # Lock around check-then-insert so two students can't grab the last slot at the same time
        with self.lock:
            course = self.db.query_one(
                "SELECT title, max_slots FROM courses WHERE code = ?",
                (course_code,),
            )
            if not course:
                return False, f"Course '{course_code}' does not exist."

            title, max_slots = course

            existing = self.db.query_one(
                "SELECT 1 FROM enrollments WHERE student_id = ? AND course_code = ?",
                (student_id, course_code),
            )
            if existing:
                return False, f"You are already enrolled in {course_code}."

            count_row = self.db.query_one(
                "SELECT COUNT(*) FROM enrollments WHERE course_code = ?",
                (course_code,),
            )
            enrolled_count = count_row[0] if count_row else 0
            if enrolled_count >= max_slots:
                return False, f"{course_code} ({title}) is already full."

            now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.db.execute_write(
                "INSERT INTO enrollments (student_id, course_code, enrolled_at) VALUES (?, ?, ?)",
                (student_id, course_code, now),
            )
            return True, f"Successfully enrolled in {course_code} - {title}."


# MVC Controller: gRPC CoursesService
class CoursesController(courses_pb2_grpc.CoursesServiceServicer):

    def __init__(self, model):
        self.model = model

    def ListCourses(self, request, context):
        user = jwt_utils.verify_grpc_context(context)
        if not user:
            return courses_pb2.ListCoursesResponse(
                success=False,
                message="Unauthorized: invalid or expired session token.",
            )

        try:
            course_list = self.model.get_courses_for_user(user["user_id"])
        except RuntimeError as err:
            print(f"[COURSES] Database error listing courses: {err}")
            return courses_pb2.ListCoursesResponse(
                success=False,
                message="Courses database is currently unavailable.",
            )

        proto_courses = [
            courses_pb2.Course(
                code=c["code"],
                title=c["title"],
                max_slots=c["max_slots"],
                enrolled_count=c["enrolled_count"],
                is_enrolled=c["is_enrolled"],
            )
            for c in course_list
        ]

        print(f"[COURSES] Listed {len(proto_courses)} courses for {user['username']} ({user['user_id']})")
        return courses_pb2.ListCoursesResponse(
            success=True,
            message="Courses retrieved successfully.",
            courses=proto_courses,
        )

    def EnrollCourse(self, request, context):
        user = jwt_utils.verify_grpc_context(context)
        if not user:
            return courses_pb2.EnrollResponse(
                success=False,
                message="Unauthorized: invalid or expired session token.",
            )

        if user["role"] != "student":
            return courses_pb2.EnrollResponse(
                success=False,
                message="Only students can enroll in courses.",
            )

        try:
            ok, msg = self.model.enroll_student(user["user_id"], request.course_code)
        except RuntimeError as err:
            print(f"[COURSES] Database error during enrollment: {err}")
            return courses_pb2.EnrollResponse(
                success=False,
                message="Enrollment database is currently unavailable.",
            )

        status = "OK" if ok else "DENIED"
        print(f"[COURSES] Enroll {status}: {user['username']} ({user['user_id']}) -> {request.course_code}")
        return courses_pb2.EnrollResponse(success=ok, message=msg)


if __name__ == "__main__":
    cfg = load_config(SCRIPT_DIR)
    courses_port = int(cfg["COURSES_PORT"])
    primary_path = os.path.join(SCRIPT_DIR, cfg["PRIMARY_DB"])
    replica_path = os.path.join(SCRIPT_DIR, cfg["REPLICA_DB"])
    pool_size = int(cfg.get("POOL_SIZE", 5))

    model = CoursesModel(primary_path, replica_path, pool_size=pool_size)
    controller = CoursesController(model)

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    courses_pb2_grpc.add_CoursesServiceServicer_to_server(controller, server)
    server.add_insecure_port(f"[::]:{courses_port}")
    server.start()

    current_time = datetime.datetime.now().strftime("%I:%M:%S %p")
    print(f"Courses Node running on port {courses_port} at {current_time}")
    print(f"  Primary DB -> {primary_path}")
    print(f"  Replica DB -> {replica_path}")
    print("Seeded 5 courses (CS101-CS105). Press Ctrl+C to stop.")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down Courses Node...")
        server.stop(0)
        model.db.close()
