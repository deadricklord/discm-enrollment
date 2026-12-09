# AGENTS.md - Monolith Distributed Enrollment System

## Architecture (5 Nodes, MVC + gRPC)
- `website_view/view_node.py` — Flask MVC View & gRPC gateway (HTTP :5000, no DB)
- `auth_node/auth_node.py` — Login, logout, session logs, JWT issuance (gRPC :50051)
- `courses_node/courses_node.py` — Course list & slot-checked enrollment (gRPC :50052)
- `grades_node/grades_node.py` — Student grade history & faculty grade upload (gRPC :50053)
- `announcements_node/announcements_node.py` — Standalone announcements board (gRPC :50054)
- `shared/` — `.proto` contracts, compiled `*_pb2*.py` stubs, `jwt_utils.py`, `backupdb.py`, `config_utils.py`

## Rules
- Backend nodes never call each other and never share a database file.
- Auth is stateless via signed JWT (`shared/jwt_utils.py`) passed in gRPC metadata (`authorization: Bearer <token>`), so other nodes stay up when `auth_node` is down.
- Every backend node uses `RedundantDatabase` (`shared/backupdb.py`) for Primary + Replica SQLite persistence and connection pooling.
- Keep comments concise and conversational. Apply the `ponytail` skill (smallest correct change, no speculative abstractions).

## Commands (run from repo root)
- Install deps: `pip install -r requirements.txt`
- Recompile protos (only after editing `shared/*.proto`):
  `python -m grpc_tools.protoc -I./shared --python_out=./shared --grpc_python_out=./shared ./shared/<name>.proto`
- Run smoke test: `.venv\Scripts\python.exe tests\smoke_test.py`
