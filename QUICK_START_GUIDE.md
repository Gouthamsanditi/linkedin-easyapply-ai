# Quick Start Guide

This repository now includes **two modes** for LinkedIn job automation:

## 🚀 Choose Your Mode

### Mode 1: Easy Apply Bot (Original)
**Automatically applies to jobs using LinkedIn's Easy Apply feature**

- ✅ Fills out applications automatically
- ✅ Answers questions using AI or configured responses
- ✅ Uploads resume and cover letter
- ✅ Completes full application flow
- ⚠️ Only works with Easy Apply jobs

**Run with:**
```bash
python main.py
```

**Configuration needed:**
- Full `config.yaml` with personal info, resume, Q&A responses

**Output:**
- `output.csv` - Successfully applied jobs
- `failed.csv` - Failed applications
- `unprepared_questions.csv` - Questions that need answers

---

### Mode 2: External Links Collector (New!)
**Collects external application links for manual application**

- ✅ Finds jobs with external application links
- ✅ Saves all job details and apply URLs to CSV
- ✅ Works with non-Easy Apply jobs
- ✅ Faster setup (no personal info needed)
- ⚠️ Requires manual application later

**Run with:**
```bash
python main_external_links.py
```

**Configuration needed:**
- Basic `config.yaml` with search criteria only
- Use `config_external_links_example.yaml` as template

**Output:**
- `external_job_links.csv` - All jobs with external apply links

---

## 📋 Setup Instructions

### Step 1: Install Dependencies
```bash
pip install -r requirements.txt
```

### Step 2: Configure Settings

#### For Easy Apply Bot:
```bash
# Use the full config.yaml (already in repo)
# Fill in ALL sections including personal info, resume, etc.
```

#### For External Links Collector:
```bash
# Copy the example config
cp config_external_links_example.yaml config.yaml

# Edit config.yaml with your details:
# - LinkedIn email/password
# - Job search criteria (positions, locations)
# - Filters (experience, job type, etc.)
```

### Step 3: Run the Bot

#### Easy Apply Mode:
```bash
python main.py
```

#### External Links Mode:
```bash
python main_external_links.py
```

---

## 🎯 Which Mode Should I Use?

### Use Easy Apply Bot if:
- ✅ You want fully automated applications
- ✅ You're okay with Easy Apply jobs only
- ✅ You have time to configure all personal info
- ✅ You want to apply to many jobs quickly

### Use External Links Collector if:
- ✅ You want to review jobs before applying
- ✅ You need jobs that aren't Easy Apply
- ✅ You want more control over applications
- ✅ You prefer direct company website applications

### Use Both! 
**Best strategy for maximum coverage:**

1. **Morning**: Run external links collector
   ```bash
   python main_external_links.py
   ```
   - Collects non-Easy Apply jobs
   - Review `external_job_links.csv`
   - Apply manually to best matches

2. **Afternoon**: Run Easy Apply bot
   ```bash
   python main.py
   ```
   - Auto-applies to Easy Apply jobs
   - Check `output.csv` for results

---

## 📊 Comparison Table

| Feature | Easy Apply Bot | External Links Collector |
|---------|---------------|--------------------------|
| **Automation** | Full | Partial (collection only) |
| **Job Coverage** | Easy Apply only | External/non-Easy Apply |
| **Setup Complexity** | High (full config) | Low (basic config) |
| **Application Speed** | Fast (automated) | Slow (manual) |
| **Configuration** | Personal info, resume, Q&A | Search criteria only |
| **Output Format** | Application status | Links for manual apply |
| **Best For** | Volume applications | Quality applications |
| **Control Level** | Low (automated) | High (manual review) |

---

## ⚙️ Configuration Tips

### Shared Settings (Both Modes)
Both modes use these same filters:
- `positions` - Job titles to search
- `locations` - Where to look
- `experienceLevel` - Entry, mid, senior, etc.
- `jobTypes` - Full-time, contract, etc.
- `date` - How recent (24h, week, month, all)
- `distance` - Search radius
- `remote` - Remote jobs only
- Company/title/poster blacklists

### Easy Apply Specific
- `personalInfo` - Name, phone, address, etc.
- `uploads` - Resume and cover letter paths
- `experience` - Years of experience per skill
- `checkboxes` - Yes/no question responses
- `languages` - Language proficiencies
- `eeo` - Demographic info
- `openaiApiKey` - For AI-powered responses

### External Links Specific
- `enableCompanySizeFilter` - Filter by company size
- `companySizeFilter` - Which sizes to include

---

## 🔍 Example Workflows

### Workflow 1: Broad Search → Manual Filter
```bash
# Step 1: Collect everything
python main_external_links.py

# Step 2: Open external_job_links.csv
# Step 3: Filter by company, location, etc.
# Step 4: Apply to top matches manually
```

### Workflow 2: Automated High Volume
```bash
# Step 1: Configure all personal info in config.yaml
# Step 2: Run bot
python main.py

# Step 3: Check output.csv for successes
# Step 4: Handle unprepared_questions.csv
# Step 5: Re-run for new questions
```

### Workflow 3: Combined Strategy
```bash
# Monday: Collect external links
python main_external_links.py

# Tuesday: Review and apply to external jobs manually

# Wednesday: Run Easy Apply bot
python main.py

# Thursday: Check results, update config

# Repeat weekly
```

---

## 🛠️ Troubleshooting

### Common Issues

**"No matching jobs found"**
- Solution: Broaden your search criteria, increase distance, or change locations

**"Security check required"**
- Solution: Complete the verification manually when prompted

**"Stale element reference"**
- Solution: This is normal, the script will retry automatically

**"No external links found"**
- Solution: Some jobs only offer Easy Apply, this is expected

**"Company size check failed"**
- Solution: Disable company size filter or select more size ranges

### Getting Help

1. Check console output for specific error messages
2. Review README files for your mode
3. Verify config.yaml is properly formatted
4. Ensure all dependencies are installed
5. Make sure Chrome/ChromeDriver is up to date

---

## 📁 File Structure

```
├── main.py                          # Easy Apply bot runner
├── main_external_links.py           # External links collector runner
├── linkedineasyapply.py             # Easy Apply bot core
├── collect_external_links.py        # External collector core
├── config.yaml                      # Your configuration (gitignored)
├── config_external_links_example.yaml  # Example config for external mode
├── QUICK_START_GUIDE.md            # This file
├── EXTERNAL_LINKS_COLLECTOR_README.md  # Detailed external mode docs
├── README.md                        # Original Easy Apply docs
├── requirements.txt                 # Python dependencies
├── output.csv                       # Easy Apply results
├── external_job_links.csv          # External links results
└── chrome_bot/                      # Browser session data
```

---

## 🚨 Important Reminders

1. **Keep credentials private**: Never commit `config.yaml` with real passwords
2. **Respect LinkedIn's ToS**: Use responsibly, don't abuse rate limits
3. **Review before applying**: Always verify job fit before submitting
4. **Backup your data**: Keep copies of output files
5. **Test first**: Start with narrow searches to verify behavior

---

## 📚 Additional Resources

- **Easy Apply Bot**: See `README.md` for full documentation
- **External Collector**: See `EXTERNAL_LINKS_COLLECTOR_README.md` for details
- **Configuration**: See `config_external_links_example.yaml` for example

---

Happy job hunting! 🎯

