================================================================================
DISTRIBUTED ONLINE ENROLLMENT SYSTEM (MVC + gRPC) - GROUP MONOLITH
================================================================================

1. SYSTEM OVERVIEW
--------------------------------------------------------------------------------
A 5-node distributed online enrollment portal built with Python, Flask, gRPC,
SQLite, and stateless JWT authentication. Each backend service owns its own
redundant SQLite persistence layer and connection pool so failures on one node
remain isolated from the rest of the system.

Architecture & Default Ports:
  - Node 1: View Node          (website_view/)        -> HTTP Port 5000
  - Node 2: Auth Node          (auth_node/)           -> gRPC Port 50051
  - Node 3: Courses Node       (courses_node/)        -> gRPC Port 50052
  - Node 4: Grades Node        (grades_node/)         -> gRPC Port 50053
  - Node 5: Announcements Node (announcements_node/)  -> gRPC Port 50054

Implemented Bonuses:
  [Bonus 1] Redundant Persistence Layer: Primary + Replica (backupdb/) SQLite
            databases with dual-write, automatic read failover, and startup
            recovery across all backend nodes.
  [Bonus 2] Additional Standalone Feature Node: Announcements Node (Node 5)
            running independently with its own database and gRPC service.
  [Bonus 3] Database Connection Pooling: Thread-safe SQLiteConnectionPool
            (configurable POOL_SIZE, WAL mode) pre-warmed for both Primary and
            Replica databases on all backend nodes.


2. FOLDER STRUCTURE
--------------------------------------------------------------------------------
P3-P4/
|-- shared/                 # .proto files, compiled gRPC stubs, jwt_utils.py,
|                           # config_utils.py, and backupdb.py (failover + pooling)
|-- website_view/           # Node 1: Flask MVC View + gRPC client gateway
|-- auth_node/              # Node 2: Login, logout, session logs, JWT issuance
|-- courses_node/           # Node 3: Course catalog and slot-checked enrollment
|-- grades_node/            # Node 4: Student grade viewing & faculty grade uploads
|-- announcements_node/     # Node 5: Campus announcements board (Bonus 2)


3. PREREQUISITES & INSTALLATION
--------------------------------------------------------------------------------
Requires Python 3.10 or higher.

Install required Python packages:
  pip install flask grpcio grpcio-tools PyJWT


4. BUILD / COMPILATION STEPS (gRPC Protocol Buffers)
--------------------------------------------------------------------------------
Run the following commands from the project root folder (P3-P4/) whenever any
.proto file inside shared/ is added or modified:

  python -m grpc_tools.protoc -I./shared --python_out=./shared --grpc_python_out=./shared ./shared/auth.proto
  python -m grpc_tools.protoc -I./shared --python_out=./shared --grpc_python_out=./shared ./shared/courses.proto
  python -m grpc_tools.protoc -I./shared --python_out=./shared --grpc_python_out=./shared ./shared/grades.proto
  python -m grpc_tools.protoc -I./shared --python_out=./shared --grpc_python_out=./shared ./shared/announcements.proto

This generates the *_pb2.py and *_pb2_grpc.py stubs inside shared/.


5. RUNNING THE SYSTEM (LOCALHOST)
--------------------------------------------------------------------------------
Open 5 separate terminals in the project root folder (P3-P4/) and run one node
per terminal:

  Terminal 1 (View):          python website_view/view_node.py
  Terminal 2 (Auth):          python auth_node/auth_node.py
  Terminal 3 (Courses):       python courses_node/courses_node.py
  Terminal 4 (Grades):        python grades_node/grades_node.py
  Terminal 5 (Announcements): python announcements_node/announcements_node.py

Once running, open a browser and visit:
  http://localhost:5000

Databases (primary + backupdb/ replica) are automatically created and seeded on
first startup.


6. MULTI-MACHINE / NETWORK DEPLOYMENT
--------------------------------------------------------------------------------
To run nodes across separate computers or VMs on the same LAN:
  1. Ensure every machine has an identical copy of the shared/ folder (so all
     nodes share the exact same JWT secret key in shared/jwt_utils.py).
  2. Edit website_view/config.txt on the View Node machine and replace
     "localhost" with each backend machine's IP address, e.g.:
       AUTH_ADDR=192.168.1.10:50051
       COURSES_ADDR=192.168.1.11:50052
       GRADES_ADDR=192.168.1.12:50053
       ANNOUNCEMENTS_ADDR=192.168.1.13:50054
  3. Allow inbound TCP traffic on ports 5000 and 50051-50054 in each machine's
     firewall.


7. SEEDED TEST ACCOUNTS
--------------------------------------------------------------------------------
  Username  | Password | Role    | User ID
  ----------|----------|---------|--------
  student1  | pass123  | student | S001
  student2  | pass123  | student | S002
  prof1     | pass123  | faculty | F001

Seeded Test Data:
  - Courses: CS101 (30 slots), CS102 (25), CS103 (20), CS104 (2 slots, 1 taken),
             CS105 (1 slot, FULL for testing slot limits).
  - Grades:  Pre-loaded past term grades for S001 and S002.
  - Notices: 2 initial announcements posted by prof1.