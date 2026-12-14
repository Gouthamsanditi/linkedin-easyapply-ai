#!/usr/bin/env python3
"""
Focused tests for the External Links Collector FIXES:
  1. Persistent CSV dedup (load_seen_jobs)
  2. get_company_size restores the original job page after navigating away
  3. get_external_apply_url captures the new-tab URL and cleans up tabs
  4. AI job-fit evaluator is wired in
  5. Easy Apply (f_EA) filter is NOT injected into the search URL

These use a lightweight fake Selenium driver so the real logic runs without
hitting LinkedIn.
"""
import csv
import os
import tempfile
from unittest.mock import Mock

from collect_external_links import LinkedinExternalJobCollector


def base_params(output_dir, **overrides):
    params = {
        'email': 'test@example.com',
        'password': 'secret',
        'disableAntiLock': True,
        'remote': False,
        'lessthanTenApplicants': True,   # would have injected f_EA=true in the old code
        'newestPostingsFirst': False,
        'experienceLevel': {'entry': True},
        'jobTypes': {'full-time': True},
        'date': {'all time': True},
        'positions': ['Software Engineer'],
        'locations': ['Remote'],
        'residentStatus': True,
        'distance': 25,
        'outputFileDirectory': output_dir,
        'enableCompanySizeFilter': False,
        'companySizeFilter': {},
        'evaluateJobFit': False,         # no API key in tests
        'openaiApiKey': '',
    }
    params.update(overrides)
    return params


class FakeElement:
    def __init__(self, text='', href=None):
        self._text = text
        self._attrs = {'href': href} if href else {}

    @property
    def text(self):
        return self._text

    def get_attribute(self, name):
        return self._attrs.get(name)

    def click(self):
        pass


def test_no_easy_apply_filter():
    print("\n[1] f_EA Easy Apply filter must NOT appear despite lessthanTenApplicants=True")
    with tempfile.TemporaryDirectory() as d:
        c = LinkedinExternalJobCollector(base_params(d), Mock())
        assert 'f_EA' not in c.base_search_url, f"f_EA leaked into URL: {c.base_search_url}"
        assert 'f_AL' not in c.base_search_url, "Easy Apply (f_AL) must not be present"
        print(f"    OK  base_search_url = {c.base_search_url}")


def test_csv_dedup():
    print("\n[2] load_seen_jobs pre-loads previously collected LinkedIn URLs")
    with tempfile.TemporaryDirectory() as d:
        csv_path = os.path.join(d, 'external_job_links.csv')
        with open(csv_path, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(['Timestamp', 'Job Title', 'Company', 'Location', 'LinkedIn URL',
                        'External Apply URL', 'Company Size', 'Poster',
                        'Search Position', 'Search Location'])
            w.writerow(['t', 'SWE', 'Acme', 'Remote', 'https://linkedin.com/jobs/view/111',
                        'https://acme.com/apply', 'N/A', 'N/A', 'SWE', 'Remote'])
            w.writerow(['t', 'SWE', 'Beta', 'Remote', 'https://linkedin.com/jobs/view/222',
                        'https://beta.com/apply', 'N/A', 'N/A', 'SWE', 'Remote'])
        c = LinkedinExternalJobCollector(base_params(d), Mock())
        assert 'https://linkedin.com/jobs/view/111' in c.seen_jobs
        assert 'https://linkedin.com/jobs/view/222' in c.seen_jobs
        assert len(c.seen_jobs) == 2
        print(f"    OK  pre-loaded {len(c.seen_jobs)} seen jobs from CSV")


def test_company_size_restores_url():
    print("\n[3] get_company_size navigates back to the job page (no context loss)")

    class SizeBrowser:
        JOB_URL = 'https://www.linkedin.com/jobs/view/999/'
        COMPANY_URL = 'https://www.linkedin.com/company/acme/'

        def __init__(self):
            self.current_url = self.JOB_URL
            self.visited = []

        def find_element(self, by, sel):
            return FakeElement(href=self.COMPANY_URL)

        def find_elements(self, by, sel):
            return [FakeElement(text='201-500 employees')]

        def get(self, url):
            self.visited.append(url)
            self.current_url = url

    with tempfile.TemporaryDirectory() as d:
        c = LinkedinExternalJobCollector(base_params(d, enableCompanySizeFilter=True,
                                                     companySizeFilter={'mediumLarge': True}), Mock())
        b = SizeBrowser()
        c.browser = b
        size = c.get_company_size('Acme')
        assert size == '201-500 employees', f"unexpected size: {size}"
        assert b.current_url == SizeBrowser.JOB_URL, f"did not return to job page: {b.current_url}"
        assert c.check_company_size_filter(size) is True
        print(f"    OK  size='{size}', browser restored to job URL, filter matched")


def test_external_url_new_tab_capture():
    print("\n[4] get_external_apply_url captures new-tab URL and closes the tab")

    class TabBrowser:
        EXTERNAL = 'https://careers.acme.com/apply/123'

        def __init__(self):
            self.window_handles = ['main']
            self.current_window_handle = 'main'
            self._current_url = 'https://www.linkedin.com/jobs/view/999/'
            self.closed = []

        @property
        def current_url(self):
            return self._current_url

        def find_element(self, by, sel):
            # The apply button lookup.
            if 'jobs-apply-button' in sel or 'company website' in sel:
                return FakeApplyButton(self)
            raise Exception("not found")

        def find_elements(self, by, sel):
            return []

        class _SwitchTo:
            def __init__(self, b):
                self.b = b
            def window(self, handle):
                self.b.current_window_handle = handle
                if handle == 'external_tab':
                    self.b._current_url = TabBrowser.EXTERNAL
                else:
                    self.b._current_url = 'https://www.linkedin.com/jobs/view/999/'

        @property
        def switch_to(self):
            return TabBrowser._SwitchTo(self)

        def close(self):
            self.closed.append(self.current_window_handle)
            self.window_handles = [h for h in self.window_handles if h != self.current_window_handle]

    class FakeApplyButton:
        def __init__(self, browser):
            self.browser = browser
        @property
        def text(self):
            return 'Apply'
        def get_attribute(self, name):
            return 'Apply on company website' if name == 'aria-label' else None
        def click(self):
            # Simulate LinkedIn opening the external site in a new tab.
            self.browser.window_handles = ['main', 'external_tab']

    with tempfile.TemporaryDirectory() as d:
        c = LinkedinExternalJobCollector(base_params(d), Mock())
        b = TabBrowser()
        c.browser = b
        url = c.get_external_apply_url()
        assert url == TabBrowser.EXTERNAL, f"unexpected url: {url}"
        assert 'external_tab' in b.closed, "external tab was not closed"
        assert b.current_window_handle == 'main', "focus not restored to job tab"
        print(f"    OK  captured '{url}', closed external tab, restored focus")


def test_ai_evaluator_wired():
    print("\n[5] AI job-fit evaluator object is constructed and respects evaluateJobFit")
    with tempfile.TemporaryDirectory() as d:
        c = LinkedinExternalJobCollector(base_params(d, evaluateJobFit=True), Mock())
        assert c.ai_response_generator is not None, "AI evaluator not constructed"
        # No API key -> internal client is None, so filtering is safely skipped.
        assert c.ai_response_generator._client is None
        assert hasattr(c.ai_response_generator, 'evaluate_job_fit')
        print("    OK  AIResponseGenerator wired; disabled gracefully without API key")


def run():
    print("=" * 70)
    print("EXTERNAL COLLECTOR — FIX VERIFICATION")
    print("=" * 70)
    tests = [
        test_no_easy_apply_filter,
        test_csv_dedup,
        test_company_size_restores_url,
        test_external_url_new_tab_capture,
        test_ai_evaluator_wired,
    ]
    passed = 0
    for t in tests:
        try:
            t()
            passed += 1
        except AssertionError as e:
            print(f"    FAIL  {t.__name__}: {e}")
        except Exception as e:
            import traceback
            print(f"    ERROR {t.__name__}: {e}")
            traceback.print_exc()
    print("\n" + "=" * 70)
    print(f"Results: {passed}/{len(tests)} fix tests passed")
    print("=" * 70)
    return passed == len(tests)


if __name__ == '__main__':
    import sys
    sys.exit(0 if run() else 1)
