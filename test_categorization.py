#!/usr/bin/env python3
"""
Standalone test for company size categorization function
"""

import yaml
from linkedineasyapply import LinkedinEasyApply

def test_categorization():
    print("Company Size Categorization Test")
    print("="*40)
    
    # Load minimal config to create bot instance
    try:
        with open("config.yaml", 'r', encoding='utf-8') as stream:
            parameters = yaml.safe_load(stream)
    except:
        # Minimal config if file not found
        parameters = {
            'enableCompanySizeFilter': True,
            'companySizeFilter': {},
            'debug': True
        }
    
    # Create a minimal bot instance (without browser)
    bot = type('TestBot', (), {})()
    bot.enable_company_size_filter = parameters.get('enableCompanySizeFilter', True)
    bot.company_size_filter = parameters.get('companySizeFilter', {})
    bot.debug = parameters.get('debug', True)
    
    # Import the categorization method directly
    from linkedineasyapply import LinkedinEasyApply
    temp_bot = LinkedinEasyApply.__new__(LinkedinEasyApply)
    temp_bot.debug = True
    
    # Test cases based on real LinkedIn formats
    test_cases = [
        # Meril-style format
        ("1K-5K employees", "veryLarge"),  # Expected: 1000-5000 -> veryLarge
        ("Medical Device • Vapi, Gujarat • 256K followers • 1K-5K employees", "veryLarge"),
        
        # Other common formats
        ("10K+ employees", "megaCorp"),  # 10000+ -> megaCorp
        ("51-200 employees", "medium"),  # 51-200 -> medium
        ("1,001-5,000 employees", "veryLarge"),  # 1001-5000 -> veryLarge
        ("500+ employees", "large"),  # 500+ -> large
        ("2-10 employees", "startup"),  # 2-10 -> startup
        ("11-50 employees", "small"),  # 11-50 -> small
        ("501-1000 employees", "large"),  # 501-1000 -> large
        ("5,001-10,000 employees", "enterprise"),  # 5001-10000 -> enterprise
        ("10,001+ employees", "megaCorp"),  # 10001+ -> megaCorp
        
        # Edge cases
        ("1K employees", "large"),  # Single K format
        ("Over 1000 employees", "large"),  # Text format
        ("About 50 people", "small"),  # Different wording
    ]
    
    print(f"\nTesting {len(test_cases)} different company size formats:\n")
    
    passed = 0
    failed = 0
    
    for i, (test_input, expected) in enumerate(test_cases, 1):
        print(f"Test {i:2d}: '{test_input}'")
        
        try:
            result = temp_bot._categorize_company_size(test_input)
            
            if result == expected:
                print(f"         ✅ PASS: {result}")
                passed += 1
            else:
                print(f"         ❌ FAIL: Got '{result}', expected '{expected}'")
                failed += 1
        except Exception as e:
            print(f"         ❌ ERROR: {e}")
            failed += 1
            
        print()
    
    print("="*50)
    print(f"SUMMARY: {passed} passed, {failed} failed out of {len(test_cases)} tests")
    
    if failed == 0:
        print("🎉 All tests passed! The categorization function should work with Meril-style formats.")
    else:
        print("⚠️  Some tests failed. The function may need adjustment.")
    print("="*50)

if __name__ == "__main__":
    test_categorization()
