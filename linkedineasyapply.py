import time, random, csv, pyautogui, traceback, os, re, sys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException
from selenium.common.exceptions import StaleElementReferenceException
from selenium.common.exceptions import NoSuchElementException
from selenium.common.exceptions import ElementNotInteractableException
from selenium.common.exceptions import ElementClickInterceptedException
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select
from datetime import date, datetime
from itertools import product
from pypdf import PdfReader
from openai import OpenAI


# --- geo applicability ------------------------------------------------------
# The candidate works from India. An ATS "location" is the single most reliable
# signal of whether they can actually hold the role, and it is often the ONLY
# signal: a listing of "Remote, US" usually never restates the restriction in its
# description, so an LLM reading the description alone waves it through.
# Records are TAGGED rather than dropped, so the cut stays visible and tunable.
_GEO_INDIA = re.compile(
    r"\bindia\b|bengaluru|bangalore|hyderabad|mumbai|new delhi|\bdelhi\b|noida|"
    r"gurgaon|gurugram|pune|chennai|kolkata|ahmedabad|kochi|coimbatore|jaipur|"
    r"telangana|karnataka|maharashtra|tamil nadu", re.I)
# Loose form, for LOCATION strings only ("Remote, Global", "Remote International").
_GEO_GLOBAL = re.compile(
    r"\b(worldwide|global|globally|anywhere|international|any country|any location|"
    r"fully distributed|work from anywhere)\b", re.I)
# STRICT form, for DESCRIPTIONS. Bare "global"/"globally" is useless here: almost every
# company blurb says "our global team", which would flip every country-locked role to
# reachable. Only phrases about where a person may WORK FROM count.
_GEO_GLOBAL_DESC = re.compile(
    r"(work from anywhere|anywhere in the world|from any country|hire (?:people )?globally|"
    r"hiring globally|globally distributed team|no location requirement|"
    r"any time ?zone|remote from anywhere|open to candidates worldwide|"
    r"candidates (?:from )?anywhere)", re.I)
# Regions that CONTAIN India, so they remain applicable.
# Regions that CONTAIN India. EMEA does NOT (Europe/Middle East/Africa), so it is
# deliberately absent here and falls through to the country check below.
_GEO_INDIA_REGION = re.compile(r"\b(asia|apac|asia[- ]pacific|india)\b", re.I)
_GEO_COUNTRY = re.compile(
    r"\b(u\.?s\.?a?|united states|canada|uk|united kingdom|england|scotland|ireland|"
    r"germany|france|spain|italy|poland|portugal|netherlands|belgium|sweden|norway|"
    r"denmark|finland|switzerland|austria|australia|new zealand|singapore|japan|korea|"
    r"china|brazil|mexico|colombia|argentina|chile|israel|uae|dubai|namer|latam|"
    r"americas|europe|european union|emea)\b", re.I)
# Bare city names that imply a country (ATS listings often omit the country).
_GEO_CITIES = re.compile(
    r"\b(san francisco|san mateo|palo alto|mountain view|sunnyvale|san jose|"
    r"los angeles|seattle|portland|denver|austin|dallas|houston|chicago|columbus|"
    r"boston|cambridge, ma|new york|nyc|brooklyn|washington|atlanta|miami|"
    r"st\.? petersburg|philadelphia|phoenix|toronto|vancouver|montreal|london|"
    r"manchester|dublin|paris|berlin|munich|hamburg|amsterdam|barcelona|madrid|"
    r"lisbon|warsaw|krakow|stockholm|helsinki|oslo|copenhagen|zurich|vienna|"
    r"tel aviv|sydney|melbourne|tokyo|seoul|shanghai|beijing)\b", re.I)
_US_STATE_SUFFIX = re.compile(r",\s*(A[KLRZ]|C[AOT]|D[CE]|FL|GA|HI|I[ADLN]|K[SY]|LA|"
                              r"M[ADEINOST]|N[CDEHJMVY]|O[HKR]|PA|RI|S[CD]|T[NX]|UT|"
                              r"V[AT]|W[AIVY])\b")


def classify_geo(location, description=""):
    """Bucket a posting by whether a candidate in India could hold it.

    Returns one of: 'india', 'global', 'india_region', 'country_locked', 'unknown'.
    Only 'country_locked' is clearly out of reach.
    """
    loc = (location or "").strip()
    desc = description or ""
    if not loc:
        return "global" if _GEO_GLOBAL_DESC.search(desc[:4000]) else "unknown"
    if _GEO_INDIA.search(loc):
        return "india"
    if _GEO_GLOBAL.search(loc):
        return "global"
    if _GEO_INDIA_REGION.search(loc):
        return "india_region"
    if _GEO_COUNTRY.search(loc) or _GEO_CITIES.search(loc) or _US_STATE_SUFFIX.search(loc):
        # Only an explicit statement about where you may WORK FROM overrides the label.
        return "global" if _GEO_GLOBAL_DESC.search(desc[:4000]) else "country_locked"
    if loc.lower() in ("remote", "remote position", "remote - multiple locations"):
        return "global"
    return "unknown"


class DailyLimitReached(Exception):
    """Raised when LinkedIn shows its daily Easy Apply cap ('We limit daily
    submissions ... apply tomorrow' + a disabled Easy Apply button). Once this
    appears, every further job is blocked, so it propagates up to
    start_applying(), which aborts the whole run cleanly instead of grinding
    through hundreds of guaranteed failures."""
    pass

class RunQuotaReached(Exception):
    """This run has submitted its share for the slot.

    The daily cap alone produced a burst: thirty applications went out in 65
    minutes, so capacity returned in that same 65-minute window a day later and
    the 10:00 and 14:00 slots both found nothing to do. Half the schedule was idle
    by construction, and the submissions arrived in exactly the shape that got
    this account throttled twice. Spreading them across the slots fixes both."""
    pass


class SelfImposedLimitReached(Exception):
    """Raised when the run hits the user's OWN `dailyApplicationLimit`. Stopping
    voluntarily, well short of LinkedIn's cap, is the main defence against the
    anti-bot throttle this account has already tripped twice."""
    pass


class BrowserGone(Exception):
    """The browser window or driver session has died — closed by hand, crashed, or
    killed by a Chrome update.

    Every subsequent Selenium call then fails identically. Without this the run
    ground through all 25 jobs on the page over 23 minutes, reported "submitted
    nothing", and gave no hint that the browser was the problem. Fail fast and say
    what actually happened.
    """
    pass


class NoMoreJobs(Exception):
    """A search page yielded no (further) results. Must propagate out of
    apply_jobs() so start_applying() advances to the next search term; when it was
    swallowed by a generic handler the bot paged forever over empty results."""
    pass


# Generic, candidate-agnostic job-fit criteria. The candidate's actual background
# comes from their resume/profile (passed as the user message), so this contains
# NO personal details. Override per-user via config `jobPreferences.criteria`.
DEFAULT_FIT_CRITERIA = """Use the candidate's resume/profile (in the user message) as the source of truth for their background, skills and seniority.

DECISION ORDER — evaluate in order:
1) REMOTE — HARD REQUIREMENT. If the role is not fully remote (hybrid/onsite/relocation-required), SKIP. Remote-from-anywhere is fine.
2) STRONG-FIT OVERRIDE — takes precedence over the years rule in (3). APPLY even if the posting asks for several more years than the candidate has, when the role's CORE is an exceptional match to the candidate's demonstrated production stack (per their resume). An excellent skills match outweighs a higher years number.
3) YEARS — for roles that are NOT a strong-fit per (2): SKIP if the role requires materially more experience than the candidate has, or is titled Staff/Principal/Lead/Manager/Director/Head-of/VP.
4) MANAGEMENT — SKIP people-management roles (managing direct reports) unless the resume shows that experience.
5) SCOPE — SKIP roles clearly outside the candidate's field/target roles and not adjacent to their skills, roles needing deep domain expertise the candidate lacks, and PhD-required research/postdoctoral roles.

Otherwise APPLY — including entry/early-career/associate roles, and any remote role in the candidate's field where they meet ~60% of the requirements or have clearly transferable experience.
Be DECISIVE. Don't hedge. Salary mismatch alone is NOT a reason to skip."""


class AIResponseGenerator:
    def __init__(self, api_key, personal_info, experience, languages, resume_path, text_resume_path=None, debug=False, job_fit_model="gpt-4.1", job_preferences=None, compensation=None, default_currency="INR"):
        self.personal_info = personal_info
        # Compensation is currency-tagged so the numeric fallback never answers a USD
        # question with an INR figure (or vice versa).
        self.compensation = compensation or {}
        self.default_currency = (default_currency or "INR").upper()
        self.experience = experience
        self.languages = languages
        self.pdf_resume_path = resume_path
        self.text_resume_path = text_resume_path
        self._resume_content = None
        # Bound every API call. The SDK defaults to a 600s read timeout with 2
        # retries — up to half an hour per call — and the bot makes one fit
        # evaluation per job plus one per unanswered question. A stalled connection
        # after the Mac wakes is enough to hang a whole run for up to two hours,
        # logging nothing because the call blocks rather than fails. These calls normally return in one to three seconds.
        self._client = (OpenAI(api_key=api_key, timeout=30.0, max_retries=2)
                       if api_key else None)
        self.debug = debug
        # Model used for job-fit evaluation; configurable so large-scale runs can
        # use a cheaper model (e.g. gpt-4o-mini) for cost/throughput.
        self.job_fit_model = job_fit_model or "gpt-4.1"
        # Per-user job-fit preferences (config `jobPreferences`); keeps the prompt
        # personalizable WITHOUT editing code. `criteria` overrides DEFAULT_FIT_CRITERIA.
        self.job_preferences = job_preferences or {}
    @property
    def resume_content(self):
        if self._resume_content is None:
            # First try to read from text resume if available
            if self.text_resume_path:
                try:
                    with open(self.text_resume_path, 'r', encoding='utf-8') as f:
                        self._resume_content = f.read()
                        print("Successfully loaded text resume")
                        return self._resume_content
                except Exception as e:
                    print(f"Could not read text resume: {str(e)}")

            # Fall back to PDF resume if text resume fails or isn't available
            try:
                content = []
                reader = PdfReader(self.pdf_resume_path)
                for page in reader.pages:
                    content.append(page.extract_text())
                self._resume_content = "\n".join(content)
                print("Successfully loaded PDF resume")
            except Exception as e:
                print(f"Could not extract text from resume PDF: {str(e)}")
                self._resume_content = ""
        return self._resume_content

    def _build_context(self):
        # Salary info, ALWAYS currency-tagged. Untagged numbers are how an INR figure
        # ends up in a USD field.
        current_compensation = self.experience.get('currentCompensation', 'Not specified')
        expected_compensation = self.experience.get('expectedCompensation', 'Not specified')
        if current_compensation != 'Not specified':
            current_compensation = f"{current_compensation} {self.default_currency}"
        if expected_compensation != 'Not specified':
            expected_compensation = f"{expected_compensation} {self.default_currency}"
        comp_lines = []
        for code, table in (self.compensation or {}).items():
            if isinstance(table, dict):
                parts = [f"{k}={v} {str(code).upper()}" for k, v in table.items() if v is not None]
                if parts:
                    comp_lines.append("        - " + ", ".join(parts))
        comp_block = ("\n".join(comp_lines)) if comp_lines else "        - (none configured)"
        
        return f"""
        Personal Information:
        - Name: {self.personal_info['First Name']} {self.personal_info['Last Name']}
        - Current Role: {self.experience.get('currentRole', '')}
        - Skills: {', '.join([k for k in self.experience.keys() if k not in ['currentCompensation', 'expectedCompensation', 'default']])}
        - Languages: {', '.join(f'{lang}: {level}' for lang, level in self.languages.items())}
        - Professional Summary: {self.personal_info.get('MessageToManager', '')}
        - Current Compensation/CTC: {current_compensation}
        - Expected Compensation/CTC: {expected_compensation}
        - Compensation by currency (use the one the QUESTION asks for):
{comp_block}

        Resume Content (Give the greatest weight to this information, if specified):
        {self.resume_content}
        
        Note: For salary/CTC questions, use the compensation information provided above. 
        Current compensation refers to current salary/CTC, expected compensation refers to desired salary/CTC.
        """

    def generate_response(self, question_text, response_type="text", options=None, max_tokens=100):
        """
        Generate a response using OpenAI's API
        
        Args:
            question_text: The application question to answer
            response_type: "text", "numeric", or "choice"
            options: For "choice" type, a list of tuples containing (index, text) of possible answers
            max_tokens: Maximum length of response
            
        Returns:
            - For text: Generated text response or None
            - For numeric: Integer value or None
            - For choice: Integer index of selected option or None
        """
        if not self._client:
            return None
            
        try:
            context = self._build_context()
            
            system_prompt = {
                "text": "You are a helpful assistant answering job application questions professionally and concisely. Use the candidate's background information and resume to personalize responses. For salary/CTC questions, use the compensation information provided in the context.",
                "numeric": "You are a helpful assistant providing numeric answers to job application questions. For salary/CTC questions, answer IN THE CURRENCY THE QUESTION ASKS FOR, using the 'Compensation by currency' table in the context; if that currency is not listed, convert from the listed figures at a realistic market rate for the role rather than copying a number from another currency. For experience questions, use the years of experience listed. Provide only a single number as your response, with no currency symbol, separators or explanation.",
                "choice": "You are a helpful assistant selecting the most appropriate answer choice for job application questions. Based on the candidate's background, select the best option by returning only its index number. No explanation needed."
            }[response_type]

            user_content = f"Using this candidate's background and resume:\n{context}\n\nPlease answer this job application question: {question_text}"
            if response_type == "choice" and options:
                options_text = "\n".join([f"{idx}: {text}" for idx, text in options])
                user_content += f"\n\nSelect the most appropriate answer by providing its index number from these options:\n{options_text}"

            response = self._client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content}
                ],
                max_tokens=max_tokens,
                temperature=0.7
            )
            
            answer = response.choices[0].message.content.strip()
            print(f"AI response: {answer}")  # TODO: Put logging behind a debug flag
            
            if response_type == "numeric":
                # Extract first number from response
                numbers = re.findall(r'\d+', answer)
                if numbers:
                    return int(numbers[0])
                return 0
            elif response_type == "choice":
                # Extract the index number from the response
                numbers = re.findall(r'\d+', answer)
                if numbers and options:
                    index = int(numbers[0])
                    # Ensure index is within valid range
                    if 0 <= index < len(options):
                        return index
                return None  # Return None if the index is not within the valid range
                
            return answer
            
        except Exception as e:
            print(f"Error using AI to generate response: {str(e)}")
            return None

    def evaluate_job_fit(self, job_title, job_description):
        """
        Evaluate whether a job is worth applying to based on the candidate's experience and the job requirements
        
        Args:
            job_title: The title of the job posting
            job_description: The full job description text
            
        Returns:
            bool: True if should apply, False if should skip
        """
        if not self._client:
            return True  # Proceed with application if AI not available
            
        try:
            context = self._build_context()
            
            # Candidate-agnostic prompt: criteria come from config (jobPreferences.criteria)
            # or the generic default; the candidate's background comes from their resume in
            # `context` below. No personal details are hardcoded here, so it's shareable.
            criteria = self.job_preferences.get("criteria") or DEFAULT_FIT_CRITERIA
            system_prompt = (
                "You are evaluating whether a job posting is a good fit for a candidate, "
                "using the candidate's resume/profile (in the user message) and the criteria "
                "below. Decide APPLY or SKIP.\n\n" + criteria
            )
            
            if self.debug:
                system_prompt += """
                You MUST start your response with exactly one of these two lines:
                DECISION: APPLY
                DECISION: SKIP

                After that line, on subsequent lines, provide your reasoning for each requirement.
                The DECISION line must come FIRST, before any reasoning."""
            else:
                # Always ask for a short reason, not just the verdict. Full debug mode
                # dumps the entire prompt per job and is far too heavy to leave on, so
                # with it off every skip was unexplained — 212 of them, all on jobs the
                # candidate could actually hold, with no way to tell good filtering from
                # over-filtering.
                system_prompt += ("Answer on one line as: APPLY - <reason> or "
                                  "SKIP - <reason>. Keep the reason under 15 words and "
                                  "name the rule number that decided it.")

            user_content = f"Job: {job_title}\n{job_description}\n\nCandidate:\n{context}"

            if self.debug:
                print("\n===== AI JOB FIT PROMPT =====")
                print("--- System ---")
                print(system_prompt)
                print("--- User ---")
                print(user_content)
                print("===== END PROMPT =====\n")

            response = self._client.chat.completions.create(
                model=self.job_fit_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content}
                ],
                # Non-debug needs enough tokens for the full word "APPLY"/"SKIP"
                # (they tokenize to ~2 tokens); max_tokens=1 truncates to "AP"/"SK"
                # and the verdict fails to parse, silently defaulting to APPLY.
                max_tokens=1000 if self.debug else 60,
                temperature=0.2  # Lower temperature for more consistent decisions
            )

            answer = response.choices[0].message.content.strip()
            print(f"AI evaluation: {answer}")

            # Robust parse: find the first standalone APPLY or SKIP token, regardless of
            # surrounding whitespace/punctuation/preamble. FAILS CLOSED: an unparseable
            # verdict SKIPs, because this filter is the primary remote-only gate.
            tokens = re.findall(r'\b(APPLY|SKIP)\b', answer.upper())
            if not tokens:
                print("AI evaluation: could not parse verdict -> SKIP (fail closed)")
                return False
            if not self.debug:
                # One line per decision, so the filter stays auditable without the
                # weight of a full prompt dump.
                reason = re.sub(r"^\W*(APPLY|SKIP)\W*", "", answer, flags=re.I).strip()
                print(f"AI reason [{tokens[0]}]: {reason[:160] or '(none given)'}")
            return tokens[0] == 'APPLY'

        except Exception as e:
            # FAIL CLOSED. This used to return True, so one API error (quota, rate limit,
            # outage) silently switched the job-fit filter OFF for the rest of the run and
            # the bot applied to everything f_WT=2 let through. A missed job is cheap; a
            # burst of off-target applications on a real account is not.
            print(f"Error evaluating job fit: {str(e)} -> SKIP (fail closed)")
            return False

# Titles where a blacklisted word does NOT mean seniority. "Member of Technical
# Staff" is the standard individual-contributor engineer title at OpenAI,
# Perplexity and similar labs — not a Staff-level role — and blocking on
# "Staff" excluded exactly the best-fitting AI jobs in the pipeline.
_SENIORITY_EXCEPTIONS = (
    "member of technical staff",
    "technical staff member",
    "members of technical staff",
)


def title_is_blacklisted(title, blacklist):
    """True when a title token matches the blacklist, allowing for the exceptions."""
    t = (title or "").lower()
    for phrase in _SENIORITY_EXCEPTIONS:
        if phrase in t:
            t = t.replace(phrase, " ")
    tokens = t.split()
    return any((w or "").lower() in tokens for w in (blacklist or []))


def _is_browser_gone(exc):
    """True when the exception means the browser/session is unusable, not that this
    one element misbehaved."""
    text = str(exc).lower()
    return any(marker in text for marker in (
        "no such window", "target window already closed", "web view not found",
        "chrome not reachable", "disconnected: not connected to devtools",
        "invalid session id", "session deleted", "browser has closed"))


class LinkedinEasyApply:
    def __init__(self, parameters, driver):
        self.browser = driver
        self.email = parameters['email']
        self.password = parameters['password']
        self.openai_api_key = parameters.get('openaiApiKey', '')  # Get API key with empty default
        self.disable_lock = parameters['disableAntiLock']
        self.company_blacklist = parameters.get('companyBlacklist', []) or []
        self.title_blacklist = parameters.get('titleBlacklist', []) or []
        self.poster_blacklist = parameters.get('posterBlacklist', []) or []
        self.positions = parameters.get('positions', [])
        self.locations = parameters.get('locations', [])
        self.residency = parameters.get('residentStatus', [])
        self.base_search_url = self.get_base_search_url(parameters)
        self.file_name = "output"
        # --- volume control -------------------------------------------------
        # LinkedIn throttles accounts that submit heavily ("we limit daily
        # submissions ... apply tomorrow"); this account has hit that wall twice.
        # Stopping voluntarily below their cap is what keeps it usable across a
        # multi-week campaign. 0 disables the self-imposed cap.
        self.daily_limit = int(parameters.get('dailyApplicationLimit', 0) or 0)
        self.submitted_today = 0
        # One staffing agency can post dozens of near-identical listings and absorb the
        # whole daily budget; 30 applications across 30 employers is worth far more than
        # 30 to one agency. 0 disables.
        self.per_company_limit = int(parameters.get('maxApplicationsPerCompany', 0) or 0)
        self.company_counts = {}
        # Share of the daily cap any one run may take. 0 = no per-run limit.
        self.per_run_limit = int(parameters.get('maxApplicationsPerRun', 0) or 0)
        self.run_submitted = 0
        # Per-run tallies, always maintained (submitted_today only moves when a cap is
        # configured). main.py writes these to last_run.json so a scheduled run that
        # quietly did nothing is detectable instead of looking like success.
        # Why the run stopped, so main.py can tell an expected halt (our own cap) from
        # a suspicious one (zero applications because something upstream broke).
        self.stopped_reason = None
        self.session_applied = 0
        self.session_failed = 0
        self.session_skipped = 0
        self.unprepared_questions_file_name = "unprepared_questions"
        self.output_file_directory = parameters['outputFileDirectory']
        # --- don't re-walk jobs already applied to ---------------------------
        # seen_jobs used to be in-memory only, so every run re-visited jobs that
        # were already submitted and burned budget on "submitted earlier" no-ops.
        self.seen_jobs = (self._load_seen_jobs()
                          if parameters.get('skipPreviouslySeenJobs', True) else [])
        self.resume_dir = parameters['uploads']['resume']
        # Fail LOUD if the resume file is missing — otherwise applications submit resume-less.
        if not os.path.exists(self.resume_dir):
            print(f"⚠⚠ RESUME NOT FOUND at '{self.resume_dir}'. Applications may submit WITHOUT a resume. "
                  f"Fix uploads.resume in config.yaml before a live run.")
        self.text_resume = parameters.get('textResume', '')
        if 'coverLetter' in parameters['uploads']:
            self.cover_letter_dir = parameters['uploads']['coverLetter']
        else:
            self.cover_letter_dir = ''
        self.checkboxes = parameters.get('checkboxes', [])
        self.university_gpa = parameters['universityGpa']
        self.education = parameters.get('education', {}) or {}
        self.salary_minimum = int(parameters['salaryMinimum'])
        self.current_salary = int(parameters.get('currentSalary', parameters['salaryMinimum']))
        # Currency-aware compensation. The legacy fields above are a SINGLE set of
        # numbers with no currency attached, so an INR figure (e.g. 2000000) was typed
        # straight into a USD field, where it reads as $2.8M and auto-rejects you.
        # config `compensation:` maps CURRENCY -> {current, expected, minimum}.
        self.compensation = parameters.get('compensation', {}) or {}
        # defaultCurrency = your HOME market (used when the posting's country is
        # unknown/ambiguous). foreignCurrency = used when the posting is clearly
        # outside it. An explicit marker in the question text still overrides both.
        self.default_currency = str(parameters.get('defaultCurrency', 'INR')).upper()
        self.foreign_currency = str(parameters.get('foreignCurrency', 'USD')).upper()
        self.home_country_markers = tuple(
            m.lower() for m in (parameters.get('homeCountryMarkers')
                                or self.DEFAULT_HOME_MARKERS))
        # Location of the job currently being applied to; set in apply_jobs() and read
        # by the currency detector so salary answers match the posting's market.
        self.current_job_location = ''
        self.notice_period = int(parameters['noticePeriod'])
        self.languages = parameters.get('languages', [])
        self.experience = parameters.get('experience', [])
        self.personal_info = parameters.get('personalInfo', [])
        self.eeo = parameters.get('eeo', [])
        self.experience_default = int(self.experience['default'])
        self.experience_aliases = self._build_experience_aliases(self.experience)
        self.debug = parameters.get('debug', False)
        self.debug_company_size = parameters.get('debugCompanySize', False)
        self.evaluate_job_fit = parameters.get('evaluateJobFit', True)
        # Drop postings whose location names a country/city you cannot work from,
        # without spending an AI call on them.
        self.geo_filter = parameters.get('geoFilter', True)
        self.enable_company_size_filter = parameters.get('enableCompanySizeFilter', False)
        self.company_size_filter = parameters.get('companySizeFilter', {})
        # Safety/ops flags:
        #  dryRun          -> fill applications but NEVER click final Submit (no real applications).
        #  interactiveLogin-> allow the input() pause for security checks only when a human is at the console.
        self.dry_run = parameters.get('dryRun', False)
        self.interactive = parameters.get('interactiveLogin', True)
        # interactiveLogin was set False in config.yaml to stop a SCHEDULED run hanging
        # forever on an input() prompt nobody would answer. But it is ONE flag shared by
        # scheduled and manual runs, and the sys.stdin.isatty() checks below already make
        # background runs safe on their own -- launchd gives them no terminal. So False
        # bought nothing and silently gagged the only person who can clear a challenge.
        # Three weeks of runs no-opped behind it. Never let that be silent again.
        if not self.interactive and sys.stdin.isatty():
            print("\n\u26a0 interactiveLogin is False in config.yaml, but you ARE at a terminal.\n"
                  "  This run cannot sign in and cannot pause for a LinkedIn security\n"
                  "  challenge, so it can only no-op. Scheduled runs are already protected\n"
                  "  by sys.stdin.isatty(); this flag adds no safety and only disables you.\n"
                  "  Set `interactiveLogin: True` in config.yaml.\n")
        self.ai_response_generator = AIResponseGenerator(
            api_key=self.openai_api_key,
            personal_info=self.personal_info,
            experience=self.experience,
            languages=self.languages,
            resume_path=self.resume_dir,
            text_resume_path=self.text_resume,
            debug=self.debug,
            job_fit_model=parameters.get('jobFitModel', 'gpt-4.1'),
            job_preferences=parameters.get('jobPreferences', {}),
            compensation=self.compensation,
            default_currency=self.default_currency
        )

    def _history_path(self):
        return os.path.join(self.output_file_directory or '.', 'output.csv')

    def _read_history(self):
        """Yield (link, status, timestamp) from output.csv. Legacy rows written before
        the status column existed yield status ''."""
        path = self._history_path()
        if not os.path.exists(path):
            return
        try:
            with open(path, 'r', newline='', encoding='utf-8', errors='ignore') as f:
                for row in csv.reader(f):
                    if len(row) >= 3:
                        yield row[2], (row[6] if len(row) >= 7 else ''), (row[5] if len(row) >= 6 else '')
        except Exception as e:
            print(f"Could not read application history ({type(e).__name__}: {e}); continuing.")

    def _read_history_rows(self):
        path = self._history_path()
        if not os.path.exists(path):
            return []
        try:
            with open(path, 'r', newline='', encoding='utf-8', errors='ignore') as f:
                return list(csv.reader(f))
        except Exception:
            return []

    def _load_seen_jobs(self):
        """Links already submitted to in earlier runs, skipped without a page visit.
        Failures are deliberately NOT included — those are worth retrying. Legacy rows
        (no status) are treated as seen; they are months old and stale."""
        seen = {link for link, status, _ in self._read_history()
                if link and status in ('applied', 'already_applied', '')}
        if seen:
            print(f"Loaded {len(seen)} previously-applied job links; they will be skipped.")
        return list(seen)

    @staticmethod
    def _within_window(ts, hours=24):
        """True if an output.csv timestamp falls inside the trailing window.

        Deliberately a ROLLING window, not the calendar day. A calendar-day cap resets
        at local midnight, so a run finishing at 23:50 and another starting at 00:05
        could submit two full days' worth within minutes — the precise burst pattern
        that got this account throttled. LinkedIn's own cap also resets on ~24h.
        """
        try:
            stamp = datetime.fromisoformat((ts or '').strip())
        except (TypeError, ValueError):
            return False
        return (datetime.now() - stamp).total_seconds() < hours * 3600

    def _count_by_company_today(self):
        """{company_lower: submissions in the trailing 24h}; survives restarts."""
        counts = {}
        for row in self._read_history_rows():
            if len(row) >= 7 and row[6] == 'applied' and self._within_window(row[5]):
                key = (row[0] or '').strip().lower()
                counts[key] = counts.get(key, 0) + 1
        return counts

    def _count_submitted_today(self):
        """Real submissions in the trailing 24h. Only status 'applied' counts — dry runs
        are tagged 'dry_run' and failures go to failed.csv, so neither inflates the cap."""
        return sum(1 for _, status, ts in self._read_history()
                   if status == 'applied' and self._within_window(ts))

    def login(self):
        try:
            # Check if the "chrome_bot" directory exists
            print("Attempting to restore previous session...")
            if os.path.exists("chrome_bot"):
                self.browser.get("https://www.linkedin.com/feed/")
                time.sleep(random.uniform(5, 10))

                # Substring, not equality: LinkedIn appends tracking params, so an
                # exact compare against ".../feed/" treated a perfectly good session
                # as logged out and triggered a needless sign-in every run.
                if "linkedin.com/feed" not in self.browser.current_url:
                    print("Feed page not loaded, proceeding to login.")
                    self._attempt_credential_login()
            else:
                print("No session found, proceeding to login.")
                self._attempt_credential_login()

        except TimeoutException:
            print("Timeout occurred, checking for security challenges...")
            self.security_check()

        # Whatever happened above, do not continue unless we are genuinely signed in.
        # Previously a failed sign-in fell through to the job search, which then found
        # nothing on what was really a login wall and reported "Job applications on
        # this page have been successfully completed" with zero jobs. A run that
        # cannot log in has to fail loudly, because a silent one looks like a day
        # with no matching jobs.
        self.browser.get("https://www.linkedin.com/feed/")
        time.sleep(random.uniform(3, 6))
        if "linkedin.com/feed" not in self.browser.current_url:
            # When a human is at the terminal this BLOCKS on input() until they have
            # cleared the challenge, so by the time it returns we may well be signed
            # in. Re-check before giving up -- the old code raised unconditionally on
            # the very next line, throwing away a challenge the user had just solved.
            self.security_check()
            self.browser.get("https://www.linkedin.com/feed/")
            time.sleep(random.uniform(3, 6))
        if "linkedin.com/feed" not in self.browser.current_url:
            raise SystemExit(
                "login: not signed in after the attempt (landed on "
                f"{self.browser.current_url.split('?')[0]}). Run `python main.py` from "
                "your own terminal once to sign in and clear any verification step.")
        print("Signed in to LinkedIn.")

    def security_check(self):
        current_url = self.browser.current_url
        page_source = self.browser.page_source

        # '/checkpoint/challenge/' MISSED the live CAPTCHA. LinkedIn serves it from
        # '/checkpoint/challengesV2/' -- the segment is "challengeS", so the trailing
        # slash in the old pattern never matched. The challenge therefore went
        # undetected, the human sitting at the terminal was never offered the pause,
        # and the run exited instead. Match the stem, case-insensitively.
        low_url = (current_url or '').lower()
        low_src = (page_source or '').lower()
        url_markers = ('/checkpoint/challenge', '/checkpoint/chall')
        src_markers = ('security check', 'quick verification', 'app challenge',
                       'verify your identity', "let us know it's you")
        if any(m in low_url for m in url_markers) or any(m in low_src for m in src_markers):
            msg = "LinkedIn SECURITY CHECK / verification detected."
            if self.interactive and sys.stdin.isatty():
                input(f"{msg} Complete it in the browser, then press Enter here...")
                time.sleep(random.uniform(5.5, 10.5))
            else:
                # Non-interactive (background/cloud): don't hang forever — exit cleanly with guidance.
                print(f"⚠ {msg} Cannot proceed unattended. Run `python main.py` in YOUR terminal once "
                      f"to complete login/2FA (the session is then reused for future runs). Exiting.")
                raise SystemExit("security_check: manual login required (non-interactive session)")

    def _attempt_credential_login(self):
        """Sign in with the stored credentials — but only when a human is present.

        Since Nov 2026 LinkedIn answers an automated sign-in with a CAPTCHA
        ("/checkpoint/challengesV2/", titled "LinkedIn App Challenge") that no
        unattended run can clear. Submitting credentials anyway would just fail the
        challenge on every scheduled slot — four a day here — and a pile of failed
        challenges is what turns a dead session into a restricted account.

        So a background run stops here instead, cheaply and without touching the
        login form. Once someone signs in by hand the session is reused from
        chrome_bot/ and scheduled runs carry on as normal, which means the scheduler
        can stay armed through a dead session without doing any harm.
        """
        if not (self.interactive and sys.stdin.isatty()):
            raise SystemExit(
                "login: the saved LinkedIn session has expired. An unattended run "
                "will not submit credentials, because LinkedIn answers automated "
                "sign-ins with a CAPTCHA and repeated failures put the account at "
                "risk. Run `python main.py` from your own terminal once, solve the "
                "challenge, and scheduled runs will resume using that session.")
        self.load_login_page_and_login()

    def load_login_page_and_login(self):
        """Sign in on the current LinkedIn login page.

        LinkedIn rebuilt this page in Nov 2026: id="username", id="password" and
        .btn__primary--large are all gone, replaced by generated React ids such as
        `_R_e3ppriejj35656j6_` and hashed class names such as `ekfj5d`. Those change
        per build, so nothing may key off them. Field *type* and the button's visible
        *label* are part of the page's meaning rather than its styling, and survive.

        The page also ships two copies of the form (one is an inert duplicate), so
        every lookup filters on is_displayed() and takes the first visible match.
        """
        self.browser.get("https://www.linkedin.com/login")

        def first_visible(css):
            for el in self.browser.find_elements(By.CSS_SELECTOR, css):
                if el.is_displayed() and el.is_enabled():
                    return el
            return None

        WebDriverWait(self.browser, 20).until(
            lambda _: first_visible("input[type='email']") is not None)

        email_field = first_visible("input[type='email']")
        password_field = first_visible("input[type='password']")
        if email_field is None or password_field is None:
            raise NoSuchElementException(
                "Login form has changed again: no visible email/password input")

        email_field.send_keys(self.email)
        password_field.send_keys(self.password)

        submit = None
        for btn in self.browser.find_elements(By.CSS_SELECTOR, "button[type='submit'], button"):
            try:
                if btn.is_displayed() and btn.text.strip().lower() in ("sign in", "log in", "continue"):
                    submit = btn
                    break
            except StaleElementReferenceException:
                continue
        if submit is None:
            raise NoSuchElementException("Login form has changed again: no visible Sign in button")
        submit.click()

        # Deliberately long: a slow sign-in that is still progressing must not be
        # mistaken for a failure, because the caller treats a failure as "needs a
        # human" and gives up the whole run.
        WebDriverWait(self.browser, 30).until(
            EC.url_contains("linkedin.com/feed")
        )

        time.sleep(random.uniform(5, 10))

    def start_applying(self):
        searches = list(product(self.positions, self.locations))
        random.shuffle(searches)

        # Earlier runs today count toward the cap, so restarting the script cannot be
        # used (accidentally) to blow past it.
        if self.per_company_limit:
            self.company_counts = self._count_by_company_today()
        if self.daily_limit:
            self.submitted_today = self._count_submitted_today()
            print(f"Self-imposed cap: {self.daily_limit} per rolling 24h "
                  f"({self.submitted_today} already submitted in the last 24h).")
            if self.submitted_today >= self.daily_limit:
                print(f"Cap of {self.daily_limit} already reached in the last 24h — "
                      f"nothing to do. Try again later.")
                self.stopped_reason = 'self_cap'
                return

        page_sleep = 0
        minimum_time = 60 * 2  # minimum time bot should run before taking a break
        minimum_page_time = time.time() + minimum_time

        for (position, location) in searches:
            location_url = "&location=" + location
            job_page_number = -1

            print("Starting the search for " + position + " in " + location + ".")

            try:
                while True:
                    page_sleep += 1
                    job_page_number += 1
                    print("Going to job page " + str(job_page_number))
                    self.next_job_page(position, location_url, job_page_number)
                    time.sleep(random.uniform(1.5, 3.5))
                    print("Starting the application process for this page...")
                    self.apply_jobs(location)
                    print("Job applications on this page have been successfully completed.")

                    time_left = minimum_page_time - time.time()
                    if time_left > 0:
                        print("Sleeping for " + str(time_left) + " seconds.")
                        time.sleep(time_left)
                        minimum_page_time = time.time() + minimum_time
                    if page_sleep % 5 == 0:
                        sleep_time = random.randint(180, 300)  # Changed from 500, 900 {seconds}
                        print("Sleeping for " + str(sleep_time / 60) + " minutes.")
                        time.sleep(sleep_time)
                        page_sleep += 1
            except BrowserGone as e:
                self.stopped_reason = 'browser_gone'
                print("\n" + "=" * 64)
                print(f"🛑 BROWSER WINDOW GONE — {e}")
                print("   Every further action would fail the same way, so the run is")
                print("   stopping. The window was closed, crashed, or was killed by a")
                print("   Chrome update. Nothing is wrong with the bot itself.")
                print("=" * 64)
                raise
            except RunQuotaReached:
                self.stopped_reason = 'run_quota'
                print("\n" + "=" * 64)
                print(f"✔ This run's share is done ({self.run_submitted}/{self.per_run_limit}).")
                print(f"   {self.submitted_today}/{self.daily_limit} used today; the next "
                      f"scheduled slot takes the rest.")
                print("=" * 64)
                return
            except SelfImposedLimitReached:
                self.stopped_reason = 'self_cap'
                print("\n" + "=" * 64)
                print(f"✋ Self-imposed daily cap reached ({self.submitted_today}/{self.daily_limit}).")
                print("   Stopping well short of LinkedIn's own limit to keep the account healthy.")
                print("=" * 64)
                return
            except NoMoreJobs as e:
                print(f"{e} Moving to the next search.")
            except DailyLimitReached:
                self.stopped_reason = 'linkedin_cap'
                print("\n" + "=" * 64)
                print("🛑 LinkedIn DAILY APPLICATION LIMIT reached ('apply tomorrow').")
                print("   Every further job is blocked, so the run is aborting cleanly.")
                print("   Resume tomorrow once the cap resets.")
                print("=" * 64)
                return  # stop the entire run — do not try more searches
            except:
                traceback.print_exc()
                pass

            time_left = minimum_page_time - time.time()
            if time_left > 0:
                print("Sleeping for " + str(time_left) + " seconds.")
                time.sleep(time_left)
                minimum_page_time = time.time() + minimum_time
            if page_sleep % 5 == 0:
                sleep_time = random.randint(500, 900)
                print("Sleeping for " + str(sleep_time / 60) + " minutes.")
                time.sleep(sleep_time)
                page_sleep += 1

    def apply_jobs(self, location):
        no_jobs_text = ""
        try:
            no_jobs_element = self.browser.find_element(By.CLASS_NAME,
                                                        'jobs-search-two-pane__no-results-banner--expand')
            no_jobs_text = no_jobs_element.text
        except:
            pass
        if 'No matching jobs found' in no_jobs_text:
            raise NoMoreJobs("No more jobs on this page.")

        if 'unfortunately, things are' in self.browser.page_source.lower():
            raise NoMoreJobs("No more jobs on this page.")

        # LinkedIn dropped the jobs-search-results-list__text class in late 2026.
        # This lookup had no guard, so every run died here before reaching a single
        # job. Its only consumer is the "Jobs you may be interested in" check
        # below, and an empty string skips that harmlessly, so a header that is simply
        # absent must never be fatal again.
        maybe_jobs_crap = ""
        try:
            maybe_jobs_crap = self.browser.find_element(
                By.CLASS_NAME, "jobs-search-results-list__text").text
        except NoSuchElementException:
            pass

        if 'Jobs you may be interested in' in maybe_jobs_crap:
            raise Exception("Nothing to do here, moving forward...")

        # Locating the job cards used to hang off absolute XPaths
        # ("/html/body/div[6]/div[3]/div[4]/...") plus the first CSS class of
        # whatever they landed on. Any wrapper div LinkedIn adds or removes shifts
        # those indices and the whole page yields nothing, which is how a selector
        # change becomes a silent zero-application day. Cards are now found by the
        # attributes that describe what they *are*, with the old XPaths kept as a
        # last resort, and the best-yielding strategy wins.
        CARD_SELECTORS = (
            "li[data-occludable-job-id]",
            "li.scaffold-layout__list-item",
            "div.job-card-container",
            "li[data-job-id]",
        )

        def collect_cards():
            best, best_sel = [], None
            for sel in CARD_SELECTORS:
                try:
                    found = [e for e in self.browser.find_elements(By.CSS_SELECTOR, sel)]
                except Exception:
                    continue
                if len(found) > len(best):
                    best, best_sel = found, sel
            return best, best_sel

        job_list, used_selector = collect_cards()

        if not job_list:
            # Fall back to the historical absolute XPaths before giving up.
            for xp in ("/html/body/div[6]/div[3]/div[4]/div/div/main/div/div[2]/div[1]/div/ul",
                       "/html/body/div[5]/div[3]/div[4]/div/div/main/div/div[2]/div[1]/div/ul"):
                try:
                    ul = self.browser.find_element(By.XPATH, xp)
                    job_list = ul.find_elements(By.CLASS_NAME, "scaffold-layout__list-item")
                    if job_list:
                        used_selector = f"legacy xpath {xp}"
                        break
                except NoSuchElementException:
                    continue

        if not job_list:
            # Nothing matched any strategy. Flow on as NoMoreJobs so the run still
            # moves to the next search term — paging past the last result lands here
            # legitimately, and aborting the whole term chain would be wrong. But say
            # plainly in the log which of the two happened, because "the markup
            # changed" and "we ran out of jobs" look identical in the counts, and
            # confusing them is what hid a three-week outage. A run that applies to
            # nothing all the way through still exits 4 and mails an alert.
            raise NoMoreJobs(
                "No job cards matched any known selector — either this page is past "
                "the last result, or LinkedIn changed the results markup and the card "
                "selectors in apply_jobs() need updating.")

        print(f"Found {len(job_list)} job cards via {used_selector}")

        # LinkedIn lazy-loads the rest of the page's cards as the left pane scrolls,
        # so without this only the first handful exist in the DOM. Find the pane by
        # walking up from a card to the first genuinely scrollable ancestor, rather
        # than by name, since its class is generated.
        try:
            pane = self.browser.execute_script("""
                let el = arguments[0];
                while (el && el !== document.body) {
                    const s = getComputedStyle(el);
                    if ((s.overflowY === 'auto' || s.overflowY === 'scroll')
                        && el.scrollHeight > el.clientHeight + 50) return el;
                    el = el.parentElement;
                }
                return null;
            """, job_list[0])
            if pane is not None:
                self.scroll_slow(pane)
                self.scroll_slow(pane, step=300, reverse=True)
                rescanned, rsel = collect_cards()
                if len(rescanned) > len(job_list):
                    print(f"  after scrolling: {len(job_list)} -> {len(rescanned)} cards")
                    job_list, used_selector = rescanned, rsel
            else:
                print("  no scrollable results pane found; using the cards already in the DOM")
        except Exception as e:
            # Scrolling is an optimisation for card count, never a reason to lose
            # the cards already in hand.
            print(f"  scroll step skipped ({type(e).__name__}); continuing with {len(job_list)} cards")

        # First, collect all job information to avoid stale element issues after navigation
        job_info_list = []
        
        # ~5 webdriver calls per card across 25 cards. On a sluggish page each can run
        # to the command timeout, so the loop needs its own ceiling: better to work
        # with the cards already read than to spend the slot here.
        extract_deadline = time.time() + 120
        for job_tile in job_list:
            if time.time() > extract_deadline:
                print(f"Card extraction over budget; continuing with "
                      f"{len(job_info_list)} of {len(job_list)} cards.")
                break
            job_title, company, poster, job_location, apply_method, link = "", "", "", "", "", ""

            try:
                ## patch to incorporate new 'verification' crap by LinkedIn
                # job_title = job_tile.find_element(By.CLASS_NAME, 'job-card-list__title').text # original code
                job_title_element = job_tile.find_element(By.CLASS_NAME, 'job-card-list__title--link')
                job_title = job_title_element.find_element(By.TAG_NAME, 'strong').text

                link = job_tile.find_element(By.CLASS_NAME, 'job-card-list__title--link').get_attribute('href').split('?')[0]
            except:
                pass
            try:
                # company = job_tile.find_element(By.CLASS_NAME, 'job-card-container__primary-description').text # original code
                company = job_tile.find_element(By.CLASS_NAME, 'artdeco-entity-lockup__subtitle').text
            except:
                pass
            try:
                # get the name of the person who posted for the position, if any is listed
                hiring_line = job_tile.find_element(By.XPATH, '//span[contains(.,\' is hiring for this\')]')
                hiring_line_text = hiring_line.text
                name_terminating_index = hiring_line_text.find(' is hiring for this')
                if name_terminating_index != -1:
                    poster = hiring_line_text[:name_terminating_index]
            except:
                pass
            # LinkedIn renames these classes regularly and the old single lookup
            # ('job-card-container__metadata-item') silently matched nothing, leaving the
            # location column blank on every recorded row. Try the known variants in
            # order and keep the first non-empty value.
            for loc_selector in ('.job-card-container__metadata-wrapper li',
                                 '.job-card-container__metadata-item',
                                 '.artdeco-entity-lockup__caption',
                                 '.job-card-list__footer-wrapper li'):
                try:
                    for meta_el in job_tile.find_elements(By.CSS_SELECTOR, loc_selector):
                        meta_text = (meta_el.text or '').strip()
                        if meta_text:
                            job_location = meta_text
                            break
                except Exception:
                    continue
                if job_location:
                    break
            try:
                apply_method = job_tile.find_element(By.CLASS_NAME, 'job-card-container__apply-method').text
            except:
                pass

            # Store job info for processing
            job_info_list.append({
                'title': job_title,
                'company': company,
                'poster': poster,
                'location': job_location,
                'apply_method': apply_method,
                'link': link
            })

        print(f"Extracted information for {len(job_info_list)} jobs")

        # Now process each job (this is safe from stale element issues)
        for job_info in job_info_list:
            job_title = job_info['title']
            company = job_info['company']
            poster = job_info['poster']
            job_location = job_info['location']
            apply_method = job_info['apply_method']
            link = job_info['link']

            contains_blacklisted_keywords = False
            job_title_parsed = job_title.lower().split(' ')

            contains_blacklisted_keywords = title_is_blacklisted(
                job_title, self.title_blacklist)

            if company.lower() not in [word.lower() for word in self.company_blacklist] and \
                    poster.lower() not in [word.lower() for word in self.poster_blacklist] and \
                    contains_blacklisted_keywords is False and link not in self.seen_jobs:
                try:
                    # Click the job to load description using the job link
                    # Location is logged here so a run's India-vs-foreign distribution can
                    # be computed for EVERY job, including ones the AI later skips (those
                    # never reach the CSV).
                    print(f"Processing job: {job_title} at {company} "
                          f"| location: {job_location or 'unknown'}")
                    
                    max_retries = 3
                    retries = 0
                    job_clicked = False
                    
                    while retries < max_retries and not job_clicked:
                        try:
                            # Find job by link (more reliable after navigation)
                            job_links = self.browser.find_elements(By.CSS_SELECTOR, f"a[href*='{link.split('/')[-1]}']")
                            
                            if not job_links:
                                # Fallback: try to find by job title
                                job_links = self.browser.find_elements(By.XPATH, f"//a[contains(@href, '/jobs/view/') and .//strong[contains(text(), '{job_title[:20]}')]]")
                            
                            if job_links:
                                job_links[0].click()
                                job_clicked = True
                                print(f"Successfully clicked on job: {job_title}")
                                break
                            else:
                                print(f"Could not find clickable element for job: {job_title}")
                                break
                                
                        except StaleElementReferenceException:
                            print(f"Stale element, retrying... (attempt {retries + 1})")
                            retries += 1
                            time.sleep(1)
                            continue
                        except Exception as e:
                            if _is_browser_gone(e):
                                raise BrowserGone(str(e).split("\n")[0])
                            print(f"Error clicking job: {e}")
                            retries += 1
                            continue
                    
                    if not job_clicked:
                        print(f"Failed to click on job after {max_retries} attempts: {job_title}")
                        continue

                    time.sleep(random.uniform(3, 5))

                    # AI job-fit evaluation runs FIRST: it's cheap, needs the freshly-loaded
                    # job-details panel, and short-circuits the slow company-size lookup on
                    # jobs we'd skip anyway.
                    # Deterministic geo gate, BEFORE paying for an AI call. The model
                    # reads "United States (Remote)" as remote-from-anywhere while
                    # correctly rejecting "Berlin, Germany (Remote)" — an inconsistency
                    # that put three US-only applications through. A country in the
                    # location field is not a judgement call, so don't make it one.
                    if self.geo_filter and job_location:
                        bucket = classify_geo(job_location)
                        if bucket == 'country_locked':
                            print(f"Skipping {job_title} at {company}: location "
                                  f"'{job_location}' excludes your market.")
                            self.session_skipped += 1
                            self.seen_jobs.append(link)
                            continue

                    if self.evaluate_job_fit:
                        try:
                            job_description_el = WebDriverWait(self.browser, 10).until(
                                EC.presence_of_element_located((By.ID, 'job-details'))
                            )
                            job_description = job_description_el.text
                            if not job_description.strip():
                                print(f"Skipping application: empty job description for {job_title} at {company}")
                                continue

                            # The location lives in the card/header, NOT inside #job-details,
                            # so without this the geo-lock rule is blind: the model sees no
                            # country and concludes "does not specify a geo-lock", and
                            # UK-only / US-only / Jordan-only roles get applied to. Observed
                            # live before this line existed.
                            if job_location:
                                job_description = f"Posting location: {job_location}\n\n{job_description}"

                            if not self.ai_response_generator.evaluate_job_fit(job_title, job_description):
                                print("Skipping application: Job requirements not aligned with candidate profile per AI evaluation.")
                                self.session_skipped += 1
                                continue
                        except Exception as e:
                            print(f"Skipping application: AI fit evaluation failed ({type(e).__name__}: {e})")
                            continue

                    # Company size filter check after AI eval — avoids unnecessary navigation
                    # for jobs already filtered out, and any page-state disruption from this
                    # lookup can't break the AI eval anymore.
                    if self.enable_company_size_filter:
                        try:
                            company_size = self.get_company_size(company)
                            if not self.check_company_size_filter(company_size):
                                if company_size:
                                    print(f"Skipping application: Company size '{company_size}' does not match filter criteria for {company}")
                                else:
                                    print(f"Skipping application: Could not determine company size for {company}")
                                continue
                            elif company_size:
                                print(f"Company size check passed: {company} ({company_size}) matches filter criteria")
                        except Exception as e:
                            print(f"Error checking company size for {company}: {e}")
                            # Continue with application if size check fails
                            pass

                    if self.per_company_limit:
                        ckey = (company or '').strip().lower()
                        if self.company_counts.get(ckey, 0) >= self.per_company_limit:
                            print(f"Skipping {job_title} at {company}: already applied to "
                                  f"{self.company_counts[ckey]} role(s) there in the last 24h "
                                  f"(max {self.per_company_limit}).")
                            self.seen_jobs.append(link)
                            continue

                    # Let the salary answers know which market this posting is in.
                    self.current_job_location = job_location or ''

                    # Record each job EXACTLY ONCE, tagged with its outcome. Previously a
                    # failure wrote a row to failed.csv and then fell through to an
                    # unconditional output.csv write, so output.csv counted every failure
                    # as an application (1026 rows for 579 distinct jobs).
                    status = None
                    try:
                        done_applying = self.apply_to_job()
                        if done_applying:
                            # A dry run reaches Submit without sending anything, so it is
                            # tagged separately: it must never be recorded as a real
                            # application nor counted against the daily cap.
                            status = 'dry_run' if self.dry_run else 'applied'
                            if self.dry_run:
                                print(f"[DRY-RUN] Would have applied to {company} for {job_title}.")
                            else:
                                print(f"Application sent to {company} for the position of {job_title}.")
                        else:
                            status = 'already_applied'
                            print(f"An application for a job at {company} has been submitted earlier.")
                    except DailyLimitReached:
                        raise  # abort the whole run — LinkedIn daily cap hit
                    except:
                        status = 'failed'
                        print("Failed to apply to job. Please submit a bug report with this link: " + link)

                    try:
                        self.write_to_file(company, job_title, link, job_location, location,
                                           status=status,
                                           file_name="failed" if status == 'failed' else self.file_name)
                    except Exception:
                        print(
                            f"Unable to save the job information in the file. The job title {job_title} or company {company} cannot contain special characters,")
                        traceback.print_exc()

                    if status == 'applied' and self.per_company_limit:
                        ckey = (company or '').strip().lower()
                        self.company_counts[ckey] = self.company_counts.get(ckey, 0) + 1

                    if status in ('applied', 'dry_run'):
                        self.session_applied += 1
                    elif status == 'failed':
                        self.session_failed += 1

                    if status == 'applied':
                        self.run_submitted += 1
                        if self.daily_limit:
                            self.submitted_today += 1
                            print(f"   [{self.submitted_today}/{self.daily_limit} today, "
                                  f"{self.run_submitted}"
                                  f"{'/' + str(self.per_run_limit) if self.per_run_limit else ''}"
                                  f" this run]")
                            if self.submitted_today >= self.daily_limit:
                                raise SelfImposedLimitReached()
                        if self.per_run_limit and self.run_submitted >= self.per_run_limit:
                            raise RunQuotaReached()
                except (DailyLimitReached, SelfImposedLimitReached, RunQuotaReached,
                        NoMoreJobs, BrowserGone):
                    raise  # run-level control flow — must reach start_applying()
                except:
                    traceback.print_exc()
                    print(f"Could not apply to the job in {company}")
                    pass
            else:
                # The old message reported `word` — the last value left over from the
                # title-blacklist loop — so duplicates and company hits were all
                # mislabelled "contains a blacklisted word <last word>".
                if link in self.seen_jobs:
                    reason = "already applied / seen"
                elif company.lower() in [w.lower() for w in self.company_blacklist]:
                    reason = f"company blacklisted ({company})"
                elif poster.lower() in [w.lower() for w in self.poster_blacklist]:
                    reason = f"poster blacklisted ({poster})"
                else:
                    reason = "title contains a blacklisted word"
                print(f"Skipping {job_title or '(untitled)'} at {company or '(unknown)'}: {reason}.")

            self.seen_jobs.append(link)

    def _dismiss_application_modal(self):
        """Close the Easy Apply modal WITHOUT submitting (used in dry-run)."""
        try:
            self.browser.find_element(By.CSS_SELECTOR, "button[aria-label='Dismiss']").click()
            time.sleep(random.uniform(1.0, 2.0))
            # Confirm the discard dialog if it appears.
            for sel in ["button[data-control-name='discard_application_confirm_btn']",
                        "button[data-test-dialog-secondary-btn]"]:
                try:
                    self.browser.find_element(By.CSS_SELECTOR, sel).click()
                    break
                except:
                    pass
            time.sleep(random.uniform(0.5, 1.0))
        except Exception as e:
            tag = "[DRY-RUN] " if self.dry_run else ""
            print(f"{tag}Could not fully dismiss modal ({type(e).__name__}); continuing.")

    def _get_primary_button(self):
        """Return the Easy Apply modal's footer action button (Next / Review /
        Submit application). Scoped to the modal so we never grab the job page's
        own 'Easy Apply' button (it shares the artdeco-button--primary class and,
        once hidden behind the modal, is not interactable — the #1 cause of
        'element not interactable' apply failures). Prefers a visible button."""
        try:
            modal = self.browser.find_element(
                By.CSS_SELECTOR, "div.jobs-easy-apply-modal, div[data-test-modal]")
        except NoSuchElementException:
            modal = self.browser
        buttons = modal.find_elements(By.CSS_SELECTOR, "footer button.artdeco-button--primary")
        if not buttons:
            buttons = modal.find_elements(By.CSS_SELECTOR, "button.artdeco-button--primary")
        for b in buttons:
            try:
                if b.is_displayed():
                    return b
            except StaleElementReferenceException:
                continue
        if buttons:
            return buttons[0]
        # Last resort: page-wide (original behaviour)
        return self.browser.find_element(By.CLASS_NAME, "artdeco-button--primary")

    def _click_element(self, element):
        """Click reliably: scroll into view first, then native click, falling back
        to a JS click if the element is reported not-interactable / intercepted."""
        try:
            self.browser.execute_script(
                "arguments[0].scrollIntoView({block:'center'});", element)
            time.sleep(0.3)
        except Exception:
            pass
        try:
            element.click()
        except (ElementNotInteractableException, ElementClickInterceptedException):
            self.browser.execute_script("arguments[0].click();", element)

    def _has_visible_form_error(self):
        """True only when LinkedIn is actually showing an inline validation error
        (a required question left blank / answered invalidly). Checks the specific
        error elements rather than scanning the whole page source for generic
        substrings like 'whole number', which also appear in normal field hints
        and caused false 'failed application' aborts."""
        selectors = [
            "div.artdeco-inline-feedback--error",
            "[data-test-form-element-error-messages]",
            ".fb-dash-form-element__error-field",
            ".artdeco-text-input--error",
        ]
        messages = []
        for sel in selectors:
            for el in self.browser.find_elements(By.CSS_SELECTOR, sel):
                try:
                    if el.is_displayed():
                        # Capture WHAT LinkedIn is complaining about, and WHICH question.
                        # The message alone ("Please enter a valid answer") does not say
                        # which field, so a form with several questions still left the
                        # culprit to guesswork.
                        text = re.sub(r"\s+", " ", (el.text or "").strip())[:90]
                        label = ""
                        try:
                            holder = el.find_element(
                                By.XPATH, "./ancestor::*[self::div or self::fieldset]"
                                          "[.//label or .//legend][1]")
                            label = re.sub(r"\s+", " ", (holder.text or "").strip())
                            # the holder's text includes the error itself; drop it
                            label = label.replace(text, "").strip(" :\u2022-")[:90]
                        except Exception:
                            pass
                        if text:
                            messages.append(f"{text}" + (f"  <- on: {label}" if label else ""))
                except StaleElementReferenceException:
                    continue
        if messages:
            for m in dict.fromkeys(messages):
                print(f"  form error: {m}")
            return True
        # An error element with no readable text still counts as an error.
        for sel in selectors:
            for el in self.browser.find_elements(By.CSS_SELECTOR, sel):
                try:
                    if el.is_displayed():
                        print("  form error: (no message text on the error element)")
                        return True
                except StaleElementReferenceException:
                    continue
        return False

    def _daily_limit_reached(self, apply_button=None):
        """True when LinkedIn is showing its account-wide daily Easy Apply cap.
        Detected by the distinctive throttle banner and/or a disabled Easy Apply
        button. These phrases are specific to that banner, so they won't
        false-match a normal job page."""
        markers = [
            'we limit daily submissions',
            'limit daily submissions',
            'save this job and apply tomorrow',
        ]
        try:
            src = self.browser.page_source.lower()
            if any(m in src for m in markers):
                return True
        except Exception:
            pass
        # Secondary confirmation: the Easy Apply button rendered but disabled.
        if apply_button is not None:
            try:
                if (apply_button.get_attribute('disabled')
                        or (apply_button.get_attribute('aria-disabled') or '').lower() == 'true'
                        or 'disabled' in (apply_button.get_attribute('class') or '').lower()):
                    # Only treat a disabled button as the cap if the banner text
                    # is also somewhere on the page (avoids a load-race misfire).
                    src = self.browser.page_source.lower()
                    if 'apply tomorrow' in src or 'daily submissions' in src:
                        return True
            except Exception:
                pass
        return False

    def apply_to_job(self):
        easy_apply_button = None

        try:
            easy_apply_button = self.browser.find_element(By.CLASS_NAME, 'jobs-apply-button')
        except:
            return False

        # LinkedIn's daily application cap: Easy Apply is disabled and the page
        # shows "We limit daily submissions ... apply tomorrow". Every further
        # job is blocked, so abort the entire run instead of failing on each one.
        if self._daily_limit_reached(easy_apply_button):
            raise DailyLimitReached()

        try:
            job_description_area = self.browser.find_element(By.ID, "job-details")
            print (f"{job_description_area}")
            self.scroll_slow(job_description_area, end=1600)
            self.scroll_slow(job_description_area, end=1600, step=400, reverse=True)
        except:
            pass

        print("Starting the job application...")
        easy_apply_button.click()

        button_text = ""
        submit_application_text = 'submit application'
        max_steps = 12  # guard: never loop forever on an unsatisfiable required field
        steps = 0
        while submit_application_text not in button_text.lower():
            steps += 1
            if steps > max_steps:
                raise Exception("Too many application steps — aborting (likely an unanswerable required field).")
            try:
                self.fill_up()
                # Modal-scoped so we never grab the job page's own Easy Apply button
                # (shares the primary-button class and is not interactable once hidden).
                next_button = self._get_primary_button()
                button_text = next_button.text.lower()
                if submit_application_text in button_text:
                    if self.dry_run:
                        # DRY RUN: reached the Submit step — do NOT submit. Dismiss and move on.
                        print("[DRY-RUN] Reached Submit — NOT submitting (dry run). Dismissing application.")
                        self._dismiss_application_modal()
                        return True
                    try:
                        self.unfollow()
                    except:
                        print("Failed to unfollow company.")
                time.sleep(random.uniform(1.5, 2.5))
                self._click_element(next_button)  # scroll-into-view + JS-click fallback
                time.sleep(random.uniform(3.0, 5.0))

                # A step only fails if LinkedIn actually renders an inline validation
                # error (required question blank / invalid). Checking the specific
                # error elements avoids the old page-source substring scan, which
                # false-matched normal field hints and aborted good applications.
                if self._has_visible_form_error():
                    raise Exception("Failed answering required questions or uploading required files.")
            except:
                traceback.print_exc()
                self._dismiss_application_modal()
                raise Exception("Failed to apply to job!")

        closed_notification = False
        time.sleep(random.uniform(3, 5))
        try:
            self.browser.find_element(By.CLASS_NAME, 'artdeco-modal__dismiss').click()
            closed_notification = True
        except:
            pass
        try:
            self.browser.find_element(By.CLASS_NAME, 'artdeco-toast-item__dismiss').click()
            closed_notification = True
        except:
            pass
        try:
            self.browser.find_element(By.CSS_SELECTOR, 'button[data-control-name="save_application_btn"]').click()
            closed_notification = True
        except:
            pass

        time.sleep(random.uniform(3, 5))

        if closed_notification is False:
            raise Exception("Could not close the applied confirmation window!")

        return True

    def home_address(self, form):
        print("Trying to fill up home address fields")
        try:
            groups = form.find_elements(By.CLASS_NAME, 'jobs-easy-apply-form-section__grouping')
            if len(groups) > 0:
                for group in groups:
                    lb = group.find_element(By.TAG_NAME, 'label').text.lower()
                    input_field = group.find_element(By.TAG_NAME, 'input')
                    if 'street' in lb:
                        self.enter_text(input_field, self.personal_info['Street address'])
                    elif 'city' in lb:
                        self.enter_text(input_field, self.personal_info['City'])
                        time.sleep(3)
                        input_field.send_keys(Keys.DOWN)
                        input_field.send_keys(Keys.RETURN)
                    elif 'zip' in lb or 'zip / postal code' in lb or 'postal' in lb:
                        self.enter_text(input_field, self.personal_info['Zip'])
                    elif 'state' in lb or 'province' in lb:
                        self.enter_text(input_field, self.personal_info['State'])
                    else:
                        pass
        except:
            pass

    # Currency markers matched against the question text; first hit wins. INR is
    # checked first because Indian postings use unambiguous markers (CTC/LPA/lakh).
    CURRENCY_MARKERS = (
        ('INR', ('inr', '\u20b9', 'rs.', 'rs ', 'rupee', 'lpa', 'lakh', 'lac', 'crore', 'ctc')),
        ('USD', ('usd', '$', 'dollar')),
        ('EUR', ('eur', '\u20ac', 'euro')),
        ('GBP', ('gbp', '\u00a3', 'pound', 'sterling')),
        ('CAD', ('cad',)),
        ('AUD', ('aud',)),
    )

    # Default home-market (India) location markers. Override via config
    # `homeCountryMarkers` if your home market is elsewhere.
    DEFAULT_HOME_MARKERS = (
        'india', 'bengaluru', 'bangalore', 'hyderabad', 'mumbai', 'new delhi', 'delhi',
        'noida', 'gurgaon', 'gurugram', 'pune', 'chennai', 'kolkata', 'ahmedabad',
        'jaipur', 'kochi', 'coimbatore', 'thiruvananthapuram', 'trivandrum', 'indore',
        'nagpur', 'chandigarh', 'bhubaneswar', 'mysuru', 'mysore', 'visakhapatnam',
        'surat', 'vadodara', 'lucknow', 'telangana', 'karnataka', 'maharashtra',
        'tamil nadu', 'kerala', 'gujarat', 'haryana', 'uttar pradesh',
    )

    # Location wording that says nothing about the country.
    _GENERIC_LOCATION_WORDS = (
        'remote', 'worldwide', 'anywhere', 'hybrid', 'on-site', 'onsite', 'on site',
        'work from home', 'wfh', 'global', 'distributed', 'full-time', 'full time',
        'contract', 'part-time', 'part time', 'internship',
    )

    def _currency_from_job_context(self):
        """Currency implied by the CURRENT posting's location: home currency for a
        home-market posting, foreign currency for a clearly-foreign one, None when the
        location is missing or purely generic ('Remote', 'Worldwide')."""
        loc = (self.current_job_location or '').lower()
        if not loc:
            return None
        if any(m in loc for m in self.home_country_markers):
            return self.default_currency
        stripped = loc
        for filler in self._GENERIC_LOCATION_WORDS:
            stripped = stripped.replace(filler, ' ')
        # Anything place-like left over means a real, non-home location.
        if re.search(r'[a-z]{3}', stripped):
            return self.foreign_currency
        return None

    # A <select>'s first entry is normally a placeholder ("Select an option"). Choosing
    # it submits an EMPTY answer, LinkedIn flags the field as unanswered, and the whole
    # application is rejected at Submit.
    _PLACEHOLDER_OPTION = re.compile(
        r"^\s*(?:-+\s*)?(?:select|choose|please\s+select|pick|none\s+selected)\b|^\s*-*\s*$",
        re.I)

    @classmethod
    def _is_placeholder_option(cls, text):
        return bool(cls._PLACEHOLDER_OPTION.match(text or ""))

    def _detect_currency(self, question_text):
        """Currency for a salary question. Precedence:
        1. an explicit marker in the question text (CTC/LPA/USD/$/EUR...) — most reliable
        2. the current posting's location (home market vs foreign)
        3. config `defaultCurrency`"""
        q = (question_text or '').lower()
        for code, markers in self.CURRENCY_MARKERS:
            if any(m in q for m in markers):
                return code
        return self._currency_from_job_context() or self.default_currency

    # Indian postings very often ask for CTC "in lakhs" or "in LPA". Answering the raw
    # rupee figure is a 100,000x error: 1800000 in a lakhs field reads as 180 billion.
    _AMOUNT_UNITS = (
        (("crore", "crores", " cr ", "(cr)"), 10_000_000),
        (("lakh", "lakhs", "lacs", "lac ", "lpa", "l.p.a"), 100_000),
    )

    @classmethod
    def _amount_divisor(cls, question_text):
        q = f" {(question_text or '').lower()} "
        for markers, div in cls._AMOUNT_UNITS:
            if any(m in q for m in markers):
                return div
        return 1

    @classmethod
    def _scale_amount(cls, value, question_text):
        """Convert a rupee figure into the unit the question asks for."""
        div = cls._amount_divisor(question_text)
        if div == 1:
            return int(value)
        scaled = value / div
        # Whole numbers where possible: LinkedIn numeric fields often reject decimals.
        return int(round(scaled)) if scaled >= 1 else round(scaled, 2)

    def _compensation_for(self, question_text, kind):
        """Return (value, currency) for kind in {'current','expected','minimum'}.

        Returns (None, currency) when the question's currency has no configured
        figure. The caller then leaves the field blank so the AI fallback answers it
        — deliberately, because typing a number from the WRONG currency is far worse
        than an AI-estimated one in the right currency."""
        currency = self._detect_currency(question_text)
        table = self.compensation.get(currency) or self.compensation.get(currency.lower()) or {}
        value = table.get(kind)
        if value is None and currency == self.default_currency:
            # Legacy single-currency fields are, by definition, in the default currency.
            legacy = {
                'current': self.experience.get('currentCompensation', self.current_salary),
                'expected': self.experience.get('expectedCompensation', self.salary_minimum),
                'minimum': self.salary_minimum,
            }
            value = legacy.get(kind)
        if value is None:
            return None, currency
        return self._scale_amount(int(value), question_text), currency

    # Experience keys are conventionally written camelCase with an "Experience"
    # suffix (awsExperience, machineToolsExperience). Matched literally those never
    # occur in a question, so every one of them fell through to experience.default —
    # OVERSTATING skills the candidate has none of (machineTools: 0 answered as 2)
    # and understating strong ones (pytorch: 3 answered as 2). Both are wrong on a
    # real application; the first is a false claim.
    _NON_SKILL_KEYS = {'default', 'currentcompensation', 'expectedcompensation'}

    @classmethod
    def _build_experience_aliases(cls, experience):
        """{phrase: years}, longest phrase first so specific beats generic."""
        aliases = {}
        for key, value in (experience or {}).items():
            if key.lower() in cls._NON_SKILL_KEYS:
                continue
            try:
                years = int(value)
            except (TypeError, ValueError):
                continue
            forms = {key.lower().strip()}
            stem = re.sub(r'experience$', '', key, flags=re.I).strip()
            if stem and stem.lower() != key.lower():
                spaced = re.sub(r'(?<=[a-z0-9])(?=[A-Z])', ' ', stem).lower().strip()
                if spaced:
                    forms.add(spaced)
                    forms.add(spaced.replace(' ', ''))
            for form in forms:
                if len(form) >= 2:
                    aliases.setdefault(form, years)
        return sorted(aliases.items(), key=lambda kv: -len(kv[0]))

    def _match_experience(self, question_text):
        """Years for the skill a question asks about, or None.

        Bounded match, not a bare substring: 'git' must not fire on "digital" and
        'java' must not fire on "javascript".
        """
        for alias, years in self.experience_aliases:
            if re.search(r'(?<![a-z0-9])' + re.escape(alias) + r'(?![a-z0-9])',
                         question_text):
                return years
        return None

    @staticmethod
    def _pick_year_range_option(options, years):
        """Index of the option whose year range contains `years`, or None.

        Experience questions are often radios whose options are bands — "less than
        6 years", "6-7 years", "7+ years". The branch below answered "yes" to those,
        which matches no option, so the answer fell through to a last-resort pick.
        On the example above that last resort was "7+ years", which is both wrong
        and overstates the candidate by four years.
        """
        parsed = []
        for i, text in enumerate(options):
            t = (text or "").lower().replace("\u2013", "-").replace("\u2014", "-")
            if "year" not in t:
                parsed.append(None)
                continue
            nums = [int(n) for n in re.findall(r"\d+", t)]
            if not nums:
                parsed.append(None)
            elif re.search(r"less than|under|fewer than|below|<", t):
                parsed.append((0, nums[0] - 1))
            elif re.search(r"\+|more than|over|at least|above|>", t):
                parsed.append((nums[0], 99))
            elif len(nums) >= 2:
                parsed.append((min(nums), max(nums)))
            else:
                parsed.append((nums[0], nums[0]))
        if not any(p for p in parsed):
            return None
        for i, rng in enumerate(parsed):
            if rng and rng[0] <= years <= rng[1]:
                return i
        # No band contains it: take the lowest band rather than overstate.
        banded = [(i, r) for i, r in enumerate(parsed) if r]
        return min(banded, key=lambda ir: ir[1][0])[0] if banded else None

    def academic_score(self, question_text):
        """The score a GPA/percentage question is asking for, or None.

        Only "grade point average" used to match, so "What was your Grade/CGPA in
        Engineering?" fell through to the generic numeric fallback and was answered
        with experience.default — 2 — on live applications. A masters question is
        worse than wrong: answering it at all invents a degree.
        """
        q = (question_text or "").lower()
        if not re.search(r"\bc?gpa\b|grade point|\bpercentage\b|\bmarks\b|\bgrade\b", q):
            return None
        # GPA and CGPA are academic on their own and need no further context.
        self_evident = re.search(r"\bc?gpa\b|grade point", q)
        # Otherwise require a schooling word, so "what percentage of your code is
        # AI-written?" is not mistaken for an exam score.
        if not self_evident and not re.search(
                r"\b(10th|12th|tenth|twelfth|ssc|hsc|school|bachelor|b\.?tech|be\b|"
                r"under ?grad|engineering|degree|university|college|master|m\.?tech|"
                r"graduation|academic)\b", q):
            return None
        ed = self.education

        def val(key):
            v = ed.get(key, "")
            return None if v in ("", None) else v

        if re.search(r"\bmasters?\b|\bm\.?tech\b|\bm\.?s\.?\b|\bpost ?grad", q):
            return val("mastersCgpa")            # None when there is no masters
        if re.search(r"\b(10th|tenth|ssc|matric)\b", q):
            return val("tenthPercentage")
        if re.search(r"\b(12th|twelfth|hsc|intermediate|senior secondary)\b", q):
            return val("twelfthPercentage")
        if "percentage" in q or "marks" in q:
            return val("bachelorsPercentage")
        return val("bachelorsCgpa") or self.university_gpa

    def get_answer(self, question):
        if self.checkboxes[question]:
            return 'yes'
        else:
            return 'no'

    def additional_questions(self, form):
        print("Trying to fill up additional questions")

        questions = form.find_elements(By.CLASS_NAME, 'fb-dash-form-element')
        for question in questions:
            needs_typeahead = False  # location fields require picking a suggestion
            radio_text = None  # stays None if this question isn't a radio (keeps the except quiet)
            try:
                # Radio check
                radio_fieldset = question.find_element(By.TAG_NAME, 'fieldset')
                question_span = radio_fieldset.find_element(By.CLASS_NAME, 'fb-dash-form-element__label').find_elements(By.TAG_NAME, 'span')[0]
                radio_text = question_span.text.lower()
                print(f"Radio question text: {radio_text}")

                radio_labels = radio_fieldset.find_elements(By.TAG_NAME, 'label')
                radio_options = [(i, text.text.lower()) for i, text in enumerate(radio_labels)]
                print(f"radio options: {[opt[1] for opt in radio_options]}")
                
                if len(radio_options) == 0:
                    raise Exception("No radio options found in question")

                answer = None

                # Try to determine answer using existing logic
                if 'driver\'s licence' in radio_text or 'driver\'s license' in radio_text:
                    answer = self.get_answer('driversLicence')
                elif any(keyword in radio_text.lower() for keyword in
                         [
                             'Aboriginal', 'native', 'indigenous', 'tribe', 'first nations',
                             'native american', 'native hawaiian', 'inuit', 'metis', 'maori',
                             'aborigine', 'ancestral', 'native peoples', 'original people',
                             'first people', 'gender', 'race', 'disability', 'latino', 'torres',
                             'do you identify'
                         ]):
                    negative_keywords = ['prefer', 'decline', 'don\'t', 'specified', 'none', 'no']
                    answer = next((option for option in radio_options if
                                   any(neg_keyword in option[1].lower() for neg_keyword in negative_keywords)), None)

                elif 'assessment' in radio_text:
                    answer = self.get_answer("assessment")

                elif 'clearance' in radio_text:
                    answer = self.get_answer("securityClearance")

                elif 'north korea' in radio_text:
                    answer = 'no'

                elif 'previously employ' in radio_text or 'previous employ' in radio_text:
                    answer = 'no'

                elif 'authorized' in radio_text or 'authorised' in radio_text or 'legally' in radio_text:
                    answer = self.get_answer('legallyAuthorized')

                elif any(keyword in radio_text.lower() for keyword in
                         ['certified', 'certificate', 'cpa', 'chartered accountant', 'qualification']):
                    answer = self.get_answer('certifiedProfessional')

                elif 'urgent' in radio_text:
                    answer = self.get_answer('urgentFill')

                elif 'commut' in radio_text or 'on-site' in radio_text or 'hybrid' in radio_text or 'onsite' in radio_text:
                    answer = self.get_answer('commute')

                elif 'remote' in radio_text:
                    answer = self.get_answer('remote')

                elif 'background check' in radio_text:
                    answer = self.get_answer('backgroundCheck')

                elif 'drug test' in radio_text:
                    answer = self.get_answer('drugTest')

                elif 'currently living' in radio_text or 'currently reside' in radio_text or 'right to live' in radio_text:
                    answer = self.get_answer('residency')

                elif 'level of education' in radio_text:
                    for degree in self.checkboxes['degreeCompleted']:
                        if degree.lower() in radio_text:
                            answer = "yes"
                            break

                elif 'experience' in radio_text:
                    # Year-band options need the band that matches, not "yes".
                    years = self._match_experience(radio_text)
                    if years is None:
                        years = self.experience_default
                    idx = self._pick_year_range_option(radio_options, years)
                    if idx is not None:
                        to_select = radio_labels[idx]
                        answer = None
                    elif self.experience_default > 0:
                        answer = 'yes'
                    else:
                        for experience in self.experience:
                            if experience.lower() in radio_text:
                                answer = "yes"
                                break

                elif 'data retention' in radio_text:
                    answer = 'no'

                elif 'sponsor' in radio_text:
                    answer = self.get_answer('requireVisa')
                
                to_select = None
                if answer is not None:
                    print(f"Choosing answer: {answer}")
                    i = 0
                    for radio in radio_labels:
                        if answer in radio.text.lower():
                            to_select = radio_labels[i]
                            break
                        i += 1
                    if to_select is None:
                        print("Answer not found in radio options")

                if to_select is None:
                    print("No answer determined")
                    self.record_unprepared_question("radio", radio_text)

                    # Since no response can be determined, we use AI to identify the best responseif available, falling back to the final option if the AI response is not available
                    ai_response = self.ai_response_generator.generate_response(
                        radio_text,
                        response_type="choice",
                        options=radio_options
                    )
                    if ai_response is not None:
                        to_select = radio_labels[ai_response]
                    else:
                        to_select = radio_labels[len(radio_labels) - 1]
                to_select.click()

                if radio_labels:
                    continue
            except Exception as e:
                # Only log if this was actually a radio question; otherwise it's just a
                # non-radio question failing the radio attempt (expected) — stay quiet.
                if radio_text is not None:
                    print(f"An exception occurred while filling a radio field: {type(e).__name__}: {e}")

            # Questions check
            try:
                question_text = question.find_element(By.TAG_NAME, 'label').text.lower()
                print( question_text )  # TODO: Put logging behind debug flag

                txt_field_visible = False
                try:
                    txt_field = question.find_element(By.TAG_NAME, 'input')
                    txt_field_visible = True
                except:
                    try:
                        txt_field = question.find_element(By.TAG_NAME, 'textarea')  # TODO: Test textarea
                        txt_field_visible = True
                    except:
                        raise Exception("Could not find textarea or input tag for question")

                if 'numeric' in txt_field.get_attribute('id').lower():
                    # For decimal and integer response fields, the id contains 'numeric' while the type remains 'text' 
                    text_field_type = 'numeric'
                elif 'text' in txt_field.get_attribute('type').lower():
                    text_field_type = 'text'
                else:
                    raise Exception("Could not determine input type of input field!")

                to_enter = ''
                # The experience branch runs first, so a compensation question phrased
                # around experience ("based on your experience, what salary do you
                # expect?") would otherwise be answered with a YEARS figure. Let those
                # fall through to the salary branch below.
                if ('experience' in question_text or 'how many years in' in question_text) \
                        and not any(k in question_text for k in
                                    ('salary', 'ctc', 'compensation', 'remuneration', 'lpa')):
                    no_of_years = self._match_experience(question_text)
                    if no_of_years is None:
                        self.record_unprepared_question(text_field_type, question_text)
                        no_of_years = int(self.experience_default)
                    to_enter = no_of_years

                elif self.academic_score(question_text) is not None:
                    to_enter = self.academic_score(question_text)

                elif 'first name' in question_text:
                    to_enter = self.personal_info['First Name']

                elif 'last name' in question_text:
                    to_enter = self.personal_info['Last Name']

                elif 'name' in question_text:
                    to_enter = self.personal_info['First Name'] + " " + self.personal_info['Last Name']

                elif 'pronouns' in question_text:
                    to_enter = self.personal_info['Pronouns']

                elif ('city' in question_text or 'current location' in question_text
                      or question_text.strip() in ('location', 'location (city)')
                      or 'where are you based' in question_text
                      or 'where are you located' in question_text
                      or 'current residence' in question_text):
                    # Location questions matched no rule and fell through to the AI,
                    # which answered from the RESUME — four applications went out
                    # saying "Mandi, Himachal Pradesh", the university's city, one of
                    # them "where I am pursuing my B.Tech" in the present tense, and
                    # one volunteering openness to relocating, which contradicts the
                    # remote-only search. The address is in config; use it.
                    # Typed text alone is rejected here: this is a typeahead, and the
                    # answer has to be chosen from its suggestions. Thirteen of the
                    # seventeen form errors logged over four days were this one field
                    # ("Please enter a valid answer" on Location (city)) — by far the
                    # largest single cause of failed applications. home_address already
                    # does the same dance for its own city field.
                    # The city alone matches a suggestion; "Hyderabad, Telangana" often
                    # does not.
                    to_enter = self.personal_info.get('City', '')
                    needs_typeahead = True

                elif 'country' in question_text and 'code' not in question_text:
                    to_enter = self.personal_info.get('Country', 'India')

                elif 'phone' in question_text:
                    to_enter = self.personal_info['Mobile Phone Number']

                elif 'linkedin' in question_text:
                    to_enter = self.personal_info['Linkedin']

                elif 'message to hiring' in question_text or 'cover letter' in question_text:
                    to_enter = self.personal_info['MessageToManager']

                elif 'website' in question_text or 'github' in question_text or 'portfolio' in question_text:
                    to_enter = self.personal_info['Website']

                elif ('notice' in question_text
                      or 'available to start' in question_text
                      or 'when can you start' in question_text
                      or 'start date' in question_text
                      or 'earliest start' in question_text
                      or ('weeks' in question_text and any(
                          k in question_text for k in ('start', 'join', 'begin', 'available', 'notice')))):
                    if text_field_type == 'numeric':
                        to_enter = int(self.notice_period)
                    else:
                        to_enter = str(self.notice_period)

                elif 'salary' in question_text or 'expectation' in question_text or 'compensation' in question_text or 'ctc' in question_text.lower() or 'salary expectation' in question_text or 'salary range' in question_text:
                    # Pick the figure in the currency the QUESTION is asking for.
                    q_lower = question_text.lower()
                    if 'current' in q_lower and ('salary' in q_lower or 'ctc' in q_lower or 'compensation' in q_lower):
                        kind = 'current'
                    elif 'expected' in q_lower or 'expectation' in q_lower:
                        kind = 'expected'
                    else:
                        kind = 'minimum'

                    amount, currency = self._compensation_for(question_text, kind)
                    if amount is None:
                        # No figure configured for this currency -> leave blank so the AI
                        # fallback below answers it in the right currency. Never fall back
                        # to a number denominated in some other currency.
                        print(f"CTC/Salary question detected: '{question_text}' -> no {currency} "
                              f"figure configured for '{kind}'; deferring to AI")
                        to_enter = ''
                    else:
                        to_enter = int(amount) if text_field_type == 'numeric' else str(amount)
                        print(f"CTC/Salary question detected: '{question_text}' -> "
                              f"Answering with: {to_enter} ({currency} {kind})")

                # Enhanced AI fallback logic - only use AI when no valid answer is determined
                if text_field_type == 'numeric':
                    # Only use AI if we don't have a valid numeric answer from our logic
                    if to_enter == '' or (not isinstance(to_enter, (int, float))):
                        print(f"Using AI for numeric question: {question_text}")
                        ai_response = self.ai_response_generator.generate_response(
                            question_text,
                            response_type="numeric"
                        )
                        if ai_response is not None and ai_response > 0:
                            to_enter = ai_response
                            print(f"AI provided numeric response: {ai_response}")
                        else:
                            # experience.default is only meaningful for an experience
                            # question. Using it for everything is how "What was your
                            # Grade/CGPA in Engineering?" came to be answered 2. Say so
                            # loudly when it is being applied to something else.
                            to_enter = self.experience_default
                            if 'experience' in question_text or 'years' in question_text:
                                print(f"No usable AI number; using experience default: {to_enter}")
                            else:
                                print(f"  ⚠ NO ANSWER CONFIGURED for a numeric question — "
                                      f"falling back to {to_enter}, which is the "
                                      f"years-of-experience default and probably wrong here: "
                                      f"'{question_text[:70]}'")
                elif to_enter == '':
                    print(f"Using AI for text question: {question_text}")
                    ai_response = self.ai_response_generator.generate_response(
                        question_text,
                        response_type="text"
                    )
                    if ai_response is not None and ai_response.strip():
                        to_enter = ai_response
                        print(f"AI provided text response: {ai_response}")
                    else:
                        to_enter = " ‏‏‎ "  # Fallback to non-breaking space

                self.enter_text(txt_field, to_enter)
                if needs_typeahead:
                    # Let the suggestions render, then take the first one.
                    time.sleep(random.uniform(2.0, 3.0))
                    try:
                        txt_field.send_keys(Keys.DOWN)
                        txt_field.send_keys(Keys.RETURN)
                    except Exception as e:
                        print(f"  could not pick a location suggestion "
                              f"({type(e).__name__}); typed value left as-is")
                continue
            except:
                print("An exception occurred while filling up text field")  # TODO: Put logging behind debug flag

            # Date Check
            try:
                # CLASS_NAME cannot contain a space — the trailing one made every
                # lookup raise rather than find the field.
                date_picker = question.find_element(
                    By.CSS_SELECTOR, 'input.artdeco-datepicker__input')
                date_picker.clear()
                # LinkedIn asks for mm/dd/yyyy and rejects a two-digit year with
                # "Please use the format mm/dd/yyyy when entering a date."
                date_picker.send_keys(date.today().strftime("%m/%d/%Y"))
                time.sleep(3)
                date_picker.send_keys(Keys.RETURN)
                time.sleep(2)
                continue
            except:
                print("An exception occurred while filling up date picker field")  # TODO: Put logging behind debug flag

            # Dropdown check
            try:
                question_text = question.find_element(By.TAG_NAME, 'label').text.lower()
                print(f"Dropdown question text: {question_text}")  # TODO: Put logging behind debug flag
                dropdown_field = question.find_element(By.TAG_NAME, 'select')

                select = Select(dropdown_field)
                options = [options.text for options in select.options]
                print(f"Dropdown options: {options}")  # TODO: Put logging behind debug flag

                if 'proficiency' in question_text:
                    proficiency = "None"
                    for language in self.languages:
                        if language.lower() in question_text:
                            proficiency = self.languages[language]
                            break
                    self.select_dropdown(dropdown_field, proficiency)

                elif 'clearance' in question_text:
                    answer = self.get_answer('securityClearance')

                    choice = ""
                    for option in options:
                        if answer == 'yes':
                            choice = option
                        else:
                            if 'no' in option.lower():
                                choice = option
                    if choice == "":
                        self.record_unprepared_question(text_field_type, question_text)
                    self.select_dropdown(dropdown_field, choice)

                elif 'assessment' in question_text:
                    answer = self.get_answer('assessment')
                    choice = ""
                    for option in options:
                        if answer == 'yes':
                            choice = option
                        else:
                            if 'no' in option.lower():
                                choice = option
                    # if choice == "":
                    #    choice = options[len(options) - 1]
                    self.select_dropdown(dropdown_field, choice)

                elif 'commut' in question_text or 'on-site' in question_text or 'hybrid' in question_text or 'onsite' in question_text:
                    answer = self.get_answer('commute')

                    choice = ""
                    for option in options:
                        if answer == 'yes':
                            choice = option
                        else:
                            if 'no' in option.lower():
                                choice = option
                    # if choice == "":
                    #    choice = options[len(options) - 1]
                    self.select_dropdown(dropdown_field, choice)

                elif 'country code' in question_text:
                    self.select_dropdown(dropdown_field, self.personal_info['Phone Country Code'])

                elif 'north korea' in question_text:
                    choice = ""
                    for option in options:
                        if 'no' in option.lower():
                            choice = option
                    if choice == "":
                        choice = options[len(options) - 1]
                    self.select_dropdown(dropdown_field, choice)

                elif 'previously employed' in question_text or 'previous employment' in question_text:
                    choice = ""
                    for option in options:
                        if 'no' in option.lower():
                            choice = option
                    if choice == "":
                        choice = options[len(options) - 1]
                    self.select_dropdown(dropdown_field, choice)

                elif 'sponsor' in question_text:
                    answer = self.get_answer('requireVisa')
                    choice = ""
                    for option in options:
                        if answer == 'yes':
                            choice = option
                        else:
                            if 'no' in option.lower():
                                choice = option
                    if choice == "":
                        choice = options[len(options) - 1]
                    self.select_dropdown(dropdown_field, choice)

                elif 'above 18' in question_text.lower():  # Check for "above 18" in the question text
                    choice = ""
                    for option in options:
                        if 'yes' in option.lower():  # Select 'yes' option
                            choice = option
                    if choice == "":
                        choice = options[0]  # Default to the first option if 'yes' is not found
                    self.select_dropdown(dropdown_field, choice)

                elif 'currently living' in question_text or 'currently reside' in question_text or 'city' in question_text or 'location' in question_text:
                    answer = self.get_answer('residency')
                    choice = ""
                    for option in options:
                        if answer == 'yes':
                            choice = option
                        else:
                            if 'no' in option.lower():
                                choice = option
                    if choice == "":
                        choice = options[len(options) - 1]
                    self.select_dropdown(dropdown_field, choice)

                elif 'authorized' in question_text or 'authorised' in question_text:
                    answer = self.get_answer('legallyAuthorized')
                    choice = ""
                    for option in options:
                        if answer == 'yes':
                            # find some common words
                            choice = option
                        else:
                            if 'no' in option.lower():
                                choice = option
                    if choice == "":
                        choice = options[len(options) - 1]
                    self.select_dropdown(dropdown_field, choice)

                elif 'citizenship' in question_text:
                    answer = self.get_answer('legallyAuthorized')
                    choice = ""
                    for option in options:
                        if answer == 'yes':
                            if 'no' in option.lower():
                                choice = option
                    if choice == "":
                        choice = options[len(options) - 1]
                    self.select_dropdown(dropdown_field, choice)

                elif 'clearance' in question_text:
                    answer = self.get_answer('clearance')
                    choice = ""
                    for option in options:
                        if answer == 'yes':
                            choice = option
                        else:
                            if 'no' in option.lower():
                                choice = option
                    if choice == "":
                        choice = options[len(options) - 1]

                    self.select_dropdown(dropdown_field, choice)

                elif any(keyword in question_text.lower() for keyword in
                         [
                             'aboriginal', 'native', 'indigenous', 'tribe', 'first nations',
                             'native american', 'native hawaiian', 'inuit', 'metis', 'maori',
                             'aborigine', 'ancestral', 'native peoples', 'original people',
                             'first people', 'gender', 'race', 'disability', 'latino'
                         ]):
                    negative_keywords = ['prefer', 'decline', 'don\'t', 'specified', 'none']

                    # Pick a "prefer not to say / decline" option; fall back to the
                    # last option (usually the decline choice) so a required
                    # demographic dropdown is never left blank.
                    choice = next((option for option in options if
                               any(neg_keyword in option.lower() for neg_keyword in negative_keywords)), None)
                    if choice is None:
                        choice = options[len(options) - 1]

                    self.select_dropdown(dropdown_field, choice)

                elif 'email' in question_text and (
                        'email address' in question_text
                        or any('@' in o for o in options)):
                    # A genuine email-address picker; LinkedIn prefills it. Previously
                    # this matched ANY question mentioning email — e.g. "we'll email you
                    # an interview link, can you complete it in 24 hours?" — and the bare
                    # `continue` left that dropdown on its placeholder, failing the step.
                    continue

                elif 'experience' in question_text or 'understanding' in question_text or 'familiar' in question_text or 'comfortable' in question_text or 'able to' in question_text:
                    answer = 'no'
                    if self.experience_default > 0:
                        answer = 'yes'
                    else:
                        for experience in self.experience:
                            if experience.lower() in question_text and self.experience[experience] > 0:
                                answer = 'yes'
                                break
                    if answer == 'no':
                        # record unlisted experience as unprepared questions
                        self.record_unprepared_question("dropdown", question_text)

                    choice = ""
                    for option in options:
                        if answer in option.lower():
                            choice = option
                    if choice == "":
                        choice = options[len(options) - 1]
                    self.select_dropdown(dropdown_field, choice)

                else:
                    print(f"Unhandled dropdown question: {question_text}")
                    self.record_unprepared_question("dropdown", question_text)

                    # Ask the AI to choose, but NEVER offer it the placeholder: picking
                    # "Select an option" submits an empty answer and LinkedIn rejects the
                    # whole application at Submit. Indices handed to the model are
                    # contiguous over the selectable options and mapped back here, because
                    # generate_response() range-checks against len(options).
                    selectable = [o for o in options if not self._is_placeholder_option(o)]
                    if not selectable:
                        selectable = list(options)  # degenerate form; nothing better to do
                    choice = selectable[len(selectable) - 1]
                    choices = list(enumerate(selectable))
                    ai_response = self.ai_response_generator.generate_response(
                        question_text,
                        response_type="choice",
                        options=choices
                    )
                    if ai_response is not None and 0 <= ai_response < len(selectable):
                        choice = selectable[ai_response]
                    else:
                        for option in selectable:
                            if 'yes' in option.lower():
                                choice = option
                                break

                    print(f"Selected option: {choice}")
                    self.select_dropdown(dropdown_field, choice)

                # Safety net: a keyword branch may match a question whose options it
                # cannot satisfy (a Yes/No dropdown caught by a branch looking for a
                # language or a country). Leaving the placeholder selected fails the
                # whole application, so make sure something real is chosen.
                try:
                    current = Select(dropdown_field).first_selected_option.text
                except Exception:
                    current = ""
                if self._is_placeholder_option(current):
                    remaining = [o for o in options if not self._is_placeholder_option(o)]
                    if remaining:
                        fallback = next((o for o in remaining if 'yes' in o.lower()),
                                        remaining[len(remaining) - 1])
                        print(f"Placeholder still selected for '{question_text[:60]}' "
                              f"-> falling back to: {fallback}")
                        self.select_dropdown(dropdown_field, fallback)
                continue
            except:
                print("An exception occurred while filling up dropdown field")  # TODO: Put logging behind debug flag

            # Checkbox — typically an attestation or terms agreement.
            try:
                # Clicking the label blindly TOGGLES: on a box LinkedIn had already
                # ticked it turned the box off, and the step then failed with
                # "Select checkbox to proceed". Only click when it is actually clear.
                box = None
                try:
                    box = question.find_element(By.CSS_SELECTOR, "input[type='checkbox']")
                except NoSuchElementException:
                    pass
                if box is not None and box.is_selected():
                    pass  # already agreed; leave it alone
                else:
                    self._click_element(question.find_element(By.TAG_NAME, 'label'))
                    if box is not None and not box.is_selected():
                        # Some layouts intercept the label click; go via the input.
                        self._click_element(box)
            except Exception:
                print("An exception occurred while filling up checkbox field")  # TODO: Put logging behind debug flag

    def unfollow(self):
        """Untick 'follow this company'. The old body called .click() and then called
        .click() again on its None return, so it ALWAYS threw and the bot silently
        followed every company it applied to — a visible mass-follow bot signal."""
        try:
            follow_checkbox = self.browser.find_element(
                By.XPATH, "//label[contains(.,'to stay up to date with their page.')]")
            self._click_element(follow_checkbox)
        except Exception:
            pass

    def send_resume(self):
        print("Trying to send resume")
        # Any file input in the Easy Apply modal is (almost always) the resume upload.
        # Default unlabeled/ambiguous inputs to the resume rather than requiring a
        # label match — the old label-matching silently uploaded nothing when the DOM differed.
        try:
            file_inputs = self.browser.find_elements(By.CSS_SELECTOR, "input[type='file']")
            if not file_inputs:
                print("No file-upload field on this step (resume may already be attached).")
                return
            uploaded_resume = False
            for inp in file_inputs:
                label = ""
                try:
                    label = inp.find_element(By.XPATH, "./ancestor::*[self::div or self::form][1]").text.lower()
                except:
                    pass
                try:
                    if 'cover' in label and self.cover_letter_dir:
                        inp.send_keys(self.cover_letter_dir)
                        print("  Uploaded cover letter.")
                    else:
                        inp.send_keys(self.resume_dir)  # resume / unlabeled / required
                        uploaded_resume = True
                        print("  Uploaded resume.")
                except Exception as e:
                    print(f"  ! upload attempt failed on one input: {type(e).__name__}: {e}")
            if not uploaded_resume:
                print("⚠ WARNING: no resume uploaded on this step — verify resume path & selectors.")
        except Exception as e:
            print(f"Failed to upload resume or cover letter! ({type(e).__name__}: {e})")

    def enter_text(self, element, text):
        # Coerce: send_keys() raises "'int' object is not iterable" on a number, and
        # YAML parses unquoted values like `Mobile Phone Number: 9000000000` and
        # `Zip: 500001` as ints. The phone field therefore failed on every
        # application that asked for it.
        element.clear()
        element.send_keys("" if text is None else str(text))

    def select_dropdown(self, element, text):
        select = Select(element)
        select.select_by_visible_text(text)

    # Radio Select
    def radio_select(self, element, label_text, clickLast=False):
        label = element.find_element(By.TAG_NAME, 'label')
        if label_text in label.text.lower() or clickLast == True:
            label.click()

    # Contact info fill-up
    def contact_info(self, form):
        print("Trying to fill up contact info fields")
        frm_el = form.find_elements(By.TAG_NAME, 'label')
        if len(frm_el) > 0:
            for el in frm_el:
                text = el.text.lower()
                if 'email address' in text:
                    continue
                elif 'phone number' in text:
                    try:
                        country_code_picker = el.find_element(By.XPATH,
                                                              '//select[contains(@id,"phoneNumber")][contains(@id,"country")]')
                        self.select_dropdown(country_code_picker, self.personal_info['Phone Country Code'])
                    except Exception as e:
                        print("Country code " + self.personal_info[
                            'Phone Country Code'] + " not found. Please make sure it is same as in LinkedIn.")
                        print(e)
                    try:
                        phone_number_field = el.find_element(By.XPATH,
                                                             '//input[contains(@id,"phoneNumber")][contains(@id,"nationalNumber")]')
                        self.enter_text(phone_number_field, self.personal_info['Mobile Phone Number'])
                    except Exception as e:
                        print("Could not enter phone number:")
                        print(e)

    def fill_up(self):
        try:
            easy_apply_modal_content = self.browser.find_element(By.CLASS_NAME, "jobs-easy-apply-modal__content")
            form = easy_apply_modal_content.find_element(By.TAG_NAME, 'form')
            try:
                label = form.find_element(By.TAG_NAME, 'h3').text.lower()
                # The specific handlers each cover a fixed set of fields:
                # home_address knows street/city/state/zip, contact_info knows only
                # email and phone. Anything else LinkedIn puts on those steps —
                # a work-authorisation dropdown, a location picker, a checkbox — was
                # left blank with nothing logged, so the step failed validation,
                # re-rendered, and the run looped on it until the step guard tripped.
                # Running the generic handler afterwards fills whatever is left.
                if 'home address' in label:
                    self.home_address(form)
                    self.additional_questions(form)
                elif 'contact info' in label:
                    self.contact_info(form)
                    self.additional_questions(form)
                elif 'resume' in label:
                    self.send_resume()
                    self.additional_questions(form)
                else:
                    self.additional_questions(form)
            except Exception as e:
                print("An exception occurred while filling up the form:")
                print(e)
        except NoSuchElementException:
            # Expected once per application: after Submit the modal is gone, and the
            # step loop calls fill_up() one last time. It was logged as "An exception
            # occurred while searching for form in modal" roughly once per SUCCESSFUL
            # application, which reads like a fault and twice sent me looking for one.
            pass
        except Exception as e:
            print(f"Could not read the application form ({type(e).__name__}: {e})")

    def write_to_file(self, company, job_title, link, location, search_location,
                      status=None, file_name=None):
        to_write = [company, job_title, link, location, search_location, datetime.now(),
                    status or '']
        file_path = (file_name or self.file_name) + ".csv"
        # Log the OUTCOME, not just 'updated <file>'. The old line fired on every write
        # attempt (including failures), which is what made run reports over-count.
        print(f'recorded {status or "row"} -> {file_path}')

        with open(file_path, 'a', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(to_write)

    def record_unprepared_question(self, answer_type, question_text):
        to_write = [answer_type, question_text]
        file_path = self.unprepared_questions_file_name + ".csv"

        try:
            with open(file_path, 'a') as f:
                writer = csv.writer(f)
                writer.writerow(to_write)
                print(f'Updated {file_path} with {to_write}.')
        except:
            print(
                "Special characters in questions are not allowed. Failed to update unprepared questions log.")
            print(question_text)

    def _size_dbg(self, msg):
        if self.debug_company_size:
            print(msg)

    def get_company_size(self, company_name):
        """
        Navigate to company page and extract company size information.
        
        Args:
            company_name: Name of the company to check
            
        Returns:
            str: Company size category ('startup', 'small', 'medium', etc.) or None if not found
        """
        if not self.enable_company_size_filter:
            return None
            
        current_url = self.browser.current_url
        
        try:
            self._size_dbg(f"[DEBUG] Checking company size for: {company_name}")
            
            # Debug: Show what elements are available on the current page
            self.debug_page_elements()
            
            # Multiple strategies to find company link
            company_link = None
            
            # Strategy 1: Look for company name in job details area
            try:
                self._size_dbg(f"[DEBUG] Strategy 1: Looking for company name '{company_name}' in links...")
                
                # More flexible company name matching
                company_name_variations = [
                    company_name,
                    company_name.split()[0] if ' ' in company_name else company_name,  # First word only
                    company_name.replace('.', '').replace(',', '').replace('Inc', '').replace('Ltd', '').strip()  # Clean version
                ]
                
                for name_variant in company_name_variations:
                    company_elements = self.browser.find_elements(By.XPATH, f"//a[contains(translate(text(), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), '{name_variant.lower()}')]")
                    for element in company_elements:
                        href = element.get_attribute('href')
                        if href and '/company/' in href:
                            company_link = href
                            self._size_dbg(f"[DEBUG] Found company link using name variant '{name_variant}': {company_link}")
                            break
                    if company_link:
                        break
                        
            except Exception as e:
                self._size_dbg(f"[DEBUG] Strategy 1 failed: {e}")
            
            # Strategy 2: Look for any company links and match by text
            if not company_link:
                try:
                    self._size_dbg(f"[DEBUG] Strategy 2: Looking for any company links...")
                    company_elements = self.browser.find_elements(By.CSS_SELECTOR, "a[href*='/company/']")
                    self._size_dbg(f"[DEBUG] Found {len(company_elements)} company links to check")
                    
                    for element in company_elements:
                        element_text = element.text.strip()
                        if element_text and any(name.lower() in element_text.lower() or element_text.lower() in name.lower() 
                                              for name in [company_name, company_name.split()[0] if ' ' in company_name else company_name]):
                            company_link = element.get_attribute('href')
                            self._size_dbg(f"[DEBUG] Found company link by text matching '{element_text}': {company_link}")
                            break
                            
                except Exception as e:
                    self._size_dbg(f"[DEBUG] Strategy 2 failed: {e}")
            
            # Strategy 3: Look in specific job posting areas
            if not company_link:
                try:
                    self._size_dbg(f"[DEBUG] Strategy 3: Looking in job posting specific areas...")
                    
                    # Common selectors for company links in job postings
                    selectors = [
                        ".jobs-unified-top-card__company-name a",
                        ".job-details-jobs-unified-top-card__company-name a", 
                        "[data-entity-urn*='company:'] a",
                        ".artdeco-entity-lockup__subtitle a",
                        ".jobs-poster__name a"
                    ]
                    
                    for selector in selectors:
                        try:
                            elements = self.browser.find_elements(By.CSS_SELECTOR, selector)
                            for element in elements:
                                href = element.get_attribute('href')
                                if href and '/company/' in href:
                                    company_link = href
                                    self._size_dbg(f"[DEBUG] Found company link using selector '{selector}': {company_link}")
                                    break
                            if company_link:
                                break
                        except:
                            continue
                            
                except Exception as e:
                    self._size_dbg(f"[DEBUG] Strategy 3 failed: {e}")
                
            if not company_link:
                self._size_dbg(f"[DEBUG] Could not find company page link for {company_name} using any strategy")
                return None
                
            self._size_dbg(f"[DEBUG] Navigating to company page: {company_link}")
            self.browser.get(company_link)
            time.sleep(random.uniform(3, 5))
            
            # Extract company size from company page with multiple strategies
            company_size = None
            
            try:
                self._size_dbg(f"[DEBUG] Extracting company size from company page...")
                
                # Enhanced size patterns based on LinkedIn's current structure (like Meril example)
                size_patterns = [
                    # Modern LinkedIn company header (where "1K-5K employees" appears)
                    "//*[contains(text(), 'K employees') or contains(text(), 'k employees')]",
                    "//*[contains(text(), 'K-') and contains(text(), 'employees')]",
                    "//*[contains(text(), 'k-') and contains(text(), 'employees')]", 
                    "//*[contains(text(), '1K-') or contains(text(), '5K-') or contains(text(), '10K-')]",
                    
                    # Standard formats with thousands separator
                    "//*[contains(text(), ',') and contains(text(), 'employees')]",
                    "//*[contains(text(), ',') and contains(text(), 'employee')]",
                    
                    # Range formats (1-10, 51-200, etc.)
                    "//*[contains(text(), '-') and contains(text(), 'employees')]",
                    "//*[contains(text(), '-') and contains(text(), 'employee')]",
                    
                    # Plus formats (10,000+, 500+)
                    "//*[contains(text(), '+') and contains(text(), 'employees')]",
                    "//*[contains(text(), '+') and contains(text(), 'employee')]",
                    
                    # Company info section patterns
                    "//div[contains(@class, 'org-top-card-summary-info-list')]//text()[contains(., 'employee')]/..",
                    "//div[contains(@class, 'org-about-company-module')]//text()[contains(., 'employee')]/..",
                    
                    # Traditional LinkedIn patterns (fallback)
                    "//dt[contains(translate(text(), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'company size')]/following-sibling::dd",
                    "//dt[contains(translate(text(), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'size')]/following-sibling::dd",
                    
                    # Generic employee-containing text
                    "//*[contains(translate(text(), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'employees')]",
                    "//*[contains(translate(text(), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'employee')]",
                    "//span[contains(translate(text(), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'employees')]",
                ]
                
                for i, pattern in enumerate(size_patterns):
                    try:
                        if pattern.startswith("//") or pattern.startswith("/"):
                            # XPath
                            size_elements = self.browser.find_elements(By.XPATH, pattern)
                        else:
                            # CSS selector
                            size_elements = self.browser.find_elements(By.CSS_SELECTOR, pattern)
                            
                        self._size_dbg(f"[DEBUG] Pattern {i+1} found {len(size_elements)} elements")
                        
                        for element in size_elements:
                            size_text = element.text.strip()
                            if size_text:
                                self._size_dbg(f"[DEBUG] Checking text: '{size_text}'")
                                if any(keyword in size_text.lower() for keyword in ['employee', 'employees', 'staff', 'people']):
                                    company_size = self._categorize_company_size(size_text)
                                    if company_size:
                                        self._size_dbg(f"[DEBUG] Successfully categorized: '{size_text}' -> {company_size}")
                                        break
                        if company_size:
                            break
                    except Exception as inner_e:
                        self._size_dbg(f"[DEBUG] Pattern {i+1} failed: {inner_e}")
                        continue
                        
            except Exception as e:
                self._size_dbg(f"[DEBUG] Error extracting company size: {e}")
                
            # Navigate back to job page
            self._size_dbg("[DEBUG] Navigating back to job page...")
            self.browser.get(current_url)
            time.sleep(random.uniform(2, 4))
            
            if company_size:
                self._size_dbg(f"[DEBUG] Company size detected: {company_size}")
                return company_size
            else:
                self._size_dbg("[DEBUG] Could not determine company size")
                return None
                
        except Exception as e:
            self._size_dbg(f"[DEBUG] Error in get_company_size: {e}")
            # Ensure we navigate back to the original job page
            try:
                self.browser.get(current_url)
                time.sleep(random.uniform(2, 4))
            except:
                pass
            return None

    def _categorize_company_size(self, size_text):
        """
        Categorize company size based on employee count text.
        
        Args:
            size_text: Text containing employee count information
            
        Returns:
            str: Size category or None
        """
        original_text = size_text
        size_text = size_text.lower().replace(',', '').replace('+', '').strip()
        
        self._size_dbg(f"[DEBUG] Categorizing size text: '{original_text}' -> '{size_text}'")
        
        # Extract numbers and handle K/k multipliers
        import re
        
        # Handle formats like "1K-5K employees", "10K+ employees", "1k to 5k", etc.
        # Match ranges first so we don't lose the upper bound to a lazy single-K match.
        k_range = re.search(r'(\d+)\s*k\s*(?:-|to|–|—)\s*(\d+)\s*k', size_text)
        k_single = re.search(r'(\d+)\s*k', size_text)

        if k_range:
            numbers = [int(k_range.group(1)) * 1000, int(k_range.group(2)) * 1000]
            self._size_dbg(f"[DEBUG] Found K range: {k_range.groups()} -> {numbers}")
        elif k_single:
            numbers = [int(k_single.group(1)) * 1000]
            self._size_dbg(f"[DEBUG] Found K single: {k_single.groups()} -> {numbers}")
        else:
            # Standard number extraction
            numbers = re.findall(r'\d+', size_text.replace(',', ''))
            if numbers:
                numbers = [int(num) for num in numbers]
                self._size_dbg(f"[DEBUG] Extracted standard numbers: {numbers}")
            else:
                self._size_dbg(f"[DEBUG] No numbers found in text: '{size_text}'")
                return None
        
        # Determine the size value to use
        max_size = None
        
        # Handle different formats
        if '-' in size_text or 'to' in size_text:
            # Range format like "51-200 employees" or "1 to 10 employees"
            if len(numbers) >= 2:
                max_size = max(numbers)  # Take the upper bound
                self._size_dbg(f"[DEBUG] Range detected, using upper bound: {max_size}")
        elif '+' in original_text or 'more' in size_text or 'over' in size_text:
            # Format like "10,000+ employees" or "more than 1000"
            max_size = numbers[0] * 2  # Assume it could be up to 2x the stated number
            self._size_dbg(f"[DEBUG] '+' or 'more than' detected, estimating: {max_size}")
        elif len(numbers) == 1:
            max_size = numbers[0]
            self._size_dbg(f"[DEBUG] Single number detected: {max_size}")
        else:
            # Multiple numbers, take the largest
            max_size = max(numbers)
            self._size_dbg(f"[DEBUG] Multiple numbers, taking largest: {max_size}")
            
        if max_size is None:
            self._size_dbg(f"[DEBUG] Could not determine max_size from: {numbers}")
            return None
            
        # Categorize based on employee count
        if max_size <= 10:
            category = 'startup'
        elif max_size <= 50:
            category = 'small'
        elif max_size <= 200:
            category = 'medium'
        elif max_size <= 500:
            category = 'mediumLarge'
        elif max_size <= 1000:
            category = 'large'
        elif max_size <= 5000:
            category = 'veryLarge'
        elif max_size <= 10000:
            category = 'enterprise'
        else:
            category = 'megaCorp'
            
        self._size_dbg(f"[DEBUG] Categorized {max_size} employees as: {category}")
        return category
            
    def check_company_size_filter(self, company_size):
        """
        Check if the company size matches the configured filter.
        
        Args:
            company_size: Company size category
            
        Returns:
            bool: True if company size is acceptable, False otherwise
        """
        if not self.enable_company_size_filter or not company_size:
            return True  # Don't filter if feature disabled or size unknown
            
        return self.company_size_filter.get(company_size, False)

    def debug_page_elements(self):
        """Debug helper to see what elements are available on the current page"""
        if not self.debug_company_size:
            return
            
        try:
            self._size_dbg("[DEBUG] === PAGE ELEMENT ANALYSIS ===")
            
            # Check for company-related elements
            company_selectors = [
                "a[href*='/company/']",
                ".jobs-unified-top-card__company-name",
                ".artdeco-entity-lockup__subtitle", 
                ".jobs-poster__name",
                "[data-entity-urn*='company:']"
            ]
            
            for selector in company_selectors:
                try:
                    elements = self.browser.find_elements(By.CSS_SELECTOR, selector)
                    self._size_dbg(f"[DEBUG] Selector '{selector}': {len(elements)} elements found")
                    for i, elem in enumerate(elements[:3]):  # Show first 3
                        text = elem.text.strip()[:50]  # First 50 chars
                        href = elem.get_attribute('href') or 'No href'
                        self._size_dbg(f"[DEBUG]   Element {i+1}: '{text}' -> {href}")
                except Exception as e:
                    self._size_dbg(f"[DEBUG] Selector '{selector}' failed: {e}")
            
            # Check for any links containing company keywords
            all_links = self.browser.find_elements(By.TAG_NAME, "a")
            company_links = [link for link in all_links if link.get_attribute('href') and '/company/' in link.get_attribute('href')]
            self._size_dbg(f"[DEBUG] Total links with '/company/': {len(company_links)}")
            
            for i, link in enumerate(company_links[:5]):  # Show first 5
                text = link.text.strip()[:30]
                href = link.get_attribute('href')
                self._size_dbg(f"[DEBUG]   Company link {i+1}: '{text}' -> {href}")
                
            self._size_dbg("[DEBUG] === END PAGE ANALYSIS ===")
            
        except Exception as e:
            self._size_dbg(f"[DEBUG] Error in debug_page_elements: {e}")

    def scroll_slow(self, scrollable_element, start=0, end=3600, step=100, reverse=False):
        if reverse:
            start, end = end, start
            step = -step

        # Purely cosmetic (bot-detection avoidance), so it must never cost real time.
        # Each iteration is a webdriver command, and on a sluggish page every one can
        # run to the command timeout — 32 of them was over an hour. Budget the whole
        # scroll and give up quietly when it is spent.
        deadline = time.time() + 20
        for i in range(start, end, step):
            if time.time() > deadline:
                break
            try:
                self.browser.execute_script(
                    "arguments[0].scrollTo(0, {})".format(i), scrollable_element)
            except Exception:
                break  # the element or page is gone; scrolling is not worth retrying
            time.sleep(random.uniform(0.1, .6))

    def avoid_lock(self):
        if self.disable_lock:
            return

        pyautogui.keyDown('ctrl')
        pyautogui.press('esc')
        pyautogui.keyUp('ctrl')
        time.sleep(1.0)
        pyautogui.press('esc')

    def get_base_search_url(self, parameters):
        remote_url = ""
        lessthanTenApplicants_url = ""
        newestPostingsFirst_url = ""

        if parameters.get('remote'):
            remote_url = "&f_WT=2"
        else:
            remote_url = ""
            # TO DO: Others &f_WT= options { WT=1 onsite, WT=2 remote, WT=3 hybrid, f_WT=1%2C2%2C3 }

        if parameters['lessthanTenApplicants']:
            lessthanTenApplicants_url = "&f_EA=true"

        if parameters['newestPostingsFirst']:
            newestPostingsFirst_url += "&sortBy=DD"

        level = 1
        experience_level = parameters.get('experienceLevel', [])
        experience_url = "f_E="
        for key in experience_level.keys():
            if experience_level[key]:
                experience_url += "%2C" + str(level)
            level += 1

        distance_url = "?distance=" + str(parameters['distance'])

        job_types_url = "f_JT="
        job_types = parameters.get('jobTypes', [])
        # job_types = parameters.get('experienceLevel', [])
        for key in job_types:
            if job_types[key]:
                job_types_url += "%2C" + key[0].upper()

        date_url = ""
        dates = {"all time": "", "month": "&f_TPR=r2592000", "week": "&f_TPR=r604800", "24 hours": "&f_TPR=r86400"}
        date_table = parameters.get('date', [])
        for key in date_table.keys():
            if date_table[key]:
                date_url = dates[key]
                break

        easy_apply_url = "&f_AL=true"

        extra_search_terms = [distance_url, remote_url, lessthanTenApplicants_url, newestPostingsFirst_url, job_types_url, experience_url]
        extra_search_terms_str = '&'.join(
            term for term in extra_search_terms if len(term) > 0) + easy_apply_url + date_url

        return extra_search_terms_str

    def next_job_page(self, position, location, job_page):
        self.browser.get("https://www.linkedin.com/jobs/search/" + self.base_search_url +
                         "&keywords=" + position + location + "&start=" + str(job_page * 25))

        self.avoid_lock()
