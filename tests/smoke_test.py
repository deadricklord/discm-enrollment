"""
Focused end-to-end smoke test for Monolith (all 5 nodes, fault isolation, and DB failover).
Run from repo root: .venv\\Scripts\\python.exe tests\\smoke_test.py
"""

import http.cookiejar
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PY = sys.executable
BASE = "http://127.0.0.1:5000"

NODES = {
    "auth": os.path.join(ROOT, "auth_node", "auth_node.py"),
    "courses": os.path.join(ROOT, "courses_node", "courses_node.py"),
    "grades": os.path.join(ROOT, "grades_node", "grades_node.py"),
    "announcements": os.path.join(ROOT, "announcements_node", "announcements_node.py"),
    "view": os.path.join(ROOT, "website_view", "view_node.py"),
}


def make_client():
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))


def req(opener, path, data=None):
    encoded = urllib.parse.urlencode(data).encode("utf-8") if data is not None else None
    with opener.open(BASE + path, data=encoded, timeout=5) as resp:
        return resp.status, resp.read().decode("utf-8")


def wait_for_view(timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(BASE + "/login", timeout=1) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.3)
    raise RuntimeError("View node did not come up in time")


def clean_dbs():
    for folder in ("auth_node", "courses_node", "grades_node", "announcements_node"):
        node_dir = os.path.join(ROOT, folder)
        for name in os.listdir(node_dir):
            if name.endswith((".db", ".db-wal", ".db-shm")):
                try:
                    os.remove(os.path.join(node_dir, name))
                except OSError:
                    pass
        backup_dir = os.path.join(node_dir, "backupdb")
        if os.path.isdir(backup_dir):
            shutil.rmtree(backup_dir, ignore_errors=True)


def main():
    clean_dbs()
    procs = {}
    try:
        for name, script in NODES.items():
            procs[name] = subprocess.Popen(
                [PY, script],
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )

        wait_for_view()
        time.sleep(1.0)

        # 1. Student login, courses, enrollment, grades
        student = make_client()
        status, body = req(student, "/login", {"username": "student1", "password": "pass123"})
        assert status == 200 and "CS101" in body and "CS105" in body, "Student login/courses failed"

        status, body = req(student, "/enroll", {"course_code": "CS101"})
        assert "Successfully enrolled in CS101" in body, "CS101 enrollment failed"

        status, body = req(student, "/enroll", {"course_code": "CS101"})
        assert "already enrolled" in body, "Duplicate enrollment check failed"

        status, body = req(student, "/enroll", {"course_code": "CS105"})
        assert "already full" in body, "Slot limit check failed"

        status, body = req(student, "/grades")
        assert "CS100" in body and "MATH101" in body, "Student grade history failed"

        # 2. Faculty login, grade upload, announcement post
        faculty = make_client()
        status, body = req(faculty, "/login", {"username": "prof1", "password": "pass123"})
        assert status == 200 and "prof1" in body, "Faculty login failed"

        status, body = req(
            faculty,
            "/grades/upload",
            {"student_id": "S001", "course_code": "CS101", "term": "Term 3 2025", "grade": "4.0"},
        )
        assert "Saved grade 4.0" in body, "Faculty grade upload failed"

        status, body = req(
            faculty,
            "/announcements/post",
            {"title": "Smoke Test Notice", "body": "Testing node 5"},
        )
        assert "Announcement posted successfully" in body and "Smoke Test Notice" in body, "Announcement post failed"

        # Verify student sees the uploaded grade and announcement
        _, body = req(student, "/grades")
        assert "CS101" in body and "Term 3 2025" in body, "Student didn't see uploaded grade"
        _, body = req(student, "/announcements")
        assert "Smoke Test Notice" in body, "Student didn't see new announcement"

        # 3. Fault isolation: kill grades_node, verify grades shows banner while courses still works
        procs["grades"].terminate()
        procs["grades"].wait(timeout=5)
        status, body = req(student, "/grades")
        assert status == 200 and "Grades service is currently unavailable" in body, "Grades fault isolation failed"
        status, body = req(student, "/courses")
        assert status == 200 and "CS101" in body, "Courses should still work when Grades is down"

        # 4. Stateless JWT: kill auth_node, verify logged-in student can still browse
        procs["auth"].terminate()
        procs["auth"].wait(timeout=5)
        status, body = req(student, "/announcements")
        assert status == 200 and "Smoke Test Notice" in body, "Stateless JWT failed when Auth is down"

        # 5. DB failover: remove courses_primary.db while running, verify read fails over to replica
        courses_primary = os.path.join(ROOT, "courses_node", "courses_primary.db")
        if os.path.exists(courses_primary):
            try:
                os.remove(courses_primary)
                status, body = req(student, "/courses")
                assert status == 200 and "CS101" in body, "Replica read failover failed"
            except PermissionError:
                # On Windows, open SQLite handles lock the primary file; test startup recovery instead
                procs["courses"].terminate()
                procs["courses"].wait(timeout=5)
                for _ in range(10):
                    try:
                        os.remove(courses_primary)
                        break
                    except PermissionError:
                        time.sleep(0.2)
                procs["courses"] = subprocess.Popen(
                    [PY, NODES["courses"]],
                    cwd=ROOT,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                time.sleep(1.5)
                status, body = req(student, "/courses")
                assert status == 200 and "CS101" in body and os.path.exists(courses_primary), "Startup DB recovery failed"

        print("ALL SMOKE, FAULT-ISOLATION, AND DB RECOVERY CHECKS PASSED!")
    finally:
        for p in procs.values():
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
        clean_dbs()


if __name__ == "__main__":
    main()
