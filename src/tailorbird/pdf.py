"""Word -> PDF conversion (Microsoft Word first, LibreOffice as fallback) and page checks.

Word is sandboxed on macOS: files outside its container trigger a "Grant File Access" dialog, so the
.docx is copied into Word's own container folder before converting. If Word fails, shows a dialog
(the call hangs), or takes longer than WORD_TIMEOUT seconds, the attempt is stopped and LibreOffice
is used instead. Word is force-quit only if Tailorbird started it: if Word was already open, the owner
may have unsaved documents, so it is left alone.
"""

from __future__ import annotations

import logging
import shutil
import sys
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)
logging.getLogger("pypdf").setLevel(logging.ERROR)   # Word PDFs trigger harmless xref warnings

WORD_TIMEOUT = 60
LIBREOFFICE_TIMEOUT = 120
WORD_APP = "Microsoft Word"
WORD_SANDBOX = Path.home() / "Library/Containers/com.microsoft.Word/Data/tmp/tailorbird"
SOFFICE_CANDIDATES = ["/Applications/LibreOffice.app/Contents/MacOS/soffice", "soffice", "libreoffice"]

# Letter page, 11 in = 792 pt. The layout's bottom margin is 400 twips = 20 pt.
PAGE_HEIGHT_PT = 792.0
BOTTOM_MARGIN_PT = 20.0
FULL_PAGE_MAX_GAP_PT = 24.0     # blank space allowed between the last line and the bottom margin (about 2 lines)


class ConversionError(RuntimeError):
    pass


def _can_use_word() -> bool:
    return sys.platform == "darwin" and shutil.which("osascript") is not None


def _word_running() -> bool:
    return subprocess.run(["pgrep", "-x", WORD_APP], capture_output=True).returncode == 0


def _as(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def word_to_pdf(docx: Path, pdf: Path, timeout: int = WORD_TIMEOUT) -> None:
    if not _can_use_word():
        raise ConversionError("Microsoft Word conversion needs macOS")
    WORD_SANDBOX.mkdir(parents=True, exist_ok=True)
    src = WORD_SANDBOX / docx.name
    out = WORD_SANDBOX / pdf.name
    shutil.copyfile(docx, src)
    out.unlink(missing_ok=True)
    was_running = _word_running()
    script = f'''
tell application "{WORD_APP}"
    open file name "{_as(str(src))}"
    set d to document "{_as(src.name)}"
    save as d file name "{_as(str(out))}" file format format PDF
    close d saving no
    {"" if was_running else "quit saving no"}
end tell
'''
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        if not was_running:
            subprocess.run(["pkill", "-x", WORD_APP], capture_output=True)
            raise ConversionError(f"Word took longer than {timeout}s (likely a dialog); Word was force-quit")
        raise ConversionError(f"Word took longer than {timeout}s (likely a dialog); Word was already open, "
                              "so it was left running: close any dialog in Word")
    finally:
        src.unlink(missing_ok=True)
    if r.returncode != 0:
        raise ConversionError(f"Word failed: {(r.stderr or r.stdout).strip()[:300]}")
    for _ in range(20):                 # Word can return a moment before the file is flushed
        if out.exists() and out.stat().st_size > 0:
            break
        time.sleep(0.25)
    if not out.exists():
        raise ConversionError("Word reported success but wrote no PDF")
    shutil.move(str(out), pdf)


def _soffice() -> str | None:
    for c in SOFFICE_CANDIDATES:
        path = c if Path(c).is_absolute() else shutil.which(c)
        if path and Path(path).exists():
            return path
    return None


def libreoffice_to_pdf(docx: Path, pdf: Path, timeout: int = LIBREOFFICE_TIMEOUT) -> None:
    exe = _soffice()
    if not exe:
        raise ConversionError("LibreOffice is not installed")
    try:
        r = subprocess.run([exe, "--headless", "--convert-to", "pdf", "--outdir", str(pdf.parent), str(docx)],
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ConversionError(f"LibreOffice took longer than {timeout}s")
    made = pdf.parent / (docx.stem + ".pdf")
    if r.returncode != 0 or not made.exists():
        raise ConversionError(f"LibreOffice failed: {(r.stderr or r.stdout).strip()[:300]}")
    if made != pdf:
        shutil.move(str(made), pdf)


def to_pdf(docx: Path, pdf: Path) -> str:
    """Convert and return the converter used ("word" or "libreoffice"). Raises ConversionError if both fail."""
    try:
        word_to_pdf(docx, pdf)
        return "word"
    except ConversionError as e:
        log.warning("%s; falling back to LibreOffice", e)
        word_error = str(e)
    try:
        libreoffice_to_pdf(docx, pdf)
        return "libreoffice"
    except ConversionError as e:
        raise ConversionError(f"{word_error}. Fallback also failed: {e}")


@dataclass
class PageCheck:
    pages: int
    bottom_gap_pt: float          # blank space between the last line of text and the bottom margin

    @property
    def one_page(self) -> bool:
        return self.pages == 1

    @property
    def full_page(self) -> bool:
        return self.one_page and self.bottom_gap_pt <= FULL_PAGE_MAX_GAP_PT


def check_pages(pdf: Path) -> PageCheck:
    from pypdf import PdfReader

    reader = PdfReader(str(pdf))
    page = reader.pages[-1]
    ys: list[float] = []

    def visit(text, cm, tm, font_dict, font_size):
        if text.strip():
            ys.append(tm[5] * cm[3] + cm[5])

    page.extract_text(visitor_text=visit)
    lowest = min(ys) if ys else PAGE_HEIGHT_PT
    # baseline -> bottom of the descenders is about 3 pt at 10 pt type
    return PageCheck(pages=len(reader.pages), bottom_gap_pt=round(max(0.0, lowest - 3 - BOTTOM_MARGIN_PT), 1))
