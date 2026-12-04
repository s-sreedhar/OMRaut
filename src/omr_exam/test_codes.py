"""Test codes: short numeric codes bubbled on the sheet that identify which paper/subject a student wrote.

The operator keeps a catalog of codes, each mapped to one subject. A test can be given one of
those codes. When sheets are read, the bubbled code is looked up in the catalog and compared
with the code given for the test, so a sheet from another paper is caught in Review.
"""
from __future__ import annotations

import re
from typing import Any

from omr_exam.layout import V3_TEST_CODE_DIGITS

TEST_CODE_DIGITS = V3_TEST_CODE_DIGITS
TEST_CODE_FLAG_KINDS = {"test_code_mismatch", "invalid_test_code", "unknown_test_code"}


def clean_test_code(value: Any) -> str:
    """Return a validated test code (exactly TEST_CODE_DIGITS digits) or raise ValueError."""
    code = str(value or "").strip()
    if not re.fullmatch(rf"[0-9]{{{TEST_CODE_DIGITS}}}", code):
        raise ValueError(f"A test code must be exactly {TEST_CODE_DIGITS} digits (0-9), e.g. 1001")
    return code


def normalize_catalog(entries: Any) -> list[dict[str, str]]:
    """Keep only well-formed, unique catalog entries, sorted by code."""
    seen: dict[str, dict[str, str]] = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        try:
            code = clean_test_code(entry.get("code"))
        except ValueError:
            continue
        seen.setdefault(code, {"code": code, "subject": str(entry.get("subject") or "").strip(),
                               "description": str(entry.get("description") or "").strip()})
    return sorted(seen.values(), key=lambda item: item["code"])


def catalog_lookup(catalog: list[dict[str, str]]) -> dict[str, dict[str, str]]:
    return {entry["code"]: entry for entry in catalog}


def expected_test_code(config: dict[str, Any] | None) -> str:
    return str(((config or {}).get("test") or {}).get("test_code") or "").strip()


def describe_code(code: str, catalog: list[dict[str, str]]) -> str:
    """'1001 (Physics)' when the code is in the catalog, otherwise just the code."""
    entry = catalog_lookup(catalog).get(code)
    return f"{code} ({entry['subject']})" if entry and entry.get("subject") else code


def test_code_flags(config: dict[str, Any], scanned_code: str | None, catalog: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Flags comparing the code bubbled on a sheet with the test's code and its mapped subject.

    * The test has a code: a blank/ambiguous code or a different code needs review.
    * The test has no code: a bubbled code whose mapped subject is not one of the test's
      subjects needs review. Blank or unknown codes are accepted.
    """
    expected = expected_test_code(config)
    scanned = str(scanned_code or "").strip()
    lookup = catalog_lookup(catalog)
    subjects = {str(value).strip().casefold() for value in (config.get("test", {}).get("subjects") or [])}
    if expected:
        if not scanned:
            return [{"kind": "invalid_test_code", "expected": expected,
                     "message": f"Test code is blank or unclear; this test expects {describe_code(expected, catalog)}"}]
        if scanned != expected:
            return [{"kind": "test_code_mismatch", "expected": expected, "value": scanned,
                     "message": f"Sheet test code {describe_code(scanned, catalog)} does not match this test's code "
                                f"{describe_code(expected, catalog)}"}]
        return []
    if scanned and scanned in lookup:
        subject = lookup[scanned].get("subject", "")
        if subject and subjects and subject.casefold() not in subjects:
            return [{"kind": "test_code_mismatch", "value": scanned,
                     "message": f"Sheet test code {scanned} is mapped to {subject}, which is not a subject of this test"}]
    return []


def replace_test_code_flags(flags: list[dict[str, Any]], new_flags: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [flag for flag in flags if flag.get("kind") not in TEST_CODE_FLAG_KINDS] + list(new_flags)
