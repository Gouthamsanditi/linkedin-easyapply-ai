import yaml, os
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from validate_email import validate_email
from webdriver_manager.chrome import ChromeDriverManager
from collect_external_links import LinkedinExternalJobCollector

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

    service = Service(ChromeDriverManager().install())
    driver = webdriver.Chrome(service=service, options=browser_options)
    driver.implicitly_wait(1)  # Wait time in seconds to allow loading of elements
    driver.set_window_position(0, 0)
    driver.maximize_window()
    return driver

def validate_yaml():
    with open("config.yaml", 'r', encoding='utf-8') as stream:
        try:
            parameters = yaml.safe_load(stream)
        except yaml.YAMLError as exc:
            raise exc

    # Only validate parameters needed for external link collection
    mandatory_params = [
        'email',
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
        'enableCompanySizeFilter',
        'companySizeFilter'
    ]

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

if __name__ == '__main__':
    print("=" * 60)
    print("LinkedIn External Job Link Collector")
    print("=" * 60)
    print("\nThis script will collect external application links from")
    print("LinkedIn job postings (not Easy Apply jobs).")
    print("\nResults will be saved to: external_job_links.csv")
    print("=" * 60)
    print()
    
    parameters = validate_yaml()
    browser = init_browser()

    collector = LinkedinExternalJobCollector(parameters, browser)
    collector.login()
    collector.security_check()
    
    print("\nStarting to collect external job links...")
    print("=" * 60)
    
    collector.start_collecting()
    
    print("\n" + "=" * 60)
    print("Collection complete! Check external_job_links.csv for results.")
    print("=" * 60)

