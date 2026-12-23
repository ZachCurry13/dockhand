"""Show a TrueNAS job's progress on one line while it runs, instead of a silent wait."""
import os
import re
import select
import shutil
import subprocess
import sys
import threading
import time

KEEP = 65536  # characters of output kept for the result and error message
CODES = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")  # midclt's own bar moves the cursor up; here that erases earlier lines


def show(text, out=sys.stdout):
    width = max(20, shutil.get_terminal_size().columns - 1)
    out.write("\r" + text[:width].ljust(width))
    out.flush()


def run_job(cmd, timeout, out=sys.stdout, tick=20):
    """Run `midclt call -j ...`, showing each progress line as it comes. When TrueNAS says nothing for `tick`
    seconds, the last line is shown again with the time spent, so a slow job doesn't look frozen.
    Returns what subprocess.run would."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    timer = threading.Timer(timeout, p.kill)
    timer.start()
    start, seen, buf, last = time.monotonic(), "", "", ""
    try:
        while True:
            if not select.select([p.stdout], [], [], tick)[0]:
                waited = int(time.monotonic() - start)
                show(f"{last or 'Working'} ({waited // 60} min {waited % 60} s; TrueNAS is still on it)", out)
                continue
            data = os.read(p.stdout.fileno(), 4096)
            if not data:
                break
            text = data.decode("utf-8", "replace")
            seen = (seen + text)[-KEEP:]
            *parts, buf = re.split(r"[\r\n]", buf + text)  # progress bars redraw with \r
            for part in (CODES.sub("", s).strip() for s in parts):
                if part.startswith("Total Progress:"):  # the bar itself isn't drawn here; its percent joins the status
                    percent = re.search(r"[\d.]+%", part)
                    show(f"{last} {percent.group(0)}" if percent and last else last, out)
                elif part and not part.startswith(("{", "[", "null")):
                    last = part
                    show(part, out)
        p.wait()
    finally:
        timer.cancel()
        show("", out)
        out.write("\r")
    if p.returncode and time.monotonic() - start >= timeout:
        raise subprocess.TimeoutExpired(cmd, timeout)
    return subprocess.CompletedProcess(cmd, p.returncode, seen, "" if not p.returncode else seen)
