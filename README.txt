Distributed Online Enrollment System (P3-P4)
Group Monolith - Akisha Africa, Ed Borromeo, Rienzel Galang

Overview
--------
This is our 5-node distributed online enrollment system built with Python,
Flask, gRPC, SQLite, and JWT. The web UI runs on its own View Node while each
feature (Auth, Courses, Grades, and Announcements) runs on a separate gRPC node
with its own Primary + Replica SQLite databases and connection pool. If one
backend node goes down, only that tab stops working and the rest of the portal
stays up.

Nodes & Default Ports:
- Node 1: View Node          (website_view/)        -> HTTP  5000
- Node 2: Auth Node          (auth_node/)           -> gRPC  50051
- Node 3: Courses Node       (courses_node/)        -> gRPC  50052
- Node 4: Grades Node        (grades_node/)         -> gRPC  50053
- Node 5: Announcements Node (announcements_node/)  -> gRPC  50054  (Bonus 2)

Bonus Features Included:
1. Redundant Persistence (shared/backupdb.py): Primary + Replica (backupdb/)
   SQLite databases per backend node with dual-write, live read failover, and
   automatic startup recovery.
2. Extra Feature Node (announcements_node/): Standalone campus notice board on
   its own port and database.
3. DB Connection Pooling (shared/backupdb.py): Thread-safe SQLiteConnectionPool
   (WAL mode, POOL_SIZE=5) pre-warmed for every Primary and Replica DB.


Folder Layout
-------------
website_view/        Flask MVC View, HTML templates, and gRPC client gateway
auth_node/           Login/logout, session logs, and JWT signing
courses_node/        Course list and slot-checked student enrollment
grades_node/         Student grade history and faculty grade uploads
announcements_node/  Campus announcements board (Bonus 2)
shared/              .proto files, compiled gRPC stubs, jwt_utils.py,
                     config_utils.py, and backupdb.py
tests/               End-to-end smoke test (tests/smoke_test.py)


Step 1: Prerequisites & Setup
-----------------------------
Make sure you have Python 3.10 or newer installed.

From the project root folder, install the required packages (we recommend using
a virtual environment):

  Windows (PowerShell):
    python -m venv .venv
    .venv\Scripts\pip.exe install -r requirements.txt

  Linux / macOS:
    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt

  Or install globally:
    pip install -r requirements.txt


Step 2: Compiling the gRPC .proto Files (Build Step)
----------------------------------------------------
The compiled *_pb2.py and *_pb2_grpc.py stubs are already included inside
shared/. If you edit or add any .proto file, recompile them from the project
root folder:

  python -m grpc_tools.protoc -I./shared --python_out=./shared --grpc_python_out=./shared ./shared/auth.proto
  python -m grpc_tools.protoc -I./shared --python_out=./shared --grpc_python_out=./shared ./shared/courses.proto
  python -m grpc_tools.protoc -I./shared --python_out=./shared --grpc_python_out=./shared ./shared/grades.proto
  python -m grpc_tools.protoc -I./shared --python_out=./shared --grpc_python_out=./shared ./shared/announcements.proto


Step 3: Running Locally (Single Machine)
----------------------------------------
Open 5 separate terminals in the project root folder and start one node per
terminal (start the 4 backend nodes first, then the View Node):

  Terminal 1 (Auth):          python auth_node/auth_node.py
  Terminal 2 (Courses):       python courses_node/courses_node.py
  Terminal 3 (Grades):        python grades_node/grades_node.py
  Terminal 4 (Announcements): python announcements_node/announcements_node.py
  Terminal 5 (View):          python website_view/view_node.py

  (If using the virtual environment, use .venv\Scripts\python.exe on Windows
  or .venv/bin/python on Linux/macOS.)

Then open your browser and go to:
  http://localhost:5000

All SQLite primary databases and backupdb/ replicas are created and seeded
automatically on first startup.


Step 4: Running Across Multiple Machines / VMs
----------------------------------------------
To split the nodes across separate computers or VMs (for example, View Node on
Windows and the 4 backend nodes on an Ubuntu VM or another laptop):

1. Put the same project folder on each machine so all nodes share the exact
   same JWT signing secret in shared/jwt_utils.py.
2. On the View Node machine, open website_view/config.txt and replace
   "localhost" with the IP address of each backend machine, e.g.:
     VIEW_PORT=5000
     AUTH_ADDR=192.168.1.25:50051
     COURSES_ADDR=192.168.1.25:50052
     GRADES_ADDR=192.168.1.25:50053
     ANNOUNCEMENTS_ADDR=192.168.1.25:50054
     GRPC_TIMEOUT=2.0
3. Make sure inbound TCP ports 5000 and 50051-50054 are allowed through the
   firewall on the host machines.
4. Start each node on its assigned machine and visit http://localhost:5000 on
   the View Node machine.


Optional: Running the Smoke Test
--------------------------------
Make sure no nodes are currently running on ports 5000 or 50051-50054, then run:

  python tests/smoke_test.py

This boots all 5 nodes, tests student and faculty flows, kills Grades and Auth
to verify fault isolation, and checks DB recovery.


Seeded Test Accounts & Data
---------------------------
  Username  | Password | Role    | User ID
  ----------|----------|---------|--------
  student1  | pass123  | student | S001
  student2  | pass123  | student | S002
  prof1     | pass123  | faculty | F001

Seeded Data:
- Courses: CS101 (30 slots), CS102 (25), CS103 (20), CS104 (2 slots, 1 taken),
           CS105 (1 slot, already full for testing slot limits).
- Grades:  Pre-loaded past grades for S001 and S002.
- Notices: 2 starter announcements posted by prof1.
