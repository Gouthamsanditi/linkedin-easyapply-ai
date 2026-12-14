#!/bin/bash
# Robust launcher for the LinkedIn Easy Apply bot.
# Kills any stale bot browser processes + clears the profile lock BEFORE running,
# so an orphaned Chrome/chromedriver never SIGKILLs the new one (status -9 crash).
# Use this instead of `python main.py` for manual runs and scheduling.
cd "$(dirname "$0")" || exit 1

# Pin the interpreter. Under launchd there is no shell init, so a pyenv SHIM on PATH
# fails ("cannot change working directory") and a bare python3 may resolve to the
# system one, which lacks selenium/yaml. PYTHON_BIN is set by the LaunchAgent.
PY="${PYTHON_BIN:-}"
if [ -z "$PY" ] || [ ! -x "$PY" ]; then PY="$(command -v python3 || command -v python)"; fi
if [ -z "$PY" ]; then echo "[run_easyapply] no python interpreter found" >&2; exit 3; fi

echo "[run_easyapply] cleaning up stale bot browser processes..."
pkill -f 'chromedriver' 2>/dev/null
pkill -f 'chrome_bot' 2>/dev/null       # only the bot's Chrome (user-data-dir=chrome_bot), not your personal Chrome
sleep 2
rm -f chrome_bot/Singleton* 2>/dev/null # stale profile locks

echo "[run_easyapply] starting main.py ..."
# Tee to a canonical path (plus a timestamped archive) so send_report.py always
# summarises THIS run rather than whatever log happens to be newest.
mkdir -p runs
stamp=$(date +%Y%m%d_%H%M%S)
PYTHONUNBUFFERED=1 "$PY" main.py 2>&1 | tee "runs/latest.log"
code=${PIPESTATUS[0]}
cp "runs/latest.log" "runs/run_$stamp.log" 2>/dev/null

# Turn a silent failure into something you actually notice. Matters most under cron:
# an expired LinkedIn session exits cleanly, so without this a scheduled run can
# no-op for days and look like success.
case "$code" in
  0) msg="" ;;
  2) msg="LinkedIn security check - log in manually once to refresh the session" ;;
  3) msg="Bot crashed - see the run log" ;;
  4) msg="Run finished but submitted 0 applications - check last_run.json" ;;
  5) msg="LinkedIn throttled the account before our own cap did - back off today" ;;
  *) msg="Bot exited with code $code" ;;
esac

if [ -n "$msg" ]; then
  echo "[run_easyapply] ALERT: $msg"
  # macOS desktop notification; needs no credentials, unlike the email report.
  osascript -e "display notification \"$msg\" with title \"LinkedIn bot\"" 2>/dev/null
fi

# Email immediately ONLY when something needs attention. The routine picture comes
# from the once-a-day digest (send_report.py --daily); mailing every run would send
# several a day, since the bot runs repeatedly as rolling-cap capacity frees up.
# No grep guard here: an earlier one tested config.yaml for a non-blank
# gmailAppPassword and matched the quote characters of an EMPTY `""`, reporting the
# mailer as configured when it was not. send_report.py already handles that case by
# printing instead of sending, so let it decide.
if [ "$code" != "0" ] && [ -f send_report.py ]; then
  "$PY" send_report.py || echo "[run_easyapply] report failed (non-fatal)"
fi

exit $code
