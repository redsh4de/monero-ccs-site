"""The alert rule: when a failing check alerts, repeats, and resolves.

Each check's state is one line in its own file: when it began failing, when it
last alerted (0 for never), and its newest text. A state changes only once its
message is posted, so no alert is lost.
"""

import contextlib
import glob
import os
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
        # one line each, so a name from a merge request cannot forge another alert
        text = "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)
        since, sent, alerted = self.now, 0, text
        # a missing or damaged state counts as none
        with contextlib.suppress(ValueError):
            first, second, alerted = lib.read(state).split(" ", 2)
            # a clock that jumped back must not push the alert past its hold or repeat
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
        # ntfy shows a message of up to 4,096 bytes inline
        posting, rest = self.queued[:20], len(self.queued[20:])
        messages = [message for message, _, _ in posting]
        if rest:
            messages.append(f"and {rest} more next run")
        posted = lib.post_alert("\n".join(messages), self.folder / ".outbox")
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
