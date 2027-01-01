"""فحص ذاتي لملف EXE بعد بنائه: يشغّل المسار الكامل على بيانات مؤقتة ليتأكد أن كل المكتبات مضمّنة.

    MusahhihAhmed.exe --selftest report.txt
"""
from __future__ import annotations

import os
import tempfile
import traceback
from pathlib import Path


def run(report: Path) -> int:
    lines = []
    try:
        with tempfile.TemporaryDirectory() as data:
            os.environ["MUSAHHIH_DATA"] = data
            from PySide6.QtWidgets import QApplication

            from . import __version__, paths
            from .app import create_app
            app = QApplication.instance() or create_app([])
            from .core import backup, results
            from .core.db import open_db
            from .core.exams import ExamStore
            from .core.results_export import export_excel
            from .core.roster import Roster
            from .core.scans import ScanStore
            from .scan import importer
            from .sheet import workflow
            from .sheet.register_pdf import write_register_pdf
            from .ui.main_window import MainWindow

            lines.append(f"version {__version__}")
            conn = open_db(paths.db_path())
            roster, store = Roster(conn), ExamStore(conn)
            section = roster.add_section(roster.add_grade("السادس العلمي"), "أ")
            roster.add_students(section, ["زينب علي", "مريم حسن"])
            exam = store.create_exam("امتحان الفحص", "الفيزياء", section, "2026-11-15", 10, 45, "مدرسة")
            q = store.add_question(exam)
            store.add_part(q, "عرّف السعة الكهربائية C = Q / ΔV.", 10, 4)
            sheets = workflow.approve(store, roster, exam)
            lines.append(f"sheets {sheets.stat().st_size} bytes")
            result = importer.import_files(ScanStore(conn), exam, [sheets], lambda d, t: True)
            lines.append(f"scan pages={result.pages} matched={result.matched}")
            assert result.pages and result.matched == result.pages, "QR/scan import failed"
            register = results.combined(conn, exam)
            write_register_pdf(register, Path(data) / "r.pdf", "السادس العلمي", "أ")
            export_excel(register, Path(data) / "r.xlsx", "السادس العلمي", "أ")
            zip_path = backup.create_backup(conn, data, full=True)
            assert backup.read_backup(zip_path).students == 2
            window = MainWindow(conn)
            window.show()
            app.processEvents()
            window.close()
            conn.close()
            lines.append("OK")
        code = 0
    except Exception:
        lines.append(traceback.format_exc())
        code = 1
    report.write_text("\n".join(lines), encoding="utf-8")
    return code
