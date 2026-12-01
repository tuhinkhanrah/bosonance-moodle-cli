# Moodle core course-read CLI

This is a read-only Python CLI for Moodle's native course web services. It does
not require `local_bosonancecoursemanager` and is intended for retrieving
production categories/courses without installing a custom plugin.

## Requirements and service setup

- Python 3.10 or later; standard library only.
- Enable Moodle web services and the REST protocol.
- Create a dedicated external service containing only the core read functions
  needed by your use case:
  - `core_course_get_categories`
  - `core_course_get_courses_by_field`
  - `core_course_get_contents` (for `course --with-contents` or `question-banks`)
- Authorize a least-privilege account and create a token for that service.
  The account must be able to see the categories/courses you intend to
  inventory. Moodle may omit hidden items the account cannot view.
- The course-contents function has additional Moodle capability requirements;
  verify the required access in the site's Web Services API documentation
  before enabling it.

Do not add this read-only CLI's functions to a broad service with write
operations. Never share or commit the token.

## Configuration

Set the base URL and token through environment variables, or pass `--url`.
The token is never accepted as a command-line argument. HTTPS is required
except for localhost and loopback addresses during local development.

```bash
export MOODLE_URL=https://bosonance.com
read -rs -p "Moodle read-only token: " MOODLE_TOKEN; printf '\n'
export MOODLE_TOKEN
```

For the configured local test installation, a separate read-only inventory
profile is available. The original `~/.local-moodle-env` is for the existing
question-bank service and need not expose the native course functions.

```bash
set -a
. "$HOME/.local-moodle-inventory-env"
set +a
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py categories
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py courses
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py get-courses-by-field \
  --field shortname --value BOSONANCE-AUTOMATION-PILOT
```

The hidden local pilot is identified by `idnumber`
`bosonance:automation:pilot`; use its returned course ID for `course
--with-contents`. Do not use the site-home course for this test: its contents
are disabled on the local site. Profiles are private environment-specific
files, not repository files.

## Commands

Run from the repository root:

```bash
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py --help

# All categories; filter by parent or retrieve a category by ID.
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py categories
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py categories --parent-id 0
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py categories --id 12

# All courses, or courses in a category.
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py courses
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py courses --category-id 12

# Directly query core_course_get_courses_by_field.
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py get-courses-by-field
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py get-courses-by-field --field id --value 345
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py get-courses-by-field --field ids --value 345,346
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py get-courses-by-field --field shortname --value neet-c12-en
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py get-courses-by-field --field idnumber --value neet-c12-en
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py get-courses-by-field --field category --value 12
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py get-courses-by-field --field sectionid --value 99

# Course metadata; optionally include sections and activities.
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py course --id 345
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py course --id 345 --with-contents

# Shared qbank modules only, with exact native module/context/instance IDs.
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py question-banks --course-id 345
```

The direct command supports Moodle's `id`, `ids`, `shortname`, `idnumber`,
`category`, and `sectionid` fields. `--field all` (the default) sends an empty
field, which requests all courses the account can see. Moodle may omit
inaccessible or hidden courses. `--value` is required for every specific field.

Output is JSON on stdout. Category/course IDs are Moodle IDs; do not infer them
from names or directory paths. `course --with-contents` may include activity
and resource metadata and requires the extra core function in the service.
`question-banks` inspects only the selected course/caller-visible modules,
excludes quiz-private banks and never guesses missing context IDs. When native
site-home contents are disabled, use the qbank CLI's administrator-only
`get-bank` endpoint instead; do not change site-home settings for discovery.

## Safety

The CLI allowlists only Moodle read functions and contains no create, update,
or delete operations. Requests use POST to Moodle's REST endpoint because
that is the web-service protocol; the functions called are read-only.
Redirects are refused to prevent sending a token to a different endpoint.
Use localhost for testing. Production use is for inventory/reference only;
write operations should be tested locally and separately approved.

Run Moodle maintenance through `docker exec --user www-data moodle_app ...`
without `sudo`. Moodle cache directories, including `/tmp/moodle_cache` in
this local container, must remain owned by `www-data`; root-owned theme or
template caches can prevent the browser from loading even when CLI startup
succeeds.
