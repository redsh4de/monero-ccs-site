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
        self.messages: list[str] = []
        self.marks: list[tuple[str, str]] = []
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
                self.queue(f"resolved: {alerted} ({name})", "resolved", name)
            return
        lib.write(state, f"{since} {sent} {text}")
        due = since + hold if sent == 0 else sent + repeat
        if self.now >= due:
            self.queue(f"{text} ({name})", "sent", name)

    def names(self, prefix: str) -> list[str]:
        """Return each check name that starts with prefix and has a state."""
        return sorted(path.name for path in self.folder.glob(glob.escape(prefix) + "*"))

    def queue(self, message: str, action: str, name: str) -> None:
        self.messages.append(message)
        self.marks.append((action, name))

    def send(self) -> bool:
        """Post the queued messages as one, then mark them; False when the post fails."""
        if not self.messages:
            return True
        messages = "\n".join(self.messages)
        lib.log(f"alert: {messages}")
        # ntfy shows a message of up to 4,096 bytes inline, so a post names at most 20
        shown = self.messages[:20]
        if len(self.messages) > 20:
            shown.append(f"and {len(self.messages) - 20} more, in the journal")
        posted = lib.post_alert("\n".join(shown), self.folder / ".outbox")
        if posted:
            for action, name in self.marks:
                self.mark_posted(action, name)
        else:
            lib.log("alert not sent")
        self.messages, self.marks = [], []
        return posted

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
