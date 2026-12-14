#!/usr/bin/env python3
"""Scheduled entrypoint for the LinkedIn Easy Apply bot.

Does what run_easyapply.sh does — clear stale browser processes, run main.py, tee
the log, alert on a bad exit — but in Python, and driven entirely off __file__
rather than the working directory.

Why not just call the shell script from launchd: macOS TCC refuses /bin/bash
permission to execute a script living under ~/Desktop, so the agent died with
exit 126 "Operation not permitted" before running anything. It also cannot
getcwd() into that directory, so anything relying on the working directory is
unreliable there. The Python interpreter already holds the needed access.

Interactive use is unchanged: ./run_easyapply.sh still works.
"""
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS = os.path.join(HERE, "runs")
PY = os.environ.get("PYTHON_BIN") or sys.executable

EXIT_NO_NETWORK = 6
EXIT_TIMED_OUT = 8

# Slots are four hours apart, so a run must finish well inside that. launchd will
# not start a second instance while one is still running, which means a hung run
# does not just lose its own slot — it blocks every later one until someone
# notices. One did, for two days, and produced no alert because it never exited.
# A healthy run finishes in 30-55 minutes, so 75 leaves ample headroom while
# halving what a hang costs. A hung run used to burn the full two hours before
# the watchdog stepped in.
MAX_RUNTIME_SECONDS = 75 * 60

EXIT_MESSAGES = {
    2: "LinkedIn security check - log in manually once to refresh the session",
    3: "Bot crashed - see the run log",
    4: "Run finished but submitted 0 applications - check last_run.json",
    5: "LinkedIn throttled the account before our own cap did - back off today",
    6: "Offline - run skipped",
    7: "Browser window closed mid-run - nothing was applied to",
    8: "Run exceeded its time limit and was stopped - it was blocking later slots",
}


def kill_stale():
    """Drop orphaned chromedriver/Chrome from a previous run, plus the profile lock.

    An orphan can SIGKILL the new browser mid-run, so this must happen before launch.
    Only the bot's own Chrome is matched (user-data-dir=chrome_bot), never a personal one.
    """
    for pattern in ("chromedriver", "chrome_bot"):
        try:
            subprocess.run(["pkill", "-f", pattern], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
    time.sleep(2)
    profile = os.path.join(HERE, "chrome_bot")
    try:
        for name in os.listdir(profile):
            if name.startswith("Singleton"):
                os.remove(os.path.join(profile, name))
    except Exception:
        pass


def notify(message):
    """Desktop notification. Needs no credentials, unlike the email report."""
    try:
        subprocess.run(
            ["osascript", "-e",
             f'display notification "{message}" with title "LinkedIn bot"'],
            check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    except Exception:
        pass


def main():
    os.makedirs(RUNS, exist_ok=True)

    # launchd runs a missed job the instant the Mac wakes, often before Wi-Fi is
    # back. Without this the run dies inside ChromeDriverManager and is reported as
    # a crash, when nothing is actually broken.
    sys.path.insert(0, HERE)
    try:
        from netwait import wait_for_network
        if not wait_for_network(timeout=300):
            print("[run_daily] offline — skipping this slot, the next one will pick it up")
            return EXIT_NO_NETWORK
    except ImportError:
        pass

    latest = os.path.join(RUNS, "latest.log")
    stamped = os.path.join(RUNS, f"run_{datetime.now():%Y%m%d_%H%M%S}.log")

    kill_stale()

    env = dict(os.environ, PYTHONUNBUFFERED="1")

    # Hold the machine awake for the duration. This laptop is set to sleep after one
    # minute idle and had slept and woken 259 times in five days; with nobody at the
    # keyboard it sleeps mid-run, which suspends the Chrome session and the next
    # webdriver call fails with "invalid session id". That cost two runs in four
    # days, and is also why slots kept firing late — the 18:00 job running at 19:00
    # is launchd catching up after a wake.
    #   -i  prevent idle sleep       -m  keep the disk awake
    # The display is left alone, so nothing lights up overnight.
    cmd = [PY, os.path.join(HERE, "main.py")]
    if shutil.which("caffeinate"):
        cmd = ["caffeinate", "-i", "-m"] + cmd
    else:
        print("[run_daily] caffeinate not found; the Mac may sleep mid-run")

    with open(latest, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            cmd, cwd=HERE, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, bufsize=1)
        deadline = time.time() + MAX_RUNTIME_SECONDS
        timed_out = threading.Event()

        def guard():
            """Stop the run if it outlives its slot, so the next one can start."""
            while not timed_out.wait(15):
                if proc.poll() is not None:
                    return
                if time.time() > deadline:
                    msg = (f"[run_daily] exceeded {MAX_RUNTIME_SECONDS // 60} min — "
                           f"terminating so it cannot block the next slot")
                    print(msg)
                    log.write(msg + "\n")
                    log.flush()
                    timed_out.set()
                    proc.terminate()
                    try:
                        proc.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    return

        watcher = threading.Thread(target=guard, daemon=True)
        watcher.start()

        try:
            for line in proc.stdout:
                log.write(line)
                log.flush()
                sys.stdout.write(line)
        except KeyboardInterrupt:
            proc.send_signal(signal.SIGINT)
        code = proc.wait()
        timed_out.set()          # release the guard whichever way we got here
        watcher.join(timeout=5)
        if code != 0 and time.time() > deadline:
            code = EXIT_TIMED_OUT

    try:
        shutil.copyfile(latest, stamped)
    except Exception:
        pass

    if code != 0:
        message = EXIT_MESSAGES.get(code, f"Bot exited with code {code}")
        print(f"[run_daily] ALERT: {message}")
        notify(message)
        # Mail immediately only when something needs attention; the routine picture
        # comes from the once-a-day digest.
        try:
            subprocess.run([PY, os.path.join(HERE, "send_report.py")],
                           cwd=HERE, check=False, timeout=120)
        except Exception as e:
            print(f"[run_daily] report failed (non-fatal): {type(e).__name__}: {e}")

    return code


if __name__ == "__main__":
    sys.exit(main())
