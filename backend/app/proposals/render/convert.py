"""PPTX -> PDF with headless LibreOffice, and PDF -> preview PNGs with pymupdf.

Each conversion runs in its own temporary directory with its own LibreOffice user profile (no
shared state between jobs, safe for concurrent workers), with a hard timeout that kills the whole
process group. Previews are rendered from the same PDF bytes that are stored and sent.
"""

import asyncio
import os
import shutil
import signal
import tempfile
from pathlib import Path

import pymupdf

PREVIEW_DPI = 96  # 960 x 540 pt slide -> 1280 x 720 px
MAX_PDF_BYTES = 50 * 1024 * 1024


class ConversionError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def soffice_path(binary: str = "soffice") -> str | None:
    return shutil.which(binary)


async def pptx_to_pdf(pptx: bytes, *, time_limit: float, binary: str = "soffice") -> bytes:
    exe = soffice_path(binary)
    if exe is None:
        raise ConversionError("renderer_unavailable", "LibreOffice is not installed here")
    with tempfile.TemporaryDirectory(prefix="render-") as tmp:
        work = Path(tmp)
        source = work / "in" / "proposal.pptx"
        outdir = work / "out"
        profile = work / "profile"
        source.parent.mkdir()
        outdir.mkdir()
        source.write_bytes(pptx)
        proc = await asyncio.create_subprocess_exec(
            exe,
            f"-env:UserInstallation={profile.as_uri()}",
            "--headless",
            "--norestore",
            "--nolockcheck",
            "--nodefault",
            "--convert-to",
            "pdf:impress_pdf_Export",
            "--outdir",
            str(outdir),
            str(source),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=tmp,
            env={"HOME": tmp, "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8"},
            start_new_session=True,  # own process group, killed as a whole on timeout
        )
        try:
            code = await asyncio.wait_for(proc.wait(), time_limit)
        except TimeoutError:
            os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
            raise ConversionError("renderer_timeout", "PDF conversion timed out") from None
        result = outdir / "proposal.pdf"
        if code != 0 or not result.is_file():
            raise ConversionError("pdf_conversion_failed", "PDF conversion failed")
        if result.stat().st_size > MAX_PDF_BYTES:
            raise ConversionError("pdf_too_large", "The rendered PDF is too large")
        return result.read_bytes()


def pdf_previews(pdf: bytes, dpi: int = PREVIEW_DPI) -> list[bytes]:
    """One PNG per page, rendered from the exact PDF bytes."""
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
        return [page.get_pixmap(dpi=dpi, alpha=False).tobytes("png") for page in doc]
