#!/usr/bin/env python3
"""
Test script to verify job iteration works correctly after company size checks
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

def test_job_iteration():
    # Load config
    with open("config.yaml", 'r', encoding='utf-8') as stream:
        parameters = yaml.safe_load(stream)
    
    # Temporarily disable actual applications for testing
    original_debug = parameters.get('debug', False)
    parameters['debug'] = True
    parameters['enableCompanySizeFilter'] = True  # Enable to test navigation
    
    browser = init_browser()
    
    try:
        # Create bot instance
        bot = LinkedinEasyApply(parameters, browser)
        
        # Override apply_to_job to prevent actual applications
        def mock_apply_to_job():
            print("  📝 [MOCK] Would apply to job here (skipping for test)")
            time.sleep(2)  # Simulate application time
            return True
            
        bot.apply_to_job = mock_apply_to_job
        
        # Login
        print("🔐 Logging in...")
        bot.login()
        bot.security_check()
        
        # Navigate to LinkedIn jobs page with limited results
        print("🔍 Navigating to LinkedIn jobs (limited results for testing)...")
        search_url = "https://www.linkedin.com/jobs/search/?f_AL=true&keywords=software+engineer&location=India&start=0"
        browser.get(search_url)
        time.sleep(5)
        
        print("\n" + "="*60)
        print("🧪 TESTING JOB ITERATION WITH COMPANY SIZE CHECKS")
        print("="*60)
        
        # Test the job iteration
        try:
            bot.apply_jobs("India")  # This should process multiple jobs now
        except Exception as e:
            if "No more jobs" in str(e):
                print("✅ Reached end of jobs normally (this is expected)")
            else:
                print(f"❌ Unexpected error: {e}")
                raise
        
        print("\n" + "="*60)
        print("📊 TEST RESULTS")
        print("="*60)
        print(f"Jobs seen: {len(bot.seen_jobs)}")
        print(f"Unique job links processed: {len(set(bot.seen_jobs))}")
        
        if len(bot.seen_jobs) > 1:
            print("✅ SUCCESS: Bot processed multiple jobs!")
            print("✅ Job iteration is working correctly")
        elif len(bot.seen_jobs) == 1:
            print("⚠️  WARNING: Only 1 job processed - may still be stuck on first job")
        else:
            print("❌ FAILED: No jobs were processed")
            
        # Show processed jobs
        print("\n📋 Processed Jobs:")
        for i, job_link in enumerate(bot.seen_jobs[:5], 1):
            job_id = job_link.split('/')[-1] if job_link else "unknown"
            print(f"  {i}. Job ID: {job_id}")
            
    except Exception as e:
        print(f"❌ Error during test: {e}")
        import traceback
        traceback.print_exc()
    
    finally:
        input("\n⏸️  Press Enter to close browser...")
        browser.quit()

if __name__ == "__main__":
    print("Job Iteration Test")
    print("="*20)
    print("This script tests if the bot can move from job to job correctly")
    print("after implementing company size checking fixes.")
    print("It will NOT actually apply to jobs (mock mode).\n")
    
    test_job_iteration()


