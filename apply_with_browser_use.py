#!/usr/bin/env python3
"""
Phase 2 — auto-apply to collected external jobs with browser-use.

Reads external_jobs.json (produced by collect_external_jobs.py) and drives a
browser-use agent to fill out each company's ATS application form. These are
external sites (Workday, Greenhouse, Lever, Ashby, JazzHR, company career
pages), so this NEVER touches LinkedIn and cannot affect your recommendations.

IMPORTANT
- Auto-applying to arbitrary ATS forms is inherently best-effort: every ATS is
  different, many require account creation / SSO / multi-step flows. Default mode
  is FILL-ONLY (it stops before final submit) so you can review. Pass --submit to
  let the agent submit.
- Already-applied jobs are tracked in applied_jobs.json so re-runs skip them.

Setup (run once):
    pip install browser-use
    playwright install chromium
    export OPENAI_API_KEY=...   (or set openaiApiKey in config.yaml)

Run:
    python apply_with_browser_use.py --limit 5            # fill only, review
    python apply_with_browser_use.py --limit 5 --submit   # actually submit
"""
import os
import re
import sys
import json
import argparse
import asyncio

import yaml
import requests

# browser-use's import surface has shifted across versions; try the common paths.
_IMPORT_ERR = None
Agent = None
ChatOpenAI = None
Browser = None
BrowserProfile = None
try:
    from browser_use import Agent
    try:
        from browser_use import ChatOpenAI  # newer
    except Exception:
        from browser_use.llm import ChatOpenAI  # older
    try:
        from browser_use import Browser, BrowserProfile  # for real-Chrome-profile mode
    except Exception:
        pass
except Exception as e:  # pragma: no cover - depends on local install
    _IMPORT_ERR = e


def build_browser_kwargs(cfg):
    """Return Agent kwargs to use your REAL Chrome (defeats most ATS anti-bot that
    serves blank pages to fresh automation browsers). Priority:
      1) browserCdpUrl  -> attach to an already-running Chrome (launch it with
         --remote-debugging-port=9222). Uses your live, logged-in session.
      2) browserExecutablePath / browserUserDataDir -> launch your real Chrome+profile
         (Chrome must NOT already be running on that profile).
      3) neither -> default fresh Chromium (current behavior; may be blocked).
    Returns (kwargs_dict, mode_description).
    """
    cdp = cfg.get("browserCdpUrl")
    exe = cfg.get("browserExecutablePath")
    udd = cfg.get("browserUserDataDir")
    pdir = cfg.get("browserProfileDirectory", "Default")
    if cdp and Browser is not None:
        return {"browser": Browser(cdp_url=cdp)}, f"real Chrome via CDP ({cdp})"
    if (exe or udd) and BrowserProfile is not None:
        prof = BrowserProfile(executable_path=exe or None, user_data_dir=udd or None,
                              profile_directory=pdir, channel="chrome", headless=False)
        return {"browser_profile": prof}, f"real Chrome profile (user_data_dir={udd}, profile={pdir})"
    return {}, "default fresh Chromium (may be blocked by ATS anti-bot)"


def load_config(path="config.yaml"):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def read_resume_text(cfg):
    text_path = cfg.get("textResume")
    if text_path and os.path.exists(text_path):
        try:
            with open(text_path, "r", encoding="utf-8") as f:
                return f.read()
        except Exception:
            pass
    return ""


def _eeo_phrase(value, kind):
    """Forms want a sentence, not a bare 'None' that reads as a missing value."""
    v = str(value or "").strip().lower()
    if v in ("", "none", "no", "false", "n/a"):
        return ("I am not a protected veteran" if kind == "veteran"
                else "No, I do not have a disability")
    if v in ("prefer not to say", "decline"):
        return "Prefer not to say"
    return str(value)


def _work_authorisation_lines(cfg):
    """Spell out authorisation the way application forms ask about it."""
    cb = cfg.get("checkboxes", {}) or {}
    pi = cfg.get("personalInfo", {}) or {}
    country = "India"
    authorised_elsewhere = bool(cb.get("legallyAuthorized"))
    needs_sponsorship = bool(cb.get("requireVisa"))
    lines = [
        f"Country of residence: {country} (based in "
        f"{pi.get('City', '')}, {pi.get('State', '')})".replace(", )", ")"),
        f"Work authorization: fully authorized to work in {country}.",
    ]
    if not authorised_elsewhere:
        lines.append("Legally authorized to work in the US / UK / EU / Canada "
                     "WITHOUT sponsorship: No.")
    else:
        lines.append("Legally authorized to work in the posting's country: Yes.")
    lines.append("Will you now or in the future require visa sponsorship: "
                 + ("Yes." if needs_sponsorship else "No."))
    lines.append("Willing to relocate: No — seeking fully remote roles workable "
                 f"from {country}.")
    return lines


def build_candidate_profile(cfg):
    """Compact candidate profile string used to fill application forms."""
    pi = cfg.get("personalInfo", {}) or {}
    eeo = cfg.get("eeo", {}) or {}
    exp = cfg.get("experience", {}) or {}
    parts = [
        f"Name: {pi.get('First Name', '')} {pi.get('Last Name', '')}".strip(),
        f"Email: {cfg.get('email', '')}",
        f"Phone: {pi.get('Phone Country Code', '')} {pi.get('Mobile Phone Number', '')}".strip(),
        f"Location: {pi.get('City', '')}, {pi.get('State', '')}, {pi.get('Zip', '')}".strip(", "),
        f"Street: {pi.get('Street address', '')}",
        f"LinkedIn: {pi.get('Linkedin', '')}",
        f"Website/GitHub: {pi.get('Website', '')}",
        f"Current compensation: {exp.get('currentCompensation', 'N/A')}",
        f"Expected compensation: {exp.get('expectedCompensation', 'N/A')}",
        # Work authorisation decided an entire run: the profile used to say
        # "Work authorization / citizenship: False", which tells an agent nothing
        # about what to pick in a dropdown asking "are you authorized to work in
        # the US?" or "will you require sponsorship?". It filled every other field,
        # failed on that one and abandoned the application. State it in the words
        # the forms actually use, and truthfully: not authorised outside India,
        # sponsorship required, fully authorised in India.
        *_work_authorisation_lines(cfg),
        f"Gender: {eeo.get('gender', 'Prefer not to say')}",
        f"Veteran status: {_eeo_phrase(eeo.get('veteran'), 'veteran')}",
        f"Disability status: {_eeo_phrase(eeo.get('disability'), 'disability')}",
        f"Notice period: {cfg.get('noticePeriod', 'N/A')} days",
        f"Earliest start: as soon as the notice period allows",
    ]
    resume = read_resume_text(cfg)
    profile = "\n".join(p for p in parts if p and not p.endswith(": "))
    if resume:
        profile += "\n\nRESUME:\n" + resume
    return profile


def _bailed_early(history, min_actions=6):
    """True when the agent gave up before really engaging with the page.

    A genuine attempt runs to 50+ actions; the render-race failure stops at about
    two. Anything in between is ambiguous, so the threshold sits low deliberately —
    a needless retry costs a little money, a missed application costs the job.
    """
    try:
        names = history.action_names() or []
    except Exception:
        return False
    if len(names) >= min_actions:
        return False
    try:
        if history.is_successful() is True:
            return False
    except Exception:
        pass
    return True


def build_task_prompt(job, profile, resume_path, submit):
    submit_instr = (
        "Complete and SUBMIT the application."
        if submit else
        "Fill in every field accurately but DO NOT click the final submit button — "
        "stop once the form is fully filled and report what remains."
    )
    resume_note = (f"A resume file is available at: {resume_path}. Upload it wherever "
                   f"a resume/CV upload is requested.\n" if resume_path else "")
    return f"""Apply to this job on the company's application site.

Job: {job.get('title')} at {job.get('company')}
Apply URL: {job.get('external_apply_url')}

Steps:
1. Open the Apply URL in the current tab.
2. Click the apply button if one is shown, to reveal the application form.
3. Fill every field from the candidate details below. For optional or unknown
   questions choose reasonable, honest defaults. Never invent credentials.
4. {resume_note}5. {submit_instr}

Work in the current tab; do not open new ones. If the form genuinely cannot be
reached — it needs a login or SSO, or the posting is gone — call done with
success=false and one line saying why.

Candidate details:
{profile}
"""


# Buckets a candidate in India can actually hold. 'country_locked' means the posting
# names a country/city that excludes them, so applying is wasted effort. Records
# collected before geo tagging existed have no bucket and are kept.
REACHABLE_GEO = ("india", "india_region", "global", "unknown", None)



# Postings expire within days, and the store accumulates across collector runs, so a
# meaningful share of any queue is already gone. An expired job rarely 404s: ATSes
# redirect it to a careers index that answers 200 with plenty of HTML, which is how
# the first test ended up driving an agent against an empty Databricks listings page
# and reporting "page appears empty". Checking first costs one request instead of a
# full agent run.
_LIVE_UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154 Safari/537.36"}
_GENERIC_PAGE = re.compile(r"(open-positions|/careers/?$|/jobs/?$|all-jobs|search|\?error=)", re.I)


def posting_is_live(url, timeout=20):
    """(ok, reason). False when the posting is gone, whatever the status code."""
    if not url:
        return False, "no url"
    try:
        r = requests.get(url, timeout=timeout, allow_redirects=True, headers=_LIVE_UA)
    except Exception as e:
        return False, f"unreachable ({type(e).__name__})"
    if r.status_code != 200:
        return False, f"HTTP {r.status_code}"
    ident = re.search(r"(?:gh_jid=|/jobs?/)([\w-]{6,})", url)
    if ident and ident.group(1) in r.url:
        return True, ""
    if _GENERIC_PAGE.search(r.url) and r.url.rstrip("/") != url.rstrip("/"):
        return False, "expired - redirected to a careers index"
    return True, ""


def load_jobs(path, geo_filter=True):
    with open(path, "r", encoding="utf-8") as f:
        jobs = json.load(f)
    if not geo_filter:
        return jobs
    kept = [j for j in jobs if j.get("geo_bucket", None) in REACHABLE_GEO]
    dropped = len(jobs) - len(kept)
    if dropped:
        print(f"[geo] skipping {dropped} country-locked job(s); {len(kept)} reachable")

    # Best first. A run is bounded by time, not by a quota, so whatever sits at the
    # top is what actually gets applied to. Left unordered the queue led with a
    # company-less "Open Call: All Roles in Tech, AI & Web3" behind a job-board
    # redirect — the least useful record in the set.
    bucket_rank = {"india": 0, "india_region": 1, "global": 2, "unknown": 3}

    def rank(j):
        url = j.get("external_apply_url") or ""
        indirect = any(b in url for b in ("indeed.com", "glassdoor.com", "linkedin.com"))
        return (
            0 if j.get("company") else 1,        # named employer first
            bucket_rank.get(j.get("geo_bucket"), 4),
            1 if indirect else 0,                # direct ATS over a redirect
            not bool(j.get("description")),      # something to reason about
        )

    kept.sort(key=rank)
    return kept


def load_applied(path):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_applied(path, applied):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(sorted(applied), f, indent=2)


async def apply_all(jobs, cfg, args):
    api_key = cfg.get("openaiApiKey") or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        print("ERROR: no OpenAI API key (set openaiApiKey in config.yaml or OPENAI_API_KEY).")
        return
    os.environ.setdefault("OPENAI_API_KEY", api_key)

    profile = build_candidate_profile(cfg)
    uploads = cfg.get("uploads", {}) or {}
    resume_path = uploads.get("resume")
    model = cfg.get("browserUseModel", "gpt-4o")

    applied_path = os.path.join(cfg.get("outputFileDirectory", "./"), "applied_jobs.json")
    applied = load_applied(applied_path)

    browser_kwargs, browser_mode = build_browser_kwargs(cfg)
    print(f"Browser: {browser_mode}")

    todo = [j for j in jobs if j.get("external_apply_url") not in applied]
    if args.limit:
        # Take extra: a quarter of any queue is typically expired, and pruning after
        # slicing would leave the run short of its limit.
        todo = todo[: args.limit * 3]

    if not args.skip_liveness:
        live, gone = [], 0
        for job in todo:
            ok, why = posting_is_live(job.get("external_apply_url"))
            if ok:
                live.append(job)
                if len(live) >= args.limit:
                    break
            else:
                gone += 1
                print(f"    skip (gone): {job.get('company')} — {job.get('title')} [{why}]")
        if gone:
            print(f"[liveness] {gone} expired posting(s) skipped")
        todo = live
    todo = todo[: args.limit]
    print(f"{len(todo)} jobs to process (mode: {'SUBMIT' if args.submit else 'FILL-ONLY'})\n")

    for i, job in enumerate(todo, 1):
        url = job.get("external_apply_url")
        print(f"[{i}/{len(todo)}] {job.get('title')} @ {job.get('company')}\n    {url}")
        task = build_task_prompt(job, profile, resume_path, args.submit)
        try:
            agent_kwargs = dict(
                task=task,
                llm=ChatOpenAI(model=model),
                # directly_open_url is NOT used: it is accepted by this browser-use
                # version but never actually loads the page, and the agent then starts
                # on about:blank. The task tells it to navigate instead.
                **browser_kwargs,  # real Chrome profile/CDP if configured
            )
            if resume_path and os.path.exists(resume_path):
                # Supported by recent browser-use; lets the agent upload the file.
                agent_kwargs["available_file_paths"] = [resume_path]
            agent = Agent(**agent_kwargs)
            # The agent loses a render race against JS-rendered boards often enough to
            # matter: three identical attempts at the same Twilio posting gave 2 fills
            # and 1 "page is empty". The failure is unmistakable — it gives up inside a
            # couple of actions, where a real attempt takes fifty or more — so it is
            # cheap to spot and retry. Two attempts take the ~33% miss rate to ~11%.
            history = await agent.run(max_steps=args.max_steps)
            if _bailed_early(history):
                print("    page did not render in time; retrying once")
                agent = Agent(**agent_kwargs)
                history = await agent.run(max_steps=args.max_steps)

            # Determine whether the agent actually succeeded. browser-use returns
            # Optional[bool] from is_successful(): True/False/None(=unconfirmed).
            succeeded = None
            try:
                succeeded = history.is_successful()
            except Exception:
                succeeded = None

            if not args.submit:
                print(f"    -> filled (not submitted){'' if succeeded else ' [agent did not confirm completion]'}")
            elif succeeded is True:
                # Only record a CONFIRMED success to avoid false 'applied' entries.
                applied.add(url)
                save_applied(applied_path, applied)
                print("    -> submitted & recorded")
            else:
                # False (explicit failure) or None (ran out of steps / no done) -> NOT recorded.
                reason = "reported failure" if succeeded is False else "did not confirm completion (ran out of steps)"
                print(f"    ! NOT recorded — agent {reason}; review/apply manually")
        except Exception as e:
            print(f"    ! failed: {type(e).__name__}: {e}")


def main():
    ap = argparse.ArgumentParser(description="Auto-apply to collected external jobs via browser-use")
    ap.add_argument("--jobs-file", default=None, help="Path to external_jobs.json")
    ap.add_argument("--limit", type=int, default=5, help="Max jobs to process this run")
    ap.add_argument("--skip-liveness", action="store_true",
                    help="Do not check whether each posting still exists before applying")
    ap.add_argument("--no-geo-filter", action="store_true",
                    help="Include postings locked to a country you cannot work in")
    ap.add_argument("--submit", action="store_true", help="Actually submit (default: fill only)")
    ap.add_argument("--max-steps", type=int, default=25, help="Max agent steps per job (lower caps wasteful looping)")
    args = ap.parse_args()

    if _IMPORT_ERR is not None:
        print("browser-use is not installed or failed to import:")
        print(f"  {type(_IMPORT_ERR).__name__}: {_IMPORT_ERR}\n")
        print("Install it with:")
        print("  pip install browser-use")
        print("  playwright install chromium")
        sys.exit(1)

    cfg = load_config()
    jobs_file = args.jobs_file or os.path.join(
        cfg.get("outputFileDirectory", "./"),
        cfg.get("jsonOutputFile", "external_jobs.json"))
    if not os.path.exists(jobs_file):
        print(f"No jobs file at {jobs_file}. Run collect_external_jobs.py first.")
        sys.exit(1)

    jobs = load_jobs(jobs_file, geo_filter=not args.no_geo_filter)
    print(f"Loaded {len(jobs)} collected jobs from {jobs_file}")
    asyncio.run(apply_all(jobs, cfg, args))


if __name__ == "__main__":
    main()
