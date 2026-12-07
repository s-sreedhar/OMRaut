"""Template, quick-key, roster, and light-theme UI tests."""
import os

import pytest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from omr_exam.answer_keys import parse_compact_key
from omr_exam.database import Repository
from omr_exam.layout import create_layout
from omr_exam.templates import TEMPLATES, build_from_template


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: t.key)
def test_every_template_builds_and_fits_the_sheet(template):
    config = build_from_template(template, title="T", class_name="C", subject="S")
    assert len(config["questions"]) == template.question_count
    assert create_layout(config).bubbles  # layout validates capacity


def test_large_and_custom_omr_templates_support_requested_question_counts():
    counts = {template.key: template.question_count for template in TEMPLATES}
    assert counts["large160"] == 160
    assert counts["large180"] == 180
    custom = next(template for template in TEMPLATES if template.key == "custom")
    config = build_from_template(custom, title="Custom", class_name="C", subject="S",
                                 question_count=137, columns=4)
    assert len(config["questions"]) == 137
    assert create_layout(config).question_columns == 4


def test_new_test_dialog_has_160_180_and_custom_question_capacity():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from omr_exam.dialogs import NewTestDialog

    app = QApplication.instance() or QApplication([])
    dialog = NewTestDialog(subjects=["Science"])
    assert {"large160", "large180", "custom"}.issubset(dialog.template_buttons)
    templates = {template.key: template for template in TEMPLATES}
    dialog.apply_template(templates["large160"])
    assert dialog.question_count.value() == 160
    dialog.apply_template(templates["large180"])
    assert dialog.question_count.value() == 180 and dialog.question_count.maximum() == 180
    dialog.apply_template(templates["custom"])
    assert not dialog.customize.isHidden()
    dialog.columns.setValue(4)
    assert dialog.question_count.maximum() == 180
    dialog.question_count.setValue(137)
    assert dialog.question_count.value() == 137
    dialog.close()


def _config(count=6):
    return build_from_template(TEMPLATES[0], title="T", class_name="C", subject="S", question_count=count)


def test_compact_key_formats_and_errors():
    config = _config()
    expected = {"1": "A", "2": "B", "3": "C", "4": "D", "5": "A", "6": "B"}
    assert parse_compact_key("ABCDAB", config) == expected
    assert parse_compact_key("a b c d a b", config) == expected
    assert parse_compact_key("1-A 2-B 3-C 4-D 5-A 6-B", config) == expected
    with pytest.raises(ValueError, match="6 questions"):
        parse_compact_key("ABC", config)
    with pytest.raises(ValueError, match="Not a valid option"):
        parse_compact_key("ABCDAZ", config)


def test_student_crud(tmp_path):
    repo = Repository(tmp_path / "db.sqlite3")
    repo.save_student("000001", "Asha", "10A")
    repo.save_student("000001", "Asha K", "10A")
    repo.save_student("000002", "Ravi")
    assert [s["name"] for s in repo.students()] == ["Asha K", "Ravi"]
    repo.delete_student("000001")
    assert [s["roll_number"] for s in repo.students()] == ["000002"]
    with pytest.raises(ValueError):
        repo.save_student("", "x")


def test_global_class_and_subject_catalogs_update_and_rename_saved_records(tmp_path):
    repo = Repository(tmp_path / "db.sqlite3")
    repo.save_student("000001", "Asha", "10A")
    config = build_from_template(TEMPLATES[0], title="Mixed", class_name="10A", subjects=["Math", "Science"],
                                 question_count=4, columns=1)
    test_id = repo.save_test(config)
    assert repo.reference_values("classes") == ["10A"]
    assert repo.reference_values("subjects") == ["Math", "Science"]
    saved = repo.config_for_test(test_id)
    assert saved["test"]["subjects"] == ["Math", "Science"]
    assert "subject" not in saved["test"]

    repo.rename_reference_value("classes", "10A", "Grade 10")
    repo.rename_reference_value("subjects", "Math", "Mathematics")
    assert repo.students()[0]["class_name"] == "Grade 10"
    renamed = repo.config_for_test(test_id)
    assert renamed["test"]["class"] == "Grade 10"
    assert renamed["test"]["subjects"] == ["Mathematics", "Science"]
    assert renamed["test"]["sections"][0]["subject"] == "Mathematics"

    repo.delete_reference_value("subjects", "Science")
    assert repo.reference_values("subjects") == ["Mathematics"]
    assert repo.config_for_test(test_id)["test"]["subjects"] == ["Mathematics", "Science"]


def test_scan_drop_zone_accepts_local_files_and_respects_disabled_state():
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QMimeData, QPoint, QPointF, QUrl, Qt
    from PySide6.QtGui import QDragEnterEvent, QDropEvent
    from PySide6.QtWidgets import QApplication
    from omr_exam.widgets import DropZone

    app = QApplication.instance() or QApplication([])
    zone = DropZone()
    received = []
    zone.dropped.connect(received.append)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile("C:/scans/page 1.png"), QUrl("https://example.com/not-local")])
    enter = QDragEnterEvent(QPoint(4, 4), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    app.sendEvent(zone, enter)
    assert enter.isAccepted()
    drop = QDropEvent(QPointF(4, 4), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    app.sendEvent(zone, drop)
    assert drop.isAccepted()
    assert received == [["C:/scans/page 1.png"]]

    zone.set_active_look(False)
    rejected = QDragEnterEvent(QPoint(4, 4), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    app.sendEvent(zone, rejected)
    assert not rejected.isAccepted()
    zone.close()


def test_new_test_and_answer_key_dialogs_support_single_paper_mode():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from omr_exam.dialogs import AnswerKeyDialog, NewTestDialog

    app = QApplication.instance() or QApplication([])
    dialog = NewTestDialog()
    dialog.title.setText("Single paper")
    dialog.class_name.setText("QA")
    dialog.subject_options = ["Science"]
    dialog._populate_subjects(["Science"])
    dialog.apply_template(TEMPLATES[0])
    dialog.use_sets.setChecked(False)
    assert not dialog.add_set_button.isEnabled()
    assert "one paper" in dialog.summary.text()
    dialog.test_code.addItem('1001', '1001'); dialog.test_code.setCurrentIndex(dialog.test_code.findData('1001'))
    dialog.attempt_accept()
    config = dialog.result_config
    assert config["sheet"]["set_codes"] == ["A"]
    assert list(config["sets"]) == ["A"]

    keys = AnswerKeyDialog(config)
    assert keys.single
    assert keys.table.columnCount() == 4
    assert keys.set_picker.isHidden()
    dialog.close()
    keys.close()


def test_new_test_set_codes_are_typed_and_final_set_cannot_be_removed(monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from omr_exam import dialogs
    from omr_exam.dialogs import NewTestDialog

    dialog = NewTestDialog(classes=["10A"], subjects=["Science"])
    dialog.title.setText("Quiz")
    dialog.class_name.setText("10A")
    dialog.subject_list.item(0).setCheckState(Qt.Checked)
    assert [b.text() for b in dialog.class_name.findChildren(type(dialog.add_set_button), "chip")] == ["10A"]
    assert dialog.selected_subjects() == ["Science"]
    assert [editor.text() for editor, _remove in dialog.set_editors] == ["A", "B"]
    dialog.add_set()
    assert [editor.text() for editor, _remove in dialog.set_editors] == ["A", "B", "C"]
    monkeypatch.setattr(dialogs, "confirm", lambda *_args, **_kwargs: True)
    dialog.remove_set(dialog.set_editors[1][0])
    assert [editor.text() for editor, _remove in dialog.set_editors] == ["A", "C"]
    dialog.remove_set(dialog.set_editors[1][0])
    assert len(dialog.set_editors) == 1
    assert not dialog.set_editors[0][1].isEnabled()
    dialog.use_sets.setChecked(False)
    assert dialog.config()["sheet"]["set_codes"] == ["A"]


def test_new_test_supports_multiple_global_subjects():
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from omr_exam.dialogs import NewTestDialog

    dialog = NewTestDialog(subjects=["Mathematics", "Science"])
    dialog.title.setText("Combined assessment")
    dialog.class_name.setText("10A")
    dialog.subject_list.item(0).setCheckState(Qt.Checked)
    dialog.subject_list.item(1).setCheckState(Qt.Checked)
    config = dialog.config()
    assert config["test"]["subjects"] == ["Mathematics", "Science"]
    assert "subject" not in config["test"]
    assert {section["subject"] for section in config["test"]["sections"]} == {"Mathematics", "Science"}
    dialog.close()


def test_student_roster_json_import_is_validated_before_upsert(tmp_path):
    import json

    repo = Repository(tmp_path / "db.sqlite3")
    path = tmp_path / "students.json"
    path.write_text(json.dumps({"students": [
        {"roll_number": "000031", "name": "Asha", "class_name": "8A"},
        {"roll": "000032", "student_name": "Ravi", "class": "8A"},
    ]}), encoding="utf-8")
    assert repo.import_students_json(path) == 2
    assert repo.students() == [
        {"roll_number": "000031", "name": "Asha", "class_name": "8A", "email": ""},
        {"roll_number": "000032", "name": "Ravi", "class_name": "8A", "email": ""},
    ]
    path.write_text(json.dumps({"students": [
        {"roll_number": "000033", "name": "Meena"},
        {"roll_number": "000033", "name": "Duplicate"},
    ]}), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate roll number"):
        repo.import_students_json(path)
    assert [student["roll_number"] for student in repo.students()] == ["000031", "000032"]


def test_window_is_light_and_workflow_pages_work(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from omr_exam.dialogs import AnswerKeyDialog, NewTestDialog
    from omr_exam.theme import apply_light_theme
    from omr_exam.ui import MainWindow

    app = QApplication.instance() or QApplication([])
    apply_light_theme(app)
    window = MainWindow(str(tmp_path / "omr.sqlite3"))
    assert window.palette().window().color().lightness() > 200
    for key in window.page_index:
        window.show_page(key)
    # Template dialog produces a valid config.
    dialog = NewTestDialog(window, subjects=["Math"])
    dialog.title.setText("Unit"); dialog.class_name.setText("9A")
    dialog.subject_list.item(0).setCheckState(Qt.Checked)
    dialog.apply_template(TEMPLATES[1])
    dialog.question_count.setValue(24)
    assert "24 questions" in dialog.summary.text()
    dialog.question_count.setValue(25)
    dialog.test_code.addItem('1001', '1001'); dialog.test_code.setCurrentIndex(dialog.test_code.findData('1001'))
    dialog.attempt_accept()
    config = dialog.result_config
    assert len(config["questions"]) == 25
    test_id = window.repo.save_test(config)
    window.refresh_tests(test_id)
    assert window.active_test_id == test_id
    assert "Incomplete" in window.tests_table.item(0, 5).text()
    assert not window.upload_button.isEnabled()  # scanning blocked until keys are complete
    # Fast key entry completes every set and enables scanning.
    keys = AnswerKeyDialog(window.config, window)
    keys.quick.setText("ABCDABCDABCDABCDABCDABCDA")
    for index in range(len(keys.codes)):
        keys.set_picker.set_current(keys.codes[index]); keys.apply_quick(); keys.quick.setText("ABCDABCDABCDABCDABCDABCDA")
    keys.attempt_accept()
    window.repo.update_test_config_and_rescore(test_id, keys.result_config)
    window.refresh_tests(test_id)
    assert window.upload_button.isEnabled()
    # Roster.
    window._save_student("000001", "Asha", "9A")
    assert window.students_table.rowCount() == 1
    window.close()


# ---------------------------------------------------------------- workflow, auto-save and recovery
def _scan_fixture(tmp_path, marks_for, set_codes=None):
    """Render the printable sheet and fill bubbles per scan; returns (config, [image paths])."""
    import cv2
    from omr_exam.ingest import scan_pages
    from omr_exam.sheets import generate_sheet_pdf

    config = build_from_template(TEMPLATES[0], title="Quiz", class_name="9A", subject="Science")
    if set_codes is not None:
        config = build_from_template(TEMPLATES[0], title="Quiz", class_name="9A", subject="Science",
                                     set_codes=set_codes)
    key = "ABCDABCDAB"
    config["sets"]["A"]["answer_key"] = {str(q["id"]): key[i] for i, q in enumerate(config["questions"])}
    base = list(scan_pages(generate_sheet_pdf(config, tmp_path / "sheet.pdf")))[0][1]
    layout = create_layout(config)
    sx, sy = base.shape[1] / layout.width, base.shape[0] / layout.height
    folder = tmp_path / "incoming"
    folder.mkdir()
    paths = []
    for number, extra in enumerate(marks_for, 1):
        image = base.copy()
        marks = [("roll", str(i), d) for i, d in enumerate(f"{number:06d}")]
        marks += [("answer", str(q["id"]), key[i]) for i, q in enumerate(config["questions"])] + list(extra)
        for group, index, value in marks:
            bubble = next(b for b in layout.bubbles if b.group == group and b.index == index and b.value == value)
            cv2.circle(image, (round(bubble.x * sx), round(bubble.y * sy)), round(1.7 * min(sx, sy)), 0, -1)
        path = folder / f"scan-{number:03d}.png"
        cv2.imwrite(str(path), image)
        paths.append(path)
    return config, paths


def _window(tmp_path):
    from PySide6.QtWidgets import QApplication
    from omr_exam.theme import apply_light_theme
    from omr_exam.ui import MainWindow

    app = QApplication.instance() or QApplication([])
    apply_light_theme(app)
    return app, MainWindow(str(tmp_path / "data" / "omr.sqlite3"))


def test_silent_update_check_notifies_without_opening_install_prompt(tmp_path, monkeypatch):
    import omr_exam.ui as ui

    _app, window = _window(tmp_path)
    window.show()
    monkeypatch.setattr(ui, "confirm", lambda *_args, **_kwargs: pytest.fail("automatic check must not prompt"))
    window._update_check_finished((object(), object()), automatic=True)

    assert window.update_notice.isVisible()
    assert "Open Settings" in window.update_notice._action.text()
    assert window.update_button.text() == "Update available"
    assert window.update_button.isEnabled()
    window.close()


def test_many_files_and_folders_queue_then_read_in_the_background(tmp_path):
    import time

    config, paths = _scan_fixture(tmp_path, [(), (), ()])
    app, window = _window(tmp_path)
    window.refresh_tests(window.repo.save_test(config))
    window.show_page("scan")
    # A folder plus an overlapping file and an unsupported file: no duplicates, junk skipped.
    (tmp_path / "notes.txt").write_text("not a scan", encoding="utf-8")
    window.add_scan_paths([str(paths[0].parent), str(paths[1]), str(tmp_path / "notes.txt")])
    assert [path.name for path, _pages in window.staged_scans] == ["scan-001.png", "scan-002.png", "scan-003.png"]
    assert "3 pages" in window.start_scan_button.text()
    window._remove_staged(paths[2])
    assert len(window.staged_scans) == 2
    window.start_scan()
    assert not window.nav_buttons["tests"].isEnabled()      # navigation locked while reading
    deadline = time.monotonic() + 60
    while window._scan_worker is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert window._scan_worker is None and window.nav_buttons["tests"].isEnabled()
    assert window.repo.batch_status(window.batch_id)["status"] == "complete"
    assert len(window.result_records) == 2 and not window.review_page.pending_count()
    window.show_page("results")
    assert window.performance_table.rowCount() == 2
    assert sum(count for _low, _high, count in window.histogram.bins()) == 2
    window.close()


def test_review_corrections_are_drafted_restored_and_confirmed(tmp_path):
    config, paths = _scan_fixture(tmp_path, [(), (("answer", "3", "A"),)])   # sheet 2: Q3 has two marks
    app, window = _window(tmp_path)
    window.refresh_tests(window.repo.save_test(config))
    window._process_scan_files(paths)
    page = window.review_page
    assert page.pending_count() == 1
    row = next(i for i, record in enumerate(window.result_records) if record["review_required"])
    result_id = int(window.result_records[row]["id"])
    page.select_row(row)
    assert list(page._cards) == ["3"]                        # one uncertain mark to decide
    image = page._pixmap(page.records[row])
    assert sum(mark[3] == "bad" for mark in page._marks(row, image)) == 2
    assert page._chips["3"].property("state") == "flagged"
    from omr_exam.review import FIRST_ANSWER_COLUMN
    from omr_exam import theme
    assert page.table.item(row, FIRST_ANSWER_COLUMN + 2).background().color().name() == theme.BAD_BG.lower()
    page._cards["3"]._choose("C")
    assert window.repo.review_drafts(window.batch_id)[result_id]["answers"]["3"] == "C"   # saved without asking
    assert window.repo.results_for_batch(window.batch_id)[row]["answers"]["3"] is None    # official result untouched
    window.close()

    # A new session (after a restart or crash) reopens the batch with the correction in place.
    _app, reopened = _window(tmp_path)
    reopened.show_page("review")
    page = reopened.review_page
    assert reopened.batch_id is not None and page.has_unsaved()
    row = next(i for i, record in enumerate(reopened.result_records) if int(record["id"]) == result_id)
    assert page.table.item(row, FIRST_ANSWER_COLUMN + 2).text() == "C"
    page.select_row(row)
    page.confirm_current()
    saved = next(r for r in reopened.repo.results_for_batch(reopened.batch_id) if int(r["id"]) == result_id)
    assert saved["answers"]["3"] == "C" and not saved["review_required"] and saved["score"] == 10
    assert not reopened.repo.review_drafts(reopened.batch_id) and not page.has_unsaved()
    assert not reopened.review_badge.isVisibleTo(reopened)
    reopened.close()


def test_sheet_viewer_supports_vertical_scan_scroll_and_zoomed_pan():
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QGraphicsView
    from omr_exam.widgets import SheetViewer

    app = QApplication.instance() or QApplication([])
    viewer = SheetViewer()
    assert viewer.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded
    assert viewer.horizontalScrollBarPolicy() == Qt.ScrollBarAsNeeded
    assert viewer.dragMode() == QGraphicsView.ScrollHandDrag
    viewer.close()


def test_export_dialog_keeps_expanded_report_choices_in_a_vertical_scroll_area():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QScrollArea
    from omr_exam.dialogs import ExportDialog
    from omr_exam.reports import EXPORTS

    app = QApplication.instance() or QApplication([])
    dialog = ExportDialog(None)
    scroll = dialog.findChild(QScrollArea)
    assert scroll is not None and scroll.maximumHeight() <= 560
    assert len(dialog.checks) == len(EXPORTS)
    assert {"responses", "assessment", "sections", "item-report", "subject-list"}.issubset(dialog.checks)
    dialog.close()


def test_single_paper_scan_opens_in_review_without_set_mark_issue(tmp_path):
    config, paths = _scan_fixture(tmp_path, [(('answer', '3', 'A'),)], set_codes=["A"])
    app, window = _window(tmp_path)
    window.refresh_tests(window.repo.save_test(config))
    window._process_scan_files(paths)

    assert window.review_page.pending_count() == 1
    record = window.result_records[0]
    assert record["set_code"] == "A"
    assert not any(flag["kind"] == "invalid_set" for flag in record["flags"])
    window.show_page("review")
    assert list(window.review_page._cards) == ["3"]
    window.close()


def test_interrupted_batch_is_closed_and_daily_safety_copy_is_made(tmp_path):
    config, _paths = _scan_fixture(tmp_path, [])
    _app, window = _window(tmp_path)
    test_id = window.repo.save_test(config)
    batch_id = window.repo.create_batch(test_id, "crashed", expected_pages=4)   # left 'processing' by a crash
    window.run_startup_maintenance()
    assert window.repo.batch_status(batch_id)["status"] == "incomplete"
    assert any("closed while" in event["message"] for event in window.repo.batch_log(batch_id))
    assert len(list((tmp_path / "data" / "auto-backups").glob("omr-exam-*.sqlite3"))) == 1
    window.close()


def test_institute_name_and_logo_print_without_disturbing_the_reader(tmp_path):
    import cv2
    import numpy as np
    from omr_exam.ingest import scan_pages
    from omr_exam.reader import read_image
    from omr_exam.sheets import generate_sheet_pdf

    config = build_from_template(TEMPLATES[1], title="Term 1 Exam", class_name="9A", subject="Science",
                                 institute="Greenfield Public School of Excellence and Learning")
    assert config["test"]["institute"].startswith("Greenfield")
    logo = tmp_path / "logo.png"
    cv2.imwrite(str(logo), np.zeros((120, 160, 3), np.uint8))          # a solid black block: worst case for the reader
    plain = list(scan_pages(generate_sheet_pdf(config, tmp_path / "plain.pdf")))[0][1]
    branded = list(scan_pages(generate_sheet_pdf(config, tmp_path / "branded.pdf", logo=logo)))[0][1].copy()
    assert (branded != plain).any()                                    # something was printed in the header
    layout = create_layout(config)
    sx, sy = branded.shape[1] / layout.width, branded.shape[0] / layout.height
    for group, index, value in [("roll", str(i), d) for i, d in enumerate("000123")] + [("set", "0", "B")]:
        bubble = next(b for b in layout.bubbles if (b.group, b.index, b.value) == (group, index, value))
        cv2.circle(branded, (round(bubble.x * sx), round(bubble.y * sy)), round(1.7 * min(sx, sy)), 0, -1)
    result = read_image(branded, config)
    assert result.roll_number == "000123" and result.set_code == "B" and not result.flags[:0]
    assert not any(flag["kind"] in ("unreadable", "invalid_id", "invalid_set") for flag in result.flags)


def test_answer_key_cells_are_typed_not_picked():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit
    from omr_exam.dialogs import AnswerKeyDialog

    app = QApplication.instance() or QApplication([])
    config = build_from_template(TEMPLATES[0], title="Typed", class_name="A", subject="B")
    keys = AnswerKeyDialog(config)
    keys.show()
    keys.table.setCurrentCell(0, 3)
    keys.table.edit(keys.table.model().index(0, 3))
    editor = keys.table.findChild(QLineEdit, "cellEditor")
    assert editor is not None and not keys.table.findChildren(QComboBox)
    editor.textEdited.emit("c")             # a complete answer is saved at once and the cursor moves down
    app.processEvents()
    assert keys.table.item(0, 3).text() == "C"
    assert keys.table.currentRow() == 1
    assert not keys.findChildren(QComboBox)
    keys._changed = False
    keys.close()


def test_new_test_validation_with_no_subjects_and_class_subject_management(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from omr_exam.dialogs import AnswerKeyDialog, NewTestDialog, ReferenceDataDialog, SetSubjectsDialog

    app = QApplication.instance() or QApplication([])
    repo = Repository(tmp_path / "db.sqlite3")
    repo.add_reference_value("classes", "10A")
    repo.add_reference_value("subjects", "Physics")
    repo.add_reference_value("subjects", "Chemistry")

    ref = ReferenceDataDialog(repo, classes_only=True)
    assert ref.cards["subjects"].isHidden()
    assert not ref.cards["classes"].isHidden()
    ref.close()

    dialog = NewTestDialog(
        classes=repo.reference_values("classes"),
        subjects=repo.reference_values("subjects"),
        manage_classes=lambda: repo.add_reference_value("classes", "10B"),
    )
    dialog.title.setText("Mock Exam")
    dialog.class_name.setText("10A")
    # Uncheck all subjects to reproduce the reported validation path.
    for i in range(dialog.subject_list.count()):
        dialog.subject_list.item(i).setCheckState(dialog.subject_list.item(i).checkState().Unchecked)
    dialog.attempt_accept()
    assert not dialog.form_error.isHidden()
    assert "at least one subject" in dialog.form_error.text()
    assert dialog.subject_list.property("invalid") == "true"

    dialog._manage_classes()
    assert [b.text() for b in dialog.class_name.findChildren(type(dialog.add_set_button), "chip")] == ["10A", "10B"]
    dialog.close()

    config = build_from_template(TEMPLATES[1], title="Multi Set", class_name="10A", subjects=["Physics"], question_count=4)
    keys = AnswerKeyDialog(config, available_subjects=["Physics", "Chemistry"])
    keys.show()
    keys.resize(960, 560)
    keys.table.setCurrentCell(0, 2)
    keys.table.repaint()
    app.processEvents()
    assert keys.save_button.isVisible()
    assert keys.save_button.mapTo(keys, keys.save_button.rect().bottomRight()).y() <= keys.height()
    assert keys.available_subjects == ["Physics", "Chemistry"]
    # Excel-style fill-down on the Subject column (col 2) for Set A:
    keys.table.item(0, 2).setText("Chemistry")
    keys.table.fill_range(2, 0, 2)
    assert keys._set_subjects["A"]["1"] == "Chemistry"
    assert keys._set_subjects["A"]["3"] == "Chemistry"
    # SetSubjectsDialog also sees all available subjects and uses fast table editing:
    sub_dialog = SetSubjectsDialog(keys.available_subjects, ["A", "B"], [1, 2, 3, 4], keys._set_subjects, keys)
    assert sub_dialog.subject_combo.count() == 2
    sub_dialog.subject_combo.setCurrentText("Chemistry")
    sub_dialog.from_q.setValue(1)
    sub_dialog.to_q.setValue(2)
    sub_dialog._apply_range(all_sets=False)
    keys._set_subjects = sub_dialog.set_subjects
    sub_dialog.close()
    for col, code in enumerate(["A", "B"], 3):
        for row in range(4):
            keys.table.item(row, col).setText("A")
    updated = keys.updated_config(complete=True)
    assert "Chemistry" in updated["test"]["subjects"]
    assert updated["sets"]["A"]["question_subjects"]["1"] == "Chemistry"
    assert updated["sets"]["B"]["question_subjects"]["1"] == "Physics"
    keys._changed = False
    keys.close()


# ---------------------------------------------------------------- deleting tests and subject drop-downs
def test_delete_test_removes_its_data_but_keeps_roster_and_other_tests(tmp_path):
    from omr_exam.database import Repository
    from omr_exam.scan_job import process_scan_batch

    config, paths = _scan_fixture(tmp_path, [[], []])
    db = tmp_path / "data" / "omr.sqlite3"
    db.parent.mkdir()
    repo = Repository(db)
    keep_id = repo.save_test(build_from_template(TEMPLATES[0], title="Keep me", class_name="9A", subject="Maths"))
    test_id = repo.save_test(config)
    repo.save_student("000001", "Asha", "9A")
    outcome = process_scan_batch(repo, db, test_id, config, [str(p) for p in paths])
    assert repo.test_usage(test_id) == {"batches": 1, "sheets": 2}
    previews = [r["preview_path"] for r in repo.results_for_batch(outcome.batch_id) if r["preview_path"]]

    assert repo.delete_test(test_id) == {"batches": 1, "sheets": 2}
    assert [t["id"] for t in repo.tests()] == [keep_id]
    assert repo.batches(test_id) == [] and repo.students()
    assert all(not Path(p).exists() for p in previews)
    assert all(p.exists() for p in paths)               # the user's own scans are never deleted
    with pytest.raises(KeyError):
        repo.delete_test(test_id)


def test_delete_test_button_confirms_and_selects_another_test(tmp_path, monkeypatch):
    import omr_exam.ui as ui

    _app, window = _window(tmp_path)
    window.show()
    first = window.repo.save_test(build_from_template(TEMPLATES[0], title="First", class_name="9A", subject="Maths"))
    second = window.repo.save_test(build_from_template(TEMPLATES[0], title="Second", class_name="9A", subject="Maths"))
    window.refresh_tests(second)
    assert window.delete_test_button.isEnabled() and window.active_test_id == second

    monkeypatch.setattr(ui, "confirm", lambda *_a, **_k: False)
    window.delete_test()
    assert [t["id"] for t in window.repo.tests()] == [second, first]        # cancelled: nothing removed

    monkeypatch.setattr(ui, "confirm", lambda *_a, **_k: True)
    window.delete_test()
    assert [t["id"] for t in window.repo.tests()] == [first] and window.active_test_id == first
    window.delete_test()
    assert window.repo.tests() == [] and window.active_test_id is None
    assert not window.delete_test_button.isEnabled()
    window.close()


def test_subject_cell_dropdown_opens_immediately_and_never_changes_value_unless_chosen(tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem
    from omr_exam.widgets import SubjectDelegate

    app = QApplication.instance() or QApplication([])
    table = QTableWidget(1, 1)
    delegate = SubjectDelegate(["Physics", "Chemistry"], table)
    table.setItemDelegate(delegate)
    table.setItem(0, 0, QTableWidgetItem(""))
    index = table.model().index(0, 0)
    editor = delegate.createEditor(table, None, index)
    delegate.setEditorData(editor, index)
    assert editor.currentIndex() == -1 and editor.view().objectName() == "comboList"
    delegate.setModelData(editor, table.model(), index)             # clicking away without choosing
    assert table.item(0, 0).text() == ""
    editor.setCurrentIndex(1)
    delegate.setModelData(editor, table.model(), index)
    assert table.item(0, 0).text() == "Chemistry"
    editor.deleteLater()


def test_results_selection_search_sort_filter_and_subject_breakdown(tmp_path):
    from types import SimpleNamespace
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, window = _window(tmp_path)
    window.resize(1366, 768)
    config = build_from_template(TEMPLATES[0], title="Midterm", class_name="10A", subjects=["Physics", "Chemistry"])
    qids = [str(q["id"]) for q in config["questions"]]
    config["sets"]["A"]["answer_key"] = {qid: "A" for qid in qids}
    test_id = window.repo.save_test(config)
    window.refresh_tests(test_id)
    batch_id = window.repo.create_batch(test_id, str(tmp_path), expected_pages=3)
    window.repo.save_student("002", "Asha", "10A")
    window.repo.save_student("010", "Bala", "10A")
    window.repo.save_student("003", "Chitra", "10B")

    # 10 questions: Q1-Q5 Physics, Q6-Q10 Chemistry (1 pt each -> max 5 per subject, 10 total)
    # Asha (002): 5 Physics + 2 Chemistry = 7 (70%, Ready)
    # Bala (010): 1 Physics + 5 Chemistry = 6 (60%, Ready) -> highest in Chemistry
    # Chitra (003): 1 Physics + 0 Chemistry = 1 (10%, Needs review)
    r_asha = SimpleNamespace(roll_number="002", set_code="A",
                             answers={**{str(i): "A" for i in range(1, 6)}, "6": "A", "7": "A"},
                             requires_review=False, image_path="p1.png", preview_path="", thresholds={}, marks={}, flags=[])
    r_bala = SimpleNamespace(roll_number="010", set_code="A",
                             answers={"1": "A", **{str(i): "A" for i in range(6, 11)}},
                             requires_review=False, image_path="p2.png", preview_path="", thresholds={}, marks={}, flags=[])
    r_chitra = SimpleNamespace(roll_number="003", set_code="A",
                               answers={"1": "A"},
                               requires_review=True, image_path="p3.png", preview_path="", thresholds={}, marks={}, flags=[])
    window.repo.store_read(batch_id, r_asha, {"total": 7})
    window.repo.store_read(batch_id, r_bala, {"total": 6})
    window.repo.store_read(batch_id, r_chitra, {"total": 1})
    window.repo.finish_batch(batch_id, 3)
    window.batch_id = batch_id
    window.result_records = window.repo.results_for_batch(batch_id)

    window.show()
    window.show_page("results")
    app.processEvents()

    # Layout fits within a standard 1366x768 viewport width without overflowing to ~1765px
    scroll = window.pages.currentWidget()
    assert scroll.widget().width() <= scroll.viewport().width() + 2

    # Subject breakdown card shows both subjects
    assert window.subject_summary_table.rowCount() == 2
    assert window.subject_summary_table.item(0, 0).text() == "Physics"
    assert window.subject_summary_table.item(1, 0).text() == "Chemistry"

    # Ranking table includes per-subject columns
    headers = [window.performance_table.horizontalHeaderItem(c).text() for c in range(window.performance_table.columnCount())]
    assert "Physics" in headers and "Chemistry" in headers
    assert window.performance_table.rowCount() == 3
    assert window.student_title.text() == "Asha"

    # Click student row 1 (Bala) and verify selection & detail panel update
    rect = window.performance_table.visualRect(window.performance_table.model().index(1, 2))
    QTest.mouseClick(window.performance_table.viewport(), Qt.LeftButton, Qt.NoModifier, rect.center())
    app.processEvents()
    assert window.performance_table.currentRow() == 1
    assert window.student_title.text() == "Bala"
    assert "Physics: 1/5" in window.student_subject_summary.text()
    assert "Chemistry: 5/5" in window.student_subject_summary.text()
    assert window.question_performance_table.rowCount() == 10

    # Filter student answers by subject
    window.question_subject_filter.setCurrentIndex(window.question_subject_filter.findData("Chemistry"))
    app.processEvents()
    assert window.question_performance_table.rowCount() == 5
    window.question_subject_filter.setCurrentIndex(0)

    # Sort by lowest marks -> Chitra first
    window.results_sort.setCurrentIndex(window.results_sort.findData("lowest"))
    assert window.performance_table.item(0, 2).text() == "Chitra"

    # Sort by highest Chemistry -> Bala (20) before Asha (8)
    window.results_sort.setCurrentIndex(window.results_sort.findData("subject_desc:Chemistry"))
    assert window.performance_table.item(0, 2).text() == "Bala"

    # Sort by roll number (natural order: 002, 003, 010)
    window.results_sort.setCurrentIndex(window.results_sort.findData("roll"))
    assert [window.performance_table.item(r, 1).text() for r in range(3)] == ["002", "003", "010"]

    # Filter by Passed / Failed / Needs review
    window.results_filter.setCurrentIndex(window.results_filter.findData("passed"))
    assert window.performance_table.rowCount() == 2
    window.results_filter.setCurrentIndex(window.results_filter.findData("failed"))
    assert [window.performance_table.item(r, 2).text() for r in range(window.performance_table.rowCount())] == ["Chitra"]
    window.results_filter.setCurrentIndex(window.results_filter.findData("review"))
    assert window.performance_table.rowCount() == 1
    window.results_filter.setCurrentIndex(window.results_filter.findData("all"))

    # Search by roll number and non-matching query
    window.results_search.setText("010")
    assert window.performance_table.rowCount() == 1
    assert window.student_title.text() == "Bala"
    assert "1 of 3 shown" in window.results_filter_hint.text()

    window.results_search.setText("no-such-roll")
    assert window.performance_table.rowCount() == 0
    assert window.question_performance_table.rowCount() == 0
    assert window.student_title.text() == "No matching students"
    window.close()


def test_tests_search_students_edit_and_reference_dialog(tmp_path):
    from omr_exam.dialogs import ReferenceDataDialog, StudentDialog

    app, window = _window(tmp_path)
    repo = window.repo
    cfg1 = build_from_template(TEMPLATES[0], title="Alpha Mock Test", class_name="10A", subjects=["Physics"])
    cfg2 = build_from_template(TEMPLATES[0], title="Beta Weekly Quiz", class_name="11B", subjects=["Chemistry"])
    repo.save_test(cfg1)
    repo.save_test(cfg2)
    repo.save_student("101", "Asha Verma", "10A")
    repo.save_student("102", "Bala Rao", "11B")
    window.refresh_tests()
    window.refresh_students()

    window.show()
    window.show_page("tests")
    app.processEvents()

    assert window.tests_table.rowCount() == 2
    window.tests_search.setText("alpha phys")
    assert window.tests_table.rowCount() == 1
    assert window.tests_table.item(0, 0).text() == "Alpha Mock Test"
    assert "1 of 2 shown" in window.tests_hint.text()
    window.tests_search.clear()
    assert window.tests_table.rowCount() == 2

    # Students page: class filter, single-selection Edit button, roll number & name update
    window.show_page("students")
    app.processEvents()
    assert window.students_table.rowCount() == 2
    assert not window.edit_student_button.isEnabled()
    window.student_class_filter.setCurrentIndex(window.student_class_filter.findData("11B"))
    assert window.students_table.rowCount() == 1
    assert window.students_table.item(0, 1).text() == "Bala Rao"
    window.student_class_filter.setCurrentIndex(0)
    window.students_table.selectRow(0)
    app.processEvents()
    assert window.edit_student_button.isEnabled()

    dlg = StudentDialog(window, "101", "Asha Verma", "10A", editing=True, classes=["10A", "11B"])
    assert dlg.roll.isEnabled() and not dlg.roll.isReadOnly()
    dlg.roll.setText("201")
    dlg.name.setText("Asha Updated")
    dlg.class_name.setText("11B")
    dlg._attempt()
    window._save_student(*dlg.values(), original_roll=dlg.original_roll_number)
    assert [s["roll_number"] for s in repo.students()] == ["102", "201"]
    assert repo.students()[1]["name"] == "Asha Updated"

    # Classes & subjects dialog: filter + inline add + rename selection
    ref_dlg = ReferenceDataDialog(repo, window)
    ref_dlg.quick_inputs["classes"].setText("12C")
    ref_dlg._add_from_inline("classes")
    assert "12C" in repo.reference_values("classes")
    assert ref_dlg.lists["classes"].currentItem().text() == "12C"
    ref_dlg.searches["classes"].setText("11")
    assert ref_dlg.lists["classes"].count() == 1
    assert ref_dlg.lists["classes"].item(0).text() == "11B"
    ref_dlg.close()
    window.close()


def test_review_remove_sheet_drops_it_from_results_and_logs_it(tmp_path, monkeypatch):
    config, paths = _scan_fixture(tmp_path, [(), (("answer", "3", "A"),)])   # sheet 2 needs review
    app, window = _window(tmp_path)
    window.refresh_tests(window.repo.save_test(config))
    window._process_scan_files(paths)
    page = window.review_page
    assert len(page.records) == 2 and page.pending_count() == 1
    row = next(i for i, record in enumerate(window.result_records) if record["review_required"])
    removed_id = int(window.result_records[row]["id"])
    page.select_row(row)
    import omr_exam.review as review_module
    monkeypatch.setattr(review_module, "confirm", lambda *args, **kwargs: False)
    page.remove_sheets()                                        # cancelled: nothing changes
    assert len(window.repo.results_for_batch(window.batch_id)) == 2
    monkeypatch.setattr(review_module, "confirm", lambda *args, **kwargs: True)
    page.remove_sheets()
    remaining = window.repo.results_for_batch(window.batch_id)
    assert [int(r["id"]) for r in remaining] == [int(r["id"]) for r in window.result_records]
    assert removed_id not in {int(r["id"]) for r in remaining} and len(remaining) == 1
    assert len(page.records) == 1 and page.pending_count() == 0   # the flagged sheet no longer blocks exports
    assert any("removed from results" in entry["message"] for entry in window.repo.batch_log(window.batch_id))
    window.close()
