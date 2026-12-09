"""
Group: Monolith
Redundant SQLite helper with connection pooling (Primary + Replica DBs).

Handles:
- Pre-warmed reusable connections per DB (SQLiteConnectionPool)
- Auto-restoring a missing DB file from the surviving copy on boot
- Dual-writes to both Primary and Replica
- Automatic read failover to Replica if Primary is missing or throws an error
"""

import os
import queue
import shutil
import sqlite3
import threading
from contextlib import contextmanager


class SQLiteConnectionPool:

    def __init__(self, db_path, pool_size=5, timeout=5.0, label="DB"):
        self.db_path = db_path
        self.pool_size = max(1, int(pool_size))
        self.timeout = timeout
        self.label = label
        self._pool = queue.Queue(maxsize=self.pool_size)
        self._created = 0
        self._lock = threading.Lock()
        self._closed = False

    def _create_connection(self):
        # check_same_thread=False lets gRPC worker threads share pooled connections
        conn = sqlite3.connect(
            self.db_path,
            check_same_thread=False,
            timeout=self.timeout,
        )
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def warm_up(self):
        # Fill the pool upfront once the DB file is ready
        if not os.path.exists(self.db_path):
            return

        with self._lock:
            while self._created < self.pool_size:
                conn_id = self._created + 1
                conn = self._create_connection()
                self._pool.put((conn_id, conn))
                self._created += 1

        print(f"[{self.label} POOL] Pre-warmed {self._created} reusable connections.")

    @contextmanager
    def get_connection(self):
        # Borrow a connection from the queue and make sure it gets returned (or dropped if broken)
        if self._closed:
            raise RuntimeError(f"Connection pool for {self.label} is closed.")
        if not os.path.exists(self.db_path):
            raise FileNotFoundError(f"Database file not found: {self.db_path}")

        # Create a connection on demand if warm_up wasn't called yet
        if self._pool.empty():
            with self._lock:
                if self._created < self.pool_size:
                    self._created += 1
                    conn_id = self._created
                    conn = self._create_connection()
                    self._pool.put((conn_id, conn))

        try:
            conn_id, conn = self._pool.get(timeout=self.timeout)
        except queue.Empty:
            raise RuntimeError(f"Connection pool exhausted for {self.label} (size={self.pool_size}).")

        print(f"[{self.label} POOL] Acquired conn #{conn_id} ({self._pool.qsize()}/{self.pool_size} idle)")

        healthy = True
        try:
            # Double-check the file is still there (useful when testing failover by deleting primary)
            if not os.path.exists(self.db_path):
                healthy = False
                raise FileNotFoundError(f"Database file missing: {self.db_path}")
            yield conn
        except (sqlite3.Error, OSError):
            try:
                conn.rollback()
            except sqlite3.Error:
                healthy = False
            raise
        finally:
            if healthy and not self._closed:
                self._pool.put((conn_id, conn))
                print(f"[{self.label} POOL] Returned conn #{conn_id} ({self._pool.qsize()}/{self.pool_size} idle)")
            else:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
                with self._lock:
                    self._created = max(0, self._created - 1)

    def close_all(self):
        self._closed = True
        closed_count = 0
        while not self._pool.empty():
            try:
                _, conn = self._pool.get_nowait()
                conn.close()
                closed_count += 1
            except (queue.Empty, sqlite3.Error):
                break
        if closed_count > 0:
            print(f"[{self.label} POOL] Closed {closed_count} pooled connection(s).")


class RedundantDatabase:

    def __init__(self, primary_path, replica_path, label="DB", pool_size=5):
        self.primary_path = primary_path
        self.replica_path = replica_path
        self.label = label
        self.pool_size = pool_size
        # ponytail: single write lock per DB; fine for low-write SQLite, move to Postgres if write contention grows
        self.write_lock = threading.Lock()

        # Make sure the DB folders (like backupdb/) exist before opening anything
        os.makedirs(os.path.dirname(os.path.abspath(self.primary_path)), exist_ok=True)
        os.makedirs(os.path.dirname(os.path.abspath(self.replica_path)), exist_ok=True)

        # If one copy got deleted while the node was off, restore it from the other
        self._sync_on_startup()

        self.primary_pool = SQLiteConnectionPool(
            self.primary_path, pool_size=self.pool_size, label=f"{self.label}-PRIMARY"
        )
        self.replica_pool = SQLiteConnectionPool(
            self.replica_path, pool_size=self.pool_size, label=f"{self.label}-REPLICA"
        )

    def _cleanup_wal_files(self, db_path):
        # Clear old WAL/SHM sidecar files before copying a restored DB over
        for suffix in ("-wal", "-shm"):
            sidecar = db_path + suffix
            if os.path.exists(sidecar):
                try:
                    os.remove(sidecar)
                except OSError:
                    pass

    def _sync_on_startup(self):
        primary_exists = os.path.exists(self.primary_path)
        replica_exists = os.path.exists(self.replica_path)

        if not primary_exists and replica_exists:
            self._cleanup_wal_files(self.primary_path)
            shutil.copy2(self.replica_path, self.primary_path)
            print(f"[{self.label} RECOVERY] Primary missing -> restored from Replica.")
        elif primary_exists and not replica_exists:
            self._cleanup_wal_files(self.replica_path)
            shutil.copy2(self.primary_path, self.replica_path)
            print(f"[{self.label} RECOVERY] Replica missing -> restored from Primary.")

    def init_schema(self, schema_statements):
        # Set up tables and WAL mode on both copies, then warm up the pools
        for role, path in [("Primary", self.primary_path), ("Replica", self.replica_path)]:
            conn = None
            try:
                conn = sqlite3.connect(path)
                conn.execute("PRAGMA journal_mode=WAL;")
                cur = conn.cursor()
                for sql in schema_statements:
                    cur.execute(sql)
                conn.commit()
            except (sqlite3.Error, OSError) as err:
                print(f"[{self.label} WARNING] Failed to initialize {role}: {err}")
            finally:
                if conn:
                    conn.close()

        self.primary_pool.warm_up()
        self.replica_pool.warm_up()

    def _run_read(self, sql, params, fetch_all):
        # Try Primary first; if it fails, automatically fall back to Replica
        for role, pool in [("Primary", self.primary_pool), ("Replica", self.replica_pool)]:
            try:
                with pool.get_connection() as conn:
                    cur = conn.cursor()
                    cur.execute(sql, params)
                    return cur.fetchall() if fetch_all else cur.fetchone()
            except (FileNotFoundError, sqlite3.Error, OSError, RuntimeError) as err:
                if role == "Primary":
                    print(f"[{self.label} FAILOVER] Primary read failed ({err}). Switching to Replica.")
                else:
                    raise RuntimeError(f"Both Primary and Replica read failed: {err}")

    def query_one(self, sql, params=()):
        return self._run_read(sql, params, fetch_all=False)

    def query_all(self, sql, params=()):
        return self._run_read(sql, params, fetch_all=True)

    def _run_write(self, sql, params, many):
        # Write to both Primary and Replica; only fail if both copies fail
        with self.write_lock:
            results = {"Primary": False, "Replica": False}

            for role, pool in [("Primary", self.primary_pool), ("Replica", self.replica_pool)]:
                try:
                    with pool.get_connection() as conn:
                        if many:
                            conn.executemany(sql, params)
                        else:
                            conn.execute(sql, params)
                        conn.commit()
                        results[role] = True
                except (FileNotFoundError, sqlite3.Error, OSError, RuntimeError) as err:
                    print(f"[{self.label} WRITE WARNING] {role} write failed: {err}")

            if not results["Primary"] and not results["Replica"]:
                raise RuntimeError("Write failed on both Primary and Replica databases.")

            return results["Primary"], results["Replica"]

    def execute_write(self, sql, params=()):
        return self._run_write(sql, params, many=False)

    def execute_many(self, sql, param_list):
        return self._run_write(sql, param_list, many=True)

    def close(self):
        self.primary_pool.close_all()
        self.replica_pool.close_all()
