"""Local SQLite store and schema bootstrap."""
from __future__ import annotations

import sqlite3
import json
import csv
import hashlib
import shutil
import tempfile
import zipfile
import re
import os
from pathlib import Path
from typing import Any

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS tests (
 id INTEGER PRIMARY KEY, title TEXT NOT NULL, config_json TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS students (
 roll_number TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', class_name TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS batches (
 id INTEGER PRIMARY KEY, test_id INTEGER NOT NULL REFERENCES tests(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, source_folder TEXT NOT NULL DEFAULT '',
 expected_pages INTEGER NOT NULL DEFAULT 0, processed_pages INTEGER NOT NULL DEFAULT 0,
 error_count INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'complete'
);
CREATE TABLE IF NOT EXISTS batch_log (
 id INTEGER PRIMARY KEY, batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
 logged_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, level TEXT NOT NULL,
 source_file TEXT NOT NULL DEFAULT '', message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS batch_log_batch_id ON batch_log(batch_id,id);
CREATE TABLE IF NOT EXISTS results (
 id INTEGER PRIMARY KEY, batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
 roll_number TEXT NOT NULL DEFAULT '', scanned_name TEXT NOT NULL DEFAULT '', set_code TEXT NOT NULL, answers_json TEXT NOT NULL,
 test_code TEXT NOT NULL DEFAULT '',
 score REAL NOT NULL DEFAULT 0, review_required INTEGER NOT NULL DEFAULT 0, image_path TEXT NOT NULL DEFAULT '',
 preview_path TEXT NOT NULL DEFAULT '', thresholds_json TEXT NOT NULL DEFAULT '{}', marks_json TEXT NOT NULL DEFAULT '{}',
 flags_json TEXT NOT NULL DEFAULT '[]', processed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 UNIQUE(batch_id, image_path)
);
CREATE INDEX IF NOT EXISTS results_batch_roll ON results(batch_id, roll_number);
CREATE TABLE IF NOT EXISTS correction_audit (
 id INTEGER PRIMARY KEY, result_id INTEGER NOT NULL REFERENCES results(id) ON DELETE CASCADE,
 question_id TEXT NOT NULL, old_answer TEXT, new_answer TEXT, changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS config_audit (
 id INTEGER PRIMARY KEY, test_id INTEGER NOT NULL REFERENCES tests(id) ON DELETE CASCADE,
 old_config_json TEXT NOT NULL, new_config_json TEXT NOT NULL, changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS app_settings (
 key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_drafts (
 result_id INTEGER PRIMARY KEY REFERENCES results(id) ON DELETE CASCADE,
 payload_json TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""
SCHEMA_VERSION = 9


def match_student_by_roll(students_by_roll: dict[str, dict[str, Any]], roll_number: str) -> dict[str, Any] | None:
    """Resolve a student record by exact roll number, else a unique leading-zero-normalized numeric match."""
    roll = str(roll_number or "").strip()
    if not roll:
        return None
    if roll in students_by_roll:
        return students_by_roll[roll]
    if roll.isdigit():
        stripped = roll.lstrip("0") or "0"
        matches = [
            student for key, student in students_by_roll.items()
            if key.isdigit() and (key.lstrip("0") or "0") == stripped
        ]
        if len(matches) == 1:
            return matches[0]
    return None


def _roster_header(value: Any) -> str:
    normalized = re.sub(r"[\s\-]+", "_", str(value).strip().lower())
    aliases = {
        "roll": "roll_number", "roll_no": "roll_number", "rollno": "roll_number",
        "student_id": "roll_number", "admission_no": "roll_number",
        "student_name": "name", "full_name": "name",
        "e_mail": "email", "email_address": "email", "mail": "email",
        "class": "class_name", "classroom": "class_name",
    }
    return aliases.get(normalized, normalized)


def _clean_email(value: Any) -> str:
    """Trim an e-mail address and reject anything that is clearly not one (blank is allowed)."""
    text = "" if value is None else str(value).strip()
    if text and not re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+", text):
        raise ValueError(f"'{text}' is not a valid email address")
    return text


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class _ClosingConnection(sqlite3.Connection):
    """Connection whose ``with`` block commits/rolls back and then closes it.

    The stock sqlite3 context manager leaves the file handle open, which keeps the
    database locked on Windows until garbage collection.
    """

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def _database_connection(path: str | Path) -> sqlite3.Connection:
    """Open a connection with schema constraints enforced for this connection."""
    connection = sqlite3.connect(path, factory=_ClosingConnection)
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def initialize_database(path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with _database_connection(target) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"Database schema {version} is newer than this app supports ({SCHEMA_VERSION})")
        connection.executescript(SCHEMA)
        batch_columns = {row[1] for row in connection.execute("PRAGMA table_info(batches)")}
        if "expected_pages" not in batch_columns:
            connection.execute("ALTER TABLE batches ADD COLUMN expected_pages INTEGER NOT NULL DEFAULT 0")
        if "processed_pages" not in batch_columns:
            connection.execute("ALTER TABLE batches ADD COLUMN processed_pages INTEGER NOT NULL DEFAULT 0")
        if "error_count" not in batch_columns:
            connection.execute("ALTER TABLE batches ADD COLUMN error_count INTEGER NOT NULL DEFAULT 0")
        if "status" not in batch_columns:
            # Existing batches predate explicit completion tracking and are retained as complete.
            connection.execute("ALTER TABLE batches ADD COLUMN status TEXT NOT NULL DEFAULT 'complete'")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(results)")}
        if "preview_path" not in columns:
            connection.execute("ALTER TABLE results ADD COLUMN preview_path TEXT NOT NULL DEFAULT ''")
        if "thresholds_json" not in columns:
            connection.execute("ALTER TABLE results ADD COLUMN thresholds_json TEXT NOT NULL DEFAULT '{}'")
        if "marks_json" not in columns:
            connection.execute("ALTER TABLE results ADD COLUMN marks_json TEXT NOT NULL DEFAULT '{}'")
        if "flags_json" not in columns:
            connection.execute("ALTER TABLE results ADD COLUMN flags_json TEXT NOT NULL DEFAULT '[]'")
        if "processed_at" not in columns:
            connection.execute("ALTER TABLE results ADD COLUMN processed_at TEXT NOT NULL DEFAULT ''")
            connection.execute("UPDATE results SET processed_at=CURRENT_TIMESTAMP WHERE processed_at=''")
        if "uploaded_at" not in columns:
            connection.execute("ALTER TABLE results ADD COLUMN uploaded_at TEXT NOT NULL DEFAULT ''")
            connection.execute("UPDATE results SET uploaded_at=COALESCE(NULLIF(processed_at,''),CURRENT_TIMESTAMP) WHERE uploaded_at=''")
        if "scanned_name" not in columns:
            connection.execute("ALTER TABLE results ADD COLUMN scanned_name TEXT NOT NULL DEFAULT ''")
        if "test_code" not in columns:
            connection.execute("ALTER TABLE results ADD COLUMN test_code TEXT NOT NULL DEFAULT ''")
        if "email" not in {row[1] for row in connection.execute("PRAGMA table_info(students)")}:
            connection.execute("ALTER TABLE students ADD COLUMN email TEXT NOT NULL DEFAULT ''")
        connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS results_batch_image ON results(batch_id,image_path)")
        connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


class Repository:
    """Small transactional repository for tests, batches, scans, and corrections."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        initialize_database(path)
        self._seed_reference_catalog()

    @staticmethod
    def _reference_setting(kind: str) -> str:
        if kind not in {"classes", "subjects"}:
            raise ValueError("Reference list must be classes or subjects")
        return f"reference_{kind}"

    @staticmethod
    def _merge_reference_values(db: sqlite3.Connection, kind: str, values: list[str]) -> None:
        key = Repository._reference_setting(kind)
        row = db.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
        existing = json.loads(row[0]) if row else []
        by_case = {str(value).strip().casefold(): str(value).strip() for value in existing if str(value).strip()}
        for value in values:
            normalized = str(value).strip()
            if normalized:
                by_case.setdefault(normalized.casefold(), normalized)
        ordered = sorted(by_case.values(), key=str.casefold)
        db.execute("INSERT INTO app_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, json.dumps(ordered, ensure_ascii=False)))

    def _seed_reference_catalog(self) -> None:
        """Backfill reusable lists from saved roster and historical test configs once at startup."""
        with _database_connection(self.path) as db:
            ready = db.execute("SELECT value FROM app_settings WHERE key='reference_catalog_seeded'").fetchone()
            if ready and ready[0] == "1":
                return
            classes = [row[0] for row in db.execute("SELECT DISTINCT class_name FROM students WHERE TRIM(class_name)<>''")]
            test_rows = db.execute("SELECT config_json FROM tests").fetchall()
            subjects: list[str] = []
            for (raw_config,) in test_rows:
                try:
                    config = json.loads(raw_config)
                    test = config.get("test", {})
                    classes.append(test.get("class", ""))
                    if test.get("subjects"):
                        subjects.extend(test["subjects"])
                    elif test.get("subject"):
                        subjects.append(test["subject"])
                    subjects.extend(section.get("subject") or section.get("title", "")
                                    for section in test.get("sections", []) if isinstance(section, dict))
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
            if not classes and not subjects:
                return
            self._merge_reference_values(db, "classes", classes)
            self._merge_reference_values(db, "subjects", subjects)
            db.execute("INSERT INTO app_settings(key,value) VALUES ('reference_catalog_seeded','1') "
                       "ON CONFLICT(key) DO UPDATE SET value='1'")

    def reference_values(self, kind: str) -> list[str]:
        key = self._reference_setting(kind)
        try:
            values = json.loads(self.get_setting(key, "[]"))
        except json.JSONDecodeError:
            values = []
        return sorted({str(value).strip() for value in values if str(value).strip()}, key=str.casefold)

    def add_reference_value(self, kind: str, value: str) -> list[str]:
        value = value.strip()
        if not value:
            raise ValueError("Enter a name first")
        values = self.reference_values(kind)
        if any(existing.casefold() == value.casefold() for existing in values):
            raise ValueError(f"{value} already exists")
        with _database_connection(self.path) as db:
            self._merge_reference_values(db, kind, [value])
        return self.reference_values(kind)

    def remember_reference_values(self, kind: str, values: list[str]) -> None:
        with _database_connection(self.path) as db:
            self._merge_reference_values(db, kind, values)

    def rename_reference_value(self, kind: str, old: str, new: str) -> list[str]:
        old, new = old.strip(), new.strip()
        if not old or not new:
            raise ValueError("A name is required")
        values = self.reference_values(kind)
        if not any(value.casefold() == old.casefold() for value in values):
            raise ValueError(f"{old} was not found")
        if any(value.casefold() == new.casefold() and value.casefold() != old.casefold() for value in values):
            raise ValueError(f"{new} already exists")
        with _database_connection(self.path) as db:
            renamed = [new if value.casefold() == old.casefold() else value for value in values]
            self._merge_reference_values(db, kind, [])
            db.execute("UPDATE app_settings SET value=? WHERE key=?", (json.dumps(sorted(renamed, key=str.casefold), ensure_ascii=False), self._reference_setting(kind)))
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT id,config_json FROM tests").fetchall()
            for row in rows:
                try:
                    config = json.loads(row["config_json"])
                    from omr_exam.config import normalize_config
                    normalize_config(config)
                    test = config.get("test", {})
                    if kind == "classes":
                        if str(test.get("class", "")).casefold() == old.casefold():
                            test["class"] = new
                    else:
                        test["subjects"] = [new if str(value).casefold() == old.casefold() else value for value in test.get("subjects", [])]
                        for section in test.get("sections", []):
                            if str(section.get("subject", "")).casefold() == old.casefold():
                                section["subject"] = new
                            if str(section.get("title", "")).casefold() == old.casefold():
                                section["title"] = new
                        for question in config.get("questions", []):
                            if str(question.get("section", "")).casefold() == old.casefold():
                                question["section"] = new
                        for set_cfg in config.get("sets", {}).values():
                            for section in set_cfg.get("sections", []):
                                if str(section.get("subject", "")).casefold() == old.casefold():
                                    section["subject"] = new
                                if str(section.get("title", "")).casefold() == old.casefold():
                                    section["title"] = new
                            for qid, subj in list(set_cfg.get("question_subjects", {}).items()):
                                if str(subj).casefold() == old.casefold():
                                    set_cfg["question_subjects"][qid] = new
                    db.execute("UPDATE tests SET config_json=? WHERE id=?", (json.dumps(config, ensure_ascii=False), row["id"]))
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
            if kind == "classes":
                db.execute("UPDATE students SET class_name=? WHERE class_name=? COLLATE NOCASE", (new, old))
        if kind == "subjects":
            codes = self.test_codes()
            if any(entry["subject"].casefold() == old.casefold() for entry in codes):
                self._write_test_codes([{**entry, "subject": new} if entry["subject"].casefold() == old.casefold() else entry
                                        for entry in codes])
        return self.reference_values(kind)

    def delete_reference_value(self, kind: str, value: str) -> list[str]:
        value = value.strip()
        values = self.reference_values(kind)
        remaining = [item for item in values if item.casefold() != value.casefold()]
        if len(remaining) == len(values):
            return values
        with _database_connection(self.path) as db:
            db.execute("UPDATE app_settings SET value=? WHERE key=?", (json.dumps(remaining, ensure_ascii=False), self._reference_setting(kind)))
        return remaining

    # ------------------------------------------------------------ test codes (code -> subject)
    def test_codes(self) -> list[dict[str, str]]:
        """The test-code catalog: [{code, subject, description}], sorted by code."""
        from omr_exam.test_codes import normalize_catalog
        try:
            return normalize_catalog(json.loads(self.get_setting("test_codes", "[]")))
        except json.JSONDecodeError:
            return []

    def _write_test_codes(self, entries: list[dict[str, str]]) -> None:
        from omr_exam.test_codes import normalize_catalog
        self.set_setting("test_codes", json.dumps(normalize_catalog(entries), ensure_ascii=False))

    def save_test_code(self, code: str, subject: str, description: str = "", *, original_code: str | None = None) -> list[dict[str, str]]:
        """Add a code, or update one (``original_code``); changing a code also updates tests that use it."""
        from omr_exam.test_codes import clean_test_code
        code = clean_test_code(code)
        subject = str(subject or "").strip()
        if not subject:
            raise ValueError("Choose the subject this test code belongs to")
        original = str(original_code or "").strip()
        entries = self.test_codes()
        if any(entry["code"] == code for entry in entries) and code != original:
            raise ValueError(f"Test code {code} already exists")
        if original and not any(entry["code"] == original for entry in entries):
            raise ValueError(f"Test code {original} was not found")
        entries = [entry for entry in entries if entry["code"] != (original or code)]
        entries.append({"code": code, "subject": subject, "description": str(description or "").strip()})
        self._write_test_codes(entries)
        self.remember_reference_values("subjects", [subject])
        if original and original != code:
            with _database_connection(self.path) as db:
                for test_id, raw in db.execute("SELECT id,config_json FROM tests").fetchall():
                    try:
                        config = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if str(config.get("test", {}).get("test_code", "")) == original:
                        config["test"]["test_code"] = code
                        db.execute("UPDATE tests SET config_json=? WHERE id=?", (json.dumps(config, ensure_ascii=False), test_id))
        return self.test_codes()

    def delete_test_code(self, code: str) -> list[dict[str, str]]:
        """Remove a code from the catalog. Tests already using it keep it."""
        self._write_test_codes([entry for entry in self.test_codes() if entry["code"] != str(code).strip()])
        return self.test_codes()

    def tests_using_test_code(self, code: str) -> list[str]:
        with _database_connection(self.path) as db:
            rows = db.execute("SELECT title,config_json FROM tests ORDER BY id").fetchall()
        titles = []
        for title, raw in rows:
            try:
                if str(json.loads(raw).get("test", {}).get("test_code", "")) == str(code).strip():
                    titles.append(str(title))
            except (TypeError, AttributeError, json.JSONDecodeError):
                continue
        return titles

    def set_test_code(self, test_id: int, code: str | None, *, test_name: str | None = None,
                      mode: str | None = None) -> dict[str, Any]:
        """Give a test a code (or clear it with an empty value) and, optionally, its Mark List test name and mode,
        then re-check its saved sheets."""
        from omr_exam.config import validate_config
        from omr_exam.test_builder import clean_mode
        config = self.config_for_test(test_id)
        old_json = json.dumps(config, ensure_ascii=False)
        code = str(code or "").strip()
        if code:
            config["test"]["test_code"] = code
        else:
            config["test"].pop("test_code", None)
        if test_name is not None:
            if str(test_name).strip():
                config["test"]["test_name"] = str(test_name).strip()
            else:
                config["test"].pop("test_name", None)
        if mode is not None:
            config["test"]["mode"] = clean_mode(mode)
        validate_config(config)
        with _database_connection(self.path) as db:
            db.execute("INSERT INTO config_audit(test_id,old_config_json,new_config_json) VALUES (?,?,?)",
                       (test_id, old_json, json.dumps(config, ensure_ascii=False)))
            db.execute("UPDATE tests SET config_json=? WHERE id=?", (json.dumps(config, ensure_ascii=False), test_id))
        self.reconcile_test_code_flags(test_id, config)
        return config

    def reconcile_test_code_flags(self, test_id: int, config: dict[str, Any] | None = None) -> int:
        """Re-check every saved sheet of a test against its (possibly changed) test code. Returns sheets changed."""
        from omr_exam.test_codes import TEST_CODE_FLAG_KINDS, replace_test_code_flags, test_code_flags
        config = config or self.config_for_test(test_id)
        catalog = self.test_codes()
        updates = []
        for record in self.results_for_test(test_id):
            old_issues = [flag for flag in record["flags"] if flag.get("kind") in TEST_CODE_FLAG_KINDS]
            new_issues = test_code_flags(config, record.get("test_code"), catalog)
            if [f.get("message") for f in old_issues] == [f.get("message") for f in new_issues]:
                continue
            flags = replace_test_code_flags(record["flags"], new_issues)
            review_required = bool(record["review_required"]) or bool(new_issues)
            if not any(flag.get("kind") != "blank" for flag in flags):
                review_required = False
            updates.append((json.dumps(flags, ensure_ascii=False), int(review_required), int(record["id"])))
        if updates:
            with _database_connection(self.path) as db:
                db.executemany("UPDATE results SET flags_json=?,review_required=? WHERE id=?", updates)
        return len(updates)

    def save_test(self, config: dict[str, Any]) -> int:
        from omr_exam.config import normalize_config
        normalize_config(config)
        with _database_connection(self.path) as db:
            cursor = db.execute("INSERT INTO tests(title,config_json) VALUES (?,?)", (config["test"]["title"], json.dumps(config, ensure_ascii=False)))
            self._merge_reference_values(db, "classes", [config["test"].get("class", "")])
            self._merge_reference_values(db, "subjects", list(config["test"].get("subjects", [])))
            return int(cursor.lastrowid)

    def test_usage(self, test_id: int) -> dict[str, int]:
        """How much saved work belongs to a test (shown before it is deleted)."""
        with _database_connection(self.path) as db:
            batches = db.execute("SELECT COUNT(*) FROM batches WHERE test_id=?", (test_id,)).fetchone()[0]
            sheets = db.execute("SELECT COUNT(*) FROM results WHERE batch_id IN (SELECT id FROM batches WHERE test_id=?)",
                                (test_id,)).fetchone()[0]
        return {"batches": int(batches), "sheets": int(sheets)}

    def delete_test(self, test_id: int) -> dict[str, int]:
        """Delete a test with its scan batches, results, corrections and audit history, in one transaction.

        The student roster, classes, subjects and the original scanned image files are never touched."""
        usage = self.test_usage(test_id)
        with _database_connection(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM tests WHERE id=?", (test_id,)).fetchone() is None:
                raise KeyError(f"Test {test_id} not found")
            previews = [row[0] for row in db.execute(
                "SELECT preview_path FROM results WHERE preview_path<>'' AND batch_id IN (SELECT id FROM batches WHERE test_id=?)",
                (test_id,))]
            db.execute("DELETE FROM batches WHERE test_id=?", (test_id,))      # results, logs, drafts and audits cascade
            db.execute("DELETE FROM tests WHERE id=?", (test_id,))
            db.execute("DELETE FROM app_settings WHERE key='last_test_id' AND value=?", (str(test_id),))
            db.commit()
        preview_root = (Path(self.path).parent / "previews").resolve()
        for raw in previews:                    # only the app's own generated previews, never user scans
            try:
                target = Path(raw).resolve()
                if preview_root in target.parents and target.is_file():
                    target.unlink()
            except OSError:
                pass
        return usage

    def get_setting(self, key: str, default: str = "") -> str:
        with _database_connection(self.path) as db:
            row = db.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
        return str(row[0]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with _database_connection(self.path) as db:
            db.execute("INSERT INTO app_settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (key, str(value)))

    # ---- unsaved review work, kept so a crash or restart never loses corrections ----
    def save_review_drafts(self, drafts: dict[int, dict[str, Any]]) -> None:
        if not drafts:
            return
        with _database_connection(self.path) as db:
            db.executemany(
                "INSERT INTO review_drafts(result_id,payload_json) VALUES (?,?) ON CONFLICT(result_id) DO UPDATE SET "
                "payload_json=excluded.payload_json,updated_at=CURRENT_TIMESTAMP",
                [(int(result_id), json.dumps(payload, ensure_ascii=False)) for result_id, payload in drafts.items()])

    def review_drafts(self, batch_id: int) -> dict[int, dict[str, Any]]:
        with _database_connection(self.path) as db:
            rows = db.execute("SELECT d.result_id,d.payload_json FROM review_drafts d JOIN results r ON r.id=d.result_id "
                              "WHERE r.batch_id=?", (batch_id,)).fetchall()
        drafts: dict[int, dict[str, Any]] = {}
        for result_id, payload in rows:
            try:
                value = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                drafts[int(result_id)] = value
        return drafts

    def delete_results(self, batch_id: int, result_ids: list[int]) -> int:
        """Remove scanned sheets from a batch so they no longer count in results; logged in the batch log."""
        ids = sorted({int(result_id) for result_id in result_ids})
        if not ids:
            return 0
        with _database_connection(self.path) as db:
            removed = 0
            for result_id in ids:
                row = db.execute("SELECT roll_number,image_path FROM results WHERE id=? AND batch_id=?",
                                 (result_id, batch_id)).fetchone()
                if row is None:
                    continue
                db.execute("DELETE FROM results WHERE id=?", (result_id,))   # drafts and audits cascade
                source = str(row[1]).split("#", 1)[0]
                page = str(row[1]).partition("#page=")[2].split("#", 1)[0]
                db.execute("INSERT INTO batch_log(batch_id,level,source_file,message) VALUES (?,?,?,?)",
                           (batch_id, "INFO", source,
                            f"Sheet removed from results by the operator (roll {row[0] or 'blank'}"
                            + (f", PDF page {page}" if page else "") + ")"))
                removed += 1
        return removed

    def clear_review_drafts(self, result_ids: list[int]) -> None:
        if not result_ids:
            return
        with _database_connection(self.path) as db:
            db.executemany("DELETE FROM review_drafts WHERE result_id=?", [(int(result_id),) for result_id in result_ids])

    def recover_interrupted_batches(self) -> int:
        """Close batches left 'processing' by a crash or power loss so they are never mistaken for complete."""
        with _database_connection(self.path) as db:
            rows = db.execute("SELECT b.id,COUNT(r.id) FROM batches b LEFT JOIN results r ON r.batch_id=b.id "
                              "WHERE b.status='processing' GROUP BY b.id").fetchall()
            for batch_id, sheet_count in rows:
                db.execute("UPDATE batches SET status='incomplete',processed_pages=? WHERE id=?", (sheet_count, batch_id))
                db.execute("INSERT INTO batch_log(batch_id,level,message) VALUES (?,?,?)",
                           (batch_id, "WARNING", f"The app closed while this batch was being read; {sheet_count} sheet(s) were saved."))
        return len(rows)

    def pending_review_counts(self) -> dict[int, int]:
        """Sheets still needing review, per batch."""
        with _database_connection(self.path) as db:
            return {int(batch_id): int(count) for batch_id, count in db.execute(
                "SELECT batch_id,COUNT(*) FROM results WHERE review_required=1 GROUP BY batch_id")}

    def tests(self) -> list[dict[str, Any]]:
        with _database_connection(self.path) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT id,title,created_at FROM tests ORDER BY created_at DESC,id DESC")]

    def config_for_test(self, test_id: int) -> dict[str, Any]:
        with _database_connection(self.path) as db:
            row = db.execute("SELECT config_json FROM tests WHERE id=?", (test_id,)).fetchone()
        if row is None:
            raise KeyError(f"Test {test_id} not found")
        from omr_exam.config import normalize_config
        return normalize_config(json.loads(row[0]))

    def update_test_config(self, test_id: int, config: dict[str, Any]) -> None:
        self.update_test_config_and_rescore(test_id, config)

    def update_test_config_and_rescore(self, test_id: int, config: dict[str, Any]) -> int:
        """Save a new key/rules and all dependent scores as one transaction."""
        from omr_exam.scoring import score_answers
        from omr_exam.config import normalize_config, validate_config
        normalize_config(config)
        validate_config(config)
        new_json = json.dumps(config, ensure_ascii=False)
        with _database_connection(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT config_json FROM tests WHERE id=?", (test_id,)).fetchone()
            if old is None:
                raise KeyError(f"Test {test_id} not found")
            rows = db.execute("SELECT r.id,r.answers_json,r.set_code FROM results r JOIN batches b ON b.id=r.batch_id WHERE b.test_id=?", (test_id,)).fetchall()
            recalculated = []
            for result_id, answers_json, set_code in rows:
                if set_code not in config.get("sets", {}):
                    raise ValueError(f"Cannot re-score result {result_id}: test set {set_code!r} is missing from the new configuration")
                scored = score_answers(config, set_code, json.loads(answers_json))
                recalculated.append((scored["total"], result_id))
            db.execute("INSERT INTO config_audit(test_id,old_config_json,new_config_json) VALUES (?,?,?)",
                       (test_id, old[0], new_json))
            db.execute("UPDATE tests SET title=?,config_json=? WHERE id=?",
                       (config["test"]["title"], new_json, test_id))
            db.executemany("UPDATE results SET score=? WHERE id=?", recalculated)
            self._merge_reference_values(db, "classes", [config["test"].get("class", "")])
            self._merge_reference_values(db, "subjects", list(config["test"].get("subjects", [])))
            return len(recalculated)

    def create_batch(self, test_id: int, source_folder: str, expected_pages: int = 0) -> int:
        if expected_pages < 0:
            raise ValueError("Expected page count cannot be negative")
        with _database_connection(self.path) as db:
            cursor = db.execute("INSERT INTO batches(test_id,source_folder,expected_pages,status) VALUES (?,?,?,'processing')",
                                (test_id, source_folder, expected_pages))
            return int(cursor.lastrowid)

    def finish_batch(self, batch_id: int, processed_pages: int, *, error_count: int = 0,
                     cancelled: bool = False) -> str:
        if processed_pages < 0 or error_count < 0:
            raise ValueError("Processed pages and error count cannot be negative")
        with _database_connection(self.path) as db:
            row = db.execute("SELECT expected_pages FROM batches WHERE id=?", (batch_id,)).fetchone()
            if row is None:
                raise KeyError(f"Batch {batch_id} not found")
            expected_pages = int(row[0])
            complete = not cancelled and error_count == 0 and processed_pages == expected_pages
            status = "complete" if complete else "incomplete"
            db.execute("UPDATE batches SET processed_pages=?,error_count=?,status=? WHERE id=?",
                       (processed_pages, error_count, status, batch_id))
            return status

    def log_batch_event(self, batch_id: int, level: str, message: str, source_file: str = "") -> int:
        level = str(level).upper()
        if level not in {"INFO", "WARNING", "ERROR"}:
            raise ValueError("Batch log level must be INFO, WARNING, or ERROR")
        message = str(message).strip()
        if not message:
            raise ValueError("Batch log message cannot be empty")
        with _database_connection(self.path) as db:
            cursor = db.execute("INSERT INTO batch_log(batch_id,level,source_file,message) VALUES (?,?,?,?)",
                                (batch_id, level, str(source_file), message))
            return int(cursor.lastrowid)

    def batch_log(self, batch_id: int) -> list[dict[str, Any]]:
        with _database_connection(self.path) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT id,logged_at,level,source_file,message FROM batch_log WHERE batch_id=? ORDER BY id",
                              (batch_id,)).fetchall()
            return [dict(row) for row in rows]

    def batch_status(self, batch_id: int) -> dict[str, Any]:
        with _database_connection(self.path) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT id,expected_pages,processed_pages,error_count,status FROM batches WHERE id=?", (batch_id,)).fetchone()
            if row is None:
                raise KeyError(f"Batch {batch_id} not found")
            return dict(row)

    def batches(self, test_id: int | None = None) -> list[dict[str, Any]]:
        with _database_connection(self.path) as db:
            db.row_factory = sqlite3.Row
            if test_id is None:
                rows = db.execute("SELECT b.id,b.test_id,t.title,b.created_at,b.source_folder,b.expected_pages,b.processed_pages,b.error_count,b.status,COUNT(r.id) AS sheet_count FROM batches b JOIN tests t ON t.id=b.test_id LEFT JOIN results r ON r.batch_id=b.id GROUP BY b.id ORDER BY b.id DESC LIMIT 100").fetchall()
            else:
                rows = db.execute("SELECT b.id,b.test_id,t.title,b.created_at,b.source_folder,b.expected_pages,b.processed_pages,b.error_count,b.status,COUNT(r.id) AS sheet_count FROM batches b JOIN tests t ON t.id=b.test_id LEFT JOIN results r ON r.batch_id=b.id WHERE b.test_id=? GROUP BY b.id ORDER BY b.id DESC LIMIT 100", (test_id,)).fetchall()
            return [dict(row) for row in rows]

    def recalculate_test_results(self, test_id: int, config: dict[str, Any]) -> int:
        from omr_exam.scoring import score_answers
        count = 0
        with _database_connection(self.path) as db:
            rows = db.execute("SELECT r.id,r.answers_json,r.set_code FROM results r JOIN batches b ON b.id=r.batch_id WHERE b.test_id=?", (test_id,)).fetchall()
            for result_id, answers_raw, set_code in rows:
                if set_code in config["sets"]:
                    scored = score_answers(config, set_code, json.loads(answers_raw))
                    db.execute("UPDATE results SET score=? WHERE id=?", (scored["total"], result_id))
                    count += 1
        return count

    def store_read(self, batch_id: int, result: Any, score_result: dict[str, Any]) -> int:
        scanned_name = str(getattr(result, "student_name", "") or "").strip()
        with _database_connection(self.path) as db:
            db.execute("""INSERT INTO results(batch_id,roll_number,scanned_name,set_code,answers_json,score,review_required,image_path,preview_path,thresholds_json,marks_json,flags_json,test_code)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(batch_id,image_path) DO UPDATE SET
                roll_number=excluded.roll_number,scanned_name=excluded.scanned_name,set_code=excluded.set_code,answers_json=excluded.answers_json,test_code=excluded.test_code,
                score=excluded.score,review_required=excluded.review_required,preview_path=excluded.preview_path,
                thresholds_json=excluded.thresholds_json,marks_json=excluded.marks_json,
                flags_json=excluded.flags_json,processed_at=CURRENT_TIMESTAMP""",
                (batch_id, result.roll_number or "", scanned_name, result.set_code or "", json.dumps(result.answers, ensure_ascii=False),
                 float(score_result.get("total", 0)), int(bool(result.requires_review)), result.image_path,
                 result.preview_path, json.dumps(result.thresholds, ensure_ascii=False),
                 json.dumps(result.marks, ensure_ascii=False),
                 json.dumps(result.flags, ensure_ascii=False), str(getattr(result, "test_code", "") or "")))
            row = db.execute("SELECT id FROM results WHERE batch_id=? AND image_path=?", (batch_id, result.image_path)).fetchone()
            return int(row[0])

    def set_result_flags(self, result_id: int, flags: list[dict[str, Any]], *, review_required: bool) -> None:
        with _database_connection(self.path) as db:
            db.execute("UPDATE results SET flags_json=?,review_required=? WHERE id=?",
                       (json.dumps(flags, ensure_ascii=False), int(review_required), result_id))

    def reconcile_batch_roster_flags(self, batch_id: int) -> None:
        """Refresh duplicate/unknown ID flags from the current batch and roster."""
        records = self.results_for_batch(batch_id)
        if not records:
            return
        students_by_roll = {str(s["roll_number"]): s for s in self.students()}
        has_roster = bool(students_by_roll)
        roll_counts: dict[str, int] = {}
        for record in records:
            roll = str(record.get("roll_number") or "")
            if roll:
                roll_counts[roll] = roll_counts.get(roll, 0) + 1
        identity_kinds = {"duplicate_id", "unknown_id"}
        updates: list[tuple[str, int, int]] = []
        for record in records:
            roll = str(record.get("roll_number") or "")
            flags = [flag for flag in record["flags"] if flag.get("kind") not in identity_kinds]
            if roll and roll_counts.get(roll, 0) > 1:
                flags.append({"kind": "duplicate_id", "message": f"Roll number {roll} appears more than once in this batch"})
            elif roll and has_roster and match_student_by_roll(students_by_roll, roll) is None:
                flags.append({"kind": "unknown_id", "message": f"Roll number {roll} is not in the imported student roster"})
            has_identity_issue = any(flag.get("kind") in identity_kinds for flag in flags)
            previous_nonidentity_issues = [flag for flag in record["flags"]
                                           if flag.get("kind") not in identity_kinds | {"blank"}]
            review_required = has_identity_issue or (bool(record["review_required"]) and
                                                     (bool(previous_nonidentity_issues) or not record["flags"]))
            if flags != record["flags"] or review_required != bool(record["review_required"]):
                updates.append((json.dumps(flags, ensure_ascii=False), int(review_required), int(record["id"])))
        if updates:
            with _database_connection(self.path) as db:
                db.executemany("UPDATE results SET flags_json=?,review_required=? WHERE id=?", updates)

    def find_student_by_roll(self, roll_number: str) -> dict[str, Any] | None:
        roll = str(roll_number or "").strip()
        if not roll:
            return None
        students_by_roll = {str(s["roll_number"]): s for s in self.students()}
        return match_student_by_roll(students_by_roll, roll)

    def students(self) -> list[dict[str, Any]]:
        with _database_connection(self.path) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT roll_number,name,class_name,email FROM students ORDER BY roll_number")]

    def save_student(self, roll_number: str, name: str, class_name: str = "", email: str = "",
                     *, original_roll_number: str | None = None) -> None:
        roll_number = roll_number.strip()
        old_roll = (original_roll_number or "").strip()
        if not roll_number:
            raise ValueError("Roll number is required")
        if not name.strip():
            raise ValueError("Student name is required")
        email = _clean_email(email)
        with _database_connection(self.path) as db:
            if old_roll and old_roll != roll_number:
                if db.execute("SELECT 1 FROM students WHERE roll_number=?", (roll_number,)).fetchone() is not None:
                    raise ValueError(f"Roll number {roll_number} already exists")
                cursor = db.execute("UPDATE students SET roll_number=?,name=?,class_name=?,email=? WHERE roll_number=?",
                                    (roll_number, name.strip(), class_name.strip(), email, old_roll))
                if cursor.rowcount == 0:
                    db.execute("INSERT INTO students(roll_number,name,class_name,email) VALUES (?,?,?,?)",
                               (roll_number, name.strip(), class_name.strip(), email))
            else:
                db.execute("INSERT INTO students(roll_number,name,class_name,email) VALUES (?,?,?,?) ON CONFLICT(roll_number) DO UPDATE SET name=excluded.name,class_name=excluded.class_name,email=excluded.email",
                           (roll_number, name.strip(), class_name.strip(), email))
            self._merge_reference_values(db, "classes", [class_name])

    def delete_student(self, roll_number: str) -> None:
        with _database_connection(self.path) as db:
            db.execute("DELETE FROM students WHERE roll_number=?", (roll_number,))

    def student_exists(self, roll_number: str) -> bool:
        with _database_connection(self.path) as db:
            return db.execute("SELECT 1 FROM students WHERE roll_number=?", (roll_number,)).fetchone() is not None

    def has_students(self) -> bool:
        with _database_connection(self.path) as db:
            return db.execute("SELECT EXISTS(SELECT 1 FROM students LIMIT 1)").fetchone()[0] == 1

    def results_for_batch(self, batch_id: int) -> list[dict[str, Any]]:
        return self._results("WHERE r.batch_id=?", (batch_id,))

    def results_for_test(self, test_id: int) -> list[dict[str, Any]]:
        """Results of every batch (all sets) of one test, combined.

        If the same roll number appears in several batches (a re-scan), only the most
        recent sheet is kept so a student is never counted twice.
        """
        rows = self._results("JOIN batches b ON b.id=r.batch_id WHERE b.test_id=?", (test_id,))
        latest: dict[str, dict[str, Any]] = {}
        unnumbered: list[dict[str, Any]] = []
        for row in sorted(rows, key=lambda item: int(item["id"])):
            roll = str(row.get("roll_number") or "").strip()
            if roll:
                latest[roll] = row
            else:
                unnumbered.append(row)
        combined = list(latest.values()) + unnumbered
        combined.sort(key=lambda item: (str(item.get("roll_number") or ""), str(item.get("image_path") or "")))
        return combined

    def test_export_status(self, test_id: int) -> dict[str, int]:
        """Counts of batches that are incomplete, to guard exam-wide exports."""
        with _database_connection(self.path) as db:
            batches = db.execute("SELECT COUNT(*) FROM batches WHERE test_id=?", (test_id,)).fetchone()[0]
            incomplete = db.execute("SELECT COUNT(*) FROM batches WHERE test_id=? AND status!='complete'", (test_id,)).fetchone()[0]
        return {"batches": int(batches), "incomplete": int(incomplete)}

    def _results(self, clause: str, params: tuple) -> list[dict[str, Any]]:
        with _database_connection(self.path) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(f"SELECT r.* FROM results r {clause} ORDER BY r.roll_number,r.image_path", params).fetchall()
            student_rows = db.execute("SELECT roll_number,name,class_name,email FROM students").fetchall()
            results = [dict(row) for row in rows]
        students_by_roll = {str(s["roll_number"]): dict(s) for s in student_rows}
        for row in results:
            row["answers"] = json.loads(row.pop("answers_json"))
            row["email"] = str(students_by_roll.get(str(row.get("roll_number")), {}).get("email") or "")
            row["flags"] = json.loads(row.pop("flags_json"))
            row["thresholds"] = json.loads(row.pop("thresholds_json"))
            row["marks"] = json.loads(row.pop("marks_json"))
            scanned_name = str(row.get("scanned_name") or "").strip()
            student = match_student_by_roll(students_by_roll, row.get("roll_number") or "")
            db_name = str(student["name"]).strip() if student else ""
            row["scanned_name"] = scanned_name
            row["student_name"] = db_name or scanned_name
            row["class_name"] = str(student["class_name"]) if student else ""
            row["in_roster"] = bool(student)
        return results

    def correct_answer(self, result_id: int, question_id: str, new_answer: str | None) -> None:
        with _database_connection(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT answers_json FROM results WHERE id=?", (result_id,)).fetchone()
            if row is None:
                raise KeyError(f"Result {result_id} not found")
            answers = json.loads(row[0])
            old = answers.get(question_id)
            answers[question_id] = new_answer
            db.execute("INSERT INTO correction_audit(result_id,question_id,old_answer,new_answer) VALUES (?,?,?,?)",
                       (result_id, question_id, old, new_answer))
            db.execute("UPDATE results SET answers_json=?,review_required=1 WHERE id=?", (json.dumps(answers), result_id))
            db.commit()

    def update_result(self, result_id: int, *, answers: dict[str, str | None], roll_number: str,
                      set_code: str, config: dict[str, Any]) -> dict[str, Any]:
        return self.update_results([{"id": result_id, "answers": answers, "roll_number": roll_number,
                                     "set_code": set_code}], config)[result_id]

    def update_results(self, updates: list[dict[str, Any]], config: dict[str, Any]) -> dict[int, dict[str, Any]]:
        """Apply a review batch atomically so a failed row cannot leave partial scores."""
        from omr_exam.scoring import score_answers
        result_ids = [int(item["id"]) for item in updates]
        if len(result_ids) != len(set(result_ids)):
            raise ValueError("A result appears more than once in this review batch")
        scored_by_id: dict[int, dict[str, Any]] = {}
        with _database_connection(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            for item in updates:
                result_id = int(item["id"])
                answers = item["answers"]
                roll_number = str(item["roll_number"])
                set_code = str(item["set_code"])
                row = db.execute("SELECT answers_json,set_code,roll_number,scanned_name,test_code,flags_json FROM results WHERE id=?", (result_id,)).fetchone()
                if row is None:
                    raise KeyError(f"Result {result_id} not found")
                previous = json.loads(row[0])
                scored = score_answers(config, set_code, answers)
                for question_id, new_answer in answers.items():
                    old_answer = previous.get(str(question_id))
                    if old_answer != new_answer:
                        db.execute("INSERT INTO correction_audit(result_id,question_id,old_answer,new_answer) VALUES (?,?,?,?)",
                                   (result_id, str(question_id), old_answer, new_answer))
                if row[2] != roll_number:
                    db.execute("INSERT INTO correction_audit(result_id,question_id,old_answer,new_answer) VALUES (?,?,?,?)",
                               (result_id, "__roll_number__", row[2], roll_number))
                if row[1] != set_code:
                    db.execute("INSERT INTO correction_audit(result_id,question_id,old_answer,new_answer) VALUES (?,?,?,?)",
                               (result_id, "__set_code__", row[1], set_code))
                scanned_name = str(item["scanned_name"]).strip() if "scanned_name" in item else str(row[3] or "")
                if "scanned_name" in item and str(row[3] or "") != scanned_name:
                    db.execute("INSERT INTO correction_audit(result_id,question_id,old_answer,new_answer) VALUES (?,?,?,?)",
                               (result_id, "__student_name__", str(row[3] or ""), scanned_name))
                test_code = str(item["test_code"]).strip() if "test_code" in item else str(row[4] or "")
                flags_json = row[5]
                if "test_code" in item and str(row[4] or "") != test_code:
                    from omr_exam.test_codes import replace_test_code_flags, test_code_flags
                    db.execute("INSERT INTO correction_audit(result_id,question_id,old_answer,new_answer) VALUES (?,?,?,?)",
                               (result_id, "__test_code__", str(row[4] or ""), test_code))
                    flags_json = json.dumps(replace_test_code_flags(json.loads(row[5] or "[]"),
                                                                    test_code_flags(config, test_code, self.test_codes())),
                                            ensure_ascii=False)
                db.execute("UPDATE results SET roll_number=?,scanned_name=?,set_code=?,answers_json=?,score=?,test_code=?,flags_json=?,review_required=0 WHERE id=?",
                           (roll_number, scanned_name, set_code, json.dumps(answers, ensure_ascii=False), scored["total"],
                            test_code, flags_json, result_id))
                scored_by_id[result_id] = scored
        return scored_by_id

    def backup_to(self, destination: str | Path) -> Path:
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        source = _database_connection(self.path)
        backup = _database_connection(target)
        try:
            source.backup(backup)
        finally:
            backup.close()
            source.close()
        return target

    def restore_from(self, source_path: str | Path) -> None:
        candidate = Path(source_path)
        if candidate.resolve() == Path(self.path).resolve():
            raise ValueError("Choose a separate backup file to restore")
        source = _database_connection(candidate)
        target = _database_connection(self.path)
        try:
            integrity = source.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise ValueError(f"Backup database failed integrity check: {integrity}")
            tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"tests", "batches", "results"}.issubset(tables):
                raise ValueError("Selected file is not an OMRaut database backup")
            source.backup(target)
        finally:
            target.close()
            source.close()
        initialize_database(self.path)

    def backup_bundle_to(self, destination: str | Path) -> Path:
        """Back up the database plus managed scan images and aligned previews."""
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="omr-backup-") as temporary:
            stage = Path(temporary)
            self.backup_to(stage / "exam.sqlite3")
            data_dir = Path(self.path).parent
            for directory in ("scans", "previews"):
                source_dir = data_dir / directory
                if source_dir.is_dir():
                    shutil.copytree(source_dir, stage / directory)
            checksums = {}
            for item in stage.rglob("*"):
                if item.is_file():
                    relative = item.relative_to(stage).as_posix()
                    digest = _sha256_file(item)
                    checksums[relative] = {"size": item.stat().st_size, "sha256": digest}
            (stage / "manifest.json").write_text(json.dumps({"format": 1, "files": checksums}, indent=2), encoding="utf-8")
            with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                for item in stage.rglob("*"):
                    if item.is_file():
                        archive.write(item, item.relative_to(stage).as_posix())
        return target

    def restore_bundle_from(self, bundle_path: str | Path) -> None:
        bundle = Path(bundle_path)
        with zipfile.ZipFile(bundle, "r") as archive:
            total_size = 0
            archive_files = set()
            seen_names = set()
            for info in archive.infolist():
                member = Path(info.filename)
                if member.is_absolute() or member.drive or ".." in member.parts or info.external_attr >> 16 & 0o170000 == 0o120000:
                    raise ValueError("Backup contains an unsafe file path")
                if info.filename in seen_names:
                    raise ValueError("Backup contains duplicate archive entries")
                seen_names.add(info.filename)
                if not info.is_dir():
                    archive_files.add(info.filename)
                total_size += info.file_size
            if total_size > 10_000_000_000:
                raise ValueError("Backup is too large to restore safely")
            data_dir = Path(self.path).parent
            data_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="omr-restore-", dir=data_dir) as temporary:
                stage = Path(temporary)
                archive.extractall(stage)
                manifest_path = stage / "manifest.json"
                if not manifest_path.is_file():
                    raise ValueError("Backup bundle has no manifest")
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if manifest.get("format") != 1 or not isinstance(manifest.get("files"), dict):
                    raise ValueError("Unsupported backup format")
                if archive_files - {"manifest.json"} != set(manifest["files"]):
                    raise ValueError("Backup manifest does not match the archive contents")
                for relative, metadata in manifest["files"].items():
                    member_path = Path(relative)
                    if member_path.is_absolute() or member_path.drive or ".." in member_path.parts:
                        raise ValueError("Backup manifest contains an unsafe path")
                    file_path = stage / member_path
                    if not isinstance(metadata, dict) or not file_path.is_file() or file_path.stat().st_size != int(metadata["size"]):
                        raise ValueError(f"Backup file is missing or has the wrong size: {relative}")
                    digest = _sha256_file(file_path)
                    if digest != metadata["sha256"]:
                        raise ValueError(f"Backup checksum failed: {relative}")
                database = stage / "exam.sqlite3"
                if "exam.sqlite3" not in manifest["files"]:
                    raise ValueError("Backup does not contain a database")
                # Validate all content before changing the active database or media.
                connection = _database_connection(database)
                try:
                    if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise ValueError("Backup database failed integrity check")
                    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if not {"tests", "batches", "results"}.issubset(tables):
                        raise ValueError("Backup database is not an OMRaut database")
                finally:
                    connection.close()
                transaction = Path(temporary)
                replacements: dict[str, Path] = {}
                previous: dict[str, Path] = {}
                # Copy and validate all media before touching the live database or folders.
                for name in ("scans", "previews"):
                    restored = stage / name
                    if restored.is_dir():
                        replacement = transaction / f"new-{name}"
                        shutil.copytree(restored, replacement)
                        replacements[name] = replacement
                    previous[name] = transaction / f"old-{name}"
                old_database = transaction / "previous.sqlite3"
                self.backup_to(old_database)
                moved_old: set[str] = set()
                moved_new: set[str] = set()
                database_restore_started = False
                try:
                    for name in ("scans", "previews"):
                        destination = data_dir / name
                        if destination.exists():
                            os.replace(destination, previous[name])
                            moved_old.add(name)
                        replacement = replacements.get(name)
                        if replacement is not None:
                            os.replace(replacement, destination)
                            moved_new.add(name)
                    database_restore_started = True
                    self.restore_from(database)
                except Exception:
                    for name in reversed(("scans", "previews")):
                        destination = data_dir / name
                        if name in moved_new and destination.exists():
                            if destination.is_dir() and not destination.is_symlink():
                                shutil.rmtree(destination)
                            else:
                                destination.unlink()
                        if name in moved_old and previous[name].exists():
                            os.replace(previous[name], destination)
                    if database_restore_started:
                        self.restore_from(old_database)
                    raise

    @staticmethod
    def _upsert_students(db: sqlite3.Connection, rows: list[tuple[str, str, str, str]]) -> None:
        """Insert or update roster rows; a blank email in an import never erases a stored one."""
        db.executemany(
            "INSERT INTO students(roll_number,name,class_name,email) VALUES (?,?,?,?) ON CONFLICT(roll_number) DO UPDATE "
            "SET name=excluded.name,class_name=excluded.class_name,"
            "email=CASE WHEN excluded.email<>'' THEN excluded.email ELSE students.email END", rows)

    def import_students_csv(self, path: str | Path) -> int:
        with Path(path).open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames is None:
                raise ValueError("Student CSV is missing a header row")
            normalized_headers = [_roster_header(name) if name else "" for name in reader.fieldnames]
            populated_headers = [name for name in normalized_headers if name]
            if len(populated_headers) != len(set(populated_headers)):
                raise ValueError("Student CSV has duplicate column headers")
            fields = {name: original for name, original in zip(normalized_headers, reader.fieldnames) if name}
            if "roll_number" not in fields or "name" not in fields:
                raise ValueError("Student CSV needs roll_number and name columns; class_name is optional")
            rows = []
            seen: set[str] = set()
            for row in reader:
                roll = (row.get(fields["roll_number"]) or "").strip()
                name = (row.get(fields["name"]) or "").strip()
                class_name = (row.get(fields["class_name"]) or "").strip() if "class_name" in fields else ""
                email = _clean_email((row.get(fields["email"]) or "") if "email" in fields else "")
                if roll:
                    if roll in seen:
                        raise ValueError(f"Student CSV contains duplicate roll number {roll}")
                    seen.add(roll)
                    rows.append((roll, name, class_name, email))
                elif name or class_name:
                    raise ValueError("Student CSV row has student data but no roll_number")
        if not rows:
            raise ValueError("Student CSV did not contain any roll numbers")
        with _database_connection(self.path) as db:
            self._upsert_students(db, rows)
        self.remember_reference_values("classes", [row[2] for row in rows])
        return len(rows)

    def import_students_json(self, path: str | Path) -> int:
        """Import a roster JSON file; accept a list or {"students": [...]} wrapper."""
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Could not read student JSON: {exc}") from exc
        records = payload.get("students") if isinstance(payload, dict) else payload
        if not isinstance(records, list) or not records:
            raise ValueError('Student JSON must be a non-empty list or an object with a "students" list')
        rows: list[tuple[str, str, str]] = []
        seen: set[str] = set()
        for index, record in enumerate(records, start=1):
            if not isinstance(record, dict):
                raise ValueError(f"Student entry {index} must be an object")
            roll_value = record.get("roll_number", record.get("roll"))
            name_value = record.get("name", record.get("student_name"))
            class_value = record.get("class_name", record.get("class"))
            roll = "" if roll_value is None else str(roll_value).strip()
            name = "" if name_value is None else str(name_value).strip()
            class_name = "" if class_value is None else str(class_value).strip()
            email = _clean_email(record.get("email", record.get("e_mail", "")))
            if not roll or not name:
                raise ValueError(f"Student entry {index} needs roll_number and name")
            if roll in seen:
                raise ValueError(f"Student JSON contains duplicate roll number {roll}")
            seen.add(roll)
            rows.append((roll, name, class_name, email))
        with _database_connection(self.path) as db:
            self._upsert_students(db, rows)
        self.remember_reference_values("classes", [row[2] for row in rows])
        return len(rows)

    def import_students_excel(self, path: str | Path, *, sheet_name: str | None = None) -> int:
        """Import a roster workbook with columns roll_number, name, and optional class_name."""
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise RuntimeError("Excel roster import requires openpyxl; install the app dependencies") from exc
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            if sheet_name is not None:
                if sheet_name not in workbook.sheetnames:
                    raise ValueError(f"Worksheet {sheet_name!r} was not found")
                sheet = workbook[sheet_name]
            else:
                sheet = workbook.active
            iterator = sheet.iter_rows()
            header = next(iterator, None)
            if not header:
                raise ValueError("Student workbook is missing a header row")
            header_names = [_roster_header(cell.value) if cell.value is not None else "" for cell in header]
            populated_headers = [name for name in header_names if name]
            if len(populated_headers) != len(set(populated_headers)):
                raise ValueError("Student workbook has duplicate column headers")
            fields = {name: index for index, name in enumerate(header_names) if name}
            if "roll_number" not in fields or "name" not in fields:
                raise ValueError("Student workbook needs roll_number and name columns; class_name is optional")
            rows: list[tuple[str, str, str]] = []
            seen: set[str] = set()
            for row_number, cells in enumerate(iterator, start=2):
                values = [cell.value for cell in cells]
                roll_index = fields["roll_number"]
                cell = cells[roll_index] if roll_index < len(cells) else None
                raw_roll = cell.value if cell is not None else None
                if raw_roll is None or str(raw_roll).strip() == "":
                    has_other_data = any(value is not None and str(value).strip() for index, value in enumerate(values) if index != roll_index)
                    if has_other_data:
                        raise ValueError(f"Student workbook row {row_number} has data but no roll number")
                    continue
                if isinstance(raw_roll, bool):
                    raise ValueError(f"Student workbook row {row_number} has a boolean roll number")
                if isinstance(raw_roll, (int, float)):
                    if not float(raw_roll).is_integer():
                        raise ValueError(f"Student workbook row {row_number} has a non-integer roll number")
                    roll = str(int(raw_roll))
                    number_format = cell.number_format if cell is not None else ""
                    if re.fullmatch(r"0+", number_format or ""):
                        roll = roll.zfill(len(number_format))
                else:
                    roll = str(raw_roll).strip()
                name_value = values[fields["name"]] if fields["name"] < len(values) else None
                class_value = values[fields["class_name"]] if "class_name" in fields and fields["class_name"] < len(values) else None
                name = str(name_value).strip() if name_value is not None else ""
                class_name = str(class_value).strip() if class_value is not None else ""
                email_value = values[fields["email"]] if "email" in fields and fields["email"] < len(values) else None
                email = _clean_email(email_value)
                if roll in seen:
                    raise ValueError(f"Student workbook row {row_number} repeats roll number {roll}")
                seen.add(roll)
                rows.append((roll, name, class_name, email))
        finally:
            workbook.close()
        if not rows:
            raise ValueError("Student workbook did not contain any roll numbers")
        with _database_connection(self.path) as db:
            self._upsert_students(db, rows)
        self.remember_reference_values("classes", [row[2] for row in rows])
        return len(rows)
