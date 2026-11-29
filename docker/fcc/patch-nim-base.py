"""Fail-closed build patch for FCC's hard-coded NIM base URL.

Preserves the built-in provider ID, request policies and model discovery.
Delete this patch once upstream supports a native equivalent.
"""
import sysconfig
from pathlib import Path

catalog = Path(sysconfig.get_path("purelib")) / "free_claude_code/config/provider_catalog.py"
original = catalog.read_text()
needle = 'NVIDIA_NIM_DEFAULT_BASE = "https://integrate.api.nvidia.com/v1"'
replacement = '''def _fcc_nim_base_url() -> str:
    import os
    from urllib.parse import urlsplit

    value = os.environ.get("FCC_NVIDIA_NIM_BASE_URL", "").strip().rstrip("/")
    if not value:
        return "https://integrate.api.nvidia.com/v1"
    parsed = urlsplit(value)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.path != "/v1" or parsed.query or parsed.fragment):
        raise ValueError("FCC_NVIDIA_NIM_BASE_URL must be an HTTP(S) origin ending in /v1")
    if os.environ.get("NVIDIA_NIM_PROXY", "").strip():
        raise ValueError("Unset NVIDIA_NIM_PROXY when using FCC_NVIDIA_NIM_BASE_URL")
    return value


NVIDIA_NIM_DEFAULT_BASE = _fcc_nim_base_url()'''
if original.count(needle) != 1:
    raise SystemExit("FCC upstream NVIDIA base URL changed; review compatibility patch before building")
updated = original.replace(needle, replacement)
compile(updated, str(catalog), "exec")
catalog.write_text(updated)
