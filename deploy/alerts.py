"""Post alerts: when a failing check alerts, repeats and resolves, and how.

Each check's state is one line in its own file: when it began failing, when it
last alerted (0 for never), and its newest text. A state changes only once its
message is posted, so no alert is lost.
"""

import contextlib
import glob
import os
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path

import lib


class Alerts:
    def __init__(self, folder: Path, now: int):
        self.folder, self.now = folder, now
        self.queued: list[tuple[str, str, str]] = []
        folder.mkdir(parents=True, exist_ok=True)

    @classmethod
    def in_memory(cls, now: int) -> "Alerts":
        """Return the unit's alerts, in its runtime folder, so a full disk can alert."""
        return cls(Path(os.environ["RUNTIME_DIRECTORY"], "alerts"), now)

    def check(self, name: str, failing: bool, hold: int, repeat: int, text: str):
        """Record a check that fails or passes, and queue what it should post.

        A failing check alerts after hold seconds, then every repeat seconds.
        """
        state = self.folder / name
        text = "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)
        since, sent, alerted = self.now, 0, text
        with contextlib.suppress(ValueError):
            first, second, alerted = lib.read(state).split(" ", 2)
            since, sent = min(int(first), self.now), min(int(second), self.now)
        if not failing:
            if sent == 0:
                state.unlink(missing_ok=True)
            else:
                self.queued.append((f"resolved: {alerted} ({name})", "resolved", name))
            return
        lib.write(state, f"{since} {sent} {text}")
        due = since + hold if sent == 0 else sent + repeat
        if self.now >= due:
            self.queued.append((f"{text} ({name})", "sent", name))

    def names(self, prefix: str) -> list[str]:
        """Return each check name that starts with prefix and has a state."""
        return sorted(path.name for path in self.folder.glob(glob.escape(prefix) + "*"))

    def send(self) -> bool:
        """Post up to 20 queued messages as one, then mark them; False when any is unsent.

        The rest stay due, so the next run posts them.
        """
        if not self.queued:
            return True
        lib.log("alert: " + "\n".join(message for message, _, _ in self.queued))
        posting, rest = self.queued[:20], len(self.queued[20:])
        messages = [message for message, _, _ in posting]
        if rest:
            messages.append(f"and {rest} more next run")
        posted = post_alert("\n".join(messages), self.folder / ".outbox")
        if posted:
            for _, action, name in posting:
                self.mark_posted(action, name)
        else:
            lib.log("alert not sent")
        self.queued = []
        return posted and not rest

    def mark_posted(self, action: str, name: str) -> None:
        """Record when a check alerted, or forget a check that resolved."""
        state = self.folder / name
        if not state.exists():
            return
        if action == "resolved":
            state.unlink()
            return
        since, _, text = state.read_text().removesuffix("\n").split(" ", 2)
        lib.write(state, f"{since} {self.now} {text}")


def credential(name: str, env: Mapping[str, str] = os.environ) -> str:
    """Return the text of the systemd credential name, or ""."""
    folder = env.get("CREDENTIALS_DIRECTORY", "/nonexistent")
    return lib.read(Path(folder, name)).strip()


def request_url(name: str, *curl: str, env: Mapping[str, str] = os.environ) -> bool:
    """Request the URL held in the credential name; False without one.

    The URL reaches curl on stdin, so ps never shows it.
    """
    url = credential(name, env)
    if not url:
        return False
    command = ["curl", "--disable", "-fsS", "-m", "20", "-K", "-", *curl]
    quiet = {"stdout": subprocess.DEVNULL, "text": True, "env": env}
    return lib.succeeds(*command, input=f"url = {url}\n", **quiet)


def post_alert(message: str, outbox: Path, env: Mapping[str, str] = os.environ) -> bool:
    """Post the message to the alert URL through the file outbox; False when it fails.

    curl reads a message that starts with @ as a file name, so it goes in a file.
    """
    lib.write(outbox, message)
    try:
        return request_url("alert_url", "--data-binary", f"@{outbox}", env=env)
    finally:
        outbox.unlink()


def post_from_root(role: str, message: str) -> bool:
    """Post the message to the alert URL in /etc/ccs; False when it fails."""
    env = dict(os.environ)
    if role == "backend":
        env = {k: v for k, v in env.items() if not k.lower().endswith("_proxy")}
        # the backend reaches out through Tor, so no service learns its address
        env["ALL_PROXY"] = "socks5h://localhost/run/tor/socks"
    env["CREDENTIALS_DIRECTORY"] = str(lib.ETC)
    with tempfile.TemporaryDirectory() as folder:
        return post_alert(message, Path(folder, "outbox"), env)
