#!/usr/bin/env python3
"""Email a daily summary of a LinkedIn Easy Apply run.

Reads last_run.json (written by main.py — authoritative for outcome and counts),
output.csv (what was actually applied to) and the run log (why jobs were skipped),
then emails the summary via Gmail SMTP. run_easyapply.sh invokes it automatically
when gmailAppPassword is set.

Setup: in config.yaml set gmailAddress + gmailAppPassword (a Gmail *app password*,
NOT your login password: Google Account -> Security -> App passwords) and reportEmail.

Test without sending:  python send_report.py --print
"""
import os
import re
import csv
import sys
import json
import glob
import smtplib
import yaml
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

STATUS_FILE = "last_run.json"
HISTORY_FILE = "output.csv"
FAILED_FILE = "failed.csv"
LOG_PATTERNS = ("runs/latest.log", "easyapply_*.log", "dryrun_*.log", "run_*.log")

# outcome -> (headline, needs_attention)
OUTCOMES = {
    "ok":                 ("Run completed", False),
    "daily":              ("Daily summary", False),
    "cap_reached":        ("Daily cap reached", False),
    "run_quota":          ("Run quota done", False),
    "no_applications":    ("Submitted nothing — needs a look", True),
    "linkedin_throttled": ("LinkedIn throttled the account", True),
    "browser_gone":       ("Browser window closed mid-run", True),
    "security_check":     ("Blocked: LinkedIn security check", True),
    "login_failed":       ("Blocked: could not sign in to LinkedIn", True),
    "crash":              ("Crashed", True),
    "interrupted":        ("Interrupted", False),
    "unknown":            ("Unknown outcome", True),
}


def load_config(path="config.yaml"):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def newest_log():
    logs = [p for pat in LOG_PATTERNS for p in glob.glob(pat) if os.path.isfile(p)]
    return max(logs, key=os.path.getmtime) if logs else None


def load_status():
    try:
        with open(STATUS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _count(pattern, text):
    return len(re.findall(pattern, text, re.I | re.M))


def _rows(path):
    if not os.path.exists(path):
        return []
    try:
        with open(path, newline="", encoding="utf-8", errors="ignore") as f:
            return [r for r in csv.reader(f) if len(r) >= 6]
    except Exception:
        return []


def _parse_ts(value):
    try:
        return datetime.fromisoformat((value or "").strip())
    except (TypeError, ValueError):
        return None


def cap_state(cfg):
    """Rolling-window cap usage, and when the next slot frees.

    Mirrors the bot's own accounting: only status 'applied' inside a trailing 24h.
    """
    limit = int(cfg.get("dailyApplicationLimit", 0) or 0)
    now = datetime.now()
    stamps = sorted(
        ts for r in _rows(HISTORY_FILE)
        if len(r) >= 7 and r[6] == "applied"
        for ts in [_parse_ts(r[5])]
        if ts and (now - ts) < timedelta(days=1)
    )
    used = len(stamps)
    frees_in = None
    if limit and used >= limit and stamps:
        frees_in = max(0, int(((stamps[0] + timedelta(days=1)) - now).total_seconds() // 60))
    return {"limit": limit, "used": used, "free": max(0, limit - used) if limit else None,
            "frees_in_min": frees_in}


def applications_since(started, dry_run=False):
    """Rows applied during this run, newest last.

    A live run must never list dry-run rows: those were filled but never submitted,
    and mixing them in overstates what actually went out.
    """
    wanted = "dry_run" if dry_run else "applied"
    start = _parse_ts(started)
    out = []
    for r in _rows(HISTORY_FILE):
        if len(r) < 7 or r[6] != wanted:
            continue
        ts = _parse_ts(r[5])
        if ts and (start is None or ts >= start):
            out.append({"company": r[0], "title": r[1], "link": r[2],
                        "location": r[3], "status": r[6]})
    return out


def failures_since(started):
    start = _parse_ts(started)
    out = []
    for r in _rows(FAILED_FILE):
        ts = _parse_ts(r[5])
        if ts and (start is None or ts >= start):
            out.append({"company": r[0], "title": r[1], "link": r[2]})
    return out


def parse_log(log_path):
    """Why jobs did not become applications. Purely supplementary."""
    if not log_path or not os.path.exists(log_path):
        return {}
    text = open(log_path, encoding="utf-8", errors="ignore").read()
    return {
        "geo_blocked": _count(r"excludes your market", text),
        "company_capped": _count(r"role\(s\) there in the last 24h", text),
        "ai_skipped": _count(r"not aligned with candidate profile", text),
        "blacklisted": _count(r"title contains a blacklisted word", text),
        "seen": _count(r"already applied / seen", text),
        "resume_uploaded": _count(r"Uploaded resume", text),
        "resume_failed": _count(r"Failed to upload|no resume uploaded", text),
        "placeholder_saves": _count(r"Placeholder still selected", text),
        "unprepared": _count(r"Updated unprepared_questions", text),
    }


def daily_window(hours=24):
    """Aggregate across every run in the trailing window.

    The bot runs several times a day (capacity frees gradually under the rolling
    cap), so a per-run email would arrive several times daily. The digest reports
    the day instead.
    """
    cutoff = datetime.now() - timedelta(hours=hours)
    apps, fails = [], []
    for r in _rows(HISTORY_FILE):
        ts = _parse_ts(r[5])
        if ts and ts >= cutoff and len(r) >= 7 and r[6] == "applied":
            apps.append({"company": r[0], "title": r[1], "link": r[2],
                         "location": r[3], "status": r[6]})
    for r in _rows(FAILED_FILE):
        ts = _parse_ts(r[5])
        if ts and ts >= cutoff:
            fails.append({"company": r[0], "title": r[1], "link": r[2]})
    logs = [p for p in glob.glob("runs/run_*.log")
            if os.path.isfile(p) and datetime.fromtimestamp(os.path.getmtime(p)) >= cutoff]
    agg = {}
    for p in logs:
        for k, v in parse_log(p).items():
            agg[k] = agg.get(k, 0) + v
    return apps, fails, agg, len(logs)


def build_email(status, cap, apps, fails, log_stats, log_path, inbox=None):
    outcome = status.get("outcome", "unknown")
    headline, attention = OUTCOMES.get(outcome, OUTCOMES["unknown"])
    applied = status.get("applied", len(apps))
    dry = status.get("dry_run")

    warn = []
    if attention:
        warn.append(f"{headline} — {status.get('message') or 'see the log'}")
    if log_stats.get("resume_failed"):
        warn.append(f"{log_stats['resume_failed']} résumé-upload failure(s)")
    if fails:
        warn.append(f"{len(fails)} application(s) failed on the form")
    if dry:
        warn.append("DRY RUN — nothing was actually submitted")
    if inbox and inbox.get("error"):
        warn.append(f"Inbox not scanned: {inbox['error']}")
    if inbox and inbox.get("unclassified"):
        warn.append(f"{len(inbox['unclassified'])} email(s) could not be classified "
                    f"— listed below, check them by hand")

    cap_line = (f"{cap['used']}/{cap['limit']} used in the rolling 24h"
                if cap["limit"] else f"{cap['used']} submitted (no cap set)")
    if cap.get("frees_in_min") is not None:
        h, m = divmod(cap["frees_in_min"], 60)
        cap_line += f" — next slot frees in {h}h {m:02d}m"
    elif cap.get("free"):
        cap_line += f" — {cap['free']} slot(s) still free"

    n_reply = len(inbox.get("actionable", [])) if inbox else 0
    if n_reply:
        subject = (f"LinkedIn bot — {n_reply} recruiter repl"
                   f"{'y' if n_reply == 1 else 'ies'}, {applied} applied")
    else:
        subject = f"LinkedIn bot — {headline}: {applied} applied"
    if dry:
        subject = "[DRY RUN] " + subject

    skipped_bits = [
        (log_stats.get("geo_blocked"), "location out of reach"),
        (log_stats.get("ai_skipped"), "AI judged a poor fit"),
        (log_stats.get("blacklisted"), "blacklisted title"),
        (log_stats.get("company_capped"), "per-employer cap"),
        (log_stats.get("seen"), "already applied"),
    ]
    skipped_rows = "".join(
        f"<tr><td>{label}</td><td align='right'><b>{n}</b></td></tr>"
        for n, label in skipped_bits if n)

    # Recruiter replies lead the email: they are the only part that needs a human.
    reply_html = ""
    if inbox and not inbox.get("error"):
        act = inbox.get("actionable", [])
        if act:
            rows = "".join(
                f"<tr><td><b>{m['category'].replace('_', ' ').title()}</b></td>"
                f"<td>{m['date']}</td><td>{m['sender'][:60]}</td>"
                f"<td>{m['subject'][:90]}</td></tr>" for m in act)
            reply_html = (
                '<h3 style="margin-bottom:6px">Needs your attention</h3>'
                '<table cellpadding="7" style="border-collapse:collapse;'
                'border:2px solid #0a7;margin-bottom:18px">'
                '<tr style="background:#e9f7ef"><th align="left">What</th>'
                '<th align="left">When</th><th align="left">From</th>'
                '<th align="left">Subject</th></tr>' + rows + "</table>")
        extras = []
        if inbox.get("rejections"):
            extras.append(f"{len(inbox['rejections'])} rejection(s)")
        if inbox.get("ack_count"):
            extras.append(f"{inbox['ack_count']} application acknowledgement(s)")
        if inbox.get("noise_count"):
            extras.append(f"{inbox['noise_count']} other")
        summary_line = (f"Inbox: scanned {inbox.get('scanned', 0)} message(s) — "
                        + (", ".join(extras) if extras else "nothing else of note"))
        if not act:
            summary_line = "No recruiter replies. " + summary_line
        reply_html += f'<p style="color:#666;margin-top:0">{summary_line}</p>'
        for m in inbox.get("unclassified", []):
            reply_html += (f'<p style="color:#b60">Unclassified: {m["sender"][:50]} — '
                           f'{m["subject"][:80]}</p>')

    app_rows = "".join(
        f"<tr><td>{a['company'] or '—'}</td><td>{a['title'] or '—'}</td>"
        f"<td>{a['location'] or '—'}</td><td><a href='{a['link']}'>open</a></td></tr>"
        for a in apps) or "<tr><td colspan='4'><i>none this run</i></td></tr>"

    fail_rows = "".join(
        f"<tr><td>{f['company'] or '—'}</td><td>{f['title'] or '—'}</td>"
        f"<td><a href='{f['link']}'>open</a></td></tr>" for f in fails)

    html = f"""<html><body style="font-family:system-ui,-apple-system,sans-serif;color:#222">
  <h2 style="margin-bottom:4px">{headline}</h2>
  <p style="margin-top:0;color:#666">{status.get('started','?')} &rarr; {status.get('finished','?')}</p>

  {('<p style="background:#fdecea;border-left:4px solid #c00;padding:10px;margin:14px 0">'
    + '<br>'.join(warn) + '</p>') if warn
   else '<p style="background:#e9f7ef;border-left:4px solid #0a0;padding:10px;margin:14px 0">'
        'Nothing needs your attention.</p>'}

  {reply_html}

  <table cellpadding="7" style="border-collapse:collapse;border:1px solid #ddd;margin-bottom:18px">
    <tr><td>Applications submitted</td><td align="right"><b>{applied}</b></td></tr>
    <tr><td>Failed on the form</td><td align="right">{len(fails)}</td></tr>
    <tr><td>Capacity</td><td align="right">{cap_line}</td></tr>
    <tr><td>Résumé uploads</td><td align="right">{log_stats.get('resume_uploaded', 0)}</td></tr>
  </table>

  {f'<h3>Why jobs were skipped</h3><table cellpadding="7" style="border-collapse:collapse;border:1px solid #ddd;margin-bottom:18px">{skipped_rows}</table>' if skipped_rows else ''}

  <h3>Applied to</h3>
  <table cellpadding="7" style="border-collapse:collapse;border:1px solid #ddd">
    <tr style="background:#f5f5f5"><th align="left">Company</th><th align="left">Title</th>
        <th align="left">Location</th><th></th></tr>{app_rows}
  </table>

  {f'<h3>Failed</h3><table cellpadding="7" style="border-collapse:collapse;border:1px solid #ddd"><tr style="background:#f5f5f5"><th align="left">Company</th><th align="left">Title</th><th></th></tr>{fail_rows}</table>' if fail_rows else ''}

  <p style="color:#888;font-size:12px;margin-top:22px">Log: {log_path or 'n/a'}
  {f" &middot; {log_stats['unprepared']} question(s) had no configured answer" if log_stats.get('unprepared') else ''}</p>
</body></html>"""

    lines = [headline, f"{status.get('started','?')} -> {status.get('finished','?')}", ""]
    if inbox and not inbox.get("error"):
        act = inbox.get("actionable", [])
        if act:
            lines.append("NEEDS YOUR ATTENTION:")
            for m in act:
                lines.append(f"  [{m['category'].upper()}] {m['date']}  {m['sender'][:50]}")
                lines.append(f"      {m['subject'][:90]}")
            lines.append("")
        else:
            lines.append("No recruiter replies.")
        lines.append(f"Inbox: {inbox.get('scanned', 0)} scanned, "
                     f"{len(inbox.get('rejections', []))} rejection(s), "
                     f"{inbox.get('ack_count', 0)} acknowledgement(s)")
        for m in inbox.get("unclassified", []):
            lines.append(f"  UNCLASSIFIED: {m['sender'][:40]} — {m['subject'][:70]}")
        lines.append("")
    if warn:
        lines += ["ATTENTION:"] + [f"  - {w}" for w in warn] + [""]
    lines += [f"Applied:  {applied}", f"Failed:   {len(fails)}", f"Capacity: {cap_line}", ""]
    skipped_present = [(n, label) for n, label in skipped_bits if n]
    if skipped_present:
        lines.append("Skipped because:")
        lines += [f"  {n:>4}  {label}" for n, label in skipped_present]
        lines.append("")
    lines.append("Applied to:")
    lines += [f"  - {a['company']} — {a['title']} [{a['location'] or '?'}]" for a in apps] or ["  (none)"]
    if fails:
        lines += ["", "Failed:"] + [f"  - {f['company']} — {f['title']}" for f in fails]
    if inbox and inbox.get("rejections"):
        lines += ["", "Rejections:"] + [f"  - {m['date']}  {m['subject'][:70]}"
                                        for m in inbox["rejections"]]
    return subject, "\n".join(lines), html


def send_email(subject, text, html, cfg):
    sender = cfg.get("gmailAddress")
    pw = cfg.get("gmailAppPassword") or os.environ.get("GMAIL_APP_PASSWORD", "")
    recipient = cfg.get("reportEmail") or sender
    if not sender or not pw:
        missing = "gmailAddress" if not sender else "gmailAppPassword"
        print(f"REPORT NOT EMAILED: {missing} is blank in config.yaml.\n"
              f"  Generate one at Google Account -> Security -> App passwords,\n"
              f"  then set gmailAppPassword in config.yaml. Printing the report instead.\n")
        print(subject + "\n\n" + text)
        return False
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, sender, recipient
    msg.attach(MIMEText(text, "plain"))
    msg.attach(MIMEText(html, "html"))
    try:
        # local_hostname is pinned. smtplib otherwise derives the EHLO name from
        # socket.getfqdn(), which raises UnicodeError("label too long") on machines
        # whose hostname has a DNS label over the 63-character IDNA limit — this one
        # does, and it killed every send before a connection was even attempted.
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30,
                          local_hostname="localhost") as s:
            s.starttls()
            s.login(sender, pw)
            s.send_message(msg)
    except Exception as e:
        # A failed report must never fail the run that produced it.
        print(f"Could not send report ({type(e).__name__}: {e}). Printing instead.\n")
        print(subject + "\n\n" + text)
        return False
    print(f"Report emailed to {recipient}.")
    return True


def main():
    cfg = load_config()

    # Both the IMAP scan and the SMTP send need DNS. On a wake-triggered run neither
    # is ready yet, and the digest would die with gaierror and never send.
    try:
        from netwait import wait_for_network
        if not wait_for_network(timeout=300):
            print("Offline — skipping this digest; the next scheduled run will send it.")
            return
    except ImportError:
        pass

    log_path = next((a for a in sys.argv[1:] if a != "--print" and os.path.exists(a)), None)
    log_path = log_path or newest_log()

    status = load_status()
    cap = cap_state(cfg)
    inbox = None

    if "--daily" in sys.argv:
        apps, fails, log_stats, n_runs = daily_window()
        status = dict(status)
        # Keep a real problem visible; otherwise present it as the day's digest.
        if status.get("outcome") in ("crash", "security_check", "login_failed", "linkedin_throttled"):
            pass
        else:
            status["outcome"] = "daily"
        status["applied"] = len(apps)
        status["started"] = (datetime.now() - timedelta(hours=24)).isoformat(timespec="seconds")
        status["finished"] = datetime.now().isoformat(timespec="seconds")
        log_path = f"{n_runs} run(s) in the last 24h"
        try:
            import inbox_scan
            inbox = inbox_scan.scan(cfg, hours=24)
        except Exception as e:
            # A scan failure must never cost you the applications summary.
            inbox = {"error": f"{type(e).__name__}: {e}", "actionable": [],
                     "rejections": [], "ack_count": 0, "noise_count": 0,
                     "scanned": 0, "unclassified": []}
    else:
        apps = applications_since(status.get("started"), bool(status.get("dry_run")))
        fails = failures_since(status.get("started"))
        log_stats = parse_log(log_path)

    subject, text, html = build_email(status, cap, apps, fails, log_stats, log_path, inbox)
    if "--daily" in sys.argv:
        subject = subject.replace("LinkedIn bot — ", "LinkedIn bot daily — ")
    if "--print" in sys.argv:
        print(subject + "\n\n" + text)
    else:
        send_email(subject, text, html, cfg)


if __name__ == "__main__":
    main()
