# Question-bank management CLI

[`manage-moodle-qbank.py`](../scripts/question-bank/manage-moodle-qbank.py) provides all
19 currently implemented `local_bosonanceqbank` REST operations plus local
shared-bank inventory export. It is an
operations tool, not a disposable-content live-test script.

It uses Python 3 and the standard library only. Run from this repository
checkout, or preserve the `scripts/` layout when copying tools.
[`moodle-qbank-transport.py`](../scripts/question-bank/moodle-qbank-transport.py)
contains the qbank prefix, XML-upload default and API contracts; it delegates
HTTP/JSON, authentication, redirect handling and draft uploads to
[`shared/moodle-transport.py`](../scripts/shared/moodle-transport.py).
Both the CLI and smoke tests use the qbank adapter. The CLI does **not** import
or require the smoke-test script. Update the CLI, adapter and shared transport
together; the former two-file standalone copy is no longer sufficient.
The original 14 commands work with 1.0.0; the four deletion commands require
**1.1.0 or newer alpha source**.
Automatic creation of missing XML tags requires **1.1.1 / `2026112505`**.
Opt-in recursive empty-category deletion requires **1.2.0 / `2026112506`**.
Deleting a subtree with all its unused question entries requires
**1.3.0 / `2026112507`**.
Read-only shared-bank identity (`get-bank`) requires **1.3.1 / `2026112600`**.
The current plugin source is **1.3.9 / `2026112807`**; check the deployed
version and the minimum version for each operation before use. The 19 REST operations include `get-bank`; the
additional `inventory-bank` and `import-batch` CLI commands are local
orchestration over the existing REST contracts.
The `get-bank`/`inventory-bank` commands also need
[`moodle-core-course-cli.py`](../scripts/moodle-core-course-cli/moodle-core-course-cli.py) and
[`moodle-core-transport.py`](../scripts/moodle-core-course-cli/moodle-core-transport.py)
in their sibling directory for shared identity validation.
Deploy the updated PHP source and complete Moodle's upgrade; updating the
Python CLI alone does not change server behavior. The immutable 1.0.0 ZIP
has neither deletion endpoints nor automatic XML tag creation.
New deletion functionality needs database-backed staging validation before
production approval. Earlier 1.3.7 passed local isolated PHPUnit validation;
the current source and its exact release artifact still need isolated-staging, service and
rollback acceptance before production writes.

Importing `bsnegativenum` or `bsconditional` XML requires the corresponding
[question-type plugins](https://github.com/tuhinkhanrah/bosonance-moodle-plugins/tree/main/qtype) and qbank 1.3.8 installed and
upgraded. Review their scoring and quiz-setting limitations before use.
`bsexactmulti` and `bsexactmatch` additionally require qbank 1.3.9 and their
separately installed plugins; their all-or-nothing rule is fixed at +4/-1.

When copying smoke tests elsewhere, include their qbank adapter and sibling
`shared/` directory, preserving relative paths. Existing live-test scripts
retain their smoke-test helper dependency. Loading the adapter or shared
transport performs no tests, network requests or CLI execution.

**Not implemented:** category moves, cascading deletion of used questions,
general question text/answer/grade editing, global tag management, or
site-wide automatic bank/context discovery. Import adds questions; it does not update
existing ones.

## Connection and permissions

Set the Moodle base URL and the token for a restricted service:

```bash
export MOODLE_URL=https://feynmaninstitute.com
read -r -s -p 'Moodle service token: ' MOODLE_TOKEN
printf '\n'
export MOODLE_TOKEN

python3 -B scripts/question-bank/manage-moodle-qbank.py --help
python3 -B scripts/question-bank/manage-moodle-qbank.py preview-xml --help
```

The token is read only from `MOODLE_TOKEN`: never put it in a command-line
argument, URL, committed file or log. Requests use HTTPS POST and refuse
redirects. For local development only, plain HTTP is accepted for `localhost`,
loopback IPv4, and `::1`; every non-loopback host must use HTTPS. Use Moodle's
configured base URL, including any installation subdirectory, rather than an
alternate host that redirects.

`--url` overrides `MOODLE_URL`; `--timeout` overrides the default 60 seconds.
These global options go **before** the subcommand:

```bash
python3 -B scripts/question-bank/manage-moodle-qbank.py \
  --url https://feynmaninstitute.com --timeout 120 \
  list-categories --contextid 16
```

Every API operation requires an authorized site administrator and an exact
question-bank/quiz **module context ID**, not a course ID. IDs are never
inferred. Examples below use earlier staging IDs; verify and replace them
before use. `questionid` identifies a specific question version;
`expectedversion` is its latest version number, not the entry ID.

For production, retain the four-function read/export service, uploads
disabled and optional write flags false. See the plugin's
[production rollout](https://github.com/tuhinkhanrah/bosonance-moodle-plugins/blob/main/local/bosonanceqbank/README.md#production-rollout).
The CLI does not change service permissions or enable plugin features.
After an approved 1.3.1-or-newer upgrade,
`local_bosonanceqbank_get_bank` can be added as
a fifth read-only function. It needs no upload permission or write-feature flag.
Do not enable preview/import or optional write functions for bank discovery.

## Shared-bank discovery and reference inventory

Moodle 5.0+ shared banks are `qbank` modules, including the bank on site home
that replaces legacy global/system question storage. `$module$/top/...` XML
paths work in the selected shared bank; do not rewrite them to `$system$`.
Course-hosted shared banks can also serve other courses with appropriate
permissions. Quiz-private banks are deliberately rejected by this workflow.

```bash
# Native discovery in one accessible course; uses the separate core-read token.
python3 -B scripts/moodle-core-course-cli/moodle-core-course-cli.py question-banks --course-id COURSE_ID

# With the qbank read-service token, confirm an explicit context (not a course ID).
python3 -B scripts/question-bank/manage-moodle-qbank.py get-bank \
  --contextid BANK_CONTEXT_ID --output /private/new-bank-discovery.json
python3 -B scripts/question-bank/manage-moodle-qbank.py inventory-bank \
  --discovery /private/new-bank-discovery.json --cmid BANK_MODULE_ID \
  --output /private/new-bank-inventory.json
```

`get-bank` returns the exact owning course/module/instance/context and configured
site URL after administrator and bank-view checks. It does not depend on the
site-home contents API being enabled. `inventory-bank` rechecks the live bank
identity, pages categories and latest question metadata across all statuses,
and rechecks category state. It never uploads XML or creates a preview token.
The snapshot is non-atomic and does not establish import provenance, question
content/grade equality, or question-use permission.

The lifecycle CLI accepts this inventory through `--shared-bank-inventory`.
It reports category-qualified, exact name/type candidates with stable entry IDs
and explicit versions; duplicate/ambiguous identities and non-ready/type-conflict
entries are blocked. Missing questions need import; partially matched files
need review, not automatic whole-file reimport. Language/category boundaries and
original XML grades/types remain unchanged. All candidates still require
import-audit/content/permission verification before any quiz slot creation.

### Verified localhost preview window

The local site is now upgraded to 1.3.7 and `get-bank`/`inventory-bank` plus the
shared-bank lifecycle plan are verified through actual REST calls.
The existing global bank is module 1/context 16, with top category 1;
always use the returned category inventory rather than copying IDs to another
environment. A separate read service exposes only the five read/export
functions, has uploads disabled, and its token is constrained to this bank.
Its private local profile is `~/.local-moodle-shared-bank-read-env`.

The separate `bosonance_local_shared_bank_preview` service contains only
`get_bank`, `list_categories`, `list_questions`, and `preview_xml`, with uploads
enabled and administrator-only authorization. The import endpoint was proven
inaccessible with that token. Its private profile is
`~/.local-moodle-shared-bank-preview-env`; the service is now disabled.
Original profiles/services and the disabled pilot/import gates were preserved.
The read-service access token expires after 24 hours; the preview-service
access token after one hour. Each file's separate confirmation token expires
after 30 minutes.
The installed REST build rejects future per-user authorization expiry dates,
so these new authorizations rely on token expiry, not a separate user expiry.
No Moodle-core code was changed.

All 43 selected Class 11 English Exemplar XMLs passed native structural,
question/grade and category-scope preview: 740 questions, zero warnings.
Question, version, category, bank-entry, quiz, slot, reference and tag table
fingerprints stayed identical. The bank remains empty and no new import audit
was created; its three historical import audits remain intact.

Saved preview tokens expire after 30 minutes and reflect the same initial
bank state. They are validation evidence, not a bulk-apply approval: importing
one file changes bank/tag state and invalidates subsequent stale previews.
A future approved import must obtain a fresh preview per file, review its
warnings and apply under the restore-tested-backup/exclusivity contract.

### Verified localhost shared-bank imports

The subsequent approved window imported all 43 Class 11 English Exemplar XMLs
into the site-home shared bank (course 1/module 1/context 16/top category 1).
There are 740 distinct ready version-1 entries: 687 `multichoice` and 53 native
`match` questions. Each fresh preview had zero warnings and no duplicate
override; import audits 8-50 reconcile exactly with the original XML hashes
and question counts. Source question names, types, grades and destination
categories were checked against every imported question.

Before importing, cron was disabled and drained, other web services were
temporarily disabled, and maintenance blocked web writes while a private
full database/code/moodledata/source-XML backup was taken. An isolated clone,
on a dedicated internal network with no published ports, restored the complete
database dump byte-identically and verified all 163 unique stored files
(4,489,645 bytes), plus the original question-bank/quiz snapshot.
During import, administrator-only maintenance, suspended cron and a separate
restricted seven-function read/preview/import service retained the write gate.

All pre-existing question, answer, category, version, tag, quiz, slot, usage and
reference rows stayed identical; new categories/questions/tags were added only
as planned. The 30 quiz-private pilot questions and three historical global
import audits remain intact. The new import service is now disabled and its
token expired; original service flags, cron and maintenance settings were
restored. No production/staging deployment or quiz population occurred.

The refreshed bank inventory and read-only Class 11 plan resolve all 43 files
to 740 unique version-pinned candidates. These are still non-executable:
shared-bank use permission, managed quiz identity, audit/content verification
and server-side slot/attempt guards are required before quiz population.
Other classes/languages and the primary question files remain outside this
import window. A full-state rollback restores the whole local instance, not
just one course; retain the private backup and do not blindly retry imports.

### Read-only primary question-bank review

A fresh localhost-only `get-bank`/`inventory-bank` read confirmed the site-home
shared bank (course 1/module 1/context 16) currently contains 740 questions in
93 categories. Offline inspection of the Class 11 English primary proposal
checked 361 checksum-verified XML files (4,898 questions) across 42 chapter
category paths. No primary category path currently exists in the bank, so all
4,898 questions are classified as `needs-import` by the exact
category-path/name/type matcher. This is a review result, not an import plan or
approval; same-content questions outside those category paths are not detected.

The XML metadata audit found 4,780 `multichoice` and 118 `numerical` questions,
all with the generated default mark of 4. Their types and marks remain in the
source XML; no native Moodle preview or question import was performed. The
p-block chapter has no primary XML. Native previews, import-audit verification,
and explicit review are still required before any import or quiz population.

The earlier structural check found one scoring issue in
`neet-ug/ncert/class11/chemistry/kech1dd/kech103/kech103_neet_ug_english_standard_mcq.xml`:
52 single-choice correct answers used fraction `1` instead of Moodle's `100`.
That source was corrected, the combined Moodle XML was rebuilt, and the
affected source hash was refreshed in its question manifest, chapter indexes,
and Class 11 English course drafts. A current offline recheck verifies all 361
planned XMLs by checksum, XML structure, question count and positive default
mark: 4,898 questions total, including all 118 numerical questions. The
corrected `kech103` answers retain their generated marks and now use full-credit
fraction `100`.

The p-block chapter still has no primary XML. Native previews, per-file
import-audit verification and explicit review remain required before any
primary import or quiz population; no primary XML has been imported.

The separate course-manager's initial 0.4.0
[shared-bank quiz pilot](../scripts/course-lifecycle-manager/README.md#guarded-shared-bank-quiz-pilot)
validated cross-bank use and version-pinned native slots without copying
questions, first populating one hidden 18-question quiz.
The subsequent 0.5.0
[chapter rollout](../scripts/course-lifecycle-manager/README.md#guarded-shared-bank-chapter-rollout)
verified all **43** Class 11 English chapter quizzes in hidden localhost
course **4**, using **740** existing context-**16**, version-**1** entries.
No questions or import audits were added; types/default marks remain unchanged.
Fresh repeats retained module/slot IDs, and native grading passed per-question
rounding checks without saving attempts. The original 18-question quiz and
all protected source rows/files were preserved. Full-state backups were
restore-tested before writes; write flags/services are disabled, tokens expired
and original site gates restored. This narrow Exemplar rollout does not make
the general portable template plan executable or modify production/staging.

## Write-operation permissions

On an approved isolated staging bank or separately approved write window,
authorize only the required preview/apply pair. Import also requires the
service's **Can upload files** setting and enabled `qbank_importquestions`.
Optional operations require their corresponding configuration flag:

| Pair | Flag to enable explicitly in Moodle configuration |
|---|---|
| `preview-move`, `move-question` | `local_bosonanceqbank_enablemoves` |
| `preview-status`, `change-status` | `local_bosonanceqbank_enablestatus` |
| `preview-tags`, `change-tags` | `local_bosonanceqbank_enabletags` |
| `preview-category`, `change-category` | `local_bosonanceqbank_enablecategories` |
| `preview-delete-question`, `delete-question`, `preview-delete-category`, `delete-category` | `local_bosonanceqbank_enabledeletions` |

Moodle still enforces the endpoint-specific capabilities, enabled question
bank plugins and usage/scope guards. Setting a flag or CLI confirmation does
not bypass those checks.

## Output and safety

- Read commands return formatted JSON on stdout unless `--output` is supplied.
- `get-question` does not request question text by default. Content requires
  **both** `--include-content` and `--output`; answers are available in XML export.
- Export and preview commands require an output file. Files are exclusively
  created, never overwritten, with mode `0600` on POSIX subject to the user's
  umask. Use a private directory/restrictive ACL on other platforms.
- XML export verifies the UTF-8 bytes against Moodle's SHA-256, the reported
  count and the actual XML question-record count. XML is not printed.
- A preview writes a private JSON envelope containing the secret preview token,
  normalized site URL, operation, request parameters and preview response.
  Console preview JSON omits the secret. These are **CLI preview files**:
  arbitrary/raw API JSON is not accepted by apply commands.
- Preview files contain sensitive metadata and a usable confirmation token.
  Do not commit, share or print their complete contents. Outputs may contain
  unpublished questions/answers; protect them and remove them when no longer needed.
- Previews do not change question-bank content, but they **are not read-only
  requests**: they store token records. XML preview first uploads a draft and
  can stage embedded files; Moodle later cleans up unused drafts.
- Every apply requires `--confirm --backup-confirmed --exclusive`.
  Permanent deletion additionally requires `--confirm-delete`.
  `--confirm` means the printed preview and all warnings were reviewed;
  `--backup-confirmed` means an independent restore-tested backup exists.
  `--exclusive` declares that no other relevant writers run from **before
  preview until apply completes**. For tags/import, include relevant global
  tag management. The CLI does not acquire a global Moodle lock or enforce
  exclusivity against UI/other services.
- Apply checks the saved operation, exact normalized base URL and expiry.
  Moodle additionally binds tokens to the caller and validates their state.
  Use the same Moodle user; tokens expire after 30 minutes and are single-use.
  Local checks are not a substitute for server authorization or stale checks.
- Apply results are JSON with the native audit ID. `--output` can preserve
  them privately. An existing output path prevents any upload/apply request.
- There are **no automatic retries, re-previews, restoration or cleanup of
  bank content**. If an apply response is lost, malformed, interrupted or
  cannot be saved, it may already have committed. Inspect Moodle state/audit
  before deciding what to do. The original preview file is retained; do not
  blindly rerun it.

Exit status is `0` for success, `1` for API/local/response errors, `2` for
invalid CLI arguments and `130` for cancellation. Diagnostics and saved-file
messages go to stderr. API errors report their error code without printing
server debug payloads. A timeout longer than the plugin's 30-second lock wait
is recommended; a timeout is not proof of rollback.

## Read categories and questions

```bash
# All category pages, including direct entry counts.
python3 -B scripts/question-bank/manage-moodle-qbank.py list-categories \
  --contextid 16 --all

# All matching latest versions in this exact category, not its descendants.
python3 -B scripts/question-bank/manage-moodle-qbank.py list-questions \
  --contextid 16 --categoryid 3 --status all --all

# Filters and an explicit page.
python3 -B scripts/question-bank/manage-moodle-qbank.py list-questions \
  --contextid 16 --categoryid 3 --status ready --qtype multichoice \
  --search "village" --tag tag-001 --offset 0 --limit 100

# Metadata, usage flags and the first page of version history.
python3 -B scripts/question-bank/manage-moodle-qbank.py get-question \
  --contextid 16 --questionid 6

# Save stored text/feedback without printing it.
python3 -B scripts/question-bank/manage-moodle-qbank.py get-question \
  --contextid 16 --questionid 6 --include-content --output question-6.json
```

Pagination supports `--offset` and `--limit` (1-100, default 50).
`get-question` pages version history; inspect `versiontotal` to request further
pages. `--all` is available for the two list commands and cannot accompany a
nonzero offset. It checks totals and duplicate IDs across pages but does not
provide database snapshot isolation; avoid concurrent changes.

Usage flags are not permission to delete, nor a guarantee of status/move
eligibility. Additional guards include references and random-selection scopes.

## Export XML

```bash
python3 -B scripts/question-bank/manage-moodle-qbank.py export-xml \
  --contextid 16 --questionids 6 --output question-6.xml
sha256sum question-6.xml
```

Pass 1-100 distinct version-specific IDs after `--questionids`. Hidden versions
are refused by Moodle. The file includes category paths and embedded files.
For more than 100 questions, select explicit batches and use different files;
this CLI does not silently merge exports or select questions for you.

## Preview and apply XML import

```bash
python3 -B scripts/question-bank/manage-moodle-qbank.py preview-xml \
  --contextid 16 --categoryid 3 --file bank.xml --output import-preview.json

# Only after reviewing categories/tags/duplicate warnings and establishing
# backup and exclusive access before preview:
python3 -B scripts/question-bank/manage-moodle-qbank.py import-xml \
  --preview-file import-preview.json \
  --confirm --backup-confirmed --exclusive --output import-result.json
```

### Bounded imports

`import-batch` reviews up to 50 distinct XMLs from one explicit artifact root.
For a remote host, both review and apply require HTTPS on port 443 and the
exact hostname in the CLI's `MOODLE_WRITE_HOSTS` environment variable. The
qbank plugin does not enforce that CLI allowlist: restrict its import service
and token independently. Remote batch mode requires
[`moodle-course-transport.py`](../scripts/course-lifecycle-manager/moodle-course-transport.py) beside
the qbank CLI. These controls do not establish staging or production approval.
The manifest is JSON with an `items` array; each item contains relative `path`,
`sha256`, `questioncount`, and the exact `$module$/top/...` `categorypath`.
Provide an existing private result directory. Review produces a checksum-bound
scope; apply requires that exact review and `batchhash`, a restore-tested backup
and exclusive access. Apply obtains a fresh Moodle preview for each XML and
stops on any warning, duplicate, unexpected category or unapproved new tag.
The review lists the tag names found in each XML. To permit creation of those
names as nonstandard question tags, include `--approve-new-tags` in both review
and apply and review the list first. Other new tags remain blocked. Items needing
additional warning review must use individual preview/import instead.

The private JSON-lines journal is retained on failure and records pending and
completed imports. Each successful audit result is saved as
`<sha256>.json` in the result directory. An interrupted or uncertain request
may already have committed: inspect the journal and Moodle audit before any
retry. Batch mode never automatically repeats imports.

The local file must be nonempty and at most 10 MiB. Upload uses a generated
safe filename in a fresh draft item; the preview hash is checked against the
actual local bytes. Subsequent apply uses that preview, not a fresh upload.
Changing the local file afterwards does not change the already staged import.

Moodle validates UTF-8 `<quiz>` XML with category directives and multichoice,
matching, or numerical questions, at most 1000 combined records and at least
one question. Numerical answers must have numeric values, nonnegative
tolerances, and at least one positive-fraction answer. The source XML remains
the authority for question types, answer fractions, tolerance and default mark;
the importer does not rescale them.
In current 1.3.7, an explicit default mark must fit Moodle's
nonnegative 12-digit, 7-decimal field exactly; the saved mark is checked before
the import transaction commits. An omitted mark retains Moodle's default.
Paths such as `$module$/top/Physics/Mechanics` reuse/create named categories
but must match the real hierarchy and remain inside the selected category's
subtree. Existing categories are not renamed.

When question tagging is enabled, XML `<tags>` and legacy `<coursetags>` are
merged. Names already in the **question tag collection** are reused; missing
names are created automatically **on confirmed import**, not during preview.
The preview's `tags` list shows each deduplicated name, `collectionid`,
`isstandard`, and `action`:
- `reuse`: `id` is the existing tag ID.
- `create`: `id=0`; Moodle will create an ordinary **nonstandard** tag.

Names are cleaned and matched case-insensitively using Moodle's rules.
For example, `standard:neet-ug` is a literal name, not an instruction to
create a standard tag. Existing standard/nonstandard flags are unchanged;
tag names in another collection do not count as existing question tags.
The separate tag-replacement commands still accept only existing standard
tags; import does not relax their eligibility rules.
No separate tag-creation command or confirmation flag is required: review
the tag plan before acknowledging the import preview.

Creation and question import share one database transaction. Failed imports
roll back newly created tag definitions as well as the questions. A planned
missing tag appearing, or existing tag metadata changing, between preview
and apply invalidates the preview. Keep relevant global tag management and
other imports that could create these names exclusive throughout the window.
With question tagging disabled, Moodle ignores XML tag elements as before.
After upgrading, obtain a **fresh preview** rather than applying an older one.

The CLI sends the saved `warningshash` to acknowledge exactly that preview's
warnings. An exact repeat is blocked locally unless `--allow-duplicate` is
also supplied; Moodle independently enforces that rule. Use that option only
when deliberately adding another copy. Import never updates existing questions.

## Move an entry within its bank

```bash
python3 -B scripts/question-bank/manage-moodle-qbank.py preview-move \
  --contextid 16 --questionid 6 --expectedversion 1 --targetid 4 \
  --output move-preview.json
python3 -B scripts/question-bank/manage-moodle-qbank.py move-question \
  --preview-file move-preview.json --confirm --backup-confirmed --exclusive
```

The selected question must be the latest version. All versions of its entry
move together. Both categories must be eligible in the same bank. Cross-bank,
in-use, parent/child question and random-question-scope cases are conservatively
refused. To move back, obtain and apply a **new** reverse preview; the CLI does
not restore automatically.

## Change latest-version status

```bash
python3 -B scripts/question-bank/manage-moodle-qbank.py preview-status \
  --contextid 16 --questionid 6 --expectedversion 1 \
  --expectedstatus ready --targetstatus draft --output status-preview.json
python3 -B scripts/question-bank/manage-moodle-qbank.py change-status \
  --preview-file status-preview.json --confirm --backup-confirmed --exclusive
```

Statuses are `ready`, `draft` or `hidden`. Get the actual current status/version
first. In-use questions and other unsupported reference cases are refused.
Hiding is **not permanent deletion**. Restoring a status requires a new preview.

## Replace or clear standard tags

```bash
python3 -B scripts/question-bank/manage-moodle-qbank.py preview-tags \
  --contextid 16 --questionid 6 --expectedversion 1 --tagids 1 2 \
  --output tags-preview.json
python3 -B scripts/question-bank/manage-moodle-qbank.py change-tags \
  --preview-file tags-preview.json --confirm --backup-confirmed --exclusive

# A separate preview/apply to clear assignments.
python3 -B scripts/question-bank/manage-moodle-qbank.py preview-tags \
  --contextid 16 --questionid 6 --expectedversion 1 --clear \
  --output clear-tags-preview.json
python3 -B scripts/question-bank/manage-moodle-qbank.py change-tags \
  --preview-file clear-tags-preview.json --confirm --backup-confirmed --exclusive
```

`--tagids` accepts 1-50 distinct existing standard question tag IDs, obtained
from Moodle tag management. Replacement is the whole assignment set, not an
append. `--clear` is mutually exclusive with `--tagids` and sends the explicit
REST clear flag without an empty-array parameter. No global tags are created.

## Create a category or rename an empty leaf

```bash
# categoryid is the existing parent for create.
python3 -B scripts/question-bank/manage-moodle-qbank.py preview-category \
  --contextid 16 --categoryid 3 --action create --name "Mechanics" \
  --output create-category-preview.json
python3 -B scripts/question-bank/manage-moodle-qbank.py change-category \
  --preview-file create-category-preview.json --confirm --backup-confirmed --exclusive

# Replace 123 with resultcategoryid from the successful creation response.
python3 -B scripts/question-bank/manage-moodle-qbank.py preview-category \
  --contextid 16 --categoryid 123 --action rename --name "Mechanics revision" \
  --output rename-category-preview.json
python3 -B scripts/question-bank/manage-moodle-qbank.py change-category \
  --preview-file rename-category-preview.json --confirm --backup-confirmed --exclusive
```

Creation adds one empty child with an empty description and no ID number.
Rename requires an empty, non-top leaf and preserves its parent/other metadata.
Names must meet Moodle/plugin rules, including nonblank plain text and no
slashes or control characters. This is not general category editing.

## Permanently delete unused entries or empty leaf categories

**Irreversible, disabled by default, experimental.** Deploy the candidate
source, complete Moodle's upgrade and authorize only the required deletion
preview/apply pair. In isolated staging, explicitly set:

```php
$CFG->local_bosonanceqbank_enabledeletions = true;
```

Question deletion requires enabled `qbank_deletequestion` and edit permission
on every version. Select the **latest question ID and version**; deletion
removes the **whole entry, every version, answers/options/files and tag
assignments**, not only the selected version. Global tag definitions survive.
Hidden/draft versions are included. Every version must be unused: any
question attempt (including preview attempts), entry reference, bank-wide
question-set/random-selection reference, or Moodle/plugin usage report blocks
deletion. Parent/child questions and missing question types are unsupported.

Category deletion requires enabled `qbank_managecategories` and category
management permission. By default only empty non-top leaves are eligible.
With `preview-delete-category --recursive`, the selected category and **all
descendants** are eligible only if every category has zero question-bank
entries, including hidden/draft entries and entries without visible versions.
Moodle's top-category and sole-child-of-top protections remain enforced.
There is **no question cascade in empty-subtree mode or automatic relocation**.

To delete a subtree that contains questions, use the separate
`--delete-unused-questions` preview option. This explicitly requests deletion
of **every entry and every version in the selected category and all
descendants**, followed by bottom-up category deletion. Every question version
must pass the same edit-permission, attempt, reference, usage, supported-type,
parent/child, options, tag and file-cleanup checks as standalone whole-entry
deletion. Any used or unsupported question rejects the entire operation; the
plugin never skips a question or partially deletes the branch. All question and
category deletions share one transaction and one audit. Existing global tag
definitions survive. “Unused” is limited to references and usage detectable
through Moodle and plugin checks; third-party plugins may maintain external
dependencies, so staging and exclusive writer control remain essential.
Cascade mode additionally requires enabled `qbank_deletequestion`.

Use fresh, verified disposable staging IDs, not these placeholders:

```bash
python3 -B scripts/question-bank/manage-moodle-qbank.py preview-delete-question \
  --contextid 16 --questionid 123 --expectedversion 1 \
  --output delete-question-preview.json
python3 -B scripts/question-bank/manage-moodle-qbank.py delete-question \
  --preview-file delete-question-preview.json \
  --confirm --backup-confirmed --exclusive --confirm-delete \
  --output deleted-question.json

python3 -B scripts/question-bank/manage-moodle-qbank.py preview-delete-category \
  --contextid 16 --categoryid 124 --output delete-category-preview.json
python3 -B scripts/question-bank/manage-moodle-qbank.py delete-category \
  --preview-file delete-category-preview.json \
  --confirm --backup-confirmed --exclusive --confirm-delete \
  --output deleted-category.json

# Delete an entirely empty branch without deleting children individually.
# Replace 125 with the verified subtree root; do not select the bank's top.
python3 -B scripts/question-bank/manage-moodle-qbank.py preview-delete-category \
  --contextid 16 --categoryid 125 --recursive \
  --output delete-subtree-preview.json
python3 -B scripts/question-bank/manage-moodle-qbank.py delete-category \
  --preview-file delete-subtree-preview.json \
  --confirm --backup-confirmed --exclusive --confirm-delete \
  --output deleted-subtree.json

# Explicitly delete every eligible unused question and the full category tree.
# Do not combine this option with --recursive.
python3 -B scripts/question-bank/manage-moodle-qbank.py preview-delete-category \
  --contextid 16 --categoryid 125 --delete-unused-questions \
  --output delete-unused-questions-preview.json
python3 -B scripts/question-bank/manage-moodle-qbank.py delete-category \
  --preview-file delete-unused-questions-preview.json \
  --confirm --backup-confirmed --exclusive --confirm-delete \
  --output deleted-unused-questions.json
```

Review the name, IDs, version list and count printed by preview. A successful
response has `deleted=true` and `deletionid`; a hidden-status fallback is
**not** success. Fresh metadata/options (including calculated datasets), tags and file-record changes invalidate
previews. Recursive previews show `recursive=true`, `categorycount` including
the root, and the complete `categories` list with IDs, parents and names.
The apply token binds that exact subtree; there is no recursive apply override.
Added, removed, moved or renamed descendants invalidate the preview.
Apply deletes children before parents in one transaction, with one successful
audit for the whole branch; a failure rolls back all its deletions and leaves
the token unused. Apply/audit category lists retain only IDs and parent IDs,
not names. Outside parents and siblings must survive unchanged.
For `--delete-unused-questions`, the preview additionally shows `entrycount`,
total `questioncount` (versions), and every `questionentries` item including
all version IDs/statuses/timestamps and names for operator review. The
successful apply response and audit preserve IDs/version metadata but omit
question/category names and content.
After upgrading, discard outstanding category-deletion previews and obtain
fresh ones. Leaf-only request/response shapes remain compatible.

Conservative limits are 100 versions per entry, 100 question entries and 1000
total versions in one question cascade, 1000 total categories in a subtree,
1000 direct category siblings and 10000 file records in the bank context.
Question previews fingerprint all
bank-context file metadata to include answer/hint and type-specific item IDs;
an unrelated file edit in that same bank therefore also requires a fresh
preview. No deleted names or question content are retained in deletion audits.

Exclude all relevant UI/services, attempts, category/tag/file management and
other writers from before preview through apply. The shared plugin lock only
coordinates cooperating plugin calls. Moodle's native helpers own
type-specific cleanup and post-commit observers; installed third-party types
and plugins require their own staging cleanup verification.
Never retry automatically after a lost response. Inspect absence and audit;
recovery requires a consistent backup restore, not another import or an undo
command. Disable the deletion flag and remove the service pair after testing.

## Errors and recovery

- `importbusy`: cooperating plugin lock could not be acquired. Ensure exclusive
  access; a token is not automatically refreshed or retried.
- Used/expired/stale preview errors: inspect state, then explicitly obtain a
  new preview if the operation is still appropriate. Never edit tokens/expiry
  in saved files to try bypassing server checks.
- `statusinuse` and move/selection-scope errors: choose eligible disposable
  staging content or resolve legitimate dependencies through Moodle. Do not
  disable the safety checks.
- `xmlscope`, invalid tag names (`xmltags`), unsupported XML or duplicate
  errors: correct the file/category selection and preview again. In 1.1.1,
  a valid missing tag name is not an error.
- `deleteinuse`, `deletecategoryoccupied`, `deleteunsupported`, `deletelimit`:
  inspect the target and its legitimate dependencies; never bypass guards.
- `deletefailed`: physical deletion postconditions failed and the database
  transaction was rolled back. Inspect native type/file cleanup and audit
  before any new preview; this is not a successful hide operation.
- A successful apply followed by a local write failure still requires
  state/audit inspection. Do not interpret CLI exit code `1` as proof that
  Moodle rolled back.

Use distinct output filenames for each run. Retain approved results securely
for reconciliation, then remove only your own explicitly identified local
preview/export files. Bank-content cleanup requires explicit operator action.
