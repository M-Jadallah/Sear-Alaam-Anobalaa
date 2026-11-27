"""Verified bootstrap/backup commands; never overwrite an existing library."""
import argparse
import codecs
from contextlib import closing
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import sys
import tempfile
import threading
import time

from .db import ROOT, DEFAULT_DB, DEFAULT_SOURCE

LEGACY_SEED_TABLES = ("sources", "biographies", "segments", "topic_hits", "person_mentions", "review_log",
                      "curation_batches", "curation_batch_members", "curation_diacritics", "reading_revision_batches",
                      "reading_revision_history", "pilot_documents", "pilot_evidence", "pilot_events", "pilot_reading_overlays")
BACKUP_FORMAT = "siyar-sqlite-backup-v1"
_SOURCE_SHA256_CACHE: dict[tuple[str, int, int], str] = {}
_SOURCE_SHA256_CACHE_LIMIT = 8
_CACHE_FLUSH_BYTES = 16 * 1024 * 1024
_BACKUP_STAGING_PREFIXES = ("tmp", "siyar-backup-")


def _progress(stage):
    if os.environ.get("SIYAR_DEPLOYMENT_DIAGNOSTICS") == "1":
        import resource
        print(json.dumps({"deployment_stage": stage, "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}), file=sys.stderr, flush=True)


def sha256(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=60)


def _flush_disk_cache(stream):
    """Bound dirty/clean page cache charged to small bootstrap/backup cgroups on Linux."""
    if stream.writable():
        stream.flush()
        os.fsync(stream.fileno())
    elif os.name == "posix":
        os.fsync(stream.fileno())
    if hasattr(os, "posix_fadvise"):
        os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def _drop_path_cache(path):
    """Release cached file pages on Linux without failing on Windows read handles."""
    if not hasattr(os, "posix_fadvise"):
        return
    with Path(path).open("rb") as handle:
        _flush_disk_cache(handle)


def _cached_source_sha256(source):
    path = Path(source).resolve()
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    cached = _SOURCE_SHA256_CACHE.get(key)
    if cached is not None:
        return cached
    digest = sha256(path)
    if len(_SOURCE_SHA256_CACHE) >= _SOURCE_SHA256_CACHE_LIMIT:
        _SOURCE_SHA256_CACHE.pop(next(iter(_SOURCE_SHA256_CACHE)))
    _SOURCE_SHA256_CACHE[key] = digest
    return digest


def _permission_error(path, exc):
    return PermissionError(
        f"تعذر الكتابة في '{path}': تحقق من ملكية وحدة التخزين وصلاحيات المستخدم UID/GID 10001:10001 ({exc})."
    )


def _sweep_stale_backup_staging(folder):
    """Remove leftover temporary staging directories after acquiring backup lock."""
    for entry in Path(folder).iterdir():
        if entry.is_dir() and not entry.is_symlink() and entry.name.startswith(_BACKUP_STAGING_PREFIXES):
            shutil.rmtree(entry, ignore_errors=True)


class _SQLiteText:
    def __init__(self, db, rowid):
        self.db, self.rowid = db, rowid

    def chunks(self):
        decoder = codecs.getincrementaldecoder("utf-8")()
        with self.db.blobopen("sources", "full_text", self.rowid, readonly=True) as stream:
            while raw := stream.read(65536):
                yield decoder.decode(raw)
            yield decoder.decode(b"", final=True)


def _hash_row(digest, row):
    """Preserve the v1 JSON bytes without duplicating the whole book string."""
    if isinstance(row, tuple) and not any(
        isinstance(value, bytes) or (isinstance(value, str) and len(value) > 65536)
        for value in row
    ):
        digest.update(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        digest.update(b"\n")
        return
    digest.update(b"[")
    for index, value in enumerate(row):
        if index:
            digest.update(b",")
        if isinstance(value, (str, _SQLiteText)):
            digest.update(b'"')
            chunks = value.chunks() if isinstance(value, _SQLiteText) else (value[start:start + 65536] for start in range(0, len(value), 65536))
            for chunk in chunks:
                escaped = json.dumps(chunk, ensure_ascii=False)
                digest.update(escaped[1:-1].encode("utf-8"))
            digest.update(b'"')
        elif isinstance(value, bytes):
            digest.update(b'{"blob":"' + value.hex().encode("ascii") + b'"}')
        else:
            digest.update(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    digest.update(b"]\n")


def _identifier(name):
    return '"' + name.replace('"', '""') + '"'


def inventory(path, *, only=None):
    """Fingerprint application tables; the database digest also covers indexes."""
    with closing(readonly(path)) as db:
        db.execute("BEGIN")
        return _table_inventory(db, only=only)


def _ordered_rows(db, table, without_rowid):
    if table == "sources" and not without_rowid:
        columns = [name for (name,) in db.execute("SELECT name FROM pragma_table_info(?) ORDER BY cid", (table,))]
        if "full_text" in columns:
            text_index = columns.index("full_text")
            selection = ",".join("NULL" if name == "full_text" else _identifier(name) for name in columns)
            for raw in db.execute(f"SELECT rowid,{selection} FROM sources ORDER BY rowid"):
                values = list(raw[1:])
                values[text_index] = _SQLiteText(db, raw[0])
                yield values
            return
    order = "rowid"
    if without_rowid:
        keys = db.execute("SELECT name FROM pragma_table_info(?) WHERE pk>0 ORDER BY pk", (table,))
        order = ",".join(_identifier(name) for (name,) in keys)
    yield from db.execute(f"SELECT * FROM {_identifier(table)} ORDER BY {order}")


def _table_inventory(db, *, only=None):
    result = {}
    tables = sorted(
        (name, without_rowid) for _, name, kind, _, without_rowid, _ in db.execute("PRAGMA main.table_list")
        if kind == "table" and not name.startswith("sqlite_")
    )
    for table, without_rowid in tables:
        if only is not None and table not in only:
            continue
        digest = hashlib.sha256()
        count = 0
        for row in _ordered_rows(db, table, without_rowid):
            _hash_row(digest, row)
            count += 1
        result[table] = {"rows": count, "sha256": digest.hexdigest()}
    return result


def _legacy_inventory(tables):
    return {name: tables[name] for name in LEGACY_SEED_TABLES if name in tables}


def _verify_integrity(db):
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("فشل فحص سلامة SQLite.")


def verify_library(database, source, *, full=True):
    if not Path(database).is_file() or not Path(source).is_file():
        raise ValueError("اختر data/source.mARkdown وقاعدة المكتبة الأصلية؛ البيانات مفقودة.")
    with closing(readonly(database)) as db:
        db.execute("BEGIN")
        rows = db.execute("SELECT sha256,is_synthetic,rowid FROM sources").fetchall()
        if len(rows) != 1 or rows[0][1]:
            raise ValueError("يجب أن تحتوي حزمة الإنتاج مصدرًا حقيقيًا واحدًا.")
        source_digest = sha256(source) if full else _cached_source_sha256(source)
        if source_digest != rows[0][0]:
            raise ValueError("بصمة ملف المصدر لا تطابق قاعدة المكتبة.")
        if full:
            _verify_integrity(db)
            # Incremental BLOB I/O also accepts SQLite TEXT and returns its UTF-8
            # bytes. Compare without creating several whole-book strings.
            with db.blobopen("sources", "full_text", rows[0][2], readonly=True) as stored, Path(source).open("rb") as original:
                if original.read(3) != b"\xef\xbb\xbf":
                    original.seek(0)
                while chunk := original.read(65536):
                    if stored.read(len(chunk)) != chunk:
                        raise ValueError("النص المخزن ليس مطابقًا للمصدر حرفيًا.")
                if stored.read(1):
                    raise ValueError("النص المخزن ليس مطابقًا للمصدر حرفيًا.")
        return {"source_sha256": rows[0][0]}


def snapshot(database, destination):
    deadline = time.monotonic() + 300
    flushed_pages = 0
    def progress(status, remaining, total):
        nonlocal flushed_pages
        if status not in (sqlite3.SQLITE_OK, sqlite3.SQLITE_DONE, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise RuntimeError(f"SQLite backup failed with status {status}")
        if time.monotonic() > deadline:
            raise TimeoutError("SQLite backup did not complete within 300 seconds")
        copied = total - remaining
        if os.name == "posix" and (copied - flushed_pages) * page_size >= _CACHE_FLUSH_BYTES:
            _flush_disk_cache(staged)
            flushed_pages = copied
    with closing(readonly(database)) as original, closing(sqlite3.connect(destination)) as target:
        page_size = original.execute("PRAGMA page_size").fetchone()[0]
        with Path(destination).open("rb") as staged:
            original.backup(target, pages=256, sleep=0.01, progress=progress)


def package(database, source, folder):
    verify_library(database, source)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if (folder / "manifest.json").exists():
        raise ValueError("حزمة التهيئة موجودة؛ اختر مجلد إصدار جديدًا.")
    with tempfile.TemporaryDirectory() as temporary:
        copied = Path(temporary) / "library.sqlite3"
        snapshot(database, copied)
        details = verify_library(copied, source)
        tables = inventory(copied)
        details.update({"format": "siyar-seed-v1", "database_sha256": sha256(copied),
                        "database_bytes": copied.stat().st_size, "tables": _legacy_inventory(tables),
                        "table_inventory": tables, "parts": []})
        compressed = Path(temporary) / "library.sqlite3.gz"
        with copied.open("rb") as src, compressed.open("wb") as dst:
            with gzip.GzipFile(fileobj=dst, mode="wb", mtime=0) as zipped:
                shutil.copyfileobj(src, zipped, length=1024 * 1024)
        with compressed.open("rb") as stream:
            number = 0
            while chunk := stream.read(20 * 1024 * 1024):
                part = folder / f"library.sqlite3.gz.part{number:03d}"
                part.write_bytes(chunk)
                details["parts"].append({"name": part.name, "size": len(chunk), "sha256": sha256(part)})
                number += 1
        (folder / "manifest.json").write_text(json.dumps(details, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return details


def _decompress(archive, destination, expected_size=None):
    with gzip.open(archive, "rb") as src, destination.open("xb") as dst:
        pending_flush = 0
        remaining = expected_size
        while chunk := src.read(1024 * 1024 if remaining is None else min(1024 * 1024, remaining + 1)):
            if remaining is not None:
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("حجم قاعدة البيانات يتجاوز حجم البيان.")
            dst.write(chunk)
            pending_flush += len(chunk)
            if pending_flush >= 16 * 1024 * 1024:
                _flush_disk_cache(dst)
                pending_flush = 0
        _flush_disk_cache(dst)
    if remaining not in (None, 0):
        raise ValueError("حجم قاعدة البيانات لا يطابق البيان.")


def _require_new_database(destination):
    if any(os.path.lexists(str(destination) + suffix) for suffix in ("", "-wal", "-shm", "-journal")):
        raise ValueError("اختر مسارًا جديدًا بلا قاعدة حية أو ملفات SQLite مساندة.")


def _publish_new_database(staged, destination):
    _require_new_database(destination)
    try:
        os.link(staged, destination)
    except FileExistsError as exc:
        raise ValueError("اختر ملفًا جديدًا؛ لا تستبدل قاعدة حية.") from exc


def unpack(folder, database, source):
    folder, database = Path(folder), Path(database)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("format") != "siyar-seed-v1" or manifest["source_sha256"] != sha256(source):
        raise ValueError("حزمة التهيئة أو بصمة المصدر غير صالحة.")
    if database.exists():
        verify_library(database, source)
        return {"status": "preserved", "source_sha256": manifest["source_sha256"]}
    _require_new_database(database)
    try:
        database.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=database.parent, prefix="siyar-unpack-") as temporary:
            zipped = Path(temporary) / "seed.gz"
            with zipped.open("wb") as target:
                for item in manifest["parts"]:
                    name = item["name"]
                    if Path(name).name != name or "/" in name or "\\" in name:
                        raise ValueError("مسار جزء الحزمة غير آمن.")
                    path = folder / name
                    if path.stat().st_size != item["size"] or sha256(path) != item["sha256"]:
                        raise ValueError("جزء حزمة تالف: " + name)
                    with path.open("rb") as stream:
                        shutil.copyfileobj(stream, target, length=1024 * 1024)
                    _flush_disk_cache(target)
            staged = Path(temporary) / "library.sqlite3"
            _progress("seed_parts_verified")
            _decompress(zipped, staged, manifest["database_bytes"])
            if sha256(staged) != manifest["database_sha256"]:
                raise ValueError("بصمة قاعدة التهيئة غير صالحة.")
            _progress("seed_database_verified")
            verify_library(staged, source)
            _progress("seed_source_verified")
            extended = manifest.get("table_inventory")
            tables = inventory(staged, only=LEGACY_SEED_TABLES if extended is None else None)
            if _legacy_inventory(tables) != manifest["tables"] or (extended is not None and extended != tables):
                raise ValueError("تغيرت الطبقات أو سجلات المراجعة أثناء النقل.")
            _progress("seed_inventory_verified")
            _publish_new_database(staged, database)
    except PermissionError as exc:
        raise _permission_error(database.parent, exc) from exc
    return {"status": "initialized", "source_sha256": manifest["source_sha256"]}


def backup(database, folder, *, kind="daily"):
    folder = Path(folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        # Coordinate periodic and manual backups across processes. The lock is a
        # separate tiny SQLite database, never a write transaction on the library.
        with closing(sqlite3.connect(folder / ".backup-coordination.sqlite3", timeout=120)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            return _backup_locked(database, folder, kind=kind)
    except PermissionError as exc:
        raise _permission_error(folder, exc) from exc
    except sqlite3.OperationalError as exc:
        if not os.access(folder, os.W_OK | os.X_OK):
            raise _permission_error(folder, exc) from exc
        raise


def backup_manifest_path(archive):
    archive = Path(archive)
    return archive.with_name(archive.name + ".manifest.json")


def _fingerprints(path):
    with closing(readonly(path)) as db:
        db.execute("BEGIN")
        tables = _table_inventory(db)
        source_sha256 = None
        if "sources" in tables and tables["sources"]["rows"] == 1:
            source_sha256 = db.execute("SELECT sha256 FROM sources").fetchone()[0]
    return {"source_sha256": source_sha256, "tables": tables}


def _backup_locked(database, folder, *, kind):
    _progress("backup_snapshot_started")
    _sweep_stale_backup_staging(folder)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    with tempfile.TemporaryDirectory(dir=folder, prefix="siyar-backup-") as temporary:
        staged = Path(temporary) / "library.sqlite3"
        snapshot(database, staged)
        _progress("backup_snapshot_complete")
        with closing(readonly(staged)) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("فشل فحص النسخة الاحتياطية.")
        _drop_path_cache(staged)
        output = folder / f"{Path(database).stem}-{kind}-{stamp}.sqlite3.gz"
        database_sha256 = sha256(staged)
        _drop_path_cache(staged)
        fingerprints = _fingerprints(staged)
        _drop_path_cache(staged)
        manifest = {"format": BACKUP_FORMAT, "database_bytes": staged.stat().st_size,
                    "database_sha256": database_sha256, **fingerprints}
        working = Path(temporary) / output.name
        # Explicit level is stable across Python versions (3.14 changed the
        # gzip default). Runtime backups share limited CPU/RAM on the VPS.
        with staged.open("rb") as src, working.open("wb") as compressed:
            last_flushed = 0
            read_since_drop = 0
            with gzip.GzipFile(filename="", fileobj=compressed, mode="wb", compresslevel=3, mtime=0) as dst:
                while chunk := src.read(1024 * 1024):
                    dst.write(chunk)
                    read_since_drop += len(chunk)
                    pos = compressed.tell()
                    if pos - last_flushed >= _CACHE_FLUSH_BYTES:
                        _flush_disk_cache(compressed)
                        last_flushed = compressed.tell()
                    if read_since_drop >= _CACHE_FLUSH_BYTES:
                        if hasattr(os, "posix_fadvise"):
                            os.posix_fadvise(src.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                        read_since_drop = 0
            _flush_disk_cache(compressed)
            if hasattr(os, "posix_fadvise"):
                os.posix_fadvise(src.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        manifest_path = backup_manifest_path(output)
        staged_manifest = Path(temporary) / manifest_path.name
        with staged_manifest.open("w", encoding="utf-8") as dst:
            json.dump(manifest, dst, ensure_ascii=False, indent=2)
            dst.write("\n")
            _flush_disk_cache(dst)
        os.replace(staged_manifest, manifest_path)
        try:
            os.replace(working, output)
        except OSError:
            manifest_path.unlink()
            raise
        _progress("backup_compression_complete")
    previous = sorted(folder.glob(f"{Path(database).stem}-{kind}-*.sqlite3.gz"), reverse=True)
    for old in previous[3 if kind == "daily" else 1:]:
        old.unlink()
        backup_manifest_path(old).unlink(missing_ok=True)
    return output


def restore(archive, destination, *, require_manifest=False):
    archive = Path(archive)
    destination = Path(destination)
    _require_new_database(destination)
    manifest_path = backup_manifest_path(archive)
    manifest = None
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (not isinstance(manifest, dict) or manifest.get("format") != BACKUP_FORMAT
                or type(manifest.get("database_bytes")) is not int or manifest["database_bytes"] <= 0
                or "source_sha256" not in manifest or not isinstance(manifest.get("tables"), dict)):
            raise ValueError("بيان النسخة الاحتياطية غير صالح.")
    elif require_manifest:
        raise ValueError("بيان النسخة الاحتياطية مفقود.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        staged = Path(temporary) / "restored.sqlite3"
        _decompress(archive, staged, manifest["database_bytes"] if manifest else None)
        if manifest and sha256(staged) != manifest.get("database_sha256"):
            raise ValueError("بصمة قاعدة البيانات المستعادة لا تطابق البيان.")
        with closing(readonly(staged)) as db:
            _verify_integrity(db)
        fingerprints = _fingerprints(staged)
        if manifest and (fingerprints["source_sha256"] != manifest.get("source_sha256")
                         or fingerprints["tables"] != manifest.get("tables")):
            raise ValueError("بصمة المصدر أو جرد الجداول لا يطابق بيان النسخة الاحتياطية.")
        _publish_new_database(staged, destination)
    return {"restored": str(destination), "verification": "manifest" if manifest else "sqlite_only",
            "source_sha256": fingerprints["source_sha256"], "table_count": len(fingerprints["tables"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("package", "init", "verify", "inventory", "backup", "backup-loop", "restore"))
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("SIYAR_DB", DEFAULT_DB)))
    parser.add_argument("--source", type=Path, default=Path(os.environ.get("SIYAR_SOURCE", DEFAULT_SOURCE)))
    parser.add_argument("--folder", type=Path, default=ROOT / "deploy" / "seed")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--require-manifest", action="store_true", help="reject backups without a companion manifest")
    args = parser.parse_args()
    if args.command == "package":
        result = package(args.db, args.source, args.folder)
    elif args.command == "init":
        _progress("init_started")
        result = unpack(args.folder, args.db, args.source)
        _progress("unpack_complete")
        if result["status"] == "preserved":
            backup(args.db, Path(os.environ.get("SIYAR_BACKUP_DIR", args.db.parent / "backups")), kind="before-migration")
        # Initialization touches schema only in the isolated persistent copy.
        from .db import initialize
        try:
            initialize(args.db)
        except PermissionError as exc:
            raise _permission_error(args.db.parent, exc) from exc
        except sqlite3.OperationalError as exc:
            if "readonly" in str(exc).lower() or not os.access(args.db.parent, os.W_OK | os.X_OK):
                raise _permission_error(args.db, exc) from exc
            raise
        _progress("schema_complete")
        verify_library(args.db, args.source)
        _progress("init_complete")
    elif args.command == "verify":
        result = verify_library(args.db, args.source)
    elif args.command == "inventory":
        result = _fingerprints(args.db)
    elif args.command == "restore":
        if not args.archive:
            parser.error("--archive is required")
        result = restore(args.archive, args.db, require_manifest=args.require_manifest)
    elif args.command == "backup":
        result = {"backup": str(backup(args.db, args.folder))}
        auth = Path(os.environ.get("SIYAR_AUTH_DB", args.db.parent / "auth.sqlite3"))
        if auth.is_file():
            result["auth_backup"] = str(backup(auth, args.folder))
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return
    else:
        stop_event = threading.Event()
        def _handle_stop(signum, _frame):
            print(json.dumps({"event": "backup_loop_stopping", "signal": signum}, ensure_ascii=False), file=sys.stderr, flush=True)
            stop_event.set()
        for sig in (signal.SIGTERM, signal.SIGINT):
            if hasattr(signal, sig.name):
                signal.signal(sig, _handle_stop)
        backoff = 30
        while not stop_event.is_set():
            try:
                result = {"backup": str(backup(args.db, args.folder))}
                auth = Path(os.environ.get("SIYAR_AUTH_DB", args.db.parent / "auth.sqlite3"))
                if auth.is_file():
                    result["auth_backup"] = str(backup(auth, args.folder))
                print(json.dumps(result, ensure_ascii=False), flush=True)
                backoff = 30
                stop_event.wait(24 * 3600)
            except Exception as exc:
                print(
                    json.dumps(
                        {
                            "event": "backup_error",
                            "error": str(exc),
                            "retry_seconds": backoff,
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        },
                        ensure_ascii=False,
                    ),
                    file=sys.stderr,
                    flush=True,
                )
                stop_event.wait(backoff)
                backoff = min(backoff * 2, 300)
        return
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
