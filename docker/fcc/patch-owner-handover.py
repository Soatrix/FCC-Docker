"""Container-only compatibility patch for FCC's single-owner handover.

Never remove or bypass the upstream advisory lock. A brief overlap can happen
during replacement; wait for the owner to exit, then fail closed if it does not.
Distinguish configuration ownership from a real socket bind conflict.
"""
import sysconfig
from pathlib import Path

commands = Path(sysconfig.get_path("purelib")) / "free_claude_code/cli/commands.py"
source = commands.read_text()
before = """                if not owner_lock.acquire():
                    if existing_server and existing_server(load_server_settings()):
                        return
                    raise OSError(
                        errno.EADDRINUSE,
                        "Another FCC server already owns this configuration.",
                    )"""
after = """                acquired = owner_lock.acquire()
                if not acquired and existing_server is None:
                    logger.info("Waiting up to 60 seconds for the previous FCC configuration owner to exit.")
                    acquired = owner_lock.acquire(wait=True, timeout=60.0)
                if not acquired:
                    if existing_server and existing_server(load_server_settings()):
                        return
                    raise OSError(
                        errno.EBUSY,
                        "Another FCC server still owns this configuration; stop the old instance before starting FCC.",
                    )"""
if source.count(before) != 1:
    raise SystemExit("FCC upstream ownership lifecycle changed; review the container patch before building")
updated = source.replace(before, after)
compile(updated, str(commands), "exec")
commands.write_text(updated)
