# Course-template generator CLI

Implemented: `scripts/course-template-generator/generate-course-template.py` consumes the pipeline's
version-1 chapter index and writes deterministic, offline YAML course-content
proposals. It makes no Moodle, OCR or AI calls. When an assessment inventory
is supplied, it revalidates the selected full-paper XML files.
See the [automation plan](https://github.com/tuhinkhanrah/bosonance-moodle-site/blob/main/plan/course-management-automation.md).

For the current subject/hub/assessment/sample tree, these preserved combined
YAMLs are source inventories, not the new shell catalog. Run
`prepare-catalog-proposals.py` to project their content into role-specific
proposals with source hashes and unchanged chapter ordering. The
[catalog workflow](../../docs/course-catalog-workflow.md) covers generation,
inspection, shell provisioning and role-aware content execution.
The contract below describes the legacy intermediate YAML, not a Class 12-only
entitlement rule for current subscriptions.

## Run

Requires Python 3, PyYAML (declared in `requirements.txt` beside this README),
and a freshly generated, reviewed chapter index. Create the example index using
the [pipeline index instructions](https://github.com/tuhinkhanrah/academic-content-pipeline#shared-chapter-sources-and-offline-index)
before running the generator:

```bash
python3 -m pip install -r scripts/course-template-generator/requirements.txt
python3 scripts/course-template-generator/generate-course-template.py \
  --index ../competitive-exams-chapters-moodle/chapter-index.review.json \
  --exam neet-ug --source-set ncert-old --class-level 11 \
  --languages english --draft \
  --output ../bosonance-moodle-site/course-templates/legacy/online-test-series/neet-ug-ncert-old-class11-english.review.yaml
```

Run from the CLI repository root with sibling checkouts as shown; the output
parent must exist. `--source-set`
is mandatory: never silently merge `ncert` and `ncert-old`. Each language
combination produces a separate course, e.g. `--languages english,bengali`.
That exact variant must have been requested when building the index; another
language's files are never substituted. JEE Advanced supports English/Hindi;
WBJEE supports English/Bengali; NEET/JEE Main support either bilingual pair.

Without `--draft`, placeholders, missing subjects/tutorials/questions,
unverified/stale sources, incomplete question generation and unresolved assessments
fail explicitly. Draft mode preserves incomplete chapters and planned missing
files instead of silently omitting them. Both modes refuse existing output
files. Write a new snapshot and use `diff -u old.yaml new.yaml` for review.

## Proposal contract

The YAML has `schema_version: 1` and
`document_type: moodle-course-content-proposal`:

- `course`: semantic identity, deterministic `idnumber`, descriptive language
  name, selected source-set/class/languages, hidden `topics`-format intent, and
  an ordered `category_path` of stable `{identity, idnumber, name}` nodes.
  The production hierarchy is `Online Test Series` → exam → class; for example,
  `Online Test Series` → `🚀JEE Advanced` → `🟢Class 11`. Source-set and
  language variants for the same exam/class share this category chain. The
  proposal identities and deterministic idnumbers are not Moodle numeric IDs.
  Missing categories are created parent-first only by the guarded course-shell
  operation. Exact stable identity/name/parent matches are reused; unmanaged
  same-name categories require review and are never adopted.
- `subjects[].chapters[]`: stable catalog identities, title, readiness issues,
  source-relative path/checksum, HTML/PDF artifact-relative paths/checksums and
  deterministic resource/subsection/quiz `idnumber` values. Their list order
  follows the indexed chapter order; do not alphabetically reorder it.
- `question_files`, actual/target counts, generation status and missing planned
  filenames refer to the existing generated XML inventory. Question types and
  grades are **not** copied or overridden in YAML. The requested target is
  informational; completed, verified XML may contain a different actual count.
- `exemplar_quiz`: a separate NEET-only chapter quiz, with a stable `idnumber`,
  mapped source identities, XML/checkpoint references and actual question counts.
  It never reuses the primary chapter-quiz ID or copies/overrides XML grades.
- `assessments`: Class 12 full-length and previous-year entries contain ordered
  portable paths, identities, names, categories, SHA-256 hashes and question
  counts when a reviewed `--assessment-inventory` is supplied. Without it
  they remain unresolved. Class 11 never gets these entries. Exemplar sources
  remain in individual chapters, not in a redundant top-level summary.
- `input_index_sha256`: exact index snapshot used to build the proposal.

IDs depend on semantic identity and language, not titles or environment numeric
IDs. Source references are relative to the source repository; tutorial/question
references are relative to the generated-artifact repository.
All Moodle-facing course, category, subject, chapter/subsection and Exemplar
source display names are generated and validated in Title Case, preserving
scientific acronyms and conventional labels such as `p-block`. This changes
display labels only; it does not change identities, ordering, source content or
asset checksums, and it does not automatically rename existing Moodle data.
`ready-for-review` does not approve official syllabus coverage or validate
rendered content/question semantics.
The generator trusts the index snapshot; rebuild it to detect later disk changes.

## Moodle course structure template

[`../bosonance-moodle-site/course-templates/legacy/moodle-course-structure.yaml`](https://github.com/tuhinkhanrah/bosonance-moodle-site/blob/main/course-templates/legacy/moodle-course-structure.yaml)
defines the shared Moodle section/activity layout for NEET-UG, JEE Main,
JEE Advanced and WBJEE. It uses each exam's configured subject order and keeps
chapter order from its content proposal, places HTML and PDF resources before chapter quizzes, orders the
standard MCQ before other filename/catalog-derived question-type quizzes, and
adds the NCERT Exemplar quiz only for NEET-UG. Chapter quizzes appear directly
in the chapter subsection after the tutorials, without a separate heading.
Existing heading activities are not removed automatically by structure apply;
remove them separately through a reviewed, guarded deletion.

Full Length Mock Tests and Previous Year Papers sections are Class 12-only.
Their quiz names use the reviewed assessment inventory (`Mock Test 1`,
`2015 - Phase I`, `2024`, etc.). Previous-year names derive from the source
category's year and phase; ambiguous duplicate names are rejected. Each
language combination remains a separate course. Existing legacy templates with
`Year 1` names remain readable.

`inspect-template` and `plan-template` consume this file when both
`--structure-template` and `--mcq-types` are provided. The resulting
`desired_structure` records ordered sections, chapters, activities and
question-type quiz titles. Supply the pipeline's `question-types.yaml` to
`--mcq-types`; kebab-case catalog names correspond to underscore-normalized
filename suffixes. Older draft inventories still refer to their original files.
Pattern-quiz population with the new names requires course-manager source
0.6.20 or newer to be installed and upgraded.
Generate a Moodle-bound read-only plan with
`plan-template`, then use `manage-moodle-courses.py course-structure` to
preview/apply its hidden section, subsection, and empty activity shells:

```bash
python3 scripts/course-lifecycle-manager/manage-moodle-courses.py course-structure \
  --url "$MOODLE_URL" --plan /private/path/course-plan.json \
  --course-id 123 --output /private/path/structure-preview.json
```

Applying requires a fresh preview's `result.planhash`, `--backup-confirmed`,
and `--exclusive`. Moodle writes are disabled until the administrator enables
the course-structure setting; remote writes additionally require the exact
hostname in both the CLI and plugin allowlists. This operation creates only
the ordered structure and empty activity shells; it does not upload tutorial
files, populate quizzes, or create assessment quiz contents. Never use a
production course ID until the preview and its blockers/operations have been
reviewed. Planner behavior is checked by
`python3 tests/test-course-structure-template.py`.

For content planning, pass `--mcq-types` to `plan-primary-content` to split
chapter question XMLs into one operation per catalog type. Populate each type
with `primary-bank-quiz --quiz-kind pattern --question-type <catalog-name>` and
the exact import result for that XML. Tutorial operations can fill a matching
empty resource shell. Class 12 assessment quiz operations use the assessment
section mapping created by `course-structure`; inventory-to-section population
is still limited to the assessment kinds and sources accepted by the current
assessment inventory implementation.

## Production chapter-title import

`scripts/course-template-generator/import-production-chapter-titles.py` reads a private JSON snapshot
keyed by production course ID, with each value in the native `course
--with-contents` response format. It checks subsection links and identical
chapter names/order across the available language variants, then creates new
title-only sources directly under each exam's class/subject folders. It
refuses to overwrite existing files. It does not connect to Moodle or copy
resources, questions, course IDs or credentials into the source files.

```bash
python3 scripts/course-template-generator/import-production-chapter-titles.py \
  --snapshot /private/path/course-structures.json \
  --source-root ../competitive-exams-chapters
```

Keep the production snapshot private. After importing, build new offline index
snapshots and generate drafts with `--source-set syllabus`. Class
12+ production courses contained no chapters and are not inferred by this
import. This is a structure reference, not an approved syllabus.

## Exemplar-enabled proposals

Use `--index ../competitive-exams-chapters-moodle/chapter-index-neet-exemplar-reviewed-order.review.json`
with the same generator arguments for the older snapshots. The Class 12 English
proposal uses `chapter-index-neet-class12-lech107-20261129.review.json`, which
includes the reviewed p-block title and `leep507` association. Its primary
assets retain stale or unverified provenance issues. The six standard NEET NCERT proposal filenames in
[the Online Test Series directory](https://github.com/tuhinkhanrah/bosonance-moodle-site/blob/main/course-templates/legacy/online-test-series/) cover `ncert` Classes 11/12,
each in English, English+Bengali and English+Hindi. They include Exemplar
chapter quizzes directly, without an `exemplar` filename suffix, and preserve different
language-specific question counts and have 43/38 chapter quiz entries per
course. The Class 12 bilingual snapshots predate the p-block association;
rebuild their proposals from a refreshed index to include it.
These older snapshots still have unresolved full-paper entries. Generate a new
snapshot with a reviewed inventory to include them.

Exemplar source paths are relative to the question-bank input root; its XML and
checkpoint paths are relative to the corresponding question-bank output root.
These are distinct from chapter/tutorial roots. The lifecycle CLI requires
explicit `--exemplar-source-root` and `--exemplar-artifact-root` when inspecting
or planning these proposals. Byte/source readiness does not certify Moodle
question semantics or imply that any question has been imported.

Shared-bank IDs are selected in the runtime lifecycle plan, not stored in these
portable templates. `--shared-bank-inventory` adds central-bank import/reference
review without changing generated XML, types, grades, categories or languages.
Existing-question matches remain candidates until audit/content/permission
verification; template generation still never imports or populates quizzes.

## Current boundaries

The included [drafts](https://github.com/tuhinkhanrah/bosonance-moodle-site/blob/main/course-templates/) demonstrate real NEET content,
dummy syllabi and title-only production-derived chapters for the other three
exams. They are **not deployable**. The production-derived chapters are
placeholders, not validated syllabi; the separate language drafts share chapter
names but do not assume translated tutorials or questions exist.
Historical assets lacking provenance remain unverified without AI regeneration;
a separate reviewed legacy-adoption procedure is still needed.

The [lifecycle CLI](../course-lifecycle-manager/README.md#template-inspection-and-dry-run-planning)
now reads these proposals for local file inspection and conservative HTTPS
dry-run comparison. Read-only managed inspection also exports explicit
site/template-bound review-only target mappings without adopting content.
Writes support the fixed pilot, bounded reviewed managed-content operations,
and a [staged workflow](../course-lifecycle-manager/README.md#staged-template-workflow)
for new managed courses. It pauses for each review and is not atomic.
Inspection validates local
relative HTML references (`src`, `href`, `srcset`, inline CSS and linked CSS),
including image/style dependencies, and reports formula/diagram markers.
Missing or escaping local references block that HTML asset. External and
root-relative URLs are not fetched, and formula/diagram rendering still needs
human/deployment review. Assessment quiz provisioning remains limited to
NEET-UG Class 12 English; general category/module adoption remains limited.
Subscription bundles and Free Sample Packs
remain deferred.

Focused tests: `python3 tests/test-generate-course-template.py`.
