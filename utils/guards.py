"""Limits on what a test definition may reach on the executor's own machine."""
from pathlib import Path
from urllib.parse import urlsplit


def require_web_url(url: str) -> str:
    """Reject file://, view-source: and similar URLs, which would expose server files."""
    if url != "about:blank" and urlsplit(str(url).strip()).scheme.lower() not in {"http", "https"}:
        raise ValueError("Only http:// and https:// URLs can be opened")
    return url


def resolve_upload(file_path, upload_root: str | None) -> str:
    """Keep uploads inside upload_root. None means unrestricted (single-tenant mode)."""
    if upload_root is None:
        return file_path
    root = Path(upload_root).resolve()
    path = (root / str(file_path)).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("Upload file was not found in this organization's upload folder")
    return str(path)
