# Bosonance Moodle CLI

Python clients, planning tools, smoke tests and the Moodle-side `qcat-cli.php`
are grouped in `scripts/`:

- [`course-lifecycle-manager/`](scripts/course-lifecycle-manager/): course-manager plugin and workflow.
- [`course-catalog/`](scripts/course-catalog/): catalog generation and management.
- [`course-template-generator/`](scripts/course-template-generator/): source proposals.
- [`question-bank/`](scripts/question-bank/): qbank plugin, smoke tests, Moodle-side category CLI and diagnostics.
- [`blocks/`](scripts/blocks/): blocks plugin.
- [`boost-union/`](scripts/boost-union/): reviewed Boost Union settings, resources, backups and draft uploads.
- [`shared/`](scripts/shared/): plugin-neutral REST and draft-upload transport used by the qbank and Boost Union clients.
- [`moodle-core-course-cli/`](scripts/moodle-core-course-cli/): native Moodle course and HTML tools.

The original top-level script paths have been removed; use the grouped paths
below. The Moodle-side PHP and SQL utilities are in `scripts/question-bank/`.

Start with the [course lifecycle guide](scripts/course-lifecycle-manager/README.md),
[template generator](scripts/course-template-generator/README.md),
[question-bank CLI guide](docs/moodle-qbank-cli.md), and
[question-category CLI guide](qcat-cli.md). The
[Boost Union CLI guide](docs/moodle-boost-union-cli.md) covers theme settings,
resources, settings backups, slider workflows and local REST testing. Follow their safety and
approval requirements; moving the tools does not enable writes or deploy them.

The separate [plugin repository](https://github.com/tuhinkhanrah/bosonance-moodle-plugins)
contains the Moodle services. Site assets and course templates remain in
[bosonance-moodle-site](https://github.com/tuhinkhanrah/bosonance-moodle-site).
Examples assume sibling checkouts and commands run from this repository root.
The HTML mapping and upload commands default to the sibling site checkout;
pass `--site-root PATH` to either command for a different location. The qbank
smoke test's optional XML default also assumes the question-papers checkout is
a sibling; use `--xml PATH` for a different file.

Install the requirements in `scripts/course-template-generator/requirements.txt`
and run `python3 -B -m unittest discover -s tests -p test.py`. The template
integration tests require a sibling `bosonance-moodle-site` checkout.

## Quick start

The [catalog workflow](docs/course-catalog-workflow.md) documents the new
role-specific proposals and per-target preview/apply/verify commands for
catalog shells, descriptions, General summaries and meta relationships.
These are separate from the legacy combined-course content lifecycle.

For the new subject/hub/assessment/sample tree, use the offline
[catalog builder](scripts/course-catalog/build-course-catalog.py):

```bash
python3 -B scripts/course-catalog/build-course-catalog.py \
  --site-root ../bosonance-moodle-site \
  --output-root /path/to/new-catalog-snapshot
```

It generates category descriptions and course description/General pairs with
uniform kebab-case catalog IDs and shortnames. Resolve navigation with
`--moodle-map /path/to/reviewed-catalog-ids.json`; the
[site catalog guide](https://github.com/tuhinkhanrah/bosonance-moodle-site/blob/main/course-templates/README.md)
defines that mapping. Existing outputs are refused, not overwritten.
This is local catalog generation, not live provisioning or enrolment.
The old content-proposal lifecycle remains a separate workflow.

From this repository root, configure an HTTPS Moodle URL and a token for the
appropriate restricted service. Do not commit the token or put it in a URL:

```bash
export MOODLE_URL=https://your-moodle.example
read -rs -p "Moodle token: " MOODLE_TOKEN; printf '\n'
export MOODLE_TOKEN
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py categories
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py list
python3 -B scripts/blocks/manage-moodle-blocks.py list
python3 -B scripts/boost-union/manage-moodle-boost-union.py list
python3 -B scripts/question-bank/manage-moodle-qbank.py list-categories --contextid BANK_CONTEXT_ID
```

The core course command uses native Moodle services; the other commands
require their corresponding installed local plugin and service functions.
Use separate least-privilege tokens where services differ. Bank context IDs
are Moodle module context IDs, not course IDs. Consult each guide before
previewing or applying writes; `qcat-cli.php` runs inside Moodle, not as a
Python REST client.