# linkedin-easyapply-ai

A fork of [madingess/EasyApplyBot](https://github.com/madingess/EasyApplyBot), a Python + Selenium bot that
applies to LinkedIn jobs through the Easy Apply button. This fork adds an LLM fit filter, LLM answers for
free-text questions, currency-aware salary answers, and a separate collector for jobs that apply on company
sites instead of LinkedIn.

> **Warning.** Automating LinkedIn is against LinkedIn's User Agreement. LinkedIn can restrict or ban
> accounts that use bots. Use it at your own risk, at low volume, and treat it as an educational project.

## What this fork adds

| Area | Change |
| --- | --- |
| Fit filter | Before applying, an OpenAI model reads the posting next to your résumé and a rubric from `config.yaml` (`jobPreferences.criteria`) and decides APPLY or SKIP, with a one-line reason in the run log. If the API call fails, the job is skipped, never applied to blindly. |
| Form answers | Questions with no configured answer go to the model, which answers from your résumé and profile. Unanswered questions are logged for you to add. |
| Salary | Answers are matched to the posting's currency (INR, USD, ...) and units (annual, monthly, lakhs), so an INR figure never lands in a USD field. |
| Academic scores | CGPA / percentage questions read from `education` in the config instead of a generic number. |
| Limits | Per-company and per-day application limits, plus a stop when LinkedIn's own daily Easy Apply limit appears. |
| Reliability | Recovers from a closed browser, network loss on wake-up (`netwait.py`), and typeahead location fields. |
| External jobs | `collect_external_jobs.py` collects remote jobs from Greenhouse / Lever / Ashby board APIs, Indeed, Remotive and RemoteOK without logging in. `collect_external_links.py` saves the external "Apply" links of LinkedIn postings. |
| Reports | `send_report.py` emails a run summary; `inbox_scan.py` reads replies from employers. |

## How to run

Requires Python 3.10+ and Google Chrome.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp config.example.yaml config.yaml      # config.yaml is git-ignored
```

Fill in `config.yaml`: LinkedIn login, OpenAI key, your details, résumé paths, positions and locations.
[SETUP.md](SETUP.md) walks through each section. Then:

```bash
python main.py                          # Easy Apply on LinkedIn
python launcher.py                      # menu: Easy Apply or external-links mode
python collect_external_jobs.py         # collect off-LinkedIn jobs (no login)
```

Run the offline tests:

```bash
pip install pytest
python -m pytest
```

`test_company_size.py` and `test_job_iteration.py` are live checks that log in to LinkedIn; they are skipped
unless `LINKEDIN_LIVE_TEST=1` is set.

## Sample output

The run log shows each fit decision and each recorded application (example values):

```
AI reason [APPLY]: Backend Python role asking for 2-4 years, remote in the candidate's region
AI reason [SKIP]: Engineering manager role with direct reports
recorded applied -> output.csv
```

`output.csv` gets one row per application: company, job title, link, job location, search location,
timestamp and status.

## Tech stack

Python, Selenium, webdriver-manager, OpenAI API, PyYAML, pypdf, python-jobspy, pandas, pytest.

## Credits

This project is built on the work of:

- [Nathan Duma](https://github.com/NathanDuma): original developer,
  [NathanDuma/LinkedIn-Easy-Apply-Bot](https://github.com/NathanDuma/LinkedIn-Easy-Apply-Bot)
- [voidbydefault](https://github.com/voidbydefault): improvements and maintenance,
  [voidbydefault/EasyApplyBot](https://github.com/voidbydefault/EasyApplyBot)
- [Micheal Dingess](https://github.com/madingess/) and taimur: maintenance and updates,
  [madingess/EasyApplyBot](https://github.com/madingess/EasyApplyBot)

Changes in this fork: Goutham Sanditi, 2026.

## License

GPL-3.0, the same as the upstream project. See [LICENSE](LICENSE). This is a modified version of
madingess/EasyApplyBot; the table above lists what was changed.
