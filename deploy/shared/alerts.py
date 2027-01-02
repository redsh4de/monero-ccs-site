"""Post alerts: when a failing check alerts, repeats and resolves, and how.

Each check's state is one line in its own file: when it began failing, when it
last alerted (0 for never), and its newest text. A state changes only once its
message is posted, so no alert is lost.
"""

import contextlib
import glob
import os
import subprocess
from pathlib import Path

from shared import config, lib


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

    def check_restart(self, machine: str) -> None:
        """Alert when a security fix has waited a week for a restart."""
        waits = Path("/run/reboot-required").exists()
        text = f"ccs: a security fix waits for a restart of the {machine}"
        self.check("restart", waits, hold=7 * 86400, repeat=86400, text=text)

    def names(self, prefix: str) -> list[str]:
        """Return each check name that starts with prefix and has a state."""
        return sorted(path.name for path in self.folder.glob(glob.escape(prefix) + "*"))

    def send(self) -> bool:
        """Post up to 20 queued messages as one, then mark them; False when any is unsent.

        The rest stay due, so the next run posts them.
        """
        if not self.queued:
            return True
        # many pages can fail at once, and must not hold up the rest
        self.queued.sort(key=lambda queued: queued[2].startswith("page-"))
        lib.log("alert: " + "\n".join(message for message, _, _ in self.queued))
        posting, rest = self.queued[:20], len(self.queued[20:])
        messages = [message for message, _, _ in posting]
        if rest:
            messages.append(f"and {rest} more next run")
        posted = post_alert("\n".join(messages))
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
        if action == "resolved":
            state.unlink()
            return
        since, _, text = state.read_text().removesuffix("\n").split(" ", 2)
        lib.write(state, f"{since} {self.now} {text}")


def credential(name: str) -> str:
    """Return the text of the systemd credential name, or ""."""
    folder = os.environ.get("CREDENTIALS_DIRECTORY", "/nonexistent")
    return lib.read(Path(folder, name)).strip()


def request_url(name: str, *curl: str) -> bool:
    """Request the URL held in the credential name; False without one.

    The URL reaches curl on stdin, so ps never shows it.
    """
    url = credential(name)
    if not url:
        return False
    command = ["curl", "--disable", "-fsS", "-m", "20", "-K", "-", *curl]
    quiet = {"stdout": subprocess.DEVNULL, "text": True}
    return lib.succeeds(*command, input=f"url = {url}\n", **quiet)


def post_alert(message: str) -> bool:
    """Post the message to the alert URL; False when it fails."""
    # --data would read a message that starts with @ as a file name
    return request_url("alert_url", "--data-raw", message)


def post_from_root(role: str, message: str) -> bool:
    """Post the message to the alert URL in /etc/ccs; False when it fails.

    The backend reaches out through Tor, so no service learns its address.
    """
    os.environ["CREDENTIALS_DIRECTORY"] = str(config.ETC)
    if role == "backend":
        for name in [name for name in os.environ if name.lower().endswith("_proxy")]:
            del os.environ[name]
        os.environ["ALL_PROXY"] = "socks5h://localhost/run/tor/socks"
    return post_alert(message)
