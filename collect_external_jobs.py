#!/usr/bin/env python3
"""
Logged-out external job collector.

Collects EXTERNAL-apply jobs (jobs that apply on a company ATS — Workday,
Greenhouse, Lever, Ashby, JazzHR, company career sites, etc.) using JobSpy,
WITHOUT logging into any account. Because nothing here authenticates against
LinkedIn, it generates ZERO personalization signal and cannot affect your
LinkedIn job recommendations.

Why not LinkedIn? LinkedIn hides the real off-site apply URL from logged-out
users (it's gated behind a sign-in wall), so a logged-out LinkedIn scrape can
tell you a job is "external" but cannot give you the company ATS URL. Indeed
(and some other boards) expose the real `job_url_direct` logged-out, which is
exactly what an auto-apply browser agent needs. So Indeed is the default source.

Output: a JSON array of jobs, each with `external_apply_url`, ready to feed to a
browser-use / agentic apply tool (see apply_with_browser_use.py).

Run:  python collect_external_jobs.py
Config: reuses config.yaml (positions, locations, filters, blacklists, AI fit).
"""
import os
import re
import csv
import json
import yaml
import time
import random
import logging
from datetime import datetime
from threading import Lock
from collections import Counter
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from concurrent.futures import ThreadPoolExecutor

import requests
import pandas as pd
from jobspy import scrape_jobs

# Shared with the Easy Apply bot so both pipelines classify geography identically.
from linkedineasyapply import classify_geo

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("collector")

# Reuse the same AI job-fit evaluator/prompt as the Easy Apply bot (optional).
try:
    from linkedineasyapply import AIResponseGenerator
except Exception:
    AIResponseGenerator = None


# JobSpy boards that expose the real company apply URL (job_url_direct) to
# logged-out requests. LinkedIn is intentionally NOT default (see module docstring).
JOBSPY_SOURCES = {"indeed", "linkedin", "glassdoor", "zip_recruiter", "google"}

# Remote-only job-board public APIs (no login, no anti-bot). These return the
# board's own LISTING url (a public page with an Apply button the agent clicks
# through), not always a direct ATS url — but they massively expand the remote pool.
API_SOURCES = {"remotive", "remoteok", "arbeitnow"}

# Keyless ATS company-board feeds — discovery straight from each company's own
# ATS, returning DIRECT apply URLs. Iterates a company-token list (ats_companies.json).
# This is the highest-yield clean-URL source: each board has dozens-hundreds of roles.
# Most company *career sites* are just a front-end over one of these ATSes.
ATS_SOURCES = {"greenhouse", "lever", "ashby", "smartrecruiters", "recruitee", "breezy"}

SUPPORTED_SOURCES = JOBSPY_SOURCES | API_SOURCES | ATS_SOURCES

# Keep only engineering / AI-relevant roles from untargeted feed/ATS sources
# BEFORE the AI filter, to avoid spending LLM calls on obvious non-fits. Broad on
# purpose — includes AI-lab titles like "Member of Technical Staff" and "Research".
_RELEVANCE_RE = re.compile(
    r"\b(engineer|developer|machine learning|ml|ai|a\.i\.|llm|software|backend|"
    r"full[\s-]?stack|platform|applied scientist|data scientist|mlops|research|"
    r"member of technical staff|technical staff|infrastructure|forward deployed|"
    r"architect|nlp|computer vision|deep learning|founding|sde|swe)\b", re.I)

# Map config jobTypes -> JobSpy job_type (JobSpy accepts a single value).
JOB_TYPE_MAP = {
    "full-time": "fulltime",
    "part-time": "parttime",
    "contract": "contract",
    "temporary": "contract",
    "internship": "internship",
}

# Map config date window -> hours_old (None = no recency filter).
DATE_TO_HOURS = {"24 hours": 24, "week": 168, "month": 720, "all time": None}




class ExternalJobCollector:
    def __init__(self, parameters):
        self.params = parameters
        self.positions = parameters.get("positions", []) or []
        self.locations = parameters.get("locations", []) or []
        self.distance = parameters.get("distance", 25)
        self.is_remote = bool(parameters.get("remote", False))

        # Collection sources (logged-out). Default: Indeed (gives real ATS URLs).
        self.sources = [s for s in (parameters.get("sources") or ["indeed"])
                        if s in SUPPORTED_SOURCES]
        if not self.sources:
            self.sources = ["indeed"]

        self.results_wanted = int(parameters.get("resultsWantedPerSearch", 30))
        self.country_indeed = parameters.get("countryIndeed", "USA")
        self.job_type = self._resolve_job_type(parameters.get("jobTypes", {}) or {})
        self.hours_old = self._resolve_hours_old(parameters.get("date", {}) or {})

        # Blacklists
        self.company_blacklist = [c.lower() for c in (parameters.get("companyBlacklist") or [])]
        self.title_blacklist = [t.lower() for t in (parameters.get("titleBlacklist") or [])]

        # Output
        out_dir = parameters.get("outputFileDirectory", "./")
        self.json_output_file = os.path.join(
            out_dir, parameters.get("jsonOutputFile", "external_jobs.json"))

        # Optional company-size filter (uses scraped employee counts — NO page visits)
        self.enable_company_size_filter = bool(parameters.get("enableCompanySizeFilter", False))
        self.company_size_filter = parameters.get("companySizeFilter", {}) or {}

        # Optional AI job-fit filtering (reuses the Easy Apply bot's evaluator/prompt)
        self.evaluate_job_fit = bool(parameters.get("evaluateJobFit", False))
        self.ai = None
        if self.evaluate_job_fit and AIResponseGenerator is not None and parameters.get("openaiApiKey"):
            uploads = parameters.get("uploads", {}) or {}
            self.ai = AIResponseGenerator(
                api_key=parameters.get("openaiApiKey", ""),
                personal_info=parameters.get("personalInfo", {}) or {},
                experience=parameters.get("experience", {}) or {},
                languages=parameters.get("languages", {}) or {},
                resume_path=uploads.get("resume", None),
                text_resume_path=parameters.get("textResume", None),
                debug=bool(parameters.get("debug", False)),
                # Configurable so big runs can use a cheaper model (e.g. gpt-4o-mini).
                job_fit_model=parameters.get("jobFitModel", "gpt-4.1"),
                # Per-user fit criteria (config jobPreferences.criteria) — no code edits.
                job_preferences=parameters.get("jobPreferences", {}) or {},
            )
        # Audit log of every AI verdict so we can monitor the filter's accuracy.
        out_dir2 = parameters.get("outputFileDirectory", "./")
        self.ai_audit_file = os.path.join(out_dir2, "ai_filter_audit.csv")
        self._ai_audit_init = False

        # Company tokens for keyless ATS feeds (greenhouse/lever/ashby).
        self.ats_companies = self._load_ats_companies(parameters.get("atsCompaniesFile", "ats_companies.json"))
        # Concurrency for the AI fit filter (parallel OpenAI calls).
        self.ai_workers = int(parameters.get("aiWorkers", 12))
        # Concurrency for ATS board fetching (parallel HTTP to greenhouse/lever/etc.).
        self.ats_workers = int(parameters.get("atsWorkers", 12))
        # Thread-safe tally of fetch outcomes per source (for debugging failures).
        self._fetch_stats = Counter()
        self._fetch_lock = Lock()

    @staticmethod
    def _load_ats_companies(path):
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return {k: v for k, v in data.items() if isinstance(v, list)}
        except Exception as e:
            print(f"  ! could not load ATS companies file ({e})")
        return {}

    # ----- config resolution helpers -----
    @staticmethod
    def _resolve_job_type(job_types):
        for key, enabled in job_types.items():
            if enabled and key in JOB_TYPE_MAP:
                return JOB_TYPE_MAP[key]
        return None

    @staticmethod
    def _resolve_hours_old(date_table):
        for key, enabled in date_table.items():
            if enabled and key in DATE_TO_HOURS:
                return DATE_TO_HOURS[key]
        return None

    # ----- company size (from scraped employee count, no navigation) -----
    @staticmethod
    def _employees_from_text(text):
        """Return the first employee count in the text (the lower bound of a range).

        Handles "201-500", "5001-10000 employees", "10,001+", "51-200 employees".
        """
        if not text:
            return None
        numbers = re.findall(r"\d+", str(text).replace(",", ""))
        return int(numbers[0]) if numbers else None

    def _passes_company_size(self, num_employees_text):
        if not self.enable_company_size_filter:
            return True
        n = self._employees_from_text(num_employees_text)
        if n is None:
            return False  # can't verify -> exclude when filter is on
        ranges = {
            "startup": (1, 10), "small": (11, 50), "medium": (51, 200),
            "mediumLarge": (201, 500), "large": (501, 1000),
            "veryLarge": (1001, 5000), "enterprise": (5001, 10000),
            "megaCorp": (10001, float("inf")),
        }
        for key, (lo, hi) in ranges.items():
            if self.company_size_filter.get(key, False) and lo <= n <= hi:
                return True
        return False

    # ----- blacklist -----
    def _is_blacklisted(self, title, company):
        title_l = (title or "").lower()
        company_l = (company or "").lower()
        if any(c and c in company_l for c in self.company_blacklist):
            return True
        # Shared with the Easy Apply bot so both honour the same exceptions —
        # "Member of Technical Staff" is an IC title, not a Staff-level role.
        from linkedineasyapply import title_is_blacklisted
        if title_is_blacklisted(title, self.title_blacklist):
            return True
        return False

    # ----- scraping -----
    def _scrape_one(self, source, term, location):
        kwargs = dict(
            site_name=[source],
            search_term=term,
            location=location,
            distance=self.distance,
            is_remote=self.is_remote,
            results_wanted=self.results_wanted,
            hours_old=self.hours_old,
            description_format="markdown",
            verbose=0,
        )
        if self.job_type:
            kwargs["job_type"] = self.job_type
        if source in ("indeed", "glassdoor"):
            kwargs["country_indeed"] = self.country_indeed
        if source == "linkedin":
            # Needed to populate descriptions (LinkedIn still won't expose ATS URL).
            kwargs["linkedin_fetch_description"] = True
        if source == "google":
            kwargs["google_search_term"] = f"{term} jobs near {location}"
        return scrape_jobs(**kwargs)

    # Query params that break standalone rendering or are pure tracking noise.
    _DROP_QUERY_PARAMS = {"embed", "embed_js", "gh_src"}

    @classmethod
    def _clean_apply_url(cls, url):
        """Drop params like Ashby's `embed=js` (renders blank when opened directly)."""
        if not url:
            return url
        try:
            parts = urlsplit(url)
            kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                    if k.lower() not in cls._DROP_QUERY_PARAMS]
            return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment))
        except Exception:
            return url

    @staticmethod
    def _val(row, key):
        v = row.get(key)
        if v is None:
            return None
        try:
            if pd.isna(v):
                return None
        except (TypeError, ValueError):
            pass
        return v

    def _audit_ai(self, verdict, title, company, location, term, url):
        """Append every AI verdict to a CSV so its accuracy can be reviewed later."""
        try:
            new_file = not self._ai_audit_init and not os.path.exists(self.ai_audit_file)
            with open(self.ai_audit_file, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if new_file:
                    w.writerow(["timestamp", "verdict", "title", "company", "location", "search_term", "url"])
                w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            "APPLY" if verdict else "SKIP", title, company, location, term, url])
            self._ai_audit_init = True
        except Exception as e:
            print(f"  ! could not write AI audit row: {e}")

    def _load_existing_records(self):
        """Load the existing store so runs ACCUMULATE (dedup across runs)."""
        if os.path.exists(self.json_output_file):
            try:
                with open(self.json_output_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    return data
            except Exception as e:
                print(f"  ! could not read existing store ({e}); starting fresh")
        return []

    # ----- remote-only job-board APIs (no login / no anti-bot) -----
    @staticmethod
    def _api_record(source, jid, title, company, url, description, location="Remote", date_posted=None):
        return {
            "id": f"{source}-{jid}", "title": title, "company": company,
            "location": location or "Remote", "date_posted": date_posted,
            "is_remote": True, "job_level": None, "company_num_employees": None,
            "job_url_direct": url, "job_url": url,
            "company_url": None, "company_url_direct": None, "description": description,
        }

    def _fetch_remotive(self, terms):
        out = []
        for term in terms:
            try:
                r = requests.get("https://remotive.com/api/remote-jobs",
                                 params={"search": term, "limit": self.results_wanted}, timeout=30)
                jobs = r.json().get("jobs", [])
            except Exception as e:
                print(f"  ! remotive '{term}' failed: {e}")
                continue
            for j in jobs:
                out.append(self._api_record("remotive", j.get("id"), j.get("title"),
                           j.get("company_name"), j.get("url"), j.get("description"),
                           j.get("candidate_required_location"), j.get("publication_date")))
            time.sleep(random.uniform(0.5, 1.2))
        return out

    def _fetch_remoteok(self, terms):
        try:
            r = requests.get("https://remoteok.com/api", timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            data = [x for x in r.json() if isinstance(x, dict) and x.get("position")]
        except Exception as e:
            print(f"  ! remoteok failed: {e}")
            return []
        out = []
        for j in data:
            title = j.get("position", "")
            if not _RELEVANCE_RE.search(f"{title} {' '.join(j.get('tags', []) or [])}"):
                continue
            out.append(self._api_record("remoteok", j.get("id") or j.get("slug"), title,
                       j.get("company"), j.get("url"), j.get("description"),
                       j.get("location"), j.get("date")))
        return out

    def _fetch_arbeitnow(self, terms):
        try:
            r = requests.get("https://www.arbeitnow.com/api/job-board-api", timeout=30)
            data = r.json().get("data", [])
        except Exception as e:
            print(f"  ! arbeitnow failed: {e}")
            return []
        out = []
        for j in data:
            if not j.get("remote"):
                continue
            title = j.get("title", "")
            if not _RELEVANCE_RE.search(title):
                continue
            out.append(self._api_record("arbeitnow", j.get("slug"), title,
                       j.get("company_name"), j.get("url"), j.get("description")))
        return out

    def _fetch_api_source(self, source):
        terms = list(dict.fromkeys(self.positions))  # dedup, keep order
        return {"remotive": self._fetch_remotive,
                "remoteok": self._fetch_remoteok,
                "arbeitnow": self._fetch_arbeitnow}.get(source, lambda _t: [])(terms)

    # ----- keyless ATS company-board feeds (direct apply URLs) -----
    @staticmethod
    def _is_remote_text(text):
        return "remote" in str(text or "").lower()

    def _tally(self, source, outcome):
        with self._fetch_lock:
            self._fetch_stats[f"{source}:{outcome}"] += 1

    def _http_get_json(self, source, token, url, **kw):
        """GET + parse JSON with DISTINCT failure logging/tallying so a run can be
        debugged: 404 (bad token) vs 429 (rate-limited!) vs block vs API change."""
        kw.setdefault("timeout", 30)
        kw.setdefault("headers", {"User-Agent": "Mozilla/5.0"})
        try:
            r = requests.get(url, **kw)
        except Exception as e:
            self._tally(source, f"error_{type(e).__name__}")
            log.warning(f"{source}:{token} request error: {type(e).__name__}")
            return None
        if r.status_code == 429:
            self._tally(source, "http_429_RATELIMIT")
            log.warning(f"{source}:{token} HTTP 429 — RATE-LIMITED (lower atsWorkers / add backoff)")
            return None
        if r.status_code != 200:
            self._tally(source, f"http_{r.status_code}")
            (log.debug if r.status_code == 404 else log.warning)(f"{source}:{token} HTTP {r.status_code}")
            return None
        try:
            return r.json()
        except Exception:
            self._tally(source, "json_error")
            log.warning(f"{source}:{token} JSON parse error (API change?)")
            return None

    def _fetch_greenhouse(self, token):
        data = self._http_get_json("greenhouse", token,
                                    f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs",
                                    params={"content": "true"})
        if data is None:
            return []
        out = []
        for j in data.get("jobs", []):
            loc = (j.get("location") or {}).get("name", "")
            title = j.get("title", "")
            if not self._is_remote_text(loc) or not _RELEVANCE_RE.search(title):
                continue
            out.append(self._api_record("greenhouse", j.get("id"), title, token,
                       j.get("absolute_url"), j.get("content", ""), loc, j.get("updated_at")))
        self._tally("greenhouse", "ok" if out else "empty")
        return out

    def _fetch_lever(self, slug):
        data = self._http_get_json("lever", slug, f"https://api.lever.co/v0/postings/{slug}",
                                   params={"mode": "json"})
        if data is None:
            return []
        out = []
        for j in data:
            cats = j.get("categories", {}) or {}
            loc = cats.get("location", "") or ""
            title = j.get("text", "")
            remote = (j.get("workplaceType", "") or "").lower() == "remote" or self._is_remote_text(loc)
            if not remote or not _RELEVANCE_RE.search(title):
                continue
            out.append(self._api_record("lever", j.get("id"), title, slug,
                       j.get("hostedUrl"), j.get("descriptionPlain", ""), loc, j.get("createdAt")))
        self._tally("lever", "ok" if out else "empty")
        return out

    def _fetch_ashby(self, org):
        data = self._http_get_json("ashby", org, f"https://api.ashbyhq.com/posting-api/job-board/{org}")
        if data is None:
            return []
        jobs = data.get("jobs", [])
        out = []
        for j in jobs:
            title = j.get("title", "")
            if not j.get("isRemote") or not _RELEVANCE_RE.search(title):
                continue
            out.append(self._api_record("ashby", j.get("id") or j.get("jobUrl"), title, org,
                       j.get("jobUrl"), j.get("descriptionPlain") or j.get("description", ""),
                       j.get("location"), j.get("publishedAt")))
        self._tally("ashby", "ok" if out else "empty")
        return out

    def _fetch_smartrecruiters(self, token):
        data = self._http_get_json("smartrecruiters", token,
                                   f"https://api.smartrecruiters.com/v1/companies/{token}/postings",
                                   params={"limit": 100})
        if data is None:
            return []
        out = []
        for j in data.get("content", []):
            loc = j.get("location", {}) or {}
            title = j.get("name", "")
            if not loc.get("remote") or not _RELEVANCE_RE.search(title):
                continue
            # No JD in the list endpoint — synthesize enough signal for the fit gate.
            desc = (f"{title}. Function: {j.get('function', {}).get('label', '')}. "
                    f"Experience level: {j.get('experienceLevel', {}).get('label', '')}. "
                    f"Location: {loc.get('fullLocation', 'Remote')} (remote).")
            url = f"https://jobs.smartrecruiters.com/{token}/{j.get('id')}"
            out.append(self._api_record("smartrecruiters", j.get("id"), title, token,
                       url, desc, loc.get("fullLocation", "Remote"), j.get("releasedDate")))
        self._tally("smartrecruiters", "ok" if out else "empty")
        return out

    def _fetch_recruitee(self, token):
        data = self._http_get_json("recruitee", token, f"https://{token}.recruitee.com/api/offers/")
        if data is None:
            return []
        out = []
        for j in data.get("offers", []):
            title = j.get("position", "")
            if not j.get("remote") or not _RELEVANCE_RE.search(title):
                continue
            desc = j.get("description") or f"{title}. {j.get('department', '')}. {j.get('location', '')}"
            out.append(self._api_record("recruitee", j.get("id"), title, token,
                       j.get("careers_url"), desc, j.get("location") or "Remote", None))
        self._tally("recruitee", "ok" if out else "empty")
        return out

    def _fetch_breezy(self, token):
        data = self._http_get_json("breezy", token, f"https://{token}.breezy.hr/json")
        if not isinstance(data, list):
            return []
        out = []
        for j in data:
            title = j.get("name", "")
            loc = j.get("location", {}) or {}
            is_remote = bool((loc.get("is_remote")) or (loc.get("remote_details") or {}).get("value") == "remote")
            if not is_remote or not _RELEVANCE_RE.search(title):
                continue
            desc = f"{title}. {j.get('department', '')}. Remote."
            out.append(self._api_record("breezy", j.get("id") or j.get("friendly_id"), title, token,
                       j.get("url"), desc, "Remote", j.get("published_date")))
        self._tally("breezy", "ok" if out else "empty")
        return out

    def _fetch_ats_source(self, source):
        fn = {"greenhouse": self._fetch_greenhouse, "lever": self._fetch_lever,
              "ashby": self._fetch_ashby, "smartrecruiters": self._fetch_smartrecruiters,
              "recruitee": self._fetch_recruitee, "breezy": self._fetch_breezy}[source]
        tokens = self.ats_companies.get(source, [])
        out = []
        # Fetch company boards in parallel (HTTP I/O bound) — ~10x faster than serial.
        with ThreadPoolExecutor(max_workers=self.ats_workers) as ex:
            for token, rows in ex.map(lambda t: (t, fn(t)), tokens):
                if rows:
                    print(f"    {source}:{token} -> {len(rows)} remote eng roles")
                out.extend(rows)
        # Per-source outcome summary — surfaces rate-limits / blocks / API breakage.
        summary = {k.split(":", 1)[1]: v for k, v in self._fetch_stats.items() if k.startswith(source + ":")}
        log.info(f"[{source}] {len(tokens)} boards probed | outcomes: {dict(sorted(summary.items()))} | "
                 f"{len(out)} roles harvested")
        rl = sum(v for k, v in summary.items() if "429" in k)
        errs = sum(v for k, v in summary.items() if k.startswith(("error_", "json_")))
        if rl or errs:
            log.warning(f"[{source}] ⚠ {rl} rate-limited, {errs} errors — results may be incomplete")
        return out

    def collect(self):
        all_rows = []
        jobspy_sources = [s for s in self.sources if s in JOBSPY_SOURCES]
        api_sources = [s for s in self.sources if s in API_SOURCES]

        # JobSpy boards: per (position x location x source). Remote-only.
        for term in self.positions:
            for location in self.locations:
                for source in jobspy_sources:
                    print(f"[collect] {source}: '{term}' in '{location}' ...")
                    try:
                        df = self._scrape_one(source, term, location)
                    except Exception as e:
                        print(f"  ! {source} scrape failed: {type(e).__name__}: {e}")
                        continue
                    if df is None or len(df) == 0:
                        print("  -> 0 results")
                        continue
                    print(f"  -> {len(df)} raw results")
                    for _, row in df.iterrows():
                        all_rows.append((source, term, location, row))
                    time.sleep(random.uniform(1.0, 2.5))  # polite jitter

        # Remote-only API boards: queried once per run (they're global remote feeds).
        for source in api_sources:
            print(f"[collect] {source} (remote API) ...")
            try:
                rows = self._fetch_api_source(source)
            except Exception as e:
                print(f"  ! {source} API failed: {type(e).__name__}: {e}")
                continue
            print(f"  -> {len(rows)} rows")
            for d in rows:
                all_rows.append((source, "api", "Remote", d))

        # Keyless ATS company-board feeds: direct apply URLs, iterate company tokens.
        ats_sources = [s for s in self.sources if s in ATS_SOURCES]
        for source in ats_sources:
            n_co = len(self.ats_companies.get(source, []))
            print(f"[collect] {source} ATS feeds ({n_co} companies) ...")
            try:
                rows = self._fetch_ats_source(source)
            except Exception as e:
                print(f"  ! {source} ATS failed: {type(e).__name__}: {e}")
                continue
            print(f"  -> {len(rows)} remote eng roles from {source}")
            for d in rows:
                all_rows.append((source, "ats", "Remote", d))

        return self._build_records(all_rows)

    def _build_records(self, all_rows):
        # Accumulate: start from the existing store and dedup against it, so each
        # run GROWS the set of valid links instead of overwriting it.
        existing = self._load_existing_records()
        records = list(existing)
        seen_urls = {r.get("external_apply_url") for r in existing if r.get("external_apply_url")}
        seen_company_title = {(str(r.get("company", "")).lower().strip(),
                               str(r.get("title", "")).lower().strip()) for r in existing}
        if existing:
            print(f"[accumulate] loaded {len(existing)} existing jobs from store (will dedup against them)")
        stats = {"raw": len(all_rows), "already_in_store": len(existing),
                 "no_external_url": 0, "duplicate": 0,
                 "blacklisted": 0, "size_filtered": 0, "ai_skipped": 0, "kept": 0}

        # Pass 1 (serial, cheap): dedup/blacklist/size filters -> candidate records.
        candidates = []  # (record_dict, title, company, location, term, url, description)
        for source, term, location, row in all_rows:
            external_url = self._clean_apply_url(self._val(row, "job_url_direct"))
            title = self._val(row, "title")
            company = self._val(row, "company")

            if not external_url or "linkedin.com" in str(external_url):
                stats["no_external_url"] += 1
                continue

            ct_key = (str(company).lower().strip(), str(title).lower().strip())
            if external_url in seen_urls or ct_key in seen_company_title:
                stats["duplicate"] += 1
                continue

            if self._is_blacklisted(title, company):
                stats["blacklisted"] += 1
                continue

            num_employees = self._val(row, "company_num_employees")
            if not self._passes_company_size(num_employees):
                stats["size_filtered"] += 1
                continue

            # Reserve dedup keys now so duplicates within this run aren't queued twice.
            seen_urls.add(external_url)
            seen_company_title.add(ct_key)
            description = self._val(row, "description")
            date_posted = self._val(row, "date_posted")
            rec = {
                "id": self._val(row, "id"),
                "title": title,
                "company": company,
                "location": self._val(row, "location"),
                "date_posted": str(date_posted) if date_posted is not None else None,
                "is_remote": bool(self._val(row, "is_remote")) if self._val(row, "is_remote") is not None else None,
                "geo_bucket": classify_geo(self._val(row, "location"), self._val(row, "description")),
                "job_level": self._val(row, "job_level"),
                "num_employees": num_employees,
                "external_apply_url": external_url,
                "listing_url": self._val(row, "job_url"),
                "company_url": self._val(row, "company_url_direct") or self._val(row, "company_url"),
                "source": source,
                "search_term": term,
                "search_location": location,
                "description": description,
            }
            candidates.append((rec, title, company, location, term, external_url, description))

        # Pass 2: AI fit judgment — parallelized across workers (OpenAI calls are I/O bound).
        if self.ai is not None and self.ai._client is not None and candidates:
            print(f"[ai] judging {len(candidates)} candidates with "
                  f"{getattr(self.ai, 'job_fit_model', '?')} x {self.ai_workers} workers ...")

            def judge(c):
                _rec, _title, _co, _loc, _term, _url, _desc = c
                try:
                    # The posting's LOCATION must reach the judge. Without it the
                    # geo-lock rule is blind: an ATS listing of "Remote, US" usually
                    # never restates the restriction in its description, so US-only
                    # roles sailed through for a candidate who cannot work in the US.
                    _loc_line = f"Posting location: {_loc}\n\n" if _loc else ""
                    v = self.ai.evaluate_job_fit(_title or "", _loc_line + (_desc or ""))
                except Exception:
                    # FAIL CLOSED, matching the Easy Apply bot: an API error must not
                    # silently disable the fit filter and wave every job through.
                    v = False
                return (c, v)

            with ThreadPoolExecutor(max_workers=self.ai_workers) as ex:
                for c, verdict in ex.map(judge, candidates):
                    rec, title, company, location, term, url, _desc = c
                    self._audit_ai(verdict, title, company, location, term, url)  # main thread
                    if verdict:
                        records.append(rec)
                        stats["kept"] += 1
                    else:
                        stats["ai_skipped"] += 1
        else:
            for c in candidates:
                records.append(c[0])
                stats["kept"] += 1

        return records, stats

    def save(self, records):
        with open(self.json_output_file, "w", encoding="utf-8") as f:
            json.dump(records, f, indent=2, ensure_ascii=False)
        print(f"\nSaved {len(records)} external jobs -> {self.json_output_file}")


def load_config(path="config.yaml"):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def main():
    print("=" * 64)
    print("External Job Collector (logged-out — no LinkedIn account signal)")
    print("=" * 64)
    params = load_config()
    collector = ExternalJobCollector(params)
    print(f"Sources: {collector.sources} | results/search: {collector.results_wanted} | "
          f"job_type: {collector.job_type} | hours_old: {collector.hours_old}")
    print(f"AI job-fit filter: {'ON' if collector.ai and collector.ai._client else 'OFF'} | "
          f"company-size filter: {'ON' if collector.enable_company_size_filter else 'OFF'}\n")

    records, stats = collector.collect()
    collector.save(records)

    print("\n--- summary ---")
    for k, v in stats.items():
        print(f"  {k}: {v}")
    new_added = stats.get("kept", 0)
    print(f"  >> new this run: {new_added} | TOTAL in store: {len(records)}")
    print("=" * 64)


if __name__ == "__main__":
    main()
