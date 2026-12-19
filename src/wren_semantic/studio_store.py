import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .credential_cipher import CredentialCipher
from .errors import ServiceError
from .modeling import manifest_bytes


def now() -> str:
    return datetime.now(UTC).isoformat()


def draft_manifest(manifest):
    """Remove retired metadata from editable content without changing caller data."""
    result = deepcopy(manifest)
    for key in ("models", "views"):
        objects = result.get(key)
        if not isinstance(objects, list):
            continue
        for obj in objects:
            properties = obj.get("properties") if isinstance(obj, dict) else None
            if isinstance(properties, dict):
                properties.pop("analysisContract", None)
    return result


class StudioStore:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "studio.db"
        self.cipher = CredentialCipher(directory)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS drafts (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, dialect TEXT NOT NULL,
                    manifest TEXT NOT NULL, revision INTEGER NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS releases (
                    bundle_id TEXT PRIMARY KEY, dialect TEXT NOT NULL, manifest TEXT NOT NULL,
                    manifest_hash TEXT NOT NULL, draft_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS execution_sources (
                    source_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    dialect TEXT NOT NULL CHECK(dialect IN ('postgres','mysql')),
                    host TEXT NOT NULL,
                    port INTEGER NOT NULL CHECK(port BETWEEN 1 AND 65535),
                    database_name TEXT NOT NULL,
                    db_user TEXT NOT NULL,
                    tls TEXT NOT NULL CHECK(tls IN ('disable','require','verify-full')),
                    password_ciphertext TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS execution_bindings (
                    bundle_id TEXT NOT NULL, manifest_hash TEXT NOT NULL,
                    source_id TEXT NOT NULL, binding_id TEXT NOT NULL,
                    PRIMARY KEY (bundle_id, manifest_hash)
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, csrf TEXT NOT NULL, expires REAL NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in db.execute("PRAGMA table_info(drafts)")}
            if "deleted_at" not in columns:
                db.execute("ALTER TABLE drafts ADD COLUMN deleted_at TEXT")
            # Publications are immutable. Only editable drafts (including trash) migrate.
            for row in db.execute("SELECT id, manifest FROM drafts").fetchall():
                previous = json.loads(row["manifest"])
                cleaned = draft_manifest(previous)
                if cleaned != previous:
                    db.execute(
                        "UPDATE drafts SET manifest=?, revision=revision+1, updated_at=? "
                        "WHERE id=?",
                        (json.dumps(cleaned, ensure_ascii=False), now(), row["id"]),
                    )

    def _execution_source(self, row, include_password=False):
        if row is None:
            return None
        item = dict(row)
        ciphertext = item.pop("password_ciphertext", None)
        item["database"] = item.pop("database_name")
        item["user"] = item.pop("db_user")
        item["has_password"] = ciphertext is not None
        if include_password:
            item["password"] = self.cipher.decrypt(ciphertext)
        return item

    def execution_sources(self, include_passwords=False):
        """Return Studio-managed sources; plaintext is only decrypted in-process."""
        with self.connect() as db:
            rows = db.execute(
                "SELECT s.*, (SELECT COUNT(*) FROM execution_bindings b "
                "WHERE b.source_id=s.source_id) AS binding_count "
                "FROM execution_sources s ORDER BY s.name COLLATE NOCASE, s.source_id"
            ).fetchall()
        return [self._execution_source(row, include_passwords) for row in rows]

    def get_execution_source(self, source_id, include_password=False):
        with self.connect() as db:
            row = db.execute(
                "SELECT s.*, (SELECT COUNT(*) FROM execution_bindings b "
                "WHERE b.source_id=s.source_id) AS binding_count "
                "FROM execution_sources s WHERE s.source_id=?",
                (source_id,),
            ).fetchone()
        return self._execution_source(row, include_password)

    def execution_source_name_taken(self, name, exclude_source_id=None):
        with self.connect() as db:
            row = db.execute(
                "SELECT 1 FROM execution_sources WHERE name=? AND source_id<>?",
                (name, exclude_source_id or ""),
            ).fetchone()
        return row is not None

    def create_execution_source(self, fields, password):
        source_id = "src-" + uuid4().hex
        timestamp = now()
        try:
            with self.connect() as db:
                db.execute(
                    "INSERT INTO execution_sources(source_id,name,dialect,host,port,"
                    "database_name,db_user,tls,password_ciphertext,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        source_id,
                        fields["name"],
                        fields["dialect"],
                        fields["host"],
                        fields["port"],
                        fields["database"],
                        fields["user"],
                        fields["tls"],
                        self.cipher.encrypt(password),
                        timestamp,
                        timestamp,
                    ),
                )
        except sqlite3.IntegrityError:
            raise ServiceError(
                "SOURCE_NAME_EXISTS", "执行源名称已存在，请使用其他名称。", 409
            ) from None
        return self.get_execution_source(source_id)

    def update_execution_source(self, source_id, fields, password=None):
        assignments = [
            "name=?",
            "dialect=?",
            "host=?",
            "port=?",
            "database_name=?",
            "db_user=?",
            "tls=?",
        ]
        values = [
            fields["name"],
            fields["dialect"],
            fields["host"],
            fields["port"],
            fields["database"],
            fields["user"],
            fields["tls"],
        ]
        if password is not None:
            assignments.append("password_ciphertext=?")
            values.append(self.cipher.encrypt(password))
        assignments.append("updated_at=?")
        values.extend([now(), source_id])
        try:
            with self.connect() as db:
                result = db.execute(
                    f"UPDATE execution_sources SET {','.join(assignments)} WHERE source_id=?",
                    values,
                )
                if result.rowcount != 1:
                    raise ServiceError("SOURCE_NOT_FOUND", "执行源不存在或已被删除。", 404)
        except sqlite3.IntegrityError:
            raise ServiceError(
                "SOURCE_NAME_EXISTS", "执行源名称已存在，请使用其他名称。", 409
            ) from None
        return self.get_execution_source(source_id)

    def source_binding_ids(self, source_id):
        with self.connect() as db:
            return [
                row["bundle_id"]
                for row in db.execute(
                    "SELECT bundle_id FROM execution_bindings WHERE source_id=? ORDER BY bundle_id",
                    (source_id,),
                )
            ]

    def delete_execution_source(self, source_id):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if (
                db.execute(
                    "SELECT 1 FROM execution_sources WHERE source_id=?", (source_id,)
                ).fetchone()
                is None
            ):
                raise ServiceError("SOURCE_NOT_FOUND", "执行源不存在或已被删除。", 404)
            bindings = db.execute(
                "SELECT bundle_id FROM execution_bindings WHERE source_id=? ORDER BY bundle_id",
                (source_id,),
            ).fetchall()
            if bindings:
                names = "、".join(row["bundle_id"] for row in bindings[:5])
                raise ServiceError(
                    "SOURCE_IN_USE",
                    f"执行源仍被已发布版本绑定（{names}），请先解除绑定。",
                    409,
                )
            db.execute("DELETE FROM execution_sources WHERE source_id=?", (source_id,))
        return {"ok": True}

    def binding(self, entry):
        with self.connect() as db:
            row = db.execute(
                "SELECT source_id, binding_id FROM execution_bindings "
                "WHERE bundle_id=? AND manifest_hash=?",
                (entry.bundle_id, entry.manifest_hash),
            ).fetchone()
            return dict(row) if row else None

    def bind_source(self, entry, source_id, expected):
        key = (entry.bundle_id, entry.manifest_hash)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT binding_id FROM execution_bindings WHERE bundle_id=? AND manifest_hash=?",
                key,
            ).fetchone()
            if (row[0] if row else None) != expected:
                raise ServiceError("BINDING_CHANGED", "绑定已更新，请刷新后重试。", 409)
            if source_id is None:
                db.execute(
                    "DELETE FROM execution_bindings WHERE bundle_id=? AND manifest_hash=?", key
                )
            else:
                db.execute(
                    "INSERT OR REPLACE INTO execution_bindings "
                    "(bundle_id,manifest_hash,source_id,binding_id) VALUES (?,?,?,?)",
                    (*key, source_id, uuid4().hex),
                )

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def draft(row):
        if row is None:
            raise ServiceError("DRAFT_NOT_FOUND", "草稿不存在。", 404)
        item = dict(row)
        item["manifest"] = json.loads(item["manifest"])
        return item

    def list_drafts(self, deleted=False):
        clause = "IS NOT NULL" if deleted else "IS NULL"
        with self.connect() as db:
            return [
                self.draft(row)
                for row in db.execute(
                    f"SELECT * FROM drafts WHERE deleted_at {clause} ORDER BY updated_at DESC"
                )
            ]

    def get_draft(self, draft_id):
        with self.connect() as db:
            return self.draft(
                db.execute(
                    "SELECT * FROM drafts WHERE id=? AND deleted_at IS NULL", (draft_id,)
                ).fetchone()
            )

    def create_draft(self, name, dialect, manifest):
        manifest = draft_manifest(manifest)
        draft_id = uuid4().hex
        with self.connect() as db:
            db.execute(
                "INSERT INTO drafts(id,name,dialect,manifest,revision,updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (draft_id, name, dialect, json.dumps(manifest, ensure_ascii=False), 1, now()),
            )
        return self.get_draft(draft_id)

    def save_draft(self, draft_id, name, dialect, manifest, revision):
        manifest = draft_manifest(manifest)
        with self.connect() as db:
            result = db.execute(
                "UPDATE drafts SET name=?,dialect=?,manifest=?,revision=revision+1,updated_at=? "
                "WHERE id=? AND revision=? AND deleted_at IS NULL",
                (
                    name,
                    dialect,
                    json.dumps(manifest, ensure_ascii=False),
                    now(),
                    draft_id,
                    revision,
                ),
            )
            if result.rowcount != 1:
                self.mutation_conflict(db, draft_id)
        return self.get_draft(draft_id)

    @staticmethod
    def mutation_conflict(db, draft_id, deleted=False):
        row = db.execute("SELECT deleted_at FROM drafts WHERE id=?", (draft_id,)).fetchone()
        if row is None or (row["deleted_at"] is not None) != deleted:
            raise ServiceError("DRAFT_NOT_FOUND", "草稿不存在或已移入回收站。", 404)
        raise ServiceError("DRAFT_CONFLICT", "草稿已在其他页面更新，请刷新后重试。", 409)

    def update_metadata(self, draft_id, name, dialect, revision):
        with self.connect() as db:
            result = db.execute(
                "UPDATE drafts SET name=?,dialect=?,revision=revision+1,updated_at=? "
                "WHERE id=? AND revision=? AND deleted_at IS NULL",
                (name, dialect, now(), draft_id, revision),
            )
            if result.rowcount != 1:
                self.mutation_conflict(db, draft_id)
        return self.get_draft(draft_id)

    def delete_draft(self, draft_id, revision):
        timestamp = now()
        with self.connect() as db:
            result = db.execute(
                "UPDATE drafts SET deleted_at=?,updated_at=?,revision=revision+1 "
                "WHERE id=? AND revision=? AND deleted_at IS NULL",
                (timestamp, timestamp, draft_id, revision),
            )
            if result.rowcount != 1:
                self.mutation_conflict(db, draft_id)
        return {"id": draft_id, "revision": revision + 1, "deleted_at": timestamp}

    def restore_draft(self, draft_id, revision):
        with self.connect() as db:
            result = db.execute(
                "UPDATE drafts SET deleted_at=NULL,updated_at=?,revision=revision+1 "
                "WHERE id=? AND revision=? AND deleted_at IS NOT NULL",
                (now(), draft_id, revision),
            )
            if result.rowcount != 1:
                self.mutation_conflict(db, draft_id, deleted=True)
        return self.get_draft(draft_id)

    def releases(self):
        with self.connect() as db:
            return [
                dict(row) for row in db.execute("SELECT * FROM releases ORDER BY created_at DESC")
            ]

    def publish(self, draft, bundle):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM drafts WHERE id=?", (draft["id"],)).fetchone()
            if (
                current is None
                or current["deleted_at"] is not None
                or current["revision"] != draft["revision"]
            ):
                raise ServiceError("DRAFT_CONFLICT", "校验期间草稿已更新，请重新校验发布。", 409)
            try:
                db.execute(
                    "INSERT INTO releases VALUES (?,?,?,?,?,?,?)",
                    (
                        bundle.entry.bundle_id,
                        bundle.entry.dialect,
                        manifest_bytes(draft["manifest"]).decode(),
                        bundle.entry.manifest_hash,
                        draft["id"],
                        draft["revision"],
                        now(),
                    ),
                )
            except sqlite3.IntegrityError:
                raise ServiceError("BUNDLE_EXISTS", "版本 ID 已存在，请使用新版本。", 409) from None

    def new_session(self):
        token, csrf = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
            db.execute(
                "INSERT INTO sessions VALUES (?,?,?)",
                (
                    hashlib.sha256(token.encode()).hexdigest(),
                    csrf,
                    time.time() + 8 * 3600,
                ),
            )
        return token, csrf

    def session(self, token):
        with self.connect() as db:
            row = db.execute(
                "SELECT csrf,expires FROM sessions WHERE token_hash=?",
                (hashlib.sha256(token.encode()).hexdigest(),),
            ).fetchone()
        return dict(row) if row and row["expires"] > time.time() else None

    def logout(self, token):
        with self.connect() as db:
            db.execute(
                "DELETE FROM sessions WHERE token_hash=?",
                (hashlib.sha256(token.encode()).hexdigest(),),
            )
