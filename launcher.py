#!/usr/bin/env python3
"""
Interactive launcher for LinkedIn Job Bot
Choose between Easy Apply mode or External Links Collector mode
"""

import sys
import os

def print_banner():
    print("\n" + "=" * 70)
    print(" " * 15 + "LinkedIn Job Bot - Interactive Launcher")
    print("=" * 70)
    print()

def print_menu():
    print("Select a mode:")
    print()
    print("  [1] Easy Apply Bot (Auto-apply to Easy Apply jobs)")
    print("      - Automatically fills and submits applications")
    print("      - Requires: Full config with personal info, resume, etc.")
    print("      - Output: output.csv with application results")
    print()
    print("  [2] External Links Collector (Collect external job links)")
    print("      - Collects job links for manual application")
    print("      - Requires: Basic config with search criteria only")
    print("      - Output: external_job_links.csv with job links")
    print()
    print("  [3] View Quick Start Guide")
    print("  [4] View External Links Collector Documentation")
    print("  [5] Check Configuration")
    print("  [Q] Quit")
    print()

def check_config():
    """Check if config.yaml exists and is configured"""
    if not os.path.exists('config.yaml'):
        print("\n⚠️  WARNING: config.yaml not found!")
        print("   Please create config.yaml before running the bot.")
        print("   For external links mode, use config_external_links_example.yaml as template.")
        return False
    
    print("\n✅ config.yaml found!")
    
    # Read and check for default values that need to be changed
    with open('config.yaml', 'r') as f:
        content = f.read()
        
    warnings = []
    if 'your.email@example.com' in content:
        warnings.append("   - Email is still set to example value")
    if 'yourpassword' in content:
        warnings.append("   - Password is still set to example value")
    
    if warnings:
        print("\n⚠️  Configuration warnings:")
        for warning in warnings:
            print(warning)
        print("   Please update these values in config.yaml before running.")
        return False
    
    print("   Configuration appears to be set up.")
    return True

def view_quick_start():
    """Display the Quick Start Guide"""
    if os.path.exists('QUICK_START_GUIDE.md'):
        with open('QUICK_START_GUIDE.md', 'r') as f:
            content = f.read()
        print("\n" + "=" * 70)
        print(content)
        print("=" * 70)
        input("\nPress Enter to continue...")
    else:
        print("\n⚠️  QUICK_START_GUIDE.md not found!")

def view_external_docs():
    """Display the External Links Collector documentation"""
    if os.path.exists('EXTERNAL_LINKS_COLLECTOR_README.md'):
        with open('EXTERNAL_LINKS_COLLECTOR_README.md', 'r') as f:
            content = f.read()
        print("\n" + "=" * 70)
        print(content)
        print("=" * 70)
        input("\nPress Enter to continue...")
    else:
        print("\n⚠️  EXTERNAL_LINKS_COLLECTOR_README.md not found!")

def run_easy_apply():
    """Run the Easy Apply bot"""
    print("\n" + "=" * 70)
    print("Starting Easy Apply Bot...")
    print("=" * 70)
    print()
    
    # Check if main.py exists
    if not os.path.exists('main.py'):
        print("❌ Error: main.py not found!")
        return
    
    # Import and run
    try:
        import main
        # The main.py script will run automatically on import
    except Exception as e:
        print(f"❌ Error running Easy Apply bot: {e}")
        import traceback
        traceback.print_exc()

def run_external_collector():
    """Run the External Links Collector"""
    print("\n" + "=" * 70)
    print("Starting External Links Collector...")
    print("=" * 70)
    print()
    
    # Check if main_external_links.py exists
    if not os.path.exists('main_external_links.py'):
        print("❌ Error: main_external_links.py not found!")
        return
    
    # Import and run
    try:
        import main_external_links
        # The main_external_links.py script will run automatically on import
    except Exception as e:
        print(f"❌ Error running External Links Collector: {e}")
        import traceback
        traceback.print_exc()

def main():
    while True:
        print_banner()
        print_menu()
        
        choice = input("Enter your choice [1/2/3/4/5/Q]: ").strip().upper()
        
        if choice == '1':
            if check_config():
                confirm = input("\nReady to start Easy Apply Bot? [y/N]: ").strip().lower()
                if confirm == 'y':
                    run_easy_apply()
                    break
        
        elif choice == '2':
            if check_config():
                confirm = input("\nReady to start External Links Collector? [y/N]: ").strip().lower()
                if confirm == 'y':
                    run_external_collector()
                    break
        
        elif choice == '3':
            view_quick_start()
        
        elif choice == '4':
            view_external_docs()
        
        elif choice == '5':
            check_config()
            input("\nPress Enter to continue...")
        
        elif choice == 'Q':
            print("\nExiting... Goodbye!")
            sys.exit(0)
        
        else:
            print("\n❌ Invalid choice. Please try again.")
            input("Press Enter to continue...")

if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print("\n\nInterrupted by user. Exiting...")
        sys.exit(0)
    except Exception as e:
        print(f"\n❌ Unexpected error: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)

