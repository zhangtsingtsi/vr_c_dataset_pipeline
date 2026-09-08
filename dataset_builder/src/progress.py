"""Dependency-free progress output for terminals and redirected server logs."""
import sys
import time


def duration(seconds):
    if seconds is None:
        return "--:--:--"
    seconds = max(0, int(seconds))
    return "{:02d}:{:02d}:{:02d}".format(seconds // 3600, seconds // 60 % 60, seconds % 60)


class Progress:
    def __init__(self, label, total, unit="items", enabled=True, stream=None, clock=None):
        self.label, self.total, self.unit = label, total, unit
        self.enabled = enabled
        self.stream = stream if stream is not None else sys.stderr
        self.clock = clock or time.monotonic
        self.terminal = self.stream.isatty()
        self.started = self.clock()
        self.last = self.started
        self.done = 0
        self.detail = ""
        self.render(force=True)

    def update(self, amount):
        self.done += amount
        self.render()

    def render(self, force=False, status=""):
        if not self.enabled:
            return
        now = self.clock()
        if not force and now - self.last < (1 if self.terminal else 30):
            return
        self.last = now
        elapsed = now - self.started
        speed = self.done / elapsed if elapsed > 0 else 0
        remaining = max(0, self.total - self.done) / speed if speed else None
        ratio = min(1, self.done / self.total) if self.total else 0
        bar = "#" * int(ratio * 20) + "-" * (20 - int(ratio * 20))
        line = "{} [{}] {:5.1%} {}/{} {} | {:.1f} {}/s | elapsed {} | ETA {} {} {}".format(
            self.label, bar, ratio, self.done, self.total, self.unit, speed, self.unit,
            duration(elapsed), duration(remaining), self.detail, status)
        self.stream.write(("\r\033[K" if self.terminal else "") + line + ("" if self.terminal else "\n"))
        self.stream.flush()

    def close(self, status="done"):
        self.render(force=True, status=status)
        if self.enabled and self.terminal:
            self.stream.write("\n")
            self.stream.flush()

    def iterate(self, iterable):
        try:
            for item in iterable:
                yield item
                self.update(1)
        except BaseException:
            self.close("interrupted")
            raise
        else:
            self.close()


def stage(message, enabled=True):
    if enabled:
        print("[stage] " + message, file=sys.stderr, flush=True)
