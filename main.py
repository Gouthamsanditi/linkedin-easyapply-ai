import yaml, os, sys, json, glob, traceback
from datetime import datetime
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from validate_email import validate_email
from webdriver_manager.chrome import ChromeDriverManager
from linkedineasyapply import LinkedinEasyApply, BrowserGone

def chromedriver_path():
    """Path to a usable chromedriver.

    ChromeDriverManager().install() contacts Google on EVERY run to check for a
    newer build. When launchd fires the job as the Mac wakes, that call raises
    ConnectionError and takes the whole run with it. Try it first (it validates the driver against the installed
    Chrome), but fall back to the newest cached driver when the network is not
    there yet.
    """
    try:
        return ChromeDriverManager().install()
    except Exception as e:
        cached = glob.glob(os.path.expanduser(
            "~/.wdm/drivers/chromedriver/*/*/*/chromedriver"))
        cached = [p for p in cached if os.path.isfile(p) and os.access(p, os.X_OK)]
        if not cached:
            raise
        newest = max(cached, key=os.path.getmtime)
        print(f"ChromeDriverManager unavailable ({type(e).__name__}); "
              f"using cached driver {newest}")
        return newest


def init_browser():
    browser_options = Options()
    options = [
        '--disable-blink-features',
        '--no-sandbox',
        '--start-maximized',
        '--disable-extensions',
        '--ignore-certificate-errors',
        '--disable-blink-features=AutomationControlled',
        '--remote-debugging-port=9222'
    ]

    # Restore session if possible (avoids login everytime)
    user_data_dir = os.path.join(os.getcwd(), "chrome_bot")
    browser_options.add_argument(f"user-data-dir={user_data_dir}")

    for option in options:
        browser_options.add_argument(option)

    service = Service(chromedriver_path())
    driver = webdriver.Chrome(service=service, options=browser_options)
    # Cap how long ANY single webdriver command may block. Without this the client
    # waits forever on an unresponsive browser: a run hung inside execute_script for
    # 11+ hours and, because launchd will not start a second instance of a job that
    # is still running, silently blocked every scheduled slot for two days.
    # Set on the live connection — the class-level RemoteConnection.set_timeout() is
    # deprecated in Selenium 4.38 and raises AttributeError before a client config
    # exists. Best effort: the run_daily watchdog is the real backstop.
    try:
        driver.command_executor.set_timeout(COMMAND_TIMEOUT_SECONDS)
        print(f"webdriver command timeout: {COMMAND_TIMEOUT_SECONDS}s")
    except Exception as e:
        print(f"Could not set webdriver command timeout ({type(e).__name__}: {e}); "
              f"relying on the run watchdog instead.")

    driver.implicitly_wait(1)  # Wait time in seconds to allow loading of elements
    # Abort a page load after 45s instead of hanging to the 120s command timeout
    # (protects against slow LinkedIn pages / a sluggish profile).
    driver.set_page_load_timeout(45)
    driver.set_window_position(0, 0)
    driver.maximize_window()
    return driver

def validate_yaml():
    with open("config.yaml", 'r', encoding='utf-8') as stream:
        try:
            parameters = yaml.safe_load(stream)
        except yaml.YAMLError as exc:
            raise exc

    mandatory_params = ['email',
                        'password',
                        'disableAntiLock',
                        'remote',
                        'lessthanTenApplicants',
                        'newestPostingsFirst',
                        'experienceLevel',
                        'jobTypes',
                        'date',
                        'positions',
                        'locations',
                        'residentStatus',
                        'distance',
                        'outputFileDirectory',
                        'checkboxes',
                        'universityGpa',
                        'languages',
                        'experience',
                        'personalInfo',
                        'eeo',
                        'uploads',
                        'enableCompanySizeFilter',
                        'companySizeFilter']

    for mandatory_param in mandatory_params:
        if mandatory_param not in parameters:
            raise Exception(mandatory_param + ' is not defined in the config.yaml file!')

    assert validate_email(parameters['email'])
    assert len(str(parameters['password'])) > 0
    assert isinstance(parameters['disableAntiLock'], bool)
    assert isinstance(parameters['remote'], bool)
    assert isinstance(parameters['lessthanTenApplicants'], bool)
    assert isinstance(parameters['newestPostingsFirst'], bool)
    assert isinstance(parameters['residentStatus'], bool)
    assert len(parameters['experienceLevel']) > 0
    experience_level = parameters.get('experienceLevel', [])
    at_least_one_experience = False

    for key in experience_level.keys():
        if experience_level[key]:
            at_least_one_experience = True
    assert at_least_one_experience

    assert len(parameters['jobTypes']) > 0
    job_types = parameters.get('jobTypes', [])
    at_least_one_job_type = False
    for key in job_types.keys():
        if job_types[key]:
            at_least_one_job_type = True

    assert at_least_one_job_type
    assert len(parameters['date']) > 0
    date = parameters.get('date', [])
    at_least_one_date = False

    for key in date.keys():
        if date[key]:
            at_least_one_date = True
    assert at_least_one_date

    approved_distances = {0, 5, 10, 25, 50, 100}
    assert parameters['distance'] in approved_distances
    assert len(parameters['positions']) > 0
    assert len(parameters['locations']) > 0
    assert len(parameters['uploads']) >= 1 and 'resume' in parameters['uploads']
    assert len(parameters['checkboxes']) > 0

    checkboxes = parameters.get('checkboxes', [])
    assert isinstance(checkboxes['driversLicence'], bool)
    assert isinstance(checkboxes['requireVisa'], bool)
    assert isinstance(checkboxes['legallyAuthorized'], bool)
    assert isinstance(checkboxes['certifiedProfessional'], bool)
    assert isinstance(checkboxes['urgentFill'], bool)
    assert isinstance(checkboxes['commute'], bool)
    assert isinstance(checkboxes['backgroundCheck'], bool)
    assert isinstance(checkboxes['securityClearance'], bool)
    assert 'degreeCompleted' in checkboxes
    assert isinstance(parameters['universityGpa'], (int, float))

    languages = parameters.get('languages', [])
    language_types = {'none', 'conversational', 'professional', 'native or bilingual'}
    for language in languages:
        assert languages[language].lower() in language_types

    experience = parameters.get('experience', [])
    for tech in experience:
        assert isinstance(experience[tech], int)
    assert 'default' in experience

    assert len(parameters['personalInfo'])
    personal_info = parameters.get('personalInfo', [])
    for info in personal_info:
        assert personal_info[info] != ''

    assert len(parameters['eeo'])
    eeo = parameters.get('eeo', [])
    for survey_question in eeo:
        assert eeo[survey_question] != ''

    if parameters.get('openaiApiKey') == 'sk-proj-your-openai-api-key':
        # Overwrite the default value with None to indicate internally that the OpenAI API key is not configured
        print("OpenAI API key not configured. Defaulting to empty responses for text fields.")
        parameters['openaiApiKey'] = None

    # Validate company size filter parameters
    assert isinstance(parameters['enableCompanySizeFilter'], bool)
    
    # If company size filter is enabled, validate that at least one size range is selected
    if parameters['enableCompanySizeFilter']:
        company_size_filter = parameters.get('companySizeFilter', {})
        assert len(company_size_filter) > 0
        
        at_least_one_size_selected = False
        valid_size_keys = ['startup', 'small', 'medium', 'mediumLarge', 'large', 'veryLarge', 'enterprise', 'megaCorp']
        
        for key in valid_size_keys:
            if key in company_size_filter:
                assert isinstance(company_size_filter[key], bool)
                if company_size_filter[key]:
                    at_least_one_size_selected = True
        
        if not at_least_one_size_selected:
            print("Warning: Company size filter is enabled but no size ranges are selected. All companies will be filtered out.")

    return parameters

# Exit codes, so a scheduled run can be alerted on instead of failing silently.
EXIT_OK = 0
EXIT_SECURITY_CHECK = 2   # LinkedIn challenge — needs a human at the browser
EXIT_CRASH = 3
EXIT_NO_APPLICATIONS = 4  # ran to completion but submitted nothing (suspicious)
EXIT_LINKEDIN_CAP = 5     # LinkedIn's own throttle fired — we did not stop first
EXIT_BROWSER_GONE = 7     # the browser window died mid-run

STATUS_FILE = "last_run.json"
# 30s, not 120. A single command never legitimately takes half a minute, and the
# bot runs loops that issue dozens of them: scroll_slow alone makes 32
# execute_script calls, so at 120s it could burn 64 minutes on its own, and a run
# hung that way is killed by the watchdog having applied to nothing.
COMMAND_TIMEOUT_SECONDS = 30


def write_status(summary):
    """Write a machine-readable run summary. A cron job that silently no-ops for days
    is the main risk of unattended running; this makes the last outcome inspectable."""
    try:
        with open(STATUS_FILE, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)
    except Exception as e:
        print(f"Could not write {STATUS_FILE}: {type(e).__name__}: {e}")


if __name__ == '__main__':
    summary = {
        "started": datetime.now().isoformat(timespec="seconds"),
        "finished": None, "outcome": "unknown", "exit_code": None,
        "dry_run": None, "applied": 0, "failed": 0, "skipped": 0, "message": "",
    }
    parameters, browser, bot, exit_code = None, None, None, EXIT_OK

    try:
        parameters = validate_yaml()
        summary["dry_run"] = bool(parameters.get("dryRun"))
        browser = init_browser()
        bot = LinkedinEasyApply(parameters, browser)
        bot.login()
        bot.security_check()
        bot.start_applying()
        summary["outcome"] = "ok"
    except SystemExit as e:
        # security_check() raises SystemExit when a challenge appears in a
        # non-interactive session. Surface it as its own code, not as success.
        #
        # PRINT IT. This handler catches EVERY SystemExit, not just a challenge, and
        # the reason used to go straight into summary["message"] and never reach the
        # screen -- so a run that died because it "landed on <some url>" reported the
        # bare word "security_check" and nothing else. The one fact needed to debug it
        # was captured and then thrown away.
        msg = str(e)
        # Take the label from what the raiser actually wrote. This handler catches
        # EVERY SystemExit, and calling them all "security_check" is exactly how a
        # plain failed login spent three weeks disguised as a CAPTCHA in the digest.
        summary["outcome"] = "login_failed" if msg.startswith("login:") else "security_check"
        summary["message"] = msg
        if msg:
            print(f"\n\u26a0 {msg}")
        exit_code = EXIT_SECURITY_CHECK
    except KeyboardInterrupt:
        summary["outcome"] = "interrupted"
        exit_code = EXIT_OK
    except BrowserGone as e:
        # Not a crash: the browser died, so no amount of retrying would have helped.
        # Reported distinctly so the alert says what actually happened.
        summary["outcome"] = "browser_gone"
        summary["message"] = f"browser window closed mid-run: {e}"
        exit_code = EXIT_BROWSER_GONE
    except Exception as e:
        summary["outcome"] = "crash"
        summary["message"] = f"{type(e).__name__}: {e}"
        traceback.print_exc()
        exit_code = EXIT_CRASH
    finally:
        if bot is not None:
            summary["applied"] = getattr(bot, "session_applied", 0)
            summary["failed"] = getattr(bot, "session_failed", 0)
            summary["skipped"] = getattr(bot, "session_skipped", 0)
        stopped = getattr(bot, "stopped_reason", None) if bot is not None else None
        if exit_code == EXIT_OK and summary["outcome"] == "ok":
            if stopped in ('self_cap', 'run_quota'):
                # Both are healthy, expected halts — alerting on either would fire a
                # false alarm every day and train the alerts to be ignored. They are
                # still reported distinctly: "took its share" and "the day is done"
                # mean different things when reading a day's runs back.
                summary["outcome"] = ("run_quota" if stopped == 'run_quota'
                                      else "cap_reached")
            elif stopped == 'linkedin_cap':
                # LinkedIn throttled us before our own cap did — that IS worth knowing.
                summary["outcome"] = "linkedin_throttled"
                exit_code = EXIT_LINKEDIN_CAP
            elif stopped == 'browser_gone':
                summary["outcome"] = "browser_gone"
                exit_code = EXIT_BROWSER_GONE
            elif summary["applied"] == 0:
                # Otherwise a clean run that applied to nothing means something upstream
                # broke: expired session, changed selectors, over-strict filter.
                summary["outcome"] = "no_applications"
                exit_code = EXIT_NO_APPLICATIONS
        summary["finished"] = datetime.now().isoformat(timespec="seconds")
        summary["exit_code"] = exit_code
        write_status(summary)
        print(f"\n=== run summary: {summary['outcome']} | applied {summary['applied']}"
              f" | failed {summary['failed']} | skipped {summary['skipped']}"
              f"{' | DRY RUN' if summary['dry_run'] else ''} ===")
        if browser is not None:
            try:
                browser.quit()
            except Exception:
                pass
    sys.exit(exit_code)