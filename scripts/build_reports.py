"""Render saved notebook outputs and publish only a verified site."""

import argparse
import filecmp
import re
import shutil
import subprocess
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urljoin
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile

from extract_title import extract_title

ROOT = Path(__file__).resolve().parents[1]
FORMATS = {"PDF": ".pdf", ".tex": ".tex", "ZIP": "_latex.zip", "Word": ".docx"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def render(root, *args):
    subprocess.run(["quarto", "render", *args, "--no-execute"], cwd=root, check=True)


def package_tex(notebook, downloads):
    """Keep the original relative paths between main.tex and its figures."""
    tex = notebook.with_suffix(".tex")
    source = tex.read_text(encoding="utf-8")
    require(
        r"\begin{document}" in source and r"\end{document}" in source,
        f"Incomplete LaTeX document: {tex}",
    )
    shutil.copyfile(tex, downloads / tex.name)
    folder = notebook.stem + "_latex"
    graphics = re.findall(r"\\includegraphics\*?(?:\[[^\]]*\])?\{([^{}]+)\}", source)
    with ZipFile(downloads / (folder + ".zip"), "w", ZIP_DEFLATED) as archive:
        archive.write(tex, f"{folder}/main.tex")
        for name in sorted(set(graphics)):
            image = (notebook.parent / name).resolve()
            require(
                image.is_relative_to(notebook.parent.resolve())
                and image.is_file()
                and image.stat().st_size,
                f"{tex.name}: missing or external figure: {name}",
            )
            archive.write(
                image, f"{folder}/{image.relative_to(notebook.parent).as_posix()}"
            )


def render_notebook(root, notebook, exports):
    name = notebook.stem
    downloads = root / "downloads"
    require(not notebook.with_suffix(".tex").exists(), f"Stale TeX output for {name}")
    # Quarto may produce redirects alongside the exports. Publish only requested files.
    for fmt, options in [
        (
            "pdf",
            [
                "keep-tex:true",
                "geometry:left=1cm,right=1cm,top=1.5cm,bottom=1.5cm",
                "fig-width:6.5",
                "fig-height:4",
                "fontsize:9pt",
                f"include-in-header:{(root / 'assets/latex/code-style.tex').as_posix()}",
            ],
        ),
        (
            "docx",
            ["toc:false", "number-sections:true", "fig-width:5.5", "fig-height:4"],
        ),
    ]:
        filename = f"{name}.{fmt}"
        print(f"Rendering {filename}", flush=True)
        metadata = [arg for option in options for arg in ("-M", option)]
        render(
            root,
            notebook.relative_to(root).as_posix(),
            "--to",
            fmt,
            *metadata,
            "-o",
            filename,
            "--output-dir",
            exports.name,
        )
        path = exports / filename
        if fmt == "pdf":
            data = path.read_bytes()
            require(
                data.startswith(b"%PDF-") and data.rstrip().endswith(b"%%EOF"),
                f"Incomplete PDF: {filename}",
            )
            package_tex(notebook, downloads)
        else:
            with ZipFile(path) as doc:
                document = ElementTree.fromstring(doc.read("word/document.xml"))
                require(
                    document.find("{*}body") is not None and doc.testzip() is None,
                    f"Invalid Word document: {filename}",
                )
        shutil.copyfile(path, downloads / filename)


def write_table(root, notebooks):
    rows = ["| Bericht | PDF | LaTeX | LaTeX+Bilder | Word |", "|---|---|---|---|---|"]
    for notebook in notebooks:
        title = extract_title(notebook, notebook.stem).replace("|", r"\|")
        links = [
            f"[{label}](../downloads/{quote(notebook.stem + suffix)})"
            for label, suffix in FORMATS.items()
        ]
        rows.append("| " + " | ".join([title, *links]) + " |")
    (root / "_downloads-list.md").write_text("\n".join(rows) + "\n", encoding="utf-8")


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = set()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                # Resolve as a project site, so links to the domain root fail the check.
                self.targets.add(
                    unquote(urljoin("/project/reports/downloads.html", href))
                )


def verify_site(root, notebooks):
    site = root / "_site"
    links = Links()
    links.feed((site / "reports/downloads.html").read_text(encoding="utf-8"))
    for notebook in notebooks:
        report = site / "notebooks" / f"{notebook.stem}.html"
        require(report.stat().st_size, f"Empty HTML report: {report}")
        for suffix in FORMATS.values():
            path = Path("downloads") / (notebook.stem + suffix)
            require(
                "/project/" + path.as_posix() in links.targets, f"Missing link: {path}"
            )
            require(
                filecmp.cmp(root / path, site / path, shallow=False),
                f"Published file differs from export: {path}",
            )


def build(root):
    notebooks = sorted((root / "notebooks").glob("*.ipynb"))
    require(notebooks, "No notebooks found in notebooks/")
    (root / "downloads").mkdir()
    # Quarto copies project resources into each export directory. Remove those
    # intermediate copies before the website discovers resources recursively.
    with tempfile.TemporaryDirectory(dir=root, prefix="_exports-") as exports:
        for notebook in notebooks:
            render_notebook(root, notebook, Path(exports))
    write_table(root, notebooks)
    render(root)
    verify_site(root, notebooks)
    print(
        f"Verified {len(notebooks)} reports and {len(notebooks) * len(FORMATS)} downloads."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "_site")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new --output directory to avoid mixing builds.")
    # Ignore previous render results and leave the checkout and saved notebooks unchanged.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        for folder in ("assets", "notebooks", "reports", "_quarto-profiles"):
            shutil.copytree(
                ROOT / folder,
                root / folder,
                ignore=shutil.ignore_patterns(
                    ".ipynb_checkpoints", "*_files", "*.quarto_ipynb"
                ),
            )
        for file in [
            ROOT / "_quarto.yml",
            ROOT / "_downloads-list.md",
            *ROOT.glob("*.qmd"),
            *ROOT.glob("*.bib"),
        ]:
            shutil.copyfile(file, root / file.name)
        build(root)
        shutil.copytree(root / "_site", args.output)


if __name__ == "__main__":
    main()
