"""
Group: Monolith
Node 1 - View Node (Flask MVC View + gRPC Client)

Serves the web UI and forwards user actions to the 4 backend nodes over gRPC.
Uses short timeouts and catches gRPC errors so a dead backend node doesn't
crash the whole website.
"""

import os
import sys
import atexit
import datetime
import grpc
from flask import Flask, render_template, request, redirect, url_for, make_response, flash

# Let Python find our shared helpers and compiled gRPC stubs
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SHARED_DIR = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "shared"))
sys.path.insert(0, SHARED_DIR)

import jwt_utils
import auth_pb2
import auth_pb2_grpc
import courses_pb2
import courses_pb2_grpc
import grades_pb2
import grades_pb2_grpc
import announcements_pb2
import announcements_pb2_grpc
from config_utils import load_config

app = Flask(__name__)
app.secret_key = "view-node-flash-secret"


class GatewayClient:
    # Keeps one reusable gRPC channel/stub per backend node instead of reconnecting every request

    def __init__(self, auth_addr, courses_addr, grades_addr, announcements_addr, timeout):
        self.timeout = timeout
        self._channels = {
            "auth": grpc.insecure_channel(auth_addr),
            "courses": grpc.insecure_channel(courses_addr),
            "grades": grpc.insecure_channel(grades_addr),
            "announcements": grpc.insecure_channel(announcements_addr),
        }
        self.auth_stub = auth_pb2_grpc.AuthServiceStub(self._channels["auth"])
        self.courses_stub = courses_pb2_grpc.CoursesServiceStub(self._channels["courses"])
        self.grades_stub = grades_pb2_grpc.GradesServiceStub(self._channels["grades"])
        self.announcements_stub = announcements_pb2_grpc.AnnouncementsServiceStub(self._channels["announcements"])

    def close(self):
        for ch in self._channels.values():
            ch.close()

    def _auth_metadata(self, token):
        return [("authorization", f"Bearer {token}")]

    # Auth Node calls
    def login(self, username, password):
        try:
            resp = self.auth_stub.Login(
                auth_pb2.LoginRequest(username=username, password=password),
                timeout=self.timeout,
            )
            return {"ok": resp.success, "token": resp.token, "message": resp.message}
        except grpc.RpcError:
            return {"ok": False, "token": "", "message": "Auth service is currently unavailable."}

    def logout(self, token):
        try:
            resp = self.auth_stub.Logout(
                auth_pb2.LogoutRequest(token=token),
                timeout=self.timeout,
            )
            return {"ok": resp.success, "message": resp.message}
        except grpc.RpcError:
            return {"ok": False, "message": "Auth service unreachable; logged out locally."}

    # Courses Node calls
    def list_courses(self, token):
        try:
            resp = self.courses_stub.ListCourses(
                courses_pb2.ListCoursesRequest(),
                metadata=self._auth_metadata(token),
                timeout=self.timeout,
            )
            return {"ok": resp.success, "courses": list(resp.courses), "message": resp.message}
        except grpc.RpcError:
            return {"ok": False, "courses": [], "message": "Courses service is currently unavailable."}

    def enroll_course(self, token, course_code):
        try:
            resp = self.courses_stub.EnrollCourse(
                courses_pb2.EnrollRequest(course_code=course_code),
                metadata=self._auth_metadata(token),
                timeout=self.timeout,
            )
            return {"ok": resp.success, "message": resp.message}
        except grpc.RpcError:
            return {"ok": False, "message": "Enrollment service is currently unavailable."}

    # Grades Node calls
    def get_grades(self, token):
        try:
            resp = self.grades_stub.GetGrades(
                grades_pb2.GetGradesRequest(),
                metadata=self._auth_metadata(token),
                timeout=self.timeout,
            )
            return {"ok": resp.success, "grades": list(resp.grades), "message": resp.message}
        except grpc.RpcError:
            return {"ok": False, "grades": [], "message": "Grades service is currently unavailable."}

    def upload_grade(self, token, student_id, course_code, term, grade):
        try:
            resp = self.grades_stub.UploadGrade(
                grades_pb2.UploadGradeRequest(
                    student_id=student_id,
                    course_code=course_code,
                    term=term,
                    grade=grade,
                ),
                metadata=self._auth_metadata(token),
                timeout=self.timeout,
            )
            return {"ok": resp.success, "message": resp.message}
        except grpc.RpcError:
            return {"ok": False, "message": "Grades service is currently unavailable."}

    # Announcements Node calls
    def list_announcements(self, token):
        try:
            resp = self.announcements_stub.ListAnnouncements(
                announcements_pb2.ListAnnouncementsRequest(),
                metadata=self._auth_metadata(token),
                timeout=self.timeout,
            )
            return {"ok": resp.success, "announcements": list(resp.announcements), "message": resp.message}
        except grpc.RpcError:
            return {"ok": False, "announcements": [], "message": "Announcements service is currently unavailable."}

    def post_announcement(self, token, title, body):
        try:
            resp = self.announcements_stub.PostAnnouncement(
                announcements_pb2.PostAnnouncementRequest(title=title, body=body),
                metadata=self._auth_metadata(token),
                timeout=self.timeout,
            )
            return {"ok": resp.success, "message": resp.message}
        except grpc.RpcError:
            return {"ok": False, "message": "Announcements service is currently unavailable."}


# Set up from config.txt when the server starts
gateway = None


def get_current_user():
    # Verifies the JWT cookie locally so logged-in users keep working even if Auth goes down
    token = request.cookies.get("jwt_token")
    user = jwt_utils.verify_token(token)
    return user, token


# Web routes

@app.route("/")
def home():
    user, _ = get_current_user()
    if user:
        return redirect(url_for("courses_page"))
    return redirect(url_for("login_page"))


@app.route("/login", methods=["GET", "POST"])
def login_page():
    user, _ = get_current_user()
    if user:
        return redirect(url_for("courses_page"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()

        result = gateway.login(username, password)
        if result["ok"]:
            flash("Logged in successfully.", "success")
            response = make_response(redirect(url_for("courses_page")))
            response.set_cookie("jwt_token", result["token"], httponly=True, samesite="Lax")
            return response
        flash(result["message"], "error")

    return render_template("login.html", user=None)


@app.route("/logout", methods=["POST"])
def logout_action():
    _, token = get_current_user()
    if token:
        result = gateway.logout(token)
        flash(result["message"], "success" if result["ok"] else "error")

    # Clear the cookie even if Auth Node is offline
    response = make_response(redirect(url_for("login_page")))
    response.delete_cookie("jwt_token")
    return response


@app.route("/courses")
def courses_page():
    user, token = get_current_user()
    if not user:
        flash("Please log in first.", "error")
        return redirect(url_for("login_page"))

    result = gateway.list_courses(token)
    service_error = None if result["ok"] else result["message"]

    return render_template(
        "courses.html",
        user=user,
        courses=result["courses"],
        service_error=service_error,
    )


@app.route("/enroll", methods=["POST"])
def enroll_action():
    user, token = get_current_user()
    if not user:
        flash("Please log in first.", "error")
        return redirect(url_for("login_page"))

    course_code = request.form.get("course_code", "").strip()
    result = gateway.enroll_course(token, course_code)
    flash(result["message"], "success" if result["ok"] else "error")
    return redirect(url_for("courses_page"))


@app.route("/grades")
def grades_page():
    user, token = get_current_user()
    if not user:
        flash("Please log in first.", "error")
        return redirect(url_for("login_page"))

    result = gateway.get_grades(token)
    service_error = None if result["ok"] else result["message"]

    return render_template(
        "grades.html",
        user=user,
        grades=result["grades"],
        service_error=service_error,
    )


@app.route("/grades/upload", methods=["POST"])
def upload_grade_action():
    user, token = get_current_user()
    if not user:
        flash("Please log in first.", "error")
        return redirect(url_for("login_page"))

    student_id = request.form.get("student_id", "").strip()
    course_code = request.form.get("course_code", "").strip()
    term = request.form.get("term", "").strip()
    grade = request.form.get("grade", "").strip()

    result = gateway.upload_grade(token, student_id, course_code, term, grade)
    flash(result["message"], "success" if result["ok"] else "error")
    return redirect(url_for("grades_page"))


@app.route("/announcements")
def announcements_page():
    user, token = get_current_user()
    if not user:
        flash("Please log in first.", "error")
        return redirect(url_for("login_page"))

    result = gateway.list_announcements(token)
    service_error = None if result["ok"] else result["message"]

    return render_template(
        "announcements.html",
        user=user,
        announcements=result["announcements"],
        service_error=service_error,
    )


@app.route("/announcements/post", methods=["POST"])
def post_announcement_action():
    user, token = get_current_user()
    if not user:
        flash("Please log in first.", "error")
        return redirect(url_for("login_page"))

    title = request.form.get("title", "").strip()
    body = request.form.get("body", "").strip()

    result = gateway.post_announcement(token, title, body)
    flash(result["message"], "success" if result["ok"] else "error")
    return redirect(url_for("announcements_page"))


if __name__ == "__main__":
    cfg = load_config(SCRIPT_DIR)
    view_port = int(cfg["VIEW_PORT"])
    timeout = float(cfg["GRPC_TIMEOUT"])

    gateway = GatewayClient(
        auth_addr=cfg["AUTH_ADDR"],
        courses_addr=cfg["COURSES_ADDR"],
        grades_addr=cfg["GRADES_ADDR"],
        announcements_addr=cfg["ANNOUNCEMENTS_ADDR"],
        timeout=timeout,
    )
    atexit.register(gateway.close)

    current_time = datetime.datetime.now().strftime("%I:%M:%S %p")
    print(f"Starting View Node on port {view_port} at {current_time}")
    print(f"  Auth Node          -> {cfg['AUTH_ADDR']}")
    print(f"  Courses Node       -> {cfg['COURSES_ADDR']}")
    print(f"  Grades Node        -> {cfg['GRADES_ADDR']}")
    print(f"  Announcements Node -> {cfg['ANNOUNCEMENTS_ADDR']}")

    app.run(host="0.0.0.0", port=view_port, debug=False)
