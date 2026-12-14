import time, random, csv, os, re, pyautogui
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException
from selenium.common.exceptions import StaleElementReferenceException
from selenium.common.exceptions import NoSuchElementException
from selenium.webdriver.common.by import By
from datetime import datetime
from itertools import product
import traceback

# Reuse the same AI job-fit evaluator as the Easy Apply bot so the collector
# filters jobs with identical logic/prompt.
from linkedineasyapply import AIResponseGenerator

class LinkedinExternalJobCollector:
    def __init__(self, parameters, driver):
        self.browser = driver
        self.email = parameters['email']
        self.password = parameters['password']
        self.disable_lock = parameters['disableAntiLock']
        self.company_blacklist = parameters.get('companyBlacklist', []) or []
        self.title_blacklist = parameters.get('titleBlacklist', []) or []
        self.poster_blacklist = parameters.get('posterBlacklist', []) or []
        self.positions = parameters.get('positions', [])
        self.locations = parameters.get('locations', [])
        self.residency = parameters.get('residentStatus', [])
        self.base_search_url = self.get_base_search_url(parameters)
        self.seen_jobs = []
        self.output_file_directory = parameters['outputFileDirectory']
        self.enable_company_size_filter = parameters.get('enableCompanySizeFilter', False)
        self.company_size_filter = parameters.get('companySizeFilter', {})

        # AI job-fit filtering (optional). Uses the same OpenAI evaluator and prompt
        # as the Easy Apply bot. Disabled automatically if no API key is configured.
        self.evaluate_job_fit = parameters.get('evaluateJobFit', True)
        self.debug = parameters.get('debug', False)
        uploads = parameters.get('uploads', {}) or {}
        self.ai_response_generator = AIResponseGenerator(
            api_key=parameters.get('openaiApiKey', ''),
            personal_info=parameters.get('personalInfo', {}) or {},
            experience=parameters.get('experience', {}) or {},
            languages=parameters.get('languages', {}) or {},
            resume_path=uploads.get('resume', None),
            text_resume_path=parameters.get('textResume', None),
            debug=self.debug
        )

        # Initialize CSV file for external links
        self.external_links_file = os.path.join(self.output_file_directory, "external_job_links.csv")
        self.init_csv_file()
        # Pre-load already-collected LinkedIn URLs so re-runs don't append duplicates.
        self.load_seen_jobs()

    def init_csv_file(self):
        """Initialize the CSV file with headers"""
        if not os.path.exists(self.external_links_file):
            with open(self.external_links_file, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow([
                    'Timestamp',
                    'Job Title',
                    'Company',
                    'Location',
                    'LinkedIn URL',
                    'External Apply URL',
                    'Company Size',
                    'Poster',
                    'Search Position',
                    'Search Location'
                ])

    def load_seen_jobs(self):
        """Pre-populate seen_jobs from the existing CSV so re-runs skip duplicates."""
        try:
            if os.path.exists(self.external_links_file):
                with open(self.external_links_file, 'r', newline='', encoding='utf-8') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        url = (row.get('LinkedIn URL') or '').strip()
                        if url:
                            self.seen_jobs.append(url)
                if self.seen_jobs:
                    print(f"Loaded {len(self.seen_jobs)} previously collected jobs (will be skipped).")
        except Exception as e:
            print(f"Could not load previously collected jobs: {e}")

    def login(self):
        try:
            # Check if the "chrome_bot" directory exists
            print("Attempting to restore previous session...")
            if os.path.exists("chrome_bot"):
                self.browser.get("https://www.linkedin.com/feed/")
                time.sleep(random.uniform(5, 10))

                # Check if the current URL is the feed page
                if self.browser.current_url != "https://www.linkedin.com/feed/":
                    print("Feed page not loaded, proceeding to login.")
                    self.load_login_page_and_login()
            else:
                print("No session found, proceeding to login.")
                self.load_login_page_and_login()

        except TimeoutException:
            print("Timeout occurred, checking for security challenges...")
            self.security_check()

    def security_check(self):
        current_url = self.browser.current_url
        page_source = self.browser.page_source

        if '/checkpoint/challenge/' in current_url or 'security check' in page_source or 'quick verification' in page_source:
            input("Please complete the security check and press enter on this console when it is done.")
            time.sleep(random.uniform(5.5, 10.5))

    def load_login_page_and_login(self):
        self.browser.get("https://www.linkedin.com/login")

        # Wait for the username field to be present
        WebDriverWait(self.browser, 10).until(
            EC.presence_of_element_located((By.ID, "username"))
        )

        self.browser.find_element(By.ID, "username").send_keys(self.email)
        self.browser.find_element(By.ID, "password").send_keys(self.password)
        self.browser.find_element(By.CSS_SELECTOR, ".btn__primary--large").click()

        # Wait for the feed page to load after login
        WebDriverWait(self.browser, 10).until(
            EC.url_contains("https://www.linkedin.com/feed/")
        )

        time.sleep(random.uniform(5, 10))

    def get_base_search_url(self, parameters):
        """Build the search URL without Easy Apply filter"""
        remote_url = ""
        newestPostingsFirst_url = ""

        if parameters.get('remote'):
            remote_url = "&f_WT=2"
        else:
            remote_url = ""

        # NOTE: The Easy Apply bot maps `lessthanTenApplicants` to `&f_EA=true`, but on
        # LinkedIn `f_EA=true` is the Easy Apply filter. Applying it here would restrict
        # results to Easy Apply jobs and defeat the whole purpose of collecting EXTERNAL
        # apply links, so it is intentionally omitted.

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

        # NOTE: Removed easy_apply_url (&f_AL=true) to get all jobs including external applications
        extra_search_terms = [distance_url, remote_url, newestPostingsFirst_url, job_types_url, experience_url]
        extra_search_terms_str = '&'.join(
            term for term in extra_search_terms if len(term) > 0) + date_url

        return extra_search_terms_str

    def next_job_page(self, position, location, job_page):
        self.browser.get("https://www.linkedin.com/jobs/search/" + self.base_search_url +
                         "&keywords=" + position + location + "&start=" + str(job_page * 25))
        self.avoid_lock()

    def avoid_lock(self):
        if not self.disable_lock:
            pyautogui.press('shift')
            time.sleep(random.uniform(1.5, 2.5))

    def scroll_slow(self, scrollable_element, step=300, reverse=False):
        """Scroll slowly through an element"""
        if reverse:
            self.browser.execute_script('arguments[0].scrollTop = arguments[0].scrollHeight', scrollable_element)
            
        scroll_pause_time = random.uniform(1.0, 2.0)
        scrollable_div_height = self.browser.execute_script("return arguments[0].scrollHeight", scrollable_element)
        
        current_scroll_position = 0 if not reverse else scrollable_div_height
        
        while (current_scroll_position < scrollable_div_height and not reverse) or \
              (current_scroll_position > 0 and reverse):
            if reverse:
                current_scroll_position -= step
                current_scroll_position = max(0, current_scroll_position)
            else:
                current_scroll_position += step
                
            self.browser.execute_script(
                f"arguments[0].scrollTo(0, {current_scroll_position});",
                scrollable_element
            )
            time.sleep(scroll_pause_time)

    def get_company_size(self, company_name):
        """Get company size from LinkedIn company page.

        IMPORTANT: this navigates the browser to the company page, so it MUST
        restore the original job-details page afterwards. Otherwise the
        subsequent external-apply-URL extraction would run against the company
        page instead of the job posting.
        """
        # Remember the job page so we can come back to it.
        current_url = self.browser.current_url
        company_size = None
        try:
            # Try to find company link
            company_link_element = self.browser.find_element(
                By.CSS_SELECTOR,
                "a.app-aware-link[href*='/company/']"
            )
            company_url = company_link_element.get_attribute('href')

            # Navigate to company page
            self.browser.get(company_url + "about/")
            time.sleep(random.uniform(2, 4))

            # Look for company size information
            try:
                size_elements = self.browser.find_elements(By.XPATH, "//dt[contains(text(), 'Company size')]/following-sibling::dd")
                if size_elements:
                    company_size = size_elements[0].text
            except:
                pass

        except Exception as e:
            print(f"Could not get company size: {e}")
        finally:
            # Always return to the job page, even on error.
            try:
                if self.browser.current_url != current_url:
                    self.browser.get(current_url)
                    time.sleep(random.uniform(2, 4))
            except Exception as e:
                print(f"Could not navigate back to job page: {e}")

        return company_size

    def check_company_size_filter(self, company_size_text):
        """Check if company size matches the filter criteria"""
        if not company_size_text:
            return False
            
        # Parse the company size text (e.g., "201-500 employees", "10,001+ employees")
        size_ranges = {
            'startup': (1, 10),
            'small': (11, 50),
            'medium': (51, 200),
            'mediumLarge': (201, 500),
            'large': (501, 1000),
            'veryLarge': (1001, 5000),
            'enterprise': (5001, 10000),
            'megaCorp': (10001, float('inf'))
        }
        
        # Extract numbers from the company size text
        numbers = re.findall(r'\d+', company_size_text.replace(',', ''))
        
        if not numbers:
            return False
            
        # Get the minimum employee count
        min_employees = int(numbers[0])
        
        # Check against enabled filters
        for size_key, (min_range, max_range) in size_ranges.items():
            if self.company_size_filter.get(size_key, False):
                if min_range <= min_employees <= max_range:
                    return True
        
        return False

    def start_collecting(self):
        """Main method to start collecting external job links"""
        searches = list(product(self.positions, self.locations))
        random.shuffle(searches)

        page_sleep = 0
        minimum_time = 60 * 2  # minimum time bot should run before taking a break
        minimum_page_time = time.time() + minimum_time

        for (position, location) in searches:
            location_url = "&location=" + location
            job_page_number = -1

            print(f"Starting the search for {position} in {location}.")

            try:
                while True:
                    page_sleep += 1
                    job_page_number += 1
                    print(f"Going to job page {job_page_number}")
                    self.next_job_page(position, location_url, job_page_number)
                    time.sleep(random.uniform(1.5, 3.5))
                    print("Starting to collect job links on this page...")
                    self.collect_job_links(position, location)
                    print("Job links on this page have been successfully collected.")

                    time_left = minimum_page_time - time.time()
                    if time_left > 0:
                        print(f"Sleeping for {time_left} seconds.")
                        time.sleep(time_left)
                        minimum_page_time = time.time() + minimum_time
                    if page_sleep % 5 == 0:
                        sleep_time = random.randint(180, 300)
                        print(f"Sleeping for {sleep_time / 60} minutes.")
                        time.sleep(sleep_time)
                        page_sleep += 1
            except:
                traceback.print_exc()
                pass

            time_left = minimum_page_time - time.time()
            if time_left > 0:
                print(f"Sleeping for {time_left} seconds.")
                time.sleep(time_left)
                minimum_page_time = time.time() + minimum_time
            if page_sleep % 5 == 0:
                sleep_time = random.randint(500, 900)
                print(f"Sleeping for {sleep_time / 60} minutes.")
                time.sleep(sleep_time)
                page_sleep += 1

    def collect_job_links(self, search_position, search_location):
        """Collect job links from the current page"""
        no_jobs_text = ""
        try:
            no_jobs_element = self.browser.find_element(By.CLASS_NAME,
                                                        'jobs-search-two-pane__no-results-banner--expand')
            no_jobs_text = no_jobs_element.text
        except:
            pass
        
        if 'No matching jobs found' in no_jobs_text:
            raise Exception("No more jobs on this page.")

        if 'unfortunately, things are' in self.browser.page_source.lower():
            raise Exception("No more jobs on this page.")

        job_results_header = ""
        maybe_jobs_crap = ""
        try:
            job_results_header = self.browser.find_element(By.CLASS_NAME, "jobs-search-results-list__text")
            maybe_jobs_crap = job_results_header.text
        except:
            pass

        if 'Jobs you may be interested in' in maybe_jobs_crap:
            raise Exception("Nothing to do here, moving forward...")

        try:
            # Define the XPaths for potentially different regions
            xpath_region1 = "/html/body/div[6]/div[3]/div[4]/div/div/main/div/div[2]/div[1]/div"
            xpath_region2 = "/html/body/div[5]/div[3]/div[4]/div/div/main/div/div[2]/div[1]/div"
            job_list = []

            # Attempt to locate the element using XPaths
            try:
                job_results = self.browser.find_element(By.XPATH, xpath_region1)
                ul_xpath = "/html/body/div[6]/div[3]/div[4]/div/div/main/div/div[2]/div[1]/div/ul"
                ul_element = self.browser.find_element(By.XPATH, ul_xpath)
                ul_element_class = ul_element.get_attribute("class").split()[0]
                print(f"Found using xpath_region1 and detected ul_element as {ul_element_class} based on {ul_xpath}")

            except NoSuchElementException:
                job_results = self.browser.find_element(By.XPATH, xpath_region2)
                ul_xpath = "/html/body/div[5]/div[3]/div[4]/div/div/main/div/div[2]/div[1]/div/ul"
                ul_element = self.browser.find_element(By.XPATH, ul_xpath)
                ul_element_class = ul_element.get_attribute("class").split()[0]
                print(f"Found using xpath_region2 and detected ul_element as {ul_element_class} based on {ul_xpath}")

            # Extract the random class name dynamically
            random_class = job_results.get_attribute("class").split()[0]
            print(f"Random class detected: {random_class}")

            # Use the detected class name to find the element
            job_results_by_class = self.browser.find_element(By.CSS_SELECTOR, f".{random_class}")
            print(f"job_results: {job_results_by_class}")
            print("Successfully located the element using the random class name.")

            # Scroll logic
            self.scroll_slow(job_results_by_class)  # Scroll down
            self.scroll_slow(job_results_by_class, step=300, reverse=True)  # Scroll up

            # Find job list elements
            job_list = self.browser.find_elements(By.CLASS_NAME, ul_element_class)[0].find_elements(By.CLASS_NAME, 'scaffold-layout__list-item')
            print(f"Found {len(job_list)} jobs on this page")

            if len(job_list) == 0:
                raise Exception("No more jobs on this page.")

        except NoSuchElementException:
            print("No job results found using the specified XPaths or class.")
            return

        except Exception as e:
            print(f"An unexpected error occurred: {e}")
            return

        # First, collect all job information to avoid stale element issues
        job_info_list = []
        
        for job_tile in job_list:
            job_title, company, poster, job_location, apply_method, link = "", "", "", "", "", ""

            try:
                job_title_element = job_tile.find_element(By.CLASS_NAME, 'job-card-list__title--link')
                job_title = job_title_element.find_element(By.TAG_NAME, 'strong').text
                link = job_tile.find_element(By.CLASS_NAME, 'job-card-list__title--link').get_attribute('href').split('?')[0]
            except:
                pass
            try:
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
            try:
                job_location = job_tile.find_element(By.CLASS_NAME, 'job-card-container__metadata-item').text
            except:
                pass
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

        # Now process each job
        for job_info in job_info_list:
            job_title = job_info['title']
            company = job_info['company']
            poster = job_info['poster']
            job_location = job_info['location']
            apply_method = job_info['apply_method']
            link = job_info['link']

            # Check blacklists
            contains_blacklisted_keywords = False
            job_title_parsed = job_title.lower().split(' ')

            for word in self.title_blacklist:
                if word.lower() in job_title_parsed:
                    contains_blacklisted_keywords = True
                    break

            if company.lower() not in [word.lower() for word in self.company_blacklist] and \
                    poster.lower() not in [word.lower() for word in self.poster_blacklist] and \
                    contains_blacklisted_keywords is False and link not in self.seen_jobs:
                try:
                    print(f"Processing job: {job_title} at {company}")
                    
                    # Click the job to load details
                    max_retries = 3
                    retries = 0
                    job_clicked = False
                    
                    while retries < max_retries and not job_clicked:
                        try:
                            job_links = self.browser.find_elements(By.CSS_SELECTOR, f"a[href*='{link.split('/')[-1]}']")
                            
                            if not job_links:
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
                            print(f"Error clicking job: {e}")
                            retries += 1
                            continue
                    
                    if not job_clicked:
                        print(f"Failed to click on job after {max_retries} attempts: {job_title}")
                        continue

                    time.sleep(random.uniform(3, 5))

                    # AI job-fit evaluation runs FIRST: it's cheap, needs the freshly
                    # loaded job-details panel, and short-circuits the slower
                    # company-size lookup / external-URL extraction on jobs we'd skip.
                    if self.evaluate_job_fit and self.ai_response_generator._client is not None:
                        try:
                            job_description_el = WebDriverWait(self.browser, 10).until(
                                EC.presence_of_element_located((By.ID, 'job-details'))
                            )
                            job_description = job_description_el.text
                            if not job_description.strip():
                                print(f"Skipping job: empty job description for {job_title} at {company}")
                                continue

                            if not self.ai_response_generator.evaluate_job_fit(job_title, job_description):
                                print("Skipping job: Not aligned with candidate profile per AI evaluation.")
                                continue
                        except Exception as e:
                            print(f"AI fit evaluation failed ({type(e).__name__}: {e}); collecting anyway.")

                    # Company size filter check
                    company_size = None
                    if self.enable_company_size_filter:
                        try:
                            company_size = self.get_company_size(company)
                            if not self.check_company_size_filter(company_size):
                                if company_size:
                                    print(f"Skipping job: Company size '{company_size}' does not match filter criteria for {company}")
                                else:
                                    print(f"Skipping job: Could not determine company size for {company}")
                                # Skip this job and continue to next one
                                continue
                            elif company_size:
                                print(f"Company size check passed: {company} ({company_size}) matches filter criteria")
                        except Exception as e:
                            print(f"Error checking company size for {company}: {e}")
                            # Continue processing even if size check fails (don't skip the job)

                    # Get external apply URL
                    external_url = self.get_external_apply_url()
                    
                    if external_url:
                        print(f"Found external apply URL: {external_url[:80]}...")
                    else:
                        print(f"No external apply URL found for {job_title} at {company}")
                        external_url = "N/A - Check LinkedIn directly"
                    
                    # Save the job info (even if no external URL found)
                    self.save_job_link(
                        job_title=job_title,
                        company=company,
                        location=job_location,
                        linkedin_url=link,
                        external_url=external_url,
                        company_size=company_size,
                        poster=poster,
                        search_position=search_position,
                        search_location=search_location
                    )

                except:
                    traceback.print_exc()
                    print(f"Could not process job at {company}")
                    pass
            else:
                if contains_blacklisted_keywords:
                    print(f"Job for {company} by {poster} contains a blacklisted word.")
                elif company.lower() in [word.lower() for word in self.company_blacklist]:
                    print(f"Company {company} is blacklisted.")
                elif link in self.seen_jobs:
                    print(f"Job already processed: {job_title} at {company}")

            self.seen_jobs.append(link)

    def get_external_apply_url(self):
        """Get the external application URL from the job posting.

        Primary strategy: find the apply button (skipping Easy Apply), click it,
        and capture the URL of the new browser tab LinkedIn opens for an external
        application. The tab is always closed and focus restored to the job tab.

        Fallback (no click): scan the job description for a careers/apply link.
        """
        # Strategy 1: click the external apply button and capture the new tab.
        try:
            apply_button = self._find_external_apply_button()
            if apply_button is not None:
                handles_before = set(self.browser.window_handles)
                main_handle = self.browser.current_window_handle
                apply_button.click()
                time.sleep(random.uniform(2, 4))  # allow the new tab / redirect to settle

                new_handles = [h for h in self.browser.window_handles if h not in handles_before]
                if new_handles:
                    new_tab = new_handles[0]
                    url = None
                    try:
                        self.browser.switch_to.window(new_tab)
                        time.sleep(random.uniform(1, 2))
                        url = self.browser.current_url
                    finally:
                        # Always close the external tab and return to the job tab.
                        try:
                            self.browser.close()
                        except:
                            pass
                        self.browser.switch_to.window(main_handle)
                    if url and 'linkedin.com' not in url and url.startswith('http'):
                        print(f"Found external URL via new tab: {url[:60]}...")
                        return url
        except Exception as e:
            print(f"Error capturing external apply tab: {e}")
            # Make sure we are back on the original (job) tab.
            try:
                self.browser.switch_to.window(self.browser.window_handles[0])
            except:
                pass

        # Strategy 2 (fallback): scan the job description for a careers/apply link.
        try:
            job_details = self.browser.find_element(By.CLASS_NAME, 'jobs-description__content')
            for link in job_details.find_elements(By.TAG_NAME, 'a'):
                try:
                    href = link.get_attribute('href')
                    if href and href.startswith('http') and 'linkedin.com' not in href:
                        href_lower = href.lower()
                        if any(keyword in href_lower for keyword in
                               ['career', 'job', 'apply', 'recruit', 'opportunity', 'opening', 'workday', 'greenhouse', 'lever', 'ashby']):
                            print(f"Found potential external URL in job description: {href[:60]}...")
                            return href
                except:
                    pass
        except:
            pass

        return None

    def _find_external_apply_button(self):
        """Return the job's apply button if it is an EXTERNAL apply (not Easy Apply), else None."""
        # Prefer an explicit "Apply on company website" button.
        try:
            btn = self.browser.find_element(By.XPATH,
                "//button[contains(@aria-label, 'Apply on company website') or contains(., 'Apply on company website')]")
            if btn:
                return btn
        except NoSuchElementException:
            pass

        # Otherwise fall back to the primary apply button, but only if it's NOT Easy Apply.
        try:
            for button in self.browser.find_elements(By.XPATH, "//button[contains(@class, 'jobs-apply-button')]"):
                try:
                    label = (button.text + ' ' + (button.get_attribute('aria-label') or '')).lower()
                    if 'apply' in label and 'easy apply' not in label:
                        return button
                except:
                    pass
        except:
            pass
        return None

    def save_job_link(self, job_title, company, location, linkedin_url, external_url, 
                      company_size, poster, search_position, search_location):
        """Save job link to CSV file"""
        try:
            with open(self.external_links_file, 'a', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow([
                    datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    job_title,
                    company,
                    location,
                    linkedin_url,
                    external_url,
                    company_size or 'N/A',
                    poster or 'N/A',
                    search_position,
                    search_location
                ])
                print(f"Saved job link for {job_title} at {company}")
        except Exception as e:
            print(f"Error saving job link: {e}")
            traceback.print_exc()

