"""Test codes: catalog (code -> subject), test assignment, scan-time check, and Review correction."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from omr_exam import test_codes as tc
from omr_exam.config import validate_config
from omr_exam.database import Repository
from omr_exam.templates import TEMPLATES, build_from_template


def _config(**overrides):
    return build_from_template(TEMPLATES[0], title="Quiz", class_name="9A", subjects=["Physics"], **overrides)


def test_catalog_add_edit_rename_and_remove(tmp_path):
    repo = Repository(tmp_path / "omr.sqlite3")
    repo.save_test_code("1001", "Physics", "Unit 1")
    repo.save_test_code("2002", "Chemistry")
    assert [(e["code"], e["subject"]) for e in repo.test_codes()] == [("1001", "Physics"), ("2002", "Chemistry")]
    assert "Chemistry" in repo.reference_values("subjects")
    with pytest.raises(ValueError):
        repo.save_test_code("1001", "Maths")              # duplicate
    with pytest.raises(ValueError):
        repo.save_test_code("12", "Maths")                # must be 4 digits
    with pytest.raises(ValueError):
        repo.save_test_code("3003", "")                   # subject required

    test_id = repo.save_test(_config(test_code="1001"))
    assert repo.tests_using_test_code("1001") == ["Quiz"]
    repo.save_test_code("1101", "Physics", "Unit 1", original_code="1001")    # renaming a code follows into tests
    assert repo.config_for_test(test_id)["test"]["test_code"] == "1101"
    repo.rename_reference_value("subjects", "Physics", "Physics I")         # subject renames follow into the catalog
    assert next(e for e in repo.test_codes() if e["code"] == "1101")["subject"] == "Physics I"
    repo.delete_test_code("2002")
    assert [e["code"] for e in repo.test_codes()] == ["1101"]


def test_config_accepts_only_four_digit_test_codes():
    assert _config(test_code="0420")["test"]["test_code"] == "0420"
    assert "test_code" not in _config()["test"]
    bad = _config()
    bad["test"]["test_code"] = "42"
    with pytest.raises(ValueError):
        validate_config(bad)


def test_flags_compare_sheet_code_with_test_code_and_subject():
    catalog = [{"code": "1001", "subject": "Physics", "description": ""},
               {"code": "2002", "subject": "Chemistry", "description": ""}]
    with_code = _config(test_code="1001")
    assert tc.test_code_flags(with_code, "1001", catalog) == []
    mismatch = tc.test_code_flags(with_code, "2002", catalog)
    assert mismatch[0]["kind"] == "test_code_mismatch" and "Chemistry" in mismatch[0]["message"]
    assert tc.test_code_flags(with_code, None, catalog)[0]["kind"] == "invalid_test_code"

    without_code = _config()
    assert tc.test_code_flags(without_code, None, catalog) == []
    assert tc.test_code_flags(without_code, "1001", catalog) == []           # Physics belongs to this test
    assert tc.test_code_flags(without_code, "2002", catalog)[0]["kind"] == "test_code_mismatch"
    assert tc.test_code_flags(without_code, "9999", catalog) == []


def _scan_with_code(tmp_path, config, codes):
    import cv2
    from omr_exam.ingest import scan_pages
    from omr_exam.layout import create_layout
    from omr_exam.sheets import generate_sheet_pdf

    key = "ABCDABCDAB"
    config["sets"]["A"]["answer_key"] = {str(q["id"]): key[i] for i, q in enumerate(config["questions"])}
    base = list(scan_pages(generate_sheet_pdf(config, tmp_path / "sheet.pdf")))[0][1]
    layout = create_layout(config)
    sx, sy = base.shape[1] / layout.width, base.shape[0] / layout.height
    folder = tmp_path / "incoming"
    folder.mkdir()
    paths = []
    for number, code in enumerate(codes, 1):
        image = base.copy()
        marks = [("roll", str(i), d) for i, d in enumerate(f"{number:06d}")]
        marks += [("answer", str(q["id"]), key[i]) for i, q in enumerate(config["questions"])]
        marks += [("test_code", str(i), d) for i, d in enumerate(code)]
        for group, index, value in marks:
            bubble = next(b for b in layout.bubbles if b.group == group and b.index == index and b.value == value)
            cv2.circle(image, (round(bubble.x * sx), round(bubble.y * sy)), round(1.7 * min(sx, sy)), 0, -1)
        path = folder / f"scan-{number:03d}.png"
        cv2.imwrite(str(path), image)
        paths.append(path)
    return paths


def test_scan_stores_code_flags_mismatch_and_review_correction_clears_it(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from omr_exam.theme import apply_light_theme
    from omr_exam.ui import MainWindow

    app = QApplication.instance() or QApplication([])
    apply_light_theme(app)
    window = MainWindow(str(tmp_path / "data" / "omr.sqlite3"))
    window.repo.save_test_code("1001", "Physics")
    window.repo.save_test_code("2002", "Chemistry")
    config = _config(test_code="1001")
    paths = _scan_with_code(tmp_path, config, ["1001", "2002"])
    window.refresh_tests(window.repo.save_test(config))
    window._process_scan_files(paths)

    records = window.repo.results_for_batch(window.batch_id)
    by_code = {r["test_code"]: r for r in records}
    assert set(by_code) == {"1001", "2002"}
    assert not by_code["1001"]["review_required"]
    wrong = by_code["2002"]
    assert wrong["review_required"]
    assert any(f["kind"] == "test_code_mismatch" for f in wrong["flags"])

    page = window.review_page
    window.show_page("review")
    row = next(i for i, r in enumerate(page.records) if int(r["id"]) == int(wrong["id"]))
    page.select_row(row)
    assert page.test_code_edit is not None and page.test_code_edit.text() == "2002"
    assert "Chemistry" in page.test_code_note.text()
    page.test_code_edit.setText("1001")
    page._test_code_edited("1001")
    assert window.repo.review_drafts(window.batch_id)[int(wrong["id"])]["test_code"] == "1001"
    page.confirm_current()
    saved = next(r for r in window.repo.results_for_batch(window.batch_id) if int(r["id"]) == int(wrong["id"]))
    assert saved["test_code"] == "1001" and not saved["review_required"]
    assert not any(f["kind"] in tc.TEST_CODE_FLAG_KINDS for f in saved["flags"])

    # Changing the test's code re-checks saved sheets.
    window.repo.set_test_code(window.active_test_id, "2002")
    rechecked = window.repo.results_for_batch(window.batch_id)
    assert all(r["review_required"] for r in rechecked)
    window.close()


def test_new_test_dialog_lists_codes_for_selected_subjects_and_manager_dialog(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from omr_exam.dialogs import NewTestDialog, TestCodesDialog

    app = QApplication.instance() or QApplication([])
    repo = Repository(tmp_path / "omr.sqlite3")
    repo.save_test_code("1001", "Physics")
    repo.save_test_code("2002", "Chemistry")
    dialog = NewTestDialog(subjects=["Physics", "Chemistry"], test_codes=repo.test_codes)
    dialog.title.setText("Unit 1")
    dialog.class_name.setText("10A")
    dialog._populate_subjects(["Physics"])
    dialog._update_summary()
    codes = [dialog.test_code.itemData(i) for i in range(dialog.test_code.count())]
    assert codes == ["", "1001"]                          # Chemistry's code is not offered
    dialog.test_code.setCurrentIndex(1)
    assert dialog.config()["test"]["test_code"] == "1001"

    manager = TestCodesDialog(repo, subjects=["Physics", "Maths"])
    manager.code_edit.setText("3003")
    manager.subject_combo.setCurrentIndex(manager.subject_combo.findData("Maths"))
    manager._save()
    assert ("3003", "Maths") in [(e["code"], e["subject"]) for e in repo.test_codes()]
    assert manager.table.rowCount() == 3


def test_create_button_works_with_low_filled_sensitivity_and_shows_errors_by_the_button():
    """Reported: filled 0.05 + faint 0.070 made 'Create test and enter answer key' silently do nothing."""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from omr_exam.dialogs import NewTestDialog

    app = QApplication.instance() or QApplication([])
    dialog = NewTestDialog(subjects=["Physics"])
    dialog.title.setText("SET - A FINAL")
    dialog.class_name.setText("Scholarship")
    dialog._populate_subjects(["Physics"])
    dialog.faint_threshold.setValue(0.07)
    dialog.mark_threshold.setValue(0.05)
    assert dialog.faint_threshold.value() < dialog.mark_threshold.value()     # clamped instead of failing later
    dialog.attempt_accept()
    assert dialog.result() == dialog.DialogCode.Accepted                     # a test code is optional
    assert "test_code" not in dialog.result_config["test"]
    assert dialog.result_config["reader"]["mark_threshold"] == pytest.approx(0.05)

    other = NewTestDialog(subjects=["Physics"])
    other.title.setText("T"); other.class_name.setText("C"); other._populate_subjects(["Physics"])
    other.bonus.setText("abc")
    other.attempt_accept()
    assert other.result() != other.DialogCode.Accepted
    assert not other.footer_error.isHidden() and "Cannot create yet" in other.footer_error.text()


def test_only_one_new_test_button_is_visible_per_screen(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QPushButton
    from omr_exam.theme import apply_light_theme
    from omr_exam.ui import MainWindow

    app = QApplication.instance() or QApplication([])
    apply_light_theme(app)
    window = MainWindow(str(tmp_path / "data" / "omr.sqlite3"))
    window.show()

    def visible_new_test_buttons():
        app.processEvents()
        return [b for b in window.findChildren(QPushButton)
                if b.isVisible() and b.text().strip() in {"New test", "Create a test"}]

    for page in ("dashboard", "tests", "students"):
        window.show_page(page)
        assert len(visible_new_test_buttons()) == 1, page
    window.refresh_tests(window.repo.save_test(_config()))
    for page in ("dashboard", "tests", "students"):
        window.show_page(page)
        assert len(visible_new_test_buttons()) <= 1, page
    window.show_page("tests")
    assert visible_new_test_buttons()                      # the Tests page always offers one
    window.close()


def test_sheets_of_a_test_without_a_code_scan_clean_and_hide_the_code_panel(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from omr_exam.reader import read_image
    from omr_exam.theme import apply_light_theme
    from omr_exam.ui import MainWindow

    app = QApplication.instance() or QApplication([])
    apply_light_theme(app)
    window = MainWindow(str(tmp_path / "data" / "omr.sqlite3"))
    window.repo.save_test_code("2002", "Chemistry")
    config = _config()
    paths = _scan_with_code(tmp_path, config, [""])
    window.refresh_tests(window.repo.save_test(config))
    window._process_scan_files(paths)
    record = window.repo.results_for_batch(window.batch_id)[0]
    assert record["roll_number"] == "000001" and record["test_code"] == ""
    assert not record["review_required"] and record["flags"] == []

    page = window.review_page
    window.show_page("review")
    page.select_row(0)
    assert page.test_code_edit is None
    # A code stored by an earlier version stays visible so its flag can be resolved.
    page.records[0]["test_code"] = "2002"
    page._row = -1
    page.select_row(0)
    assert page.test_code_edit is not None and page.test_code_edit.text() == "2002"
    window.close()

    # A sheet printed earlier with the box still reads for a test that has no code.
    old = tmp_path / "old"
    old.mkdir()
    image = cv2_read(_scan_with_code(old, _config(test_code="1001"), ["1001"])[0])
    result = read_image(image, config)
    assert result.roll_number == "000001" and result.test_code is None and result.flags == []
    assert all(result.answers.values())


def cv2_read(path):
    import cv2
    return cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
