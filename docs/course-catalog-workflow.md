# Course catalog workflow

The versioned site catalog describes subject courses, subscription hubs,
class-independent assessments and exam-only free samples. The legacy
combined-course workflow remains available for its old inputs. Role proposals
use the same guarded content commands with their real catalog identity;
their shells are created by the catalog workflow, never by legacy adoption.

## Local preparation

From the CLI repository:

```bash
python3 -B scripts/course-catalog/inspect-course-catalog.py --site-root ../bosonance-moodle-site
python3 -B scripts/course-catalog/prepare-catalog-proposals.py \
  --site-root ../bosonance-moodle-site --output-root /path/to/new-proposal-snapshot
```

Role proposals preserve legacy chapter records, asset references, ordering
and provenance exactly. Assessment proposals retain reviewed paper records,
but their old checksums must be freshly inspected after XML migrations.
Missing or unreviewed content is explicitly marked, not made ready by creating
a shell. Sample selections remain empty until reviewed assets are supplied.

The site layout separates:

- `course-templates/catalog/`: authored YAML configuration and generated JSON graph.
- `course-templates/structures/`: human-maintained YAML role layout contracts.
- `course-templates/proposals/`: generated subject, hub, assessment and sample proposals.
- `course-templates/legacy/`: preserved combined-course proposals and local migration map.

The historical JSON migration map is an immutable generated audit, not authored
configuration. Preserve its original hashes rather than converting or editing it.
All role structures are authored YAML; all role proposals are generated JSON.

### English Class 11 automated pilot

The NEET UG English pilot covers the Class 11 offering, its six subject courses
(both curriculum classes), and shared full-mock/previous-year assessments:

```bash
python3 -B tests/test-prepare-catalog-proposals.py
```

In the plugin repository, run `tests/catalog_content_test.php` using an already
initialized, isolated Moodle PHPUnit installation. The
`test_class11_english_offering_subjects_and_assessments` case exercises real
Moodle course/content operations, directed meta enrolments, and sample-only
enrolment isolation. It provisions one representative chapter per subject/class
with HTML, a minimal PDF fixture and a graded quiz, plus both assessment kinds.
Question-bank import audit rows are synthetic test fixtures, not XML imports.
Neither test certifies complete source assets, learner-visible publication,
payment integration or subscription expiry. Do not initialize or reset shared
Moodle databases/dataroots to run these tests.

## Preconditions for Moodle operations

Install course-manager **0.6.25 or later** and restrict its new catalog
operation service to an administrator token. Catalog writes require a
separately enabled plugin feature flag and server host policy; remote applies
also require an exact `MOODLE_WRITE_HOSTS` entry. Use a restore-tested backup
and exclusive writer window. Do not reuse earlier approvals. The grouped
chapter migration remains an alpha candidate; 0.6.25 passed isolated Moodle
5.3.1 integration tests, but each target still requires a fresh preview.

Existing managed courses retain their old identities. New catalog idnumbers
are kebab-case; the new operation does not adopt unmanaged courses by names or
rewrite native IDs. Legacy content migration is separate from shell creation.
Do not grant learners access until content and access rules have been tested.

Configure `MOODLE_TOKEN` without putting credentials in source, command
arguments, URLs or output files. Set a site URL, for example:

```bash
export MOODLE_URL=https://your-staging.example
python3 -B scripts/course-catalog/manage-course-catalog.py --url "$MOODLE_URL" \
  plan --output /private/catalog-plan.json
```

The plan maps only exact idnumbers. Conflicts and ambiguous matches require
inspection, not automatic adoption.

HTML previews resolve links for the selected target only. Every link in that
target must resolve to an already provisioned catalog object; unrelated,
unprovisioned catalog objects do not block the preview. Category descriptions
list only provisioned direct children and explicitly note when others are
omitted.

## Reviewed stages

Operations are deliberately per-target, not a purported atomic deployment.
Later stages require fresh previews because newly created IDs did not exist
when earlier reviews were made.

1. **Shells:** create missing categories parent-first, then hidden courses.
2. **HTML:** after all shells exist, resolve every navigation token and update
   category descriptions, course summaries and General section summaries.
3. **Links:** create only the catalog's exact hub-to-subject/assessment meta
   enrolment relationships. Links are configured on the target course with
   the hub as source. All three subscription classes include assessments.
4. **Verification:** re-inspect HTML/metadata and every enrolment link.

Avoid manually selecting hundreds of targets: `next` finds the next missing
or differing operation within the selected stage, without writing Moodle:

```bash
python3 -B scripts/course-catalog/manage-course-catalog.py --url "$MOODLE_URL" next \
  --stage shells --output /private/next-shell-001.json
```

Review/apply that file as below, then repeat with a new output filename.
For shells, it selects parent categories before children and courses.
For `html` and `links`, it skips already verified state. A completed stage
returns a `bosonance-catalog-stage-verification` report, not an apply review.
This keeps each changing numeric-ID dependency bound to fresh inspection.
Stage verification alone does not certify imported content or learner access.

Preview one exact catalog entity:

```bash
python3 -B scripts/course-catalog/manage-course-catalog.py --url "$MOODLE_URL" preview \
  --stage shells --target bosonance-category-learning-programs \
  --output /private/category-review.json
sha256sum /private/category-review.json
```

Review the payload and observed state, then apply its exact file hash:

```bash
python3 -B scripts/course-catalog/manage-course-catalog.py --url "$MOODLE_URL" apply \
  --review /private/category-review.json --review-sha256 REVIEWED_SHA256 \
  --journal /private/catalog-events.jsonl \
  --backup-confirmed --exclusive-window-confirmed
```

Use the same preview/apply sequence with `--stage html --target CATALOG_ID`.
For a relationship:

```bash
python3 -B scripts/course-catalog/manage-course-catalog.py --url "$MOODLE_URL" preview \
  --stage links --target HUB_CATALOG_ID --link-target TARGET_COURSE_CATALOG_ID \
  --output /private/link-review.json
```

Every apply obtains a fresh matching preview before writing and checks for
the desired state afterward. Reviews/output files are non-overwriting and
private. Journals record/fsync `pending` before a request and `completed`
after verification. Do not edit a review to bypass a stale-state failure.

If a request fails after `pending`, it may have committed. Further writes
using that journal are blocked. Reconcile by read-only inspection:

```bash
python3 -B scripts/course-catalog/manage-course-catalog.py --url "$MOODLE_URL" recover \
  --review /private/category-review.json --review-sha256 REVIEWED_SHA256 \
  --journal /private/catalog-events.jsonl
```

Recovery never replays the operation. It closes the pending entry only if
the exact desired state is already verified. Otherwise inspect Moodle and
resolve the uncertainty explicitly before making a new write plan.

## Subject and standalone assessment content

The role-aware template loader verifies a proposal against its catalog and
preserved source snapshots. Keep the complete snapshot together; do not move
one JSON file outside its `course-templates` tree. Refresh/review the source
proposals and regenerate role proposals rather than editing projected content
to bypass provenance checks.

`inspect-template`, `plan-template`, `plan-primary-content`, the chapter/
tutorial/pattern-quiz batches and course verification accept subject proposals.
They retain the exact one-subject scope, source class and language while
keeping the new course ID. Class 12 subject courses do not receive exam
assessments. The old `standard_mcq`, `match_list`, `numerical` and
`statement-based-multi` filename
labels remain explicit compatibility labels, not inferred question types;
neither XML response types nor grades are rewritten.

Use the [content lifecycle](../scripts/course-lifecycle-manager/README.md)
with an already provisioned hidden catalog course. For example, substitute
these arguments into its initialization command:

```bash
--existing-course-id SUBJECT_COURSE_ID \
--shortname neet-ug-ncert-class12-biology-english-online \
--template ../bosonance-moodle-site/course-templates/proposals/subjects/neet-ug-ncert-class12-biology-english-online.json \
--structure-template ../bosonance-moodle-site/course-templates/structures/subject.yaml
```

The subject structure uses each chapter as a course section. Its managed
subsections are ordered as Notes/Tutorials, Practice/Mock Tests, and (for
NEET-UG only) NCERT Exemplar Test. HTML/PDF resources belong in Notes;
question-pattern quizzes belong in Practice; reviewed Exemplar quizzes belong
in the Exemplar subsection. The General section remains Moodle's section 0.

The course-structure preview reports the exact chapter/group creation, activity
moves and legacy-wrapper removal before applying a migration. It only moves
activities with verified managed identities, and blocks on unmanaged content,
namesakes or incomplete legacy structure. Re-preview after any Moodle change;
the apply requires the exact fresh preview hash.

For assessment courses use their proposal and `structures/assessment.yaml`,
the exact assessment shortname/native ID, and explicit `--previous-root` and
`--mock-root`. The workflow revalidates the paper bytes, prepares bounded
imports, populates audited quizzes and verifies their structure, order and
marks. Paper activity identities are bound to the new assessment course,
not reused from a legacy combined course. All subscription classes access
the same assessment course; no Class 12 content gate is introduced.

Content initialization reads the target's managed ownership and metadata;
it never creates/adopts another shell. Missing assets, placeholders, stale
hashes, unreviewed Exemplar mappings or import/audit conflicts still stop it
before writes. A hub contains navigation rather than copies of subject
activities. Sample imports remain blocked while their explicit selections
are empty; no sample is inferred from arbitrary bank questions.

## Metadata verification is not content or subscription readiness

```bash
python3 -B scripts/course-catalog/manage-course-catalog.py --url "$MOODLE_URL" verify \
  --output /private/catalog-verification.json
```

This verifies the catalog's metadata, resolved HTML and meta relationships.
The output deliberately retains `content_ready: false` and per-course
content blockers. It does not certify tutorial imports, question-bank audits,
quiz slots/marks, selected samples, subscription payments, expiry or renewal.
Content readiness needs the separate role-aware lifecycle's successful final
verification. Its ownership, hidden-course, no-enrolment, no-attempt and
audited-source guards still apply.

Meta enrolment does not aggregate activities, grades or completion. Hubs need
an appropriate non-meta source enrolment; do not chain meta links. Validate
expiry and overlapping subscriptions, role synchronization, free-sample
isolation and direct-URL access on an isolated site before learner release.
No live Moodle operation is authorized merely by generating this catalog.
