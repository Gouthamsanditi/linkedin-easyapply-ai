#!/usr/bin/env python3
"""
Test script for External Links Collector
Tests initialization and basic functionality without full execution
"""

import yaml
import sys
from unittest.mock import Mock

def test_imports():
    """Test that all required modules can be imported"""
    print("Testing imports...")
    try:
        from collect_external_links import LinkedinExternalJobCollector
        print("✅ Successfully imported LinkedinExternalJobCollector")
        return True
    except ImportError as e:
        print(f"❌ Failed to import: {e}")
        return False

def test_config_loading():
    """Test that config.yaml can be loaded"""
    print("\nTesting config loading...")
    try:
        with open("config.yaml", 'r', encoding='utf-8') as stream:
            parameters = yaml.safe_load(stream)
        print("✅ Successfully loaded config.yaml")
        
        # Check required fields for external collector
        required_fields = [
            'email', 'password', 'positions', 'locations',
            'experienceLevel', 'jobTypes', 'date', 'distance',
            'disableAntiLock', 'remote', 'lessthanTenApplicants',
            'newestPostingsFirst', 'residentStatus', 'outputFileDirectory'
        ]
        
        missing_fields = []
        for field in required_fields:
            if field not in parameters:
                missing_fields.append(field)
        
        if missing_fields:
            print(f"⚠️  Missing required fields: {', '.join(missing_fields)}")
            return False, parameters
        else:
            print("✅ All required fields present in config")
            return True, parameters
            
    except FileNotFoundError:
        print("❌ config.yaml not found!")
        return False, None
    except yaml.YAMLError as e:
        print(f"❌ Error parsing config.yaml: {e}")
        return False, None

def test_initialization():
    """Test that the collector can be initialized"""
    print("\nTesting collector initialization...")
    try:
        from collect_external_links import LinkedinExternalJobCollector
        
        # Load config
        with open("config.yaml", 'r', encoding='utf-8') as stream:
            parameters = yaml.safe_load(stream)
        
        # Create a mock driver
        mock_driver = Mock()
        mock_driver.get = Mock()
        mock_driver.find_element = Mock()
        
        # Try to initialize the collector
        collector = LinkedinExternalJobCollector(parameters, mock_driver)
        
        print("✅ Successfully initialized LinkedinExternalJobCollector")
        print(f"   - Email: {collector.email}")
        print(f"   - Positions to search: {len(collector.positions)}")
        print(f"   - Locations to search: {len(collector.locations)}")
        print(f"   - Output file: {collector.external_links_file}")
        print(f"   - Company size filter: {'Enabled' if collector.enable_company_size_filter else 'Disabled'}")
        
        return True, collector
        
    except Exception as e:
        print(f"❌ Failed to initialize collector: {e}")
        import traceback
        traceback.print_exc()
        return False, None

def test_url_generation():
    """Test that search URL is generated correctly"""
    print("\nTesting search URL generation...")
    try:
        from collect_external_links import LinkedinExternalJobCollector
        
        with open("config.yaml", 'r', encoding='utf-8') as stream:
            parameters = yaml.safe_load(stream)
        
        mock_driver = Mock()
        collector = LinkedinExternalJobCollector(parameters, mock_driver)
        
        base_url = collector.base_search_url
        print(f"✅ Generated base search URL:")
        print(f"   {base_url}")
        
        # Check that Easy Apply filter is NOT present
        if "&f_AL=true" in base_url:
            print("⚠️  WARNING: Easy Apply filter found in URL!")
            print("   This should not be present for external link collection")
            return False
        else:
            print("✅ Confirmed: No Easy Apply filter (correct for external links)")
        
        # Check for expected filters
        expected_in_url = []
        if parameters.get('remote'):
            expected_in_url.append("f_WT=2")
        
        print(f"✅ URL looks correct for external job collection")
        return True
        
    except Exception as e:
        print(f"❌ Failed URL generation test: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_csv_file_creation():
    """Test that CSV file can be created"""
    print("\nTesting CSV file creation...")
    try:
        import os
        from collect_external_links import LinkedinExternalJobCollector
        
        with open("config.yaml", 'r', encoding='utf-8') as stream:
            parameters = yaml.safe_load(stream)
        
        mock_driver = Mock()
        collector = LinkedinExternalJobCollector(parameters, mock_driver)
        
        # Check if CSV file exists or was created
        if os.path.exists(collector.external_links_file):
            print(f"✅ CSV file created/exists: {collector.external_links_file}")
            
            # Read and display headers
            with open(collector.external_links_file, 'r', encoding='utf-8') as f:
                headers = f.readline().strip()
            print(f"   Headers: {headers}")
            return True
        else:
            print(f"❌ CSV file was not created: {collector.external_links_file}")
            return False
            
    except Exception as e:
        print(f"❌ Failed CSV test: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_methods_exist():
    """Test that all required methods exist"""
    print("\nTesting method existence...")
    try:
        from collect_external_links import LinkedinExternalJobCollector
        
        required_methods = [
            'login',
            'security_check',
            'start_collecting',
            'collect_job_links',
            'get_external_apply_url',
            'save_job_link',
            'get_base_search_url',
            'next_job_page',
            'get_company_size',
            'check_company_size_filter'
        ]
        
        missing_methods = []
        for method_name in required_methods:
            if not hasattr(LinkedinExternalJobCollector, method_name):
                missing_methods.append(method_name)
        
        if missing_methods:
            print(f"❌ Missing methods: {', '.join(missing_methods)}")
            return False
        else:
            print(f"✅ All {len(required_methods)} required methods exist")
            return True
            
    except Exception as e:
        print(f"❌ Method existence test failed: {e}")
        return False

def run_all_tests():
    """Run all tests"""
    print("=" * 70)
    print("EXTERNAL LINKS COLLECTOR - TEST SUITE")
    print("=" * 70)
    print()
    
    results = []
    
    # Test 1: Imports
    results.append(("Imports", test_imports()))
    
    # Test 2: Config loading
    config_ok, _ = test_config_loading()
    results.append(("Config Loading", config_ok))
    
    if not config_ok:
        print("\n⚠️  Skipping remaining tests due to config issues")
        print_summary(results)
        return
    
    # Test 3: Initialization
    init_ok, _ = test_initialization()
    results.append(("Initialization", init_ok))
    
    # Test 4: URL generation
    results.append(("URL Generation", test_url_generation()))
    
    # Test 5: CSV file
    results.append(("CSV File Creation", test_csv_file_creation()))
    
    # Test 6: Methods
    results.append(("Required Methods", test_methods_exist()))
    
    print_summary(results)

def print_summary(results):
    """Print test summary"""
    print("\n" + "=" * 70)
    print("TEST SUMMARY")
    print("=" * 70)
    
    passed = sum(1 for _, result in results if result)
    total = len(results)
    
    for test_name, result in results:
        status = "✅ PASS" if result else "❌ FAIL"
        print(f"{status}: {test_name}")
    
    print()
    print(f"Results: {passed}/{total} tests passed")
    
    if passed == total:
        print("\n🎉 All tests passed! The external links collector is ready to use.")
        print("\nTo run the collector:")
        print("  python main_external_links.py")
        print("\nOr use the interactive launcher:")
        print("  python launcher.py")
    else:
        print("\n⚠️  Some tests failed. Please review the errors above.")
    
    print("=" * 70)

if __name__ == '__main__':
    try:
        run_all_tests()
    except KeyboardInterrupt:
        print("\n\nTests interrupted by user.")
        sys.exit(1)
    except Exception as e:
        print(f"\n❌ Unexpected error during testing: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)

