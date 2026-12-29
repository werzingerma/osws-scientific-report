import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import BadZipFile, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_reports as reports


class ReportBuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.downloads = self.root / "downloads"
        self.site = self.root / "_site"
        self.notebook = self.root / "notebooks/demo.ipynb"
        self.notebook.parent.mkdir()
        cell = {"cell_type": "raw", "source": ['title: "Größe | Demo"']}
        self.notebook.write_text(json.dumps({"cells": [cell]}), encoding="utf-8")
        self.figure = self.notebook.parent / "demo_files/figure-pdf/chart.png"
        self.calls = []
        self.fail = None
        self.pdf = b"%PDF-1.7\n%%EOF\n"
        self.docx = True
        self.html = "".join(
            f'<a href="../downloads/demo{suffix}">Download</a>'
            for suffix in (".pdf", ".docx", ".tex", "_latex.zip")
        )
        mock = patch.object(subprocess, "run", side_effect=self.quarto)
        mock.start()
        self.addCleanup(mock.stop)

    def quarto(self, cmd, *, cwd, check):
        self.assertEqual(cwd, self.root)
        self.assertTrue(check)
        self.assertIn("--no-execute", cmd)
        fmt = cmd[cmd.index("--to") + 1] if "--to" in cmd else "html"
        self.calls.append(fmt)
        if fmt == self.fail:
            raise subprocess.CalledProcessError(1, cmd)
        if fmt == "html":
            self.assertFalse(list(cwd.glob("_exports*")))
            shutil.copytree(self.downloads, self.site / "downloads")
            (self.site / "notebooks").mkdir()
            (self.site / "notebooks/demo.html").write_text("Report")
            (self.site / "reports").mkdir()
            (self.site / "reports/downloads.html").write_text(self.html)
            return
        self.assertEqual(cmd[2], "notebooks/demo.ipynb")
        exports = cwd / cmd[cmd.index("--output-dir") + 1]
        exports.mkdir(exist_ok=True)
        if fmt == "pdf":
            (exports / "demo.pdf").write_bytes(self.pdf)
            self.notebook.with_suffix(".tex").write_text(
                r"\begin{document}\includegraphics[width=2cm]{demo_files/figure-pdf/chart.png}\end{document}"
            )
            self.figure.parent.mkdir(parents=True)
            self.figure.write_bytes(b"chart")
        elif self.docx:
            with ZipFile(exports / "demo.docx", "w") as doc:
                doc.writestr(
                    "word/document.xml",
                    '<w:document xmlns:w="urn:word"><w:body/></w:document>',
                )
        else:
            (exports / "demo.docx").write_bytes(b"not a zip")

    def test_complete_site(self):
        reports.build(self.root)
        self.assertEqual(self.calls, ["pdf", "docx", "html"])
        table = (self.root / "_downloads-list.md").read_text(encoding="utf-8")
        self.assertIn(r"Größe \| Demo", table)
        self.assertEqual(table.count("](../downloads/demo"), 4)
        with ZipFile(self.downloads / "demo_latex.zip") as archive:
            self.assertEqual(
                archive.read("demo_latex/main.tex"),
                (self.downloads / "demo.tex").read_bytes(),
            )
            self.assertEqual(
                archive.read("demo_latex/demo_files/figure-pdf/chart.png"), b"chart"
            )

    def test_no_notebooks(self):
        self.notebook.unlink()
        with self.assertRaisesRegex(ValueError, "No notebooks"):
            reports.build(self.root)

    def test_pdf_failure_stops_before_word(self):
        self.fail = "pdf"
        with self.assertRaises(subprocess.CalledProcessError):
            reports.build(self.root)
        self.assertEqual(self.calls, ["pdf"])

    def test_word_failure_stops_before_table(self):
        self.fail = "docx"
        with self.assertRaises(subprocess.CalledProcessError):
            reports.build(self.root)
        self.assertEqual(self.calls, ["pdf", "docx"])
        self.assertFalse((self.root / "_downloads-list.md").exists())

    def test_truncated_pdf(self):
        self.pdf = b"%PDF-1.7\n"
        with self.assertRaisesRegex(ValueError, "Incomplete PDF"):
            reports.build(self.root)

    def test_corrupt_word(self):
        self.docx = False
        with self.assertRaises(BadZipFile):
            reports.build(self.root)

    def test_missing_figure(self):
        reports.build(self.root)
        self.figure.unlink()
        with self.assertRaisesRegex(ValueError, "chart.png"):
            reports.package_tex(self.notebook, self.downloads)

    def test_link_outside_project(self):
        self.html = self.html.replace("../downloads/demo.pdf", "/downloads/demo.pdf")
        with self.assertRaisesRegex(ValueError, "Missing link"):
            reports.build(self.root)

    def test_published_file_changed(self):
        reports.build(self.root)
        (self.site / "downloads/demo.docx").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "differs"):
            reports.verify_site(self.root, [self.notebook])

    def test_failed_html_render_has_no_site(self):
        self.fail = "html"
        with self.assertRaises(subprocess.CalledProcessError):
            reports.build(self.root)
        self.assertEqual(self.calls, ["pdf", "docx", "html"])
        self.assertFalse(self.site.exists())

    def test_stale_download_cannot_mask_failed_build(self):
        self.downloads.mkdir()
        stale = self.downloads / "demo.pdf"
        stale.write_bytes(self.pdf)
        for folder in ("assets", "reports", "_quarto-profiles"):
            (self.root / folder).mkdir()
        for filename in ("_quarto.yml", "_downloads-list.md"):
            (self.root / filename).touch()
        with (
            patch.object(reports, "ROOT", self.root),
            patch.object(sys, "argv", ["build_reports.py"]),
            patch.object(reports, "render"),
            self.assertRaises(FileNotFoundError),
        ):
            reports.main()
        self.assertFalse(self.site.exists())
        self.assertEqual(stale.read_bytes(), self.pdf)
