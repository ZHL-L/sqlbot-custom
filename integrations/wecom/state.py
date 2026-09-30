import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def single_instance(path: Path):
    """OS releases this lock even if the process crashes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        lock.seek(0, 2)
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            if __import__("os").name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("机器人接入进程已经运行，请先停止旧进程") from None
        try:
            yield
        finally:
            lock.seek(0)
            if __import__("os").name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


class State:
    """Only routing identifiers and timestamps; no questions, results or tokens."""

    def __init__(self, path: Path, namespace: str, ttl=86400):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.namespace = namespace
        self.ttl = ttl
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS chats (
                key TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, touched REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                key TEXT PRIMARY KEY, created REAL NOT NULL
            );
        """)

    def key(self, value):
        return json.dumps([self.namespace, value], ensure_ascii=False)

    def claim(self, msgid):
        now = time.time()
        with self.db:
            self.db.execute("DELETE FROM messages WHERE created < ?", (now - 7 * 86400,))
            self.db.execute("DELETE FROM chats WHERE touched < ?", (now - self.ttl,))
            inserted = self.db.execute("INSERT OR IGNORE INTO messages VALUES (?, ?)",
                                       (self.key(msgid), now))
        return inserted.rowcount == 1

    def get_chat(self, key):
        row = self.db.execute("SELECT chat_id FROM chats WHERE key = ? AND touched >= ?",
                              (self.key(key), time.time() - self.ttl)).fetchone()
        return row[0] if row else None

    def set_chat(self, key, chat_id):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO chats VALUES (?, ?, ?)",
                            (self.key(key), chat_id, time.time()))

    def reset(self, key):
        with self.db:
            self.db.execute("DELETE FROM chats WHERE key = ?", (self.key(key),))

    def close(self):
        self.db.close()
