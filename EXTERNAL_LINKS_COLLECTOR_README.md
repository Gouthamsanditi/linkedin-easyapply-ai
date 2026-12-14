# LinkedIn External Job Link Collector

This is an extension of the LinkedIn Easy Apply Bot that collects external application links instead of automatically applying through Easy Apply.

## What it does

Instead of submitting Easy Apply applications, this script:
1. Searches LinkedIn jobs with the same filters you configure (location, experience, job type, etc.)
2. Finds jobs that have **external application links** (not Easy Apply)
3. Extracts the external company website/ATS links where you can apply
4. Saves all information to a CSV file for later review

## Files

- **`collect_external_links.py`**: Core collector class
- **`main_external_links.py`**: Main script to run the collector
- **`external_job_links.csv`**: Output file with all collected links (created when you run the script)

## How to Use

### 1. Configure Your Settings

The script uses the **same `config.yaml`** file as the Easy Apply bot. Make sure you have set:

- Your LinkedIn credentials (`email` and `password`)
- Job search criteria:
  - `positions`: Job titles to search for
  - `locations`: Where to search
  - `experienceLevel`: Entry, mid-senior, etc.
  - `jobTypes`: Full-time, contract, etc.
  - `distance`: Search radius
  - `remote`: Filter for remote jobs
  - `date`: How recent the postings should be
- Blacklists (optional):
  - `companyBlacklist`: Companies to skip
  - `titleBlacklist`: Job titles to avoid
  - `posterBlacklist`: Recruiters to avoid
- Company size filter (optional):
  - `enableCompanySizeFilter`: Set to `true` to filter by company size
  - `companySizeFilter`: Specify which company sizes to include

### 2. Run the Collector

```bash
python main_external_links.py
```

### 3. Review the Results

The script will create/append to a file called **`external_job_links.csv`** with the following columns:

| Column | Description |
|--------|-------------|
| Timestamp | When the job was found |
| Job Title | The position title |
| Company | Company name |
| Location | Job location |
| LinkedIn URL | LinkedIn job posting link |
| External Apply URL | The external website where you can apply |
| Company Size | Number of employees (if available) |
| Poster | Name of recruiter who posted (if shown) |
| Search Position | Which search term found this job |
| Search Location | Which location search found this job |

## Key Differences from Easy Apply Bot

| Feature | Easy Apply Bot | External Link Collector |
|---------|---------------|------------------------|
| Job Filter | Only Easy Apply jobs (`&f_AL=true`) | All jobs (including external) |
| Action | Automatically fills and submits applications | Just collects links for manual review |
| Output | `output.csv` with application status | `external_job_links.csv` with apply links |
| Configuration | Needs resume, personal info, etc. | Only needs search criteria |

## Configuration Examples

### Example 1: Collect All External Links (Minimal Config)

```yaml
email: your.email@example.com
password: yourpassword
disableAntiLock: False
remote: False
lessthanTenApplicants: False
newestPostingsFirst: False

experienceLevel:
  entry: True
  associate: True
  mid-senior level: False

jobTypes:
  full-time: True
  contract: False

date:
  all time: True
  month: False

positions:
  - Software Engineer
  - Data Scientist

locations:
  - United States
  - Remote

residentStatus: True
distance: 25
outputFileDirectory: ./

companyBlacklist: []
titleBlacklist: []
posterBlacklist: []

enableCompanySizeFilter: False
companySizeFilter: {}
```

### Example 2: Only Large Companies

```yaml
# ... (same as above, plus:)

enableCompanySizeFilter: True
companySizeFilter:
  startup: False      # 1-10
  small: False        # 11-50
  medium: False       # 51-200
  mediumLarge: False  # 201-500
  large: True         # 501-1000
  veryLarge: True     # 1001-5000
  enterprise: True    # 5001-10000
  megaCorp: True      # 10001+
```

## Features

✅ Uses the same filters as Easy Apply bot (experience, job type, location, etc.)
✅ Respects blacklists (company, title, poster)
✅ Optional company size filtering
✅ Avoids duplicate jobs
✅ Anti-lock mechanism to prevent PC from sleeping
✅ Smart rate limiting to avoid LinkedIn restrictions
✅ Session management (reuses login session)
✅ Automatic scrolling to load all jobs

## Tips

1. **Start with a narrow search**: Test with one position and one location first
2. **Review regularly**: Check the CSV file to ensure you're getting relevant jobs
3. **Use blacklists**: Add companies or titles you want to avoid to save time
4. **Company size filter adds time**: Each job requires visiting the company page, so it's slower
5. **External links may vary**: Some jobs might not have easily accessible external links
6. **Combine with Easy Apply**: Run this for external jobs, use the main bot for Easy Apply

## Troubleshooting

### No external links found
- Some jobs may only offer Easy Apply and have no external link
- The script looks for "Apply on company website" buttons and links
- Check the LinkedIn URL manually to see if an external link exists

### Script stops after a few pages
- LinkedIn has rate limits; the script includes automatic breaks
- If you hit a security check, complete it manually when prompted

### Company size filter not working
- Some companies don't list their size publicly
- Jobs from these companies will be skipped if the filter is enabled

### Login issues
- Make sure your credentials in `config.yaml` are correct
- If you have 2FA enabled, you'll need to complete it manually
- The script will prompt you if it detects a security check

## Output Example

After running, `external_job_links.csv` might look like:

```
Timestamp,Job Title,Company,Location,LinkedIn URL,External Apply URL,Company Size,Poster,Search Position,Search Location
2024-01-15 10:30:00,Senior Software Engineer,Acme Corp,San Francisco,https://linkedin.com/jobs/view/123,https://acme.com/careers/apply/456,501-1000,John Doe,Software Engineer,United States
2024-01-15 10:32:15,Data Scientist,TechCo,Remote,https://linkedin.com/jobs/view/789,https://techco.workday.com/apply/xyz,5001-10000,N/A,Data Scientist,Remote
```

You can then:
- Open the CSV in Excel/Google Sheets
- Sort/filter by company, location, etc.
- Click the External Apply URLs to submit applications
- Track which ones you've applied to

## Running Both Scripts

You can run both the Easy Apply bot AND the external link collector:

1. **Morning**: Run `main_external_links.py` to collect external jobs
2. **Review**: Check `external_job_links.csv` and apply to external jobs manually
3. **Afternoon**: Run `main.py` (original bot) to auto-apply to Easy Apply jobs

This gives you comprehensive coverage of all job opportunities!

## Safety & Ethics

- ⚠️ **Rate Limiting**: The script includes delays to avoid triggering LinkedIn's anti-bot measures
- ⚠️ **Account Safety**: Use at your own risk; automated scraping may violate LinkedIn's ToS
- ⚠️ **Review Before Applying**: Always review jobs manually before submitting applications
- ⚠️ **Keep Credentials Safe**: Never commit your `config.yaml` with real credentials

## Support

If you encounter issues:
1. Check that all required packages are installed (`requirements.txt`)
2. Verify your `config.yaml` is properly formatted
3. Look at the console output for error messages
4. Make sure Chrome/ChromeDriver is properly installed

## License

Same as the main Easy Apply Bot (see LICENSE file)

