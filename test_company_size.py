#!/usr/bin/env python3
"""
Test script to debug company size detection functionality
Run this to test company size detection on a single job without running the full bot
"""

import yaml
import os
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager
from linkedineasyapply import LinkedinEasyApply
import time


# Live check, not a unit test: it logs in to LinkedIn with config.yaml and drives a real browser.
# Under pytest it runs only when LINKEDIN_LIVE_TEST=1; run it directly with `python <this file>`.
try:
    import pytest
    pytestmark = pytest.mark.skipif(not os.environ.get("LINKEDIN_LIVE_TEST"),
                                    reason="live LinkedIn check: set LINKEDIN_LIVE_TEST=1 (needs config.yaml and a login)")
except ImportError:
    pass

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

    # Restore session if possible
    user_data_dir = os.path.join(os.getcwd(), "chrome_bot")
    browser_options.add_argument(f"user-data-dir={user_data_dir}")

    for option in options:
        browser_options.add_argument(option)

    service = Service(ChromeDriverManager().install())
    driver = webdriver.Chrome(service=service, options=browser_options)
    driver.implicitly_wait(1)
    driver.set_window_position(0, 0)
    driver.maximize_window()
    return driver

def test_company_size():
    # Load config
    with open("config.yaml", 'r', encoding='utf-8') as stream:
        parameters = yaml.safe_load(stream)
    
    browser = init_browser()
    
    try:
        # Create bot instance
        bot = LinkedinEasyApply(parameters, browser)
        
        # Login
        print("Logging in...")
        bot.login()
        bot.security_check()
        
        # Navigate to LinkedIn jobs page
        print("Navigating to LinkedIn jobs...")
        browser.get("https://www.linkedin.com/jobs/search/?f_AL=true&keywords=software+engineer&location=India")
        time.sleep(5)
        
        # Test with a sample company name
        test_company = input("Enter a company name to test (or press Enter for 'Microsoft'): ").strip()
        if not test_company:
            test_company = "Microsoft"
            
        print(f"\nTesting company size detection for: {test_company}")
        print("="*50)
        
        # Test the company size detection
        company_size = bot.get_company_size(test_company)
        
        print("="*50)
        print(f"RESULT: Company '{test_company}' -> Size: {company_size}")
        
        if company_size:
            filter_result = bot.check_company_size_filter(company_size)
            print(f"Filter check: {'PASS' if filter_result else 'FAIL'} (size '{company_size}' {'matches' if filter_result else 'does not match'} your criteria)")
        else:
            print("Could not determine company size - filter would allow application by default")
            
        # Test the categorization function with sample inputs
        print("\n" + "="*50)
        print("TESTING CATEGORIZATION FUNCTION")
        print("="*50)
        
        test_cases = [
            "1K-5K employees",  # Meril format
            "10K+ employees",
            "51-200 employees", 
            "1,001-5,000 employees",
            "500+ employees",
            "2-10 employees"
        ]
        
        for test_text in test_cases:
            result = bot._categorize_company_size(test_text)
            print(f"'{test_text}' -> {result}")
            
        print("="*50)
            
    except Exception as e:
        print(f"Error during test: {e}")
        import traceback
        traceback.print_exc()
    
    finally:
        input("\nPress Enter to close browser...")
        browser.quit()

if __name__ == "__main__":
    print("Company Size Detection Test")
    print("="*30)
    print("This script will test the company size detection feature")
    print("Make sure you're logged into LinkedIn in your browser session")
    print()
    
    test_company_size()
