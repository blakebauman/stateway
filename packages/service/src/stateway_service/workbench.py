"""The workbench's static files, served under ``/workbench`` (ADR-0011).

The files are a built single-page application. They hold no secrets and nothing about the
deployment, so they are served without a caller identity; every API call the page makes is
verified like any other. The page is sent with a content security policy that allows scripts
from this origin and the page's own inline bootstrap scripts, by hash, and nothing else.
"""

from __future__ import annotations

import base64
import hashlib
import mimetypes
import re
from pathlib import Path

from starlette.responses import FileResponse, Response

__all__ = ["PACKAGED_ASSETS", "WORKBENCH_PATH", "Workbench", "WorkbenchError"]

WORKBENCH_PATH = "/workbench"
PACKAGED_ASSETS = Path(__file__).parent / "workbench_assets"
"""Where a built wheel carries the workbench. Absent from a source checkout."""

_INLINE_SCRIPT = re.compile(rb"<script(?![^>]*\ssrc=)[^>]*>(.*?)</script>", re.DOTALL)
_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
    "x-frame-options": "DENY",
    "cross-origin-opener-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=()",
}


class WorkbenchError(ValueError):
    """The workbench's files are missing or unusable."""


def _policy(page: bytes) -> str:
    hashes = " ".join(
        "'sha256-" + base64.b64encode(hashlib.sha256(script).digest()).decode() + "'"
        for script in dict.fromkeys(_INLINE_SCRIPT.findall(page))
        if script.strip()
    )
    return "; ".join(
        [
            "default-src 'self'",
            f"script-src 'self' {hashes}".rstrip(),
            # Components set inline styles, and the code highlighter colours with them.
            "style-src 'self' 'unsafe-inline'",
            "font-src 'self'",
            "img-src 'self' data:",
            "connect-src 'self'",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]
    )


class Workbench:
    """Serves one built workbench directory. The page is read once, at startup."""

    def __init__(self, directory: Path) -> None:
        self._root = directory.resolve()
        index = self._root / "index.html"
        try:
            self._page = index.read_bytes()
        except OSError as error:
            raise WorkbenchError(
                f"No workbench at {directory}: build it with `make web-check`, or set "
                "[workbench] assets to a built directory"
            ) from error
        self._policy = _policy(self._page)

    @property
    def content_security_policy(self) -> str:
        return self._policy

    def response(self, path: str) -> Response:
        """The file at ``path`` under the workbench, or the page for one of its routes."""
        parts = [part for part in path.split("/") if part]
        if any(part in {".", ".."} or "\\" in part or "\x00" in part for part in parts):
            return Response(status_code=404, headers=_HEADERS)
        target = self._root.joinpath(*parts).resolve() if parts else self._root
        if parts and target.is_relative_to(self._root) and target.is_file():
            hashed = parts[0] == "assets"
            return FileResponse(
                target,
                media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream",
                headers={
                    **_HEADERS,
                    # Build output under assets/ is named by its content hash.
                    "cache-control": "public, max-age=31536000, immutable"
                    if hashed
                    else "no-cache",
                },
            )
        if parts and "." in parts[-1]:
            return Response(status_code=404, headers=_HEADERS)
        return Response(
            self._page,
            media_type="text/html; charset=utf-8",
            headers={
                **_HEADERS,
                "content-security-policy": self._policy,
                "cache-control": "no-store",
            },
        )
