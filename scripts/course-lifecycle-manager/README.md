# Moodle course lifecycle CLI

Supports read-only category/course inventory, template/file inspection,
HTTPS template-driven dry-run comparison, the narrowly scoped fixed
chapter pilot, and reviewed Class 11 English shared-bank Exemplar chapter
provisioning/population. A staged template workflow is available for new
managed courses, with separate reviews and no automatic rollback.
See the [course automation plan](https://github.com/tuhinkhanrah/bosonance-moodle-site/blob/main/plan/course-management-automation.md).
Examples run from the CLI repository root and assume sibling content and site
checkouts; substitute the actual paths if your checkout layout differs.

## Staged template workflow

`scripts/course-lifecycle-manager/course-workflow.py` orchestrates the existing shell, structure,
tutorial, qbank import, quiz and verification commands.
For the new subject/assessment tree, first use the
[catalog workflow](../../docs/course-catalog-workflow.md) to create hidden
owned shells, then initialize content with the corresponding role proposal,
role structure, exact shortname and `--existing-course-id`. The subject course
keeps its own class/subject/language scope and contains no full-paper stages;
standalone assessment courses are independent of subscription class.
Hubs contain catalog navigation; samples with empty selections cannot import.
Neither route adopts an unmanaged course.

The legacy YAML route still creates a new hidden combined course only.
Its Class 11 has no full-paper stages; legacy Class 12 assessment provisioning
remains restricted to NEET-UG NCERT English. Other legacy Class 12 variants
fail before any Moodle write. These old restrictions do not gate assessment
access through the new catalog hubs.
This is not an atomic transaction or a production-readiness guarantee.

Use the existing plugin versions and their enabled write settings, restricted
service capabilities, exact remote host allowlists, and a current restore-tested
backup. `MOODLE_TOKEN` must permit the course-manager and native course reads;
`MOODLE_QBANK_TOKEN` must permit the separate qbank service. The workflow never
stores tokens. The work directory and its parent must be private; it contains
question import audits and journals. On Linux, create a **new**, nonexistent
work directory with:

```bash
python3 -B scripts/course-lifecycle-manager/course-workflow.py init \
  --workdir /private/new-workflow --url "$MOODLE_URL" --shortname my-course \
  --template /private/reviewed-template.yaml \
  --source-root ../competitive-exams-chapters \
  --artifact-root ../competitive-exams-chapters-moodle \
  --structure-template ../bosonance-moodle-site/course-templates/legacy/moodle-course-structure.yaml \
  --mcq-types ../academic-content-pipeline/src/academic_content_pipeline/resources/catalogs/question-types.yaml \
  --exemplar-source-root ../question-papers-vault/ncert-exemplar-question-bank \
  --exemplar-artifact-root ../question-papers-vault-moodle/ncert-exemplar-question-bank \
  --bank-context-id 123 --bank-category-id 456 \
  --seconds-per-question 60 --grace-period 30 --approve-existing-quiz
```

Omit the Exemplar roots for a template without Exemplar quizzes. For the
supported Class 12 course also provide `--previous-root` and `--mock-root`;
the template must already contain the reviewed paper selection. The bank
context and category are exact Moodle IDs, not course IDs. `--approve-existing-quiz`
explicitly permits populating the managed empty quiz shells created by the
structure stage; matching candidates are still checked by the plugin. Add
`--approve-new-tags` only if creating source-named nonstandard tags is
acceptable after reviewing each batch. Duplicate questions, import warnings,
unapproved tags, missing sources and conflicting unmanaged content stop the
workflow; names alone are never used to adopt existing bank questions.

If new nonstandard source tags are approved after initialization, first resolve
any uncertain write as described below, then run `course-workflow.py
approve-new-tags --workdir /private/new-workflow --confirm`. This records the
approval without changing the original configuration and invalidates outstanding
import reviews. Review each new batch's source tag names before approving it;
duplicate questions and other warnings still stop the import.

Legacy initialization is offline and creates the inspection and import manifests.
Role initialization additionally performs a read-only managed-target inspection.
Review the entire inspection, including provenance/readiness issues. Byte
checksums alone do not certify academic correctness or source provenance.
Run the following command to prepare the next review:

```bash
python3 -B scripts/course-lifecycle-manager/course-workflow.py next --workdir /private/new-workflow
```

Read the printed review file and its stage-specific approval hash. Only after
reviewing it, repeat with that exact hash:

```bash
python3 -B scripts/course-lifecycle-manager/course-workflow.py next --workdir /private/new-workflow \
  --approve <approval-hash> --backup-confirmed --exclusive
```

Repeat `next` and review/approval for every stage. Backup and exclusive-writer
confirmations apply to each write, not indefinitely. Preflight approval records
explicit review of the inspection's issues; it is not a Moodle write. Each
later stage obtains its own preview or bounded batch review, and batch writes
obtain fresh per-item Moodle previews. Source/template changes stop execution
and require a new workflow. Qbank duplicate/warning conflicts stop for
individual investigation rather than being approved automatically.

The private JSON-lines journal records pending and completed stages with
fsync. Never retry a pending stage blindly: a request may have committed even
if the client saw an error. Inspect its stage journal, Moodle state and qbank
audits under an exclusive writer window. If independent inspection establishes
that the **uncertain item did not write**, save the evidence and explicitly
record that conclusion:

```bash
python3 -B scripts/course-lifecycle-manager/course-workflow.py resolve-no-write \
  --workdir /private/new-workflow --step <pending-stage> \
  --evidence /private/inspection-evidence.json --confirm-no-write
```

Then run `next` for a fresh review. Recorded completed items in a partial batch
are excluded from the new batch; completed import results must match their
durable audits. An uncertain import with a nonempty result is not automatically
reconciled or replayed: inspect and reconcile it separately. If a failed
initialization left a partial work directory, inspect it and choose a new
directory rather than overwriting it.

At the end, `verify-course` obtains fresh managed snapshots and server
previews, checks the structure and chapter order, resource hashes, audited
question IDs/types/marks and pinned slots, and checks assessment order using
native course contents. It refuses to certify changes observed during the
check. The final private report is `verification.apply.json`; success does not
certify rendered tutorials, academic content, negative marking or historical
optional-section rules. Full live acceptance must be performed separately in
an independently scoped staging environment.

The 0.6.9 plugin source candidate connects the chapter, primary tutorial and
quiz operations to plugin-owned hidden course variants as well as the earlier
shared-bank pilot. It has not been deployed automatically. Use a
fresh managed-content plan after creating a chapter, and keep the existing
preview, approval, backup and exclusive-window requirements.

The 0.6.10 source candidate additionally supports a separate NCERT Exemplar
quiz under a managed NEET chapter. Regenerate the managed-content plan and use
`primary-bank-quiz --quiz-kind exemplar` with the Exemplar artifact root and
audited import results. The CLI binds the XML category to the reviewed
association and checks the same question types and marks as chapter quizzes.
The reviewed `primary-quiz-batch --quiz-kind exemplar` uses the same bounded
batch and journal safeguards.

The 0.6.11 source candidate adds separate Class 12 English NEET full-paper
provisioning; it is not deployed merely by changing these source files.
`assessment-inventory` is a read-only, exam-specific inventory: supply the
exact Class 12 `--course-identity` and one or more full mocks. Repeat `--mock-xml`
in the desired quiz order; the resulting names are `Mock Test 1`, `Mock Test 2`,
and so on. Keep the order stable across inventories.

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py assessment-inventory \
  --course-identity neet-ug:ncert:class12:english \
  --previous-root ../question-papers-vault-moodle \
  --mock-root ../exam-practice-papers \
  --mock-xml ../exam-practice-papers/neet-ug/2027/english/neet_ug_english_test_001_full_paper.xml \
  --output /private/new-assessment-inventory.json
```

Previous-year XMLs are discovered recursively under
`previous-year-question-bank/<exam>` with the suffix `_<exam>_<languages>.xml`;
hyphens in the exam and `+` between languages become underscores in that
suffix. The XML category must also match the selected exam and languages.
Its category must have two to five path components between the exam and
language, using lowercase letters, digits, hyphens or underscores.
Full mocks must be within the specified mock root and have a category of
`full-length-mock-papers/<exam>/<year>/<languages>/test_<three digits>/full_paper`.
The inventory currently requires both previous-year papers and at least one
mock; it rejects Class 11 full-paper inventories.

The inventory and full-paper import-manifest preparation support other exam
identities that use these conventions. Assessment **quiz provisioning** in
the CLI and plugin remains limited to NEET-UG Class 12 English; a generic
inventory does not enable writes for other courses.
Review its source hashes, categories, counts and limitations; the inventory
does not certify academic correctness or language. Include that reviewed
inventory when generating a new Class 12 template:

```bash
python3 scripts/course-template-generator/generate-course-template.py \
  --index /private/chapter-index.json --exam neet-ug --source-set ncert \
  --class-level 12 --languages english --draft \
  --assessment-inventory /private/new-assessment-inventory.json \
  --output /private/new-course-template.yaml
```

The generator checks the inventory hash, course identity and actual XML files.
The YAML contains portable relative paths and exact paper metadata, not
machine-specific roots. To check all paper bytes with `inspect-template` or
`plan-template`, provide both `--previous-root` and `--mock-root`; without
them the report explicitly marks assessment files unchecked. Chapter and
Exemplar roots are still required as before.

For imports and assessment quiz provisioning, derive a fresh runtime inventory
from the final template rather than rediscovering or overriding its selection:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py assessment-inventory \
  --template /private/new-course-template.yaml \
  --previous-root ../question-papers-vault-moodle \
  --mock-root ../exam-practice-papers \
  --output /private/template-assessment-inventory.json
```

This rechecks every XML, category, identity, name, count and hash; it fails if
the template or files no longer match. The derived inventory records the exact
template SHA-256 inside its own hash. Pass this derived inventory to the
existing manifest and assessment commands. Updating the template requires new
inspection, manifests, imports/reviews as applicable, and previews. The
structure plan lists selected assessment quizzes but creates only their
sections; separate audited assessment operations create/populate the quizzes.
Previous-year names derive from the source category's year and phase. Existing
legacy `Year 1`-style inventories remain readable, but regenerating a template
or inventory does not rename quizzes already in Moodle.
Plugin 0.6.18 adds a guarded in-place rename for populated previous-year
quizzes: use `assessment-quiz --expected-current-name 'Year 1'` with the
corrected template-derived inventory, the original audited import result,
and the existing timing values. Preview first, review the `rename` action and
its question/slot identities, then repeat with the preview's `planhash` as
`--expected-plan` plus `--apply --backup-confirmed --exclusive` and a new
output file. The same server write flag and host allowlists apply. The plugin
requires the exact old name, derives the new year and phase from the audited
category, and refuses changed, empty, attempted, or colliding quizzes. It does
not reimport questions. Reconfirm a current restore-tested backup and an
exclusive writer window before applying; inspect Moodle and the result if a
write has an uncertain outcome.
`assessment-quiz` accepts an exact inventoried identity and its separately
audited qbank import result. `assessment-batch` accepts a JSON manifest
`{"items":[{"identity":"bcm:assessment:...","import_result":"/private/import.json"}]}`
and creates a bounded review or durable JSON-lines apply journal. Batch apply
requires the exact review and hash, restore-tested backup, exclusive window,
and the default-disabled server flag. Each item gets a fresh server preview
before apply; execution stops on any conflict, without automatic retries.
`prepare-import-batches` derives up-to-50-file qbank manifests and quiz-to-audit
mappings from an inspected chapter/Exemplar inventory or the assessment
inventory. `manage-moodle-qbank.py import-batch` reviews these manifests and
produces the per-file audits used by the quiz batches; see the
[qbank CLI guide](../../docs/moodle-qbank-cli.md). Imports requiring duplicate
or warning approval still need a separately reviewed individual operation.
Chapter manifests accept supported course identities for either class and each
supported language variant; Exemplar manifests remain limited to NEET. This
does not expand the separate assessment quiz provisioning restriction.
The chapter mapping groups all of a chapter's XMLs together; it is not a
pattern-quiz manifest. With a fresh primary-content plan made using
`--mcq-types`, partition it into bounded per-pattern mappings:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py prepare-pattern-quiz-batches \
  --plan /private/reviewed-primary-plan.json \
  --chapter-mapping /private/manifests/chapter-quiz-imports.json \
  --output-dir /private/pattern-manifests
```

The output directory must already exist. Each `pattern-<type>-<number>.json`
is a `primary-quiz-batch --quiz-kind pattern` manifest for that question type.
The command requires every chapter import to appear in exactly one pattern;
it creates mappings, not import audits or Moodle changes. Review each mapping
and its audited results before reviewing/applying the corresponding quiz
batch. Do not pass the chapter-wide mapping unchanged.

Full papers cover the complete syllabus. All 200 questions in historical
200-question papers are included as practice; optional-section rules are not
represented. Do not describe those quizzes as official exam simulations.
A zero wrong-answer fraction does not implement a deduction. This workflow
preserves source grading and does not add negative marking.
For chapter, Exemplar and assessment quizzes, explicitly supply reviewed
`--seconds-per-question` and `--grace-period` values. Chapter/Exemplar timing
is optional for backward compatibility: omitted values preserve existing
behavior. Requested timing is set only for new or default empty managed
quizzes; a populated quiz with different settings is rejected, not retimed.

## Explicit existing-course mapping

### Read-only reconciliation and mapping review

`reconcile-course` compares an explicitly selected existing course with a
template without requiring a hidden course or changing Moodle. It uses
`inspect_managed`, so the token needs the course-manager inspection service and
its administrative permissions. It checks the exact course ID and native
idnumber, takes two managed snapshots and rejects changes observed between
them. This is not an atomic snapshot and does not authorize writes.

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py --url "$MOODLE_URL" reconcile-course \
  --course-id 123 --expected-idnumber '' \
  --template /private/reviewed-template.yaml \
  --source-root ../competitive-exams-chapters \
  --artifact-root ../competitive-exams-chapters-moodle \
  --structure-template ../bosonance-moodle-site/course-templates/legacy/moodle-course-structure.yaml \
  --mcq-types ../academic-content-pipeline/src/academic_content_pipeline/resources/catalogs/question-types.yaml \
  --exemplar-source-root ../question-papers-vault/ncert-exemplar-question-bank \
  --exemplar-artifact-root ../question-papers-vault-moodle/ncert-exemplar-question-bank \
  --output /private/new-reconciliation.json
```

Provide the exact native idnumber; `''` is only for a course with a blank
idnumber. Omit both Exemplar roots for a template without Exemplar content.
For assessment source checks provide both `--previous-root` and `--mock-root`.
The report lists matching candidates, ambiguity, unmatched sections/modules,
resource hashes, quiz references and aggregate enrolments/attempts. A matching
name, identity or file hash is not proof of semantic equivalence or ownership.
Question content/types, question audit provenance and module sequence are not
verified; source and snapshot warnings are retained.

To explicitly select existing targets—including a differently named activity—
write a private JSON file with an `items` array. Use the section `key` and the
chapter/activity `identity` from the report; target IDs must be selected by
review and must belong to this exact course:

```json
{"items":[
  {"kind":"section","identity":"physics","target_id":10},
  {"kind":"chapter","identity":"bcm:chapter:...","target_id":20},
  {"kind":"activity","identity":"bcm:tutorial:...","target_id":30}
]}
```

Then validate the selections against a fresh snapshot:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py --url "$MOODLE_URL" review-reconciliation-map \
  --course-id 123 --expected-idnumber '' --report /private/new-reconciliation.json \
  --selection /private/my-selection.json --output /private/new-mapping-review.json
```

Chapter selections require their selected subject; activity selections require
their selected chapter, or their selected assessment section. The review
checks module types, parent relationships, unique targets, report hash and
unchanged course snapshot. It records current files or quiz slots for selected
activities, but **does not adopt them or authorize updates**. Refresh the
report if Moodle changes. Hashes detect accidental changes; they are not
signatures or proof of approval. Keep both reports private.

### Applying explicit module mappings

The 0.6.19 source candidate can register one explicitly selected chapter
subsection, resource, label or quiz at a time. First adopt the course and its
parent sections as described below. The course and selected modules must be
hidden, the course must have no enrolments or quiz attempts, and the subject
or assessment section and chapter parents must already be mapped. Class 11
cannot map assessment sections. Mapping does not change module content,
settings, learner data or native idnumbers; it stores a separate identity.
A module whose native idnumber already starts with `bcm:` cannot be mapped
to a different managed identity.

After mapping the parent section, regenerate the reconciliation report and
mapping review against the new snapshot. For one selected module, preview:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py --url "$MOODLE_URL" module-adoption \
  --mapping-review /private/new-mapping-review.json \
  --identity 'bcm:chapter:REPLACE_WITH_REVIEWED_ID' \
  --output /private/new-module-preview.json
```

In an explicitly approved exclusive window with a restore-tested backup, enable
the default-disabled `enablemoduleadoption` setting and use a restricted
service with `local_bosonancecoursemanager_module_adoption` and
`local_bosonancecoursemanager_inspect_managed`. Repeat the command with a new
output path and `--apply --expected-plan REVIEWED_HASH --approve-adoption
--backup-confirmed --exclusive`. The preview hash binds the target, parent,
reviewed template, current snapshot and all existing module mappings. Disable
the write setting and restricted service afterwards. A timeout is uncertain:
inspect Moodle before any retry.

After every new mapping, regenerate the report and mapping review before mapping
another module; map chapters before their activities. Existing Moodle native
idnumbers remain visible as `idnumber`, while `managedidentity` shows the
separate effective identity. Exact, correctly named mapped tutorial resources
can then be updated through the existing individually reviewed
`primary-tutorial-resource` workflow below with `--approve-update`; the
resource ID is retained. Differently named resources remain conflicts until
separately resolved. Existing quizzes still require the audited questions,
settings and slots to match; arbitrary populated-quiz replacement is not
supported. Unmapped content is preserved and may block structure changes.
The managed section/module deletion operation is blocked while module mappings
exist; full-course deletion still follows its separate destructive safeguards.
To remove an exact mapping (including a stale mapping after an external
change), use values from the original module-adoption result:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py --url "$MOODLE_URL" module-unmap \
  --course-id 123 --course-identity 'neet-ug:ncert:class11:english' \
  --expected-course-idnumber '' --identity 'bcm:tutorial:REPLACE_WITH_REVIEWED_ID' \
  --cmid 30 --native-idnumber 'legacy-resource-id' --output /private/new-unmap-preview.json
```

In an approved exclusive window with a restore-tested backup, enable
`enablemoduleadoption`, use a restricted service containing
`local_bosonancecoursemanager_module_unadoption`, and repeat with a new output
path and `--apply --expected-plan REVIEWED_HASH --approve-unmap
--backup-confirmed --exclusive`. This removes only the mapping, not the
module or content. Unmap child activities before their chapter and refresh
all reports afterwards. Keep the original result files private for recovery.

The 0.6.9 source candidate provides `course-adoption` through a separate
restricted write service. It maps an exact hidden local course to a proposal,
not its sections or activities. Specify every root-to-leaf category ID
explicitly in proposal order, and the exact native course idnumber (including
`''` if blank). Preview first; review course metadata, counts and a separate
managed inspection. Example IDs below are illustrative:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py course-adoption \
  --template /private/proposal.yaml --course-id 42 --native-idnumber 'legacy-id' \
  --category-id 10 --category-id 20 --category-id 30 --output /private/adoption-preview.json
```

In an explicitly approved local exclusive window, after a fresh restore-tested
backup, enable `enablecourseadoption` temporarily and apply with the reviewed
`planhash` and a new output file:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py course-adoption \
  --template /private/proposal.yaml --course-id 42 --native-idnumber 'legacy-id' \
  --category-id 10 --category-id 20 --category-id 30 --apply \
  --expected-plan REVIEWED_HASH --approve-adoption --backup-confirmed --exclusive \
  --output /private/adoption-result.json
```

Disable the flag and restricted service afterwards. Moodle checks the exact
parent chain and names, hidden/topics state, no enrolments or attempts,
ownership conflicts and preview freshness. No course/category idnumber is
changed, and no existing content is adopted. For managed chapter and content
commands targeting a mapped legacy course, pass `--native-idnumber` with the
same exact value used for adoption; a blank value must be passed explicitly as
`''`. The chapter plan requires the actual course full name to match the
proposal, and existing unmanaged subject or module namesakes remain conflicts.
This is not a general migration command. Production and staging remain untouched.

Existing hidden subject and Class 12 assessment sections can be mapped separately using
`subject-adoption` and a restricted service containing
`local_bosonancecoursemanager_subject_adoption`. Inspect the section first:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py subject-adoption \
  --template /private/proposal.yaml --course-id 42 --section-id 123 \
  --subject physics --output /private/subject-preview.json
```

In an approved exclusive window with a restore-tested backup, enable
`enablesubjectadoption` temporarily and repeat with `--apply --expected-plan
REVIEWED_HASH --approve-adoption --backup-confirmed --exclusive` and a new
output path. Disable the flag and restricted service afterwards. Only the
section mapping is registered. By default populated sections are rejected.
Plugin 0.6.19 permits an explicitly reviewed populated section when
`--allow-populated` is supplied on **both** preview and apply. Its preview
binds a fresh managed-course snapshot; the section's activities remain
unmanaged and unchanged. Later unmanaged activities still block chapter
provisioning. The existing hidden-course, no-enrolment and no-attempt guards
continue to apply.
For assessment sections use `--subject assessment:full-length-mock-tests` or
`--subject assessment:previous-year-papers`; their exact existing names must be
`Full Length Mock Tests` or `Previous Year Papers`, respectively.

## Requirements

- Python 3.10 or later; the inventory CLI uses the Python standard library.
- Template commands additionally require PyYAML, declared in
  [the generator requirements](../course-template-generator/requirements.txt).
- The `local_bosonancecoursemanager` plugin installed on Moodle 5.3.1 or later.
- A read-only Moodle REST service containing the inventory function, and a
  token belonging to an authorized site administrator.

## Configuration

Read the token from `MOODLE_TOKEN`; never pass it as an argument or put it in
a URL, checked-in file, or log. Set `MOODLE_URL` or pass `--url`.
HTTPS is required except for localhost and loopback addresses used in local
development.

Remote previews require HTTPS. Remote course-management writes are disabled
unless the exact hostname is configured in both the plugin's **Remote write
hostnames** setting and the CLI's `MOODLE_WRITE_HOSTS` environment variable.
Remote Moodle URLs must use port 443. The host allowlist has no wildcard,
port or path syntax; default is empty.
The fixed chapter and shared-bank pilots remain localhost-only. See the
[plugin remote-write policy](https://github.com/tuhinkhanrah/bosonance-moodle-plugins/blob/main/local/bosonancecoursemanager/README.md#remote-write-allowlist).

```bash
read -rs -p "Moodle token: " MOODLE_TOKEN; printf '\n'
export MOODLE_TOKEN
export MOODLE_URL=http://localhost
```

The local development instance has a separate mode-0600 inventory profile,
`~/.local-moodle-inventory-env`, authorized for the inventory endpoint and the
three native course read functions. Load it without printing its contents:

```bash
set -a
. "$HOME/.local-moodle-inventory-env"
set +a
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py list --json
```

Keep the original question-bank profile unchanged; it belongs to a different
service. Do not commit any environment profile.

## Inventory commands

From the repository root:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py --help
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py list
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py list --kind categories
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py list --kind courses --json
```

The command is read-only. It does not create, update, or delete Moodle data.
Course/category IDs are returned as provided by Moodle; do not infer IDs from
course names or paths.

Generated course proposals use the verified production category hierarchy
`Online Test Series` → exam → class. Source-set and language variants share the
same production class category. Proposal category identities are semantic keys,
not Moodle numeric IDs.

## Read-only managed-state inspection and target mappings

Requires course-manager **0.6.2 / 2026112702** and a restricted read-only
service containing `local_bosonancecoursemanager_inspect_managed`. No upload/
download permissions or write flags are needed. The command inspects actual
identities and content metadata; it never adopts, updates or creates content.

Select the exact local course and explicitly expected idnumber. Bind the
reviewed proposal and export a new private target mapping:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py inspect-managed \
  --course-id 4 --expected-idnumber bosonance:automation:shared-bank-pilot \
  --template ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --mapping-output /private/new-target-mapping.json \
  --output /private/new-managed-inspection.json
```

For legacy courses with no idnumber, explicitly pass `--expected-idnumber ''`;
omitting the argument is rejected. Omit `--template`/`--mapping-output` for
standalone inspection without semantic course mapping.

Review the exported `moodle-course-target-mapping`: exact site URL, proposal
SHA-256, semantic course identity and actual target metadata. Its status stays
`review-only`; it is **not** permission to adopt existing modules or write.
Recheck it against the same proposal and a fresh server observation:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py inspect-managed \
  --target-mapping /private/new-target-mapping.json \
  --template ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --output /private/new-mapped-recheck.json
```

Wrong sites, changed proposal bytes or target metadata fail explicitly.
Reports/mappings are exclusive-create mode `0600`; existing paths prevent
requests. Empty outputs after errors are not verified reports; choose new
paths after inspecting the error.

Reports contain registered subjects, native sections/module idnumbers/parents,
verified resource SHA-1/SHA-256, quiz grades and fixed version/source-context
references, plus aggregate enrolment/attempt counts—not question text,
answers, file bytes or student identities. Latest-version/random/missing
references remain unresolved with warnings. Unknown/unmanaged identities
are observations, not auto-adoption candidates.

The endpoint requires existing contexts and cannot create missing ones.
It limits modules/sections to 1000, slots/resource files to 10000, individual
resource files to 20 MiB and combined resource bytes to 100 MiB. Failures
and corrupt content stop inspection. Only resource-module files are hashed;
shared-bank question attachments and other module files are outside this
inspection. The observation hash is not an atomic snapshot or apply hash,
and this command does not exclude UI/other writers.

### Verified locally

Course **4**: 3 registered subjects, 43 chapter subsections/quizzes, all 740
original pinned references from shared context **16**. Export/recheck of the
Class 11 English target mapping produced identical observations and no warnings.
Course **2**: 2 existing tutorial resource files with verified hashes and 30
quiz-private references from context **22**. Unmanaged nullable idnumbers remain
blank, with no backfill or adoption.

All protected content/context/file rows remained unchanged across the local
upgrade and inspection. A fresh full-state backup passed isolated SQL/file
restoration. Focused validation passes **27** CLI tests and **36** Moodle
tests/**115** assertions. Temporary read service disabled/token expired;
original service flags/cron/maintenance restored; production/staging untouched.
No tutorials, questions, slots or course/module identities were created/updated.

## Course shell review

`plan-course-shell` compares a validated proposal with the Moodle catalog.
The proposal's ordered `course.category_path` selects the category; provide an
explicit short name and either `--new` or an existing `--course-id`. The plan
records category matches/creation candidates, collisions, proposed metadata
differences and the template hash in a private, non-overwriting report.

```bash
python3 scripts/course-lifecycle-manager/manage-moodle-courses.py plan-course-shell \
  --template ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --shortname NEET-C11-LOCAL --new \
  --output /private/new-course-shell-review.json
```

The default chain matches production: `Online Test Series` → exam → class.
Each node carries a stable identity/idnumber and a Title Case display name.
Source-set and language variants of one exam/class use the same chain. Exact
identity, parent and name matches are reused; missing nodes are proposed
parent-first. An unmanaged same-name category blocks the plan rather than
being adopted. The first path node is a top-level Moodle category with parent
ID `0`, not a child of the default category.

The existing `list_catalog` service must be authorized. All actions are
review-only: `review-create`, `review-update`, `review-unchanged`, or
`blocked`. Matching an idnumber never adopts a course. Catalog visibility,
ownership, format, enrolments, attempts and concurrent writers are not proven;
this is not an executable plan or permission to write.
On localhost, the NEET Class 11 English proposal produced `review-create` for
an unused proposed short name; selecting the existing shared-bank pilot
produced `blocked` because its idnumber differs. No course was created or
changed.

### Managed course shell

The separate `course-shell` command previews or applies one hidden
course shell. It requires the course-manager 0.6.5 endpoint in a dedicated,
restricted write service; the existing inventory service is not widened.
Local Moodle has been upgraded to 0.6.6. A WBJEE Class 11 review and server
preview proposed three missing category nodes from root 0; neither created a
category or course. The course-shell write flag remains disabled.
An approved creation makes any missing category nodes and records plugin course
ownership transactionally. Updates require an explicit owned course ID and
cannot adopt legacy courses, move categories, expose courses, or modify courses
with enrolments or quiz attempts. The only updated fields are full name and
short name.

The four existing local NEET Physics chapters and their empty quizzes have
been migrated to their Title Case proposal names; all four now preview as
`keep` with the original module identities.

```bash
python3 scripts/course-lifecycle-manager/manage-moodle-courses.py course-shell \
  --template ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --shortname NEET-C11-LOCAL --new \
  --output /private/shell-preview.json
```

Inspect the returned current/proposed names, resolved category chain and
`planhash`. Existing courses must already be in the path's leaf category;
course-shell never moves a course.
Apply requires the same parameters, `--apply --expected-plan HASH
--backup-confirmed --exclusive` and the disabled-by-default
`enablecourseshell` plugin flag. Updates also require `--approve-update`.
For repeat operations use the created `--course-id`; `--new` never adopts or
reuses an existing course. The hash is rechecked under a plugin lock, but that
lock does not exclude Moodle UI or other services. An independently restored
backup and an exclusive-writer window remain operator responsibilities.
This operation does not provision chapters, quizzes or enrolments, or authorize
template-wide application. On localhost, a dedicated restricted service contains
only this function; the inventory service remains separate and the write flag
is disabled. Its administrator token expires on 28 November 2026 at 18:32 IST
and is stored in the mode-0600 `~/.local-moodle-course-shell-env` profile:

```bash
set -a
. "$HOME/.local-moodle-course-shell-env"
set +a
```

After expiry, create a new time-limited token for the same restricted service
through Moodle administration and securely update the private profile; never
print or commit the token. The localhost URL check is not a network firewall:
restrict network access separately. A verified preview used category 1 and
short name `NEET-C11-SHELL-PREVIEW-ONLY` as examples, not approved targets.
Moodle core adds its default empty Announcements forum during course creation;
the operation does not create tutorials, quizzes, questions or enrolments.

## Managed primary-content planning

`plan-primary-content` combines a fresh `inspect-managed` observation with the
primary proposal and verified local assets. It requires an authorized
localhost-only read service containing `inspect_managed`, an explicit course ID
and expected idnumber (or a matching review-only mapping), and new private
mapping/report paths. It does not create an apply authorization or write to
Moodle.

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py plan-primary-content \
  --course-id 4 --expected-idnumber bosonance:automation:shared-bank-pilot \
  --template ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --title-reference ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --source-root ../competitive-exams-chapters \
  --artifact-root ../competitive-exams-chapters-moodle \
  --exemplar-source-root ../question-papers-vault/ncert-exemplar-question-bank \
  --exemplar-artifact-root ../question-papers-vault-moodle/ncert-exemplar-question-bank \
  --mapping-output /private/new-primary-target-mapping.json \
  --output /private/new-primary-content-plan.json
```

The optional title reference must have the same course/languages and exact
chapter-ID set, with a populated title for every chapter. It supplies reviewed
title candidates without modifying the primary proposal. The plan retains
unresolved candidates for human review; it does not adopt modules by name or
hash. Question-file integrity/count checks do not import questions, confirm
grading rules, or certify syllabus coverage.

Verified against hidden localhost course **4** using the primary Class 11
English proposal and its reviewed Exemplar title reference: all **43** chapter
IDs aligned; **43** existing chapter parents were review-only reuse candidates;
**84** tutorial resources across **42** chapters had conditional-create
actions; and **42** primary quiz shells were conditional empty-shell proposals.
Chemistry's p-block chapter had no tutorial assets or checksum-verified primary
question XML, so its primary quiz operation was blocked. The report retained
**522** source/readiness issues; these are not silently treated as resolved.
The primary quiz shells remain unpopulated pending primary question imports,
audits and grade review. A second fresh inspection matched the plan observation
hash. The report is read-only, `apply_supported` is false, and no course content
was created, adopted or changed.

### Fresh primary question-bank review

A current read-only snapshot of site-home bank context **16** has **740**
questions and **93** categories. Offline inspection matched the Class 11
English proposal's **361** verified XML files (**4,898** questions across
**42** chapter category paths); none of those paths currently exists in the
bank, so all questions are `needs-import` candidates, not approved imports.
The XMLs contain **4,780** multichoice and **118** numerical questions, all
with their generated default mark **4**. The p-block chapter has no primary
question XML. This matcher uses category path, name and type; it does not prove
content uniqueness outside those categories. No native preview or import was
performed. Continue with primary XML preview and review before any import.
See the [question-bank CLI notes](../../docs/moodle-qbank-cli.md#read-only-primary-question-bank-review).

The earlier structural validation found one scoring issue in the chemistry
`kech103` standard-MCQ file: 52 single-choice correct answers used fraction `1`
instead of Moodle's `100` full-credit value. This was corrected in the source,
the combined Moodle XML was rebuilt, and the source checksum was refreshed in
the question manifest, chapter indexes and Class 11 English course drafts.
Current offline inspection verifies all 361 planned XML files (4,898
questions, including all 118 numerical questions) by checksum, XML structure,
question count and positive default mark. The corrected `kech103` answers
retain their generated marks and use full-credit fraction `100`.

The refreshed localhost plan keeps 42 available chapter quizzes conditional
on imports/audits/grade review and leaves only the p-block quiz blocked because
its primary question XML is unavailable. The Class 12 mock sources are not
part of this Class 11 plan and remain deferred for a later course update. No
primary question imports or course-content writes were performed.

## Template inspection and dry-run planning

Use the available `ncert` outputs; `ncert-old` generation can continue independently.
The [Class 11 English proposal](https://github.com/tuhinkhanrah/bosonance-moodle-site/blob/main/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml)
includes all 43 source chapters, with separate source-set/language identities.

Inspect files offline without a URL, token, plugin, or Moodle calls:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py inspect-template \
  --template ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --source-root ../competitive-exams-chapters \
  --artifact-root ../competitive-exams-chapters-moodle \
  --output /path/to/new-inspection.json
```

Compare with an explicitly selected hidden localhost `topics` sandbox course:

```bash
set -a
. "$HOME/.local-moodle-inventory-env"
set +a
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py plan-template \
  --template ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --source-root ../competitive-exams-chapters \
  --artifact-root ../competitive-exams-chapters-moodle \
  --course-id 3 --output /path/to/new-plan.json
```

Course 3 is the existing hidden restore-check sandbox on this local installation;
choose an explicit local ID, never a copied production ID. Only
`core_course_get_courses_by_field` and `core_course_get_contents` are called.
Nonlocal URLs, site-home, visible/non-topics courses, and missing course
identities are rejected. These guards are not proof of no enrolments/attempts;
no write command is available.

Reports are JSON on stdout; optional `--output` writes a new file and refuses
overwrite. Local asset paths must remain inside their respective roots,
including symlink resolution. Inspection verifies SHA-256, HTML/PDF signatures
and XML structure/question counts; malformed proposals/unsafe paths fail
explicitly. Missing, checksum-changed or invalid artifacts receive statuses and
are skipped while other verified files remain plannable. Source/provenance
warnings remain visible; verifying artifact bytes is not certifying the source
relationship or official syllabus completeness.

The dry-run contains:

- `propose-create`: intended subject sections, chapter subsections, available
  tutorial resources and quiz shells. Child proposals depend on resolving their
  parent identities.
- `review-existing`: name/hierarchy candidates that must not be auto-adopted.
  Native course contents do not expose module `idnumber` values or the plugin's
  subject mapping. Matching names do **not** justify `keep`, update or deletion.
- `skip`: missing titles, placeholder syllabi, invalid/missing resources, or
  quiz shells with no verified question files.
- `chapter_inventory`, warnings, target hierarchy and a deterministic `planhash`.
  Repeating with identical inputs/state produces the same plan/hash; source
  checksums, template bytes or compared target hierarchy changes affect it.

Quizzes are **shell proposals only**. XML references/counts are retained without
overriding types/grades; importing/populating them requires confirmed qbank
import audit IDs and server-side validation. All existing content is preserved.
Class 11 full-length/previous-year mocks remain excluded.

Live verification against the restore-check course inspected 43 chapters,
84 existing tutorials and 361 question XML files. The plan reported 126
conditional creates, one existing-subject review candidate and 46 skips.
Twelve title candidates were absent from the current index (OCR heading/layout
coverage and one absent mapped Markdown); those are review gaps, not a request
to rerun AI generation. Existing tutorial/question byte checks passed.

This is a read-only review plan, **not an executable apply plan or a verified
post-apply no-op guarantee**. It cannot prove existing remote file hashes, quiz
slots, enrolments, or managed module identities. Use `inspect-managed`
separately for actual identities/resource hashes/reference metadata; integrating
those observations into reviewed general template apply remains subsequent work.
Local relative HTML/CSS dependencies are checked during inspection, including
images and stylesheets referenced through `src`, `href`, `srcset`, `poster`,
inline CSS and linked CSS. Missing or escaping references block that HTML
asset. The report includes linked-file SHA-256 values and counts formula and
diagram markers. External/root-relative URLs are not fetched, and static
markers do not validate actual formula or diagram rendering.

Focused tests: `python3 -B tests/test-moodle-template-plan.py`.

### Separate Exemplar quiz planning

Exemplar-enabled proposals use a distinct quiz per chapter, not the primary
chapter quiz. Inspect offline or plan with the additional explicit roots:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py plan-template \
  --template ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --source-root ../competitive-exams-chapters \
  --artifact-root ../competitive-exams-chapters-moodle \
  --exemplar-source-root ../question-papers-vault/ncert-exemplar-question-bank \
  --exemplar-artifact-root ../question-papers-vault-moodle/ncert-exemplar-question-bank \
  --course-id 3 --output /path/to/new-exemplar-plan.json
```

Load the same read-only localhost inventory profile as above. Substitute
`inspect-template` and omit `--course-id` for fully offline inspection.
Source PDF, final XML and extraction-checkpoint hashes are checked at inspection
time. A changed chapter source, Exemplar source/checkpoint, an incomplete file,
or review-required mapping prevents the affected Exemplar file from being
planned; other available content remains visible and plannable.
English/bilingual variants must use their exact indexed files. Different
language-specific counts are not errors.

The dry-run uses `kind: exemplar-quiz-shell`, with its own stable key and
question-file references. Existing Exemplar names are review candidates, never
primary-quiz candidates or auto-adopted objects. Quiz population remains
`not-planned`: confirmed qbank import audits and server validation are required
before writes.

Verified Class 11 English localhost plan: 43 Exemplar shell proposals backed by
740 existing questions; 214 total conditional creates, one existing-subject
review and one primary-quiz skip. Approved crosswalk titles resolve the earlier
missing-title skips; one primary chapter quiz still lacks generated questions.
No resources, questions, slots, grades or enrolments were written.

### Shared-bank reference review

Use the [question-bank CLI](../../docs/moodle-qbank-cli.md#shared-bank-discovery-and-reference-inventory)
to confirm the central `qbank` module and save its read-only inventory. This
supports global/site-home and course-hosted shared banks, not quiz-private banks.
Bank IDs belong to the runtime environment, not the portable course template.

```bash
# MOODLE_TOKEN is the native course-read token.
# MOODLE_QBANK_TOKEN is the separate read-only qbank token; never pass tokens as arguments.
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py plan-template \
  --template ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --source-root ../competitive-exams-chapters \
  --artifact-root ../competitive-exams-chapters-moodle \
  --exemplar-source-root ../question-papers-vault/ncert-exemplar-question-bank \
  --exemplar-artifact-root ../question-papers-vault-moodle/ncert-exemplar-question-bank \
  --shared-bank-inventory /private/new-bank-inventory.json \
  --course-id 3 --output /private/new-shared-bank-plan.json
```

The bank read service must contain the `local_bosonanceqbank_get_bank`
function after an approved 1.3.1-or-newer upgrade (current source: 1.3.7).
It needs no uploads, previews or
write-feature flags. Planning rechecks the exact site/module/instance/context
identity through that read endpoint without needing site-home contents.
Missing permissions, stale identities and API errors fail explicitly.
`inspect-template` can use the same inventory offline without credentials;
offline results do not establish freshness. JSON output files are created
privately (mode `0600` on POSIX) and never overwritten.

Each verified question XML gains a `shared_bank_plan`, using its actual
category paths and names/types:

- `review-existing`: unique ready candidates, with entry/question/category IDs
  and explicit versions. This is not content/grade/provenance verification.
- `needs-import`: no matching entries in the selected shared bank.
- `review-partial-import`: mixed missing/existing entries; do not blindly
  reimport the entire XML and create duplicates.
- `blocked`: ambiguity, non-ready/type-conflicting entries, duplicate/malformed
  XML identities, or unverified source/XML/checkpoint dependencies.

Plan hashes include the bank snapshot and proposed references. Population
remains `not-planned`: confirmed shared-bank import audits, question content/
grade checks, use permissions, managed quiz identities and server slot/attempt
guards are required. No names are used for automatic bank-entry adoption.
The previous fixed quiz-local pilot remains unchanged and disabled.

The real local shared bank is on course 1, module 1, context 16. Before the
Exemplar import below, its two categories contained zero question entries;
the earlier 30-question pilot remains in its separate quiz-private context.
Read-only Class 11 planning
identified 404 available XML files needing shared-bank import, including
43 Exemplar XMLs / 740 questions. The new metadata endpoint was exercised
directly against Moodle, including return-schema, non-admin/quiz-private
rejection and unchanged question/course table counts. Existing REST read
functions supplied the inventory. The subsequent localhost window deployed
and registered the new read endpoint and verified the full CLI route over REST.

### Verified Class 11 English Exemplar previews

The existing global bank (module 1/context 16) was selected explicitly.
All 43 XML files passed native import preview with matching source checksums
and counts: 740 questions, zero warnings, no duplicate overrides.
The temporary preview-only service had no import/apply function and is disabled
again. Its import endpoint was denied before dispatch. The new persistent
read-only service has uploads disabled and a short-lived bank-constrained token.

No questions, categories, marks, quizzes, slots, references or tags were
created/changed; table fingerprints matched before/after. Three old global
import audits were retained and no new audit was created. Preview calls did
stage owned draft files and expiring preview-token records, as documented.

This is XML validation, not quiz population or syllabus/answer-quality approval.
Fresh per-file previews, reviewed warnings, a restore-tested global-state backup
and exclusivity are still required for an import window. Do not apply the 43
saved previews in sequence: each bank-changing import invalidates later
snapshots. The primary question files and other language/class variants are
not imported or previewed by this window.

### Verified Class 11 English Exemplar shared-bank imports

The subsequent approved local window imported those 43 XMLs with fresh,
sequential previews: 740 distinct ready version-1 questions, zero warnings
or duplicate overrides, and audited source hashes/counts (import IDs 8-50).
Every question's name, native type, original grade and category was verified.
A private full database/code/moodledata/source-XML backup was restore-tested
in an isolated clone: byte-identical complete SQL and all 163 unique stored
files passed integrity checks. Cron and other services were gated for the
window; original settings are restored and the new import service/token
are disabled/expired.

The new inventory and read-only plan resolve all 43 Exemplar files to 740
unique entry/question/version candidates. No quiz slots, grades or references
were changed; the quiz-private pilot and all other pre-existing rows survive
unchanged. Other class/language variants and primary question XMLs were not
imported. Shared-bank-to-quiz population still requires guarded server support,
question-use permission and audit/content verification; template apply remains
unsupported. Site-home storage does not itself certify suitability for CUET
or grant teachers in other courses permission to use the bank.

## Guarded shared-bank quiz pilot

Plugin 0.4.0 adds a separate administrator-only localhost endpoint for one
explicitly managed hidden pilot quiz. It never imports or copies questions,
creates quiz shells, or applies the portable template. The original quiz-private
pilot remains unchanged. Source-bank view/use permissions and audited source
hash/category/version are validated before using the existing entries.

```bash
# Token for a separate restricted service containing shared_bank_quiz only.
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py shared-bank-quiz \
  --quiz-cmid MANAGED_QUIZ_MODULE_ID \
  --import-report /private/verified-shared-bank-import-report.json \
  --chapter-id neet-ug:ncert:class11:physics:keph103 \
  --output /private/new-shared-quiz-preview.json
```

The target course must have idnumber `bosonance:automation:shared-bank-pilot`;
the hidden deferred-feedback quiz must have the documented managed idnumber
and name from the [plugin contract](https://github.com/tuhinkhanrah/bosonance-moodle-plugins/blob/main/local/bosonancecoursemanager/README.md#shared-bank-quiz-pilot-contract-040).
An exact verified chapter import is required, including question/entry IDs.
Report/site mismatches, non-ready or non-original versions, source-hash
mismatches, enrolled/attempted courses, partial/drifted slots and unsafe targets
fail rather than adopting or repairing content.

After reviewing the preview under a restore-tested current full-state backup
and exclusive local write window, enable only `enablesharedquiz=1`, then add
`--apply --expected-plan REVIEWED_PLANHASH --backup-confirmed --exclusive` and
use a new output path. Outputs are exclusive-create mode `0600`; existing paths
prevent any request. There are no automatic retries. An empty/error output after
an apply failure is not rollback evidence: inspect native slots first.

The server binds current definitions/answers/tags, source file metadata,
bank/audit identity and quiz/slot state into its hash. Native references pin
version 1, using source default marks without rescaling. A fresh exact repeat
keeps the same slots; the CLI checks returned quiz/question/entry/version IDs.
Disable the separate service and write flag in all success/error cases.

Verified locally with a separate hidden course **4**, quiz module **13**
(quiz ID 3/context 30), and source audit **10** in shared-bank context **16**:
18 questions, 18 version-1 references, original 4-mark slots and total 72.
Native correct-response grading matches the maximum within Moodle rounding
tolerance without saving attempts. Fresh repeat/apply retained identical slots;
no new questions/imports or changes to pre-existing rows occurred.
The new write flag/service are disabled and the short-lived token expired;
original operational gates were restored. Current full-state restore proof
preceded the live window. This initial slice was a one-quiz pilot, not all-43-chapter population
or template apply; production and staging remain untouched.

## Guarded shared-bank chapter rollout

Plugin **0.5.0 / 2026112604** adds `shared-bank-chapter`. It accepts only the
reviewed Class 11 NEET `ncert` English Exemplar proposal and an exact verified
chapter import. This is a limited Exemplar rollout, not general template apply.
It creates hidden subject sections, real chapter subsections and empty named
quiz shells in the shared pilot course; it does not upload tutorials or XML.

Use a separate restricted administrator service containing only
`shared_bank_chapter` and `shared_bank_quiz`, without uploads/downloads.
Establish suspended cron, administrator-only maintenance and no other writers,
and independently restore-test a current full SQL/code/moodledata backup.
Load that service's token privately before running:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py shared-bank-chapter \
  --course-id 4 \
  --template ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --import-report /private/verified-shared-bank-import-report.json \
  --chapter-id neet-ug:ncert:class11:physics:keph103 \
  --output /private/new-chapter-preview.json
```

Review the exact title, resolved/absent parent/module IDs and fresh `planhash`.
Enable `enablesharedchapters=1` only for the reviewed apply, repeating the
command with `--apply --expected-plan REVIEWED_PLANHASH --backup-confirmed
--exclusive` and a new output path. The result provides resolved `quizcmid`
and `quizname`; use both exactly for a **new** population preview:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py shared-bank-quiz \
  --quiz-cmid QUIZCMID_FROM_CHAPTER_RESULT \
  --quiz-name 'EXACT_QUIZNAME_FROM_CHAPTER_RESULT' \
  --import-report /private/verified-shared-bank-import-report.json \
  --chapter-id neet-ug:ncert:class11:physics:keph103 \
  --output /private/new-chapter-quiz-preview.json
```

Review the audited question/version/mark IDs, enable `enablesharedquiz=1`, and
apply with that population preview's hash and the same confirmation flags,
using another new output. Never reuse a pre-provisioning population snapshot.
Repeat sequentially for each reviewed chapter. Fresh provisioning/population
repeats must keep IDs/slots; partial or drifted content is not repaired.
Matching unmanaged children in the intended parent are refused, while equal
chapter titles in different subjects remain distinct. The existing generic
managed quiz may be organized once without changing its slot/module IDs.

Always disable **both** flags/service, expire its token, and restore original
service flags, cron and maintenance, including on failure. Inspect committed
native state before any deliberate resumption; do not automatically retry.
The original fixed pilot stays gated. Other languages/classes, tutorials,
primary quizzes, enrolments and production-course adoption remain out of scope.
Focused validation: 22 CLI tests and 31 Moodle tests (98 assertions),
including parent-scoped title collisions and unchanged original pilot behavior.

### Verified 43-chapter localhost outcome

Hidden course **4** now contains **3** managed subject sections, **43** chapter
subsections and **43** named Exemplar quizzes: Physics **14/205**,
Chemistry **10/295**, Biology **19/240** (quizzes/questions).
Their **740** unique slots reference existing bank-context **16** entries,
pinned to version **1**, with original **4** marks each (**2960** total).
Native correct-response grading passed a **1e-6 per-question** tolerance;
no enrolments or attempts were created. Fresh preview/apply repeats retained
all module/slot IDs, including original quiz module **13** and its **18** slots.

No imports/copies occurred: shared entries remain **740**, total questions
**770**, and import audits unchanged. Protected pre-existing rows, source/
template bytes and all **163** stored file contents stayed unchanged.
Full-state backups passed isolated SQL/file restoration before writes.
The title-collision guard initially stopped before Chemistry Thermodynamics;
native inspection confirmed committed state, the parent-scoped fix passed
tests, and a fresh restore-tested backup preceded deliberate continuation.
Both write flags/services are disabled, tokens expired, and original service
flags/cron/maintenance restored. This outcome covers Exemplar quizzes only;
tutorials, primary quizzes and production/staging were not modified.

## Environment policy

- Use `http://localhost` for development and write-operation testing.
- Use `https://bosonance.com` only with read-only credentials to inspect the
  manually created production course architecture. The pilot refuses nonlocal
  URLs in both the CLI/transport and the plugin.
- Do not use `https://feynmaninstitute.com` until a staging phase is approved.

## Local chapter pilot

The fixed pilot targets only a hidden `topics` course with idnumber
`bosonance:automation:pilot`, no enrolled users, and no quiz attempts. The
current local course ID is **2**; IDs must not be copied between environments.
It preserves the initial General/blank sections and creates:

- Physics subject section.
- Units and Measurements chapter as a real `subsection` activity.
- Two hidden `resource` activities containing the real English HTML/PDF tutorials.
- One hidden quiz, initially created as an ungraded empty shell. The subsequent
  question pilot has now populated it with the available source questions.

The chapter is not complete: question generation is still in progress.
Other chapters/languages, template-driven writes, general updates, adoption, and
deletion are outside this fixed pilot. HTML must
be standalone; linked dependencies are not uploaded or rewritten.

Use the separate restricted pilot service, not the inventory or question-bank
service. Its private mode-0600 profile is `~/.local-moodle-pilot-env`:

```bash
set -a
. "$HOME/.local-moodle-pilot-env"
set +a
ASSETS=../competitive-exams-chapters-moodle/neet-ug/ncert-old/class11/physics/keph1dd/keph101
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py pilot-chapter --course-id 2 \
  --html-file "$ASSETS/keph101_neet_ug_english.html" \
  --pdf-file "$ASSETS/keph101_neet_ug_english.pdf"
```

Default behavior is dry-run. Review all five objects (`create` or `keep`) and
the `planhash`. Each file must be nonempty and at most 5 MiB. Preview does not
stage files or create course content; it sends the file bytes to localhost to
compare the requested assets with the current target.

Writes are disabled by default and were disabled again after live testing.
To intentionally apply a reviewed plan, first back up the local course, exclude
UI/other writers throughout preview/apply, and enable the local pilot flag:

```bash
docker exec --user www-data moodle_app \
  php /var/www/html/admin/cli/cfg.php \
  --component=local_bosonancecoursemanager --name=enablepilot --set=1
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py pilot-chapter --course-id 2 \
  --html-file "$ASSETS/keph101_neet_ug_english.html" \
  --pdf-file "$ASSETS/keph101_neet_ug_english.pdf" \
  --apply --expected-plan REVIEWED_64_CHARACTER_PLANHASH \
  --backup-confirmed --exclusive
docker exec --user www-data moodle_app \
  php /var/www/html/admin/cli/cfg.php \
  --component=local_bosonancecoursemanager --name=enablepilot --set=0
```

Always run the final disable command, including after an error. Confirmation
flags attest to operator actions; they do not create a backup or block the UI.
The plugin lock coordinates this plugin's calls only. A stale hash or conflict
fails explicitly, without adopting, overwriting, or deleting existing content.
An apply response describes the resulting objects (`keep` with resolved IDs);
its hash identifies the reviewed pre-apply plan. Run a fresh dry-run afterwards.

### Verified locally

Real HTML/PDF files were imported with matching SHA-256 checksums. Native
`core_course_get_contents` independently confirmed the subject/chapter/resource
hierarchy. A stale-plan retry was rejected; a fresh preview and second apply
kept identical IDs without duplicates. The original announcements forum was
preserved. Production and staging were not modified.

## Partial question/quiz pilot

The existing question-bank plugin and
[question-bank CLI](../../docs/moodle-qbank-cli.md) handle XML preview/import;
the course manager does not duplicate that importer. The pilot uses the quiz's
own module question context, **22**, and its top category, **12**, on the
current local installation only. These are not course IDs or production IDs.

### Source completeness and grading

The `keph101_neet_ug_english_question_types.json` manifest reports
`status=in_progress`, target **120**, and allocated **89** questions. Only four
completed files currently exist:

| Source suffix | Questions | Stored Moodle type |
| --- | ---: | --- |
| `assertion_reason.xml` | 10 | multichoice |
| `diagram_image.xml` | 6 | multichoice |
| `match_list.xml` | 10 | multichoice |
| `sequencing.xml` | 4 | multichoice |

The planned `standard_mcq.xml`, `statement_based_2.xml`, and
`statement_based_3.xml` files are missing. Thus **30 actual questions** were
imported, not 89 or 120. The four file hashes match the manifest; all passed
the installed question-bank validator. No types were silently omitted or
converted: these source files really encode all four typologies as
`multichoice`, distinguished by their source tags/content.

Each imported question has default mark **4**. Quiz slot marks use those
imported defaults, and the maximum quiz grade equals their sum, **120**, with
no rescaling. XML answer fractions and the `0.25` penalty are preserved.
The existing deferred-feedback behavior does **not** reinterpret that penalty
as negative marking for wrong MCQ answers; the supplied wrong-answer fractions
are zero. No new exam grading policy is inferred.

### Import and population

A fresh local course backup was successfully restored to hidden course **3**
(`BOSONANCE-PILOT-RESTORE-CHECK`) before importing into course **2**. It has a
distinct restore-check idnumber and does not replace the live pilot.
This tests course-content recovery, not a full database/global-tag rollback.

The separate restricted service `bosonance_local_pilot_qbank` has only the
existing list/details/export/XML-preview/import functions, uploads enabled,
and no move/delete/status/category-write functions. Its mode-0600 token profile
is `~/.local-moodle-pilot-qbank-env`. **The entire service is now disabled.**
Intentionally enable it only for a new localhost import window, then disable
it again through Site administration > Server > Web services > External services.
The original inventory and question-bank services/profiles remain unchanged.

For a new environment, use the existing qbank CLI's `preview-xml` and
`import-xml` workflow with an explicit module context/category, private preview
output, reviewed warnings, `--confirm --backup-confirmed --exclusive`, and
restore-tested backup. Preview stages a draft file and records a preview token:
it is not a zero-write operation. Source files are imported unchanged.
Do not pass `--allow-duplicate` to replay the pilot.

The four confirmed imports already exist locally with audit IDs **4, 5, 6, 7**.
Reuse them rather than reimporting. Populate/inspect their deterministic slots
using the course pilot profile (not the disabled import profile):

```bash
set -a
. "$HOME/.local-moodle-pilot-env"
set +a
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py pilot-quiz \
  --course-id 2 --import-ids 4 5 6 7
```

Default is a read-only quiz preview; the current result is `action=keep`,
`questioncount=30`, `totalmarks=120`. Audit IDs are not question IDs.
Population requires the same enable flag, reviewed `--expected-plan`,
`--apply --backup-confirmed --exclusive`, and final disable command documented
above. It is allowed only for an empty managed shell, or an exact no-op repeat.

The hidden quiz is named **Chapter quiz (partial pilot)**. Slots follow ascending
import-audit ID and source-file question order, one question per page. Each slot
is pinned to its imported version, never "always latest". Changed marks,
different/partial slots, newer question versions, wrong chapter/context,
duplicate-override imports, enrolments, or any attempts cause explicit errors.
Preview returns IDs/types/marks only, not question text or answers.

### Verification

- Imported/exported all 30 questions and compared types, default marks,
  penalties, question text, general feedback, answer fractions/text, and tags.
- Confirmed the existing importer rejects an exact source replay without an
  explicit duplicate override.
- Verified stale quiz plans fail; fresh preview and no-op apply keep all
  question/slot/version IDs unchanged.
- Graded an initialized, in-memory native question-engine run at **120/120**;
  no real quiz attempt was saved. The hidden pilot still has zero attempts.
- Focused validation passes: **24 Python tests; 20 Moodle tests/58 assertions**.

Next: review a versioned YAML representation of this verified hierarchy and
source mapping, making incomplete source status explicit before generation
expands to other courses.

## Guarded primary-content operations

The CLI supports reviewed individual tutorials and primary quizzes, and bounded
tutorial and primary-quiz batches, from a read-only `plan-primary-content`
report. The tutorial command binds the
local asset bytes to the operation's checksum and chapter identity:

Regenerate older `plan-primary-content` reports with this CLI before use: an
earlier version calculated their final hash incorrectly after adding the
target mapping. Invalid hashes are rejected rather than repaired.

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py primary-tutorial-resource \
  --course-id 4 --plan /private/reviewed-primary-plan.json \
  --artifact-root ../competitive-exams-chapters-moodle \
  --chapter-id neet-ug:ncert:class11:physics:keph101 --role html \
  --approve-shared-parent --output /private/new-tutorial-preview.json
```

When a fresh plan reports `update-proposed`, review the existing and desired
hashes, then repeat the tutorial command with `--apply`,
`--expected-plan <preview-planhash>`, `--backup-confirmed`, `--exclusive`, and
`--approve-update`. The command retains the exact managed resource module and
replaces only its file.

For several eligible tutorial resources, first review an explicit batch:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py primary-tutorial-batch \
  --course-id 5 --plan /private/reviewed-primary-plan.json \
  --artifact-root ../competitive-exams-chapters-moodle \
  --items neet-ug:ncert:class11:physics:keph101=html neet-ug:ncert:class11:physics:keph101=pdf \
  --output /private/new-tutorial-batch-review.json
```

The batch accepts at most 100 distinct chapter/role pairs and creates or
keeps exact managed resources only. It refuses updates, missing assets and
unresolved parents; use the individually reviewed operation for an update.
Add `--approve-shared-parent` only when explicitly reviewing reuse of shared
pilot chapters. The private review binds the site, content-plan hash,
identities and file hashes; it contains no file bytes and does not itself
contact Moodle. After review, repeat the same arguments with `--apply`,
`--review /private/new-tutorial-batch-review.json`,
`--expected-plan <batchhash>`, `--backup-confirmed`, `--exclusive`, and a
new journal output path. Each item rechecks its source and performs a fresh
server preview before creation. Apply requires a restore-tested backup,
drained cron and an exclusive writer window. An unfinished `pending` journal
entry requires inspecting Moodle, then generating and reviewing a fresh plan;
never blindly replay a partial batch.

Deletion is intentionally separate from reconciliation. Take the chapter and
resource IDs, stable idnumber, and file hash from managed inspection:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py prune-primary-tutorial-resource \
  --course-id 4 --chapter-cmid 120 --chapter-id neet-ug:ncert:class11:physics:keph101 \
  --resource-cmid 240 --idnumber bcm:tutorial:0123456789abcdef0123456789abcdef \
  --expected-sha256 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef \
  --output /private/new-tutorial-delete-preview.json
```

Review the deletion preview before repeating with `--apply`,
`--expected-plan <preview-planhash>`, `--backup-confirmed`, `--exclusive`, and
`--approve-delete`.

For a primary quiz, provide one verified qbank import result per planned XML:

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py primary-bank-quiz \
  --course-id 4 --plan /private/reviewed-primary-plan.json \
  --artifact-root ../competitive-exams-chapters-moodle \
  --import-results /private/import-keph101-mcq.json /private/import-keph101-numerical.json \
  --bank-context-id 16 \
  --chapter-id neet-ug:ncert:class11:physics:keph101 \
  --approve-shared-parent --output /private/new-primary-quiz-preview.json
```

For a batch of up to 50 quizzes, prepare a private JSON manifest with one
entry per chapter and the exact per-file audited import result paths:

```json
{"items": [
  {"chapter_id": "neet-ug:ncert:class11:physics:keph101",
   "import_results": ["/private/import-keph101-mcq.json", "/private/import-keph101-numerical.json"]}
]}
```

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py primary-quiz-batch \
  --course-id 5 --plan /private/reviewed-primary-plan.json \
  --artifact-root ../competitive-exams-chapters-moodle \
  --manifest /private/quiz-batch-manifest.json --bank-context-id 16 \
  --approve-existing-quiz --output /private/new-quiz-batch-review.json
```

Use `--approve-existing-quiz` only after reviewing the exact existing quiz
candidates; shared pilot chapter reuse also needs `--approve-shared-parent`.
The review binds all source checksums, import audit IDs, question IDs, types,
marks, and quiz identities without making a Moodle request. To apply, repeat
the same arguments with `--apply`, `--review /private/new-quiz-batch-review.json`,
`--expected-plan <batchhash>`, `--backup-confirmed`, `--exclusive`, and a new
journal output path. Each item rechecks its source and audit, takes a fresh
server preview, and uses that preview hash. Only empty quizzes can be
populated; an exact already-populated quiz is kept, not reordered or replaced.
Failures leave a flushed journal. Inspect any unfinished `pending` entry,
then generate and review a fresh content plan before retrying.

These are dry-run by default. Remote writes require the exact hostname in both
the course-manager plugin and CLI allowlists. Local 0.6.6 accepts only the
hidden `bosonance:automation:shared-bank-pilot` course; the 0.6.8 source
candidate also accepts supported plugin-owned course variants.
Apply requires a fresh
preview hash, `--backup-confirmed --exclusive`, a current restore-tested
full-state backup, and the disabled-by-default `enableprimarycontent` flag
enabled only for the approved window. Register write functions only in a
separate restricted service. Exact managed tutorial content is kept; changed
files are proposed as updates and require `--approve-update` on apply. Updates
preserve the resource module identity and replace only its content file.
Deletion is a separate `prune-primary-tutorial-resource` operation using the
exact module ID, stable idnumber, and reviewed file SHA-256 from managed
inspection. It requires `--approve-delete` in addition to the normal apply
gates. Ordinary reconciliation never deletes content. The quiz endpoint pins
imported shared-bank versions and preserves XML types/default marks. Stale
hashes, mismatched identities, unmanaged namesakes, and unapproved changes
fail explicitly.

### Primary chapter structure

The `primary-chapter-structure` command previews or provisions exactly one
eligible chapter from a read-only `plan-template` report. The 0.6.8 source
candidate supports plugin-owned hidden localhost course variants.
It creates/verifies the subject mapping, hidden chapter subsection and an
empty hidden quiz shell. It imports no questions or tutorials and does not
adopt native content. The server requires the exact preceding managed chapters
in the subject to match the proposal order. A missing, reordered or unmanaged
predecessor blocks provisioning instead of silently appending out of order.

Version 0.6.6 adds a case-only update for an exact managed chapter and
its empty quiz. A server preview reports `update`, the current chapter and quiz
names, and a hash covering their current state. Applying it additionally
requires `--approve-update` with the normal `--apply`, `--expected-plan`,
`--backup-confirmed` and `--exclusive` gates. A legacy quiz-only capitalization
change also requires approval. Different wording, unowned or
ambiguous names, changed state, and renaming nonempty quizzes remain conflicts. The
native plan matches by name and cannot prove ownership; review the server
preview before applying. This version is deployed locally; other sites require
the corresponding plugin upgrade before using the changed CLI signature.

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py primary-chapter-structure \
  --course-id 5 --plan /private/reviewed-native-template-plan.json \
  --template ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --artifact-root ../competitive-exams-chapters-moodle \
  --chapter-id neet-ug:ncert:class11:physics:keph101 \
  --output /private/new-primary-chapter-preview.json
```

### Ordered chapter batch (0.6.8 source)

`primary-chapter-batch` reviews up to 250 explicit chapter identities in
template order. It only creates missing managed chapter/quiz shells or keeps
exact existing ones; it never approves updates, imports questions, creates
tutorials, or adopts existing content. It requires the **0.6.8 source
candidate** with the preceding-chapter API, not the deployed 0.6.6 plugin.

The review is an offline scope bound to the exact localhost URL, native plan,
template, chapter IDs and observed native candidates. It is not a server
preview for every future item: later chapters cannot be previewed until their
predecessors exist. Review the plan and scope before approving the batch.

```bash
python3 -B scripts/course-lifecycle-manager/manage-moodle-courses.py primary-chapter-batch \
  --course-id 5 --plan /private/reviewed-native-template-plan.json \
  --template ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-class11-english.draft.yaml \
  --artifact-root ../competitive-exams-chapters-moodle \
  --chapter-ids neet-ug:ncert:class11:physics:keph101 neet-ug:ncert:class11:physics:keph102 \
  --output /private/new-chapter-batch-review.json
```

After review, use the same arguments with `--apply --review
/private/new-chapter-batch-review.json --expected-plan <batchhash>
--backup-confirmed --exclusive` and a **different**, new `--output` path.
Apply requires a fresh restore-tested backup, drained cron and an exclusive
window with no authenticated or unclassifiable sessions or other writers.
Each item revalidates source files, checks its reviewed native candidate IDs,
performs a fresh server preview, and applies only its matching preview hash.
The private JSON-lines journal is flushed before and after each item. A
`pending` entry without `completed` has an uncertain outcome: stop, inspect
Moodle and the journal, then generate and review a fresh native plan and batch
review for the remaining items. Never blindly replay a partial batch.
Placeholder chapters and chapters without any verified question XML fail
instead of being skipped; this shell operation does not import the XML.
The review path was checked against a fresh read-only plan for the first two
Physics chapters in local course 5. No batch was applied to that course.

Course-manager **0.6.4 / 2026112704** was initially deployed on localhost after a fresh
full backup was restore-checked. The source PHPUnit suite passed **3
tests/19 assertions** in an isolated database. A separate service exposes only
`local_bosonancecoursemanager_primary_chapter`, is restricted to the admin,
and has file transfers disabled. Inventory and question-bank service scopes
remain unchanged.

A fresh read-only plan and server preview for Physics `keph101` (“Units and
Measurements”) both passed; the preview action was `create`. A fresh
post-deployment backup was restored to an isolated schema before applying:
all **1,015** tables restored, the database dump round-trip matched exactly,
and all **76,438** code-file and **839** Moodledata-file checksums matched.
The first operation created Physics subject section **58**, hidden chapter
subsection module **100**, and empty hidden quiz module **101** in course 5.
The quiz has no slots or attempts; no tutorial or question content was added.

A second fresh plan selected Physics `keph102` (“Motion in a Straight Line”)
as the next eligible chapter in proposal order. The server preview was
create-only. Its fresh pre-apply backup restored all **1,015** database tables,
matched the database dump byte-for-byte, and verified **76,438** code-file and
**799** Moodledata-file checksums. The apply reused subject section **58** and
created hidden chapter subsection module **102** and empty hidden quiz module
**103**. The quiz has no slots or attempts; no tutorials, question content or
enrolments were added.

A third fresh plan selected Physics `keph103` (“Motion in a Plane”) as the
next eligible chapter in proposal order. Its server preview was create-only.
The pre-apply backup restored **1,015** tables; canonical live and restored
database dumps matched byte-for-byte with schema/header and timestamp metadata
excluded. The **76,438** code files and **600** Moodledata files matched the
live trees. The apply reused subject section **58** and created hidden chapter
subsection module **104** and empty hidden quiz module **105**. The quiz has no
slots or attempts; no tutorials, question content or enrolments were added.

A fourth fresh plan selected Physics `keph104` (“Laws of Motion”) as the next
eligible chapter in proposal order. Its server preview was create-only. The
pre-apply backup restored **1,015** tables; canonical live and restored database
dumps matched byte-for-byte with schema/header and timestamp metadata excluded.
The **76,438** code files and **611** Moodledata files matched the live trees.
The apply reused subject section **58** and created hidden chapter subsection
module **106** and empty hidden quiz module **107**. The quiz has no slots or
attempts; no tutorials, question content or enrolments were added.

All four apply windows had zero authenticated Moodle sessions and cron
stopped. Writer services 2, 4 and 14 were disabled only during the writes, then
restored to their pre-window enabled state. Each temporary primary-service
token was revoked and the write flag returned to its unset default-off state.
Cron and localhost access were restored; localhost returned HTTP 200 after the
fourth apply. No production or staging changes were made. Before each later
chapter, take a fresh restore-tested backup, generate a fresh plan and preview,
confirm zero authenticated sessions and no competing writers, then use that
preview's `result.planhash` with `--backup-confirmed --exclusive`. Enable the
write flag only for the short localhost apply window and remove it immediately
afterward.

The deployed 0.6.6 primary tutorial/quiz endpoints remain bound to the earlier
hidden shared-bank pilot. The 0.6.11 course-manager and 1.3.7 qbank candidates
are now deployed locally; the NEET Class 12 English course status is recorded
below.
The `kech103` full-credit fractions have been corrected
and their checksums refreshed; native preview, import audits and explicit
grade review are still required before use.

Focused validation: **38 course CLI tests**, **25 template-planner tests**,
**29 qbank CLI tests**, and **41 Moodle course-manager PHPUnit tests/159
assertions**.

## NEET-UG Class 12 English local deployment

On 2026-11-28, the reviewed `ncert` English Class 12 course was created in
local Moodle as course **6** (`NEET-C12-EN-LOCAL`,
`neet-ug:ncert:class12:english`). It remains hidden; its current short name is
`neet-ug-ncert-class-12-english`. Deployment imported 380
audited XML files into the question bank and created 38 chapter subsections,
76 tutorial resources, 76 chapter/Exemplar quizzes and 18 assessment quizzes
(17 previous-year papers and one full mock), containing 8,545 questions.
All 94 quizzes have unlimited attempts, a 60-second limit per question and a
60-second submission grace period. No users are enrolled and no attempts exist.

The course was deployed only to localhost after a restore-tested backup and an
exclusive maintenance window. Moodle sessions were terminated; cron and the
four existing integration services were paused during writes and restored.
The existing web-service registry was unchanged, and localhost returned HTTP
200 after deployment. No production or staging changes were made.

The course layout was then reorganized from the reviewed XML filenames, with
question-pattern names and ordering checked against the `question-types.yaml`
catalog from the `academic-content-pipeline` repository.
Each chapter now places its HTML and PDF tutorials first, followed by one
subsection and quiz per available filename-defined pattern in catalog order,
and an NCERT Exemplar subsection last. The former 38 mixed chapter quizzes are
now 324 pattern-specific quizzes; the 38 Exemplar quizzes remain separate.
Previous-year papers are grouped under **Previous Year Papers**. The full mock
is under **Full Length Mock Tests > Mock Test 1**. The resulting course has 403
subsections, 380 quizzes and the same 8,545 unique question slots, with source
marks preserved.

This reorganization followed a fresh backup whose database restore, code and
Moodledata archives were verified. During the localhost-only write window,
nginx/web access, cron and writer services 2, 4, 14 and 15 were stopped or
disabled; all were restored afterward. The course remains hidden with no
enrolments or attempts, and localhost returned HTTP 200 after the change.

Source grading was preserved. The selected chapter, previous-year and mock XMLs
do not encode the requested -1 wrong-answer penalty, so the course must not be
presented as applying that rule. Exemplar grading has not been independently
validated. Nine unmapped Exemplar sources were excluded; optional-section rules
are absent from four 200-question historical papers, and formula/diagram
rendering has not been visually inspected.
