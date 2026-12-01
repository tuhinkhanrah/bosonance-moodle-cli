# Boost Union settings CLI

The standard-library Python client
[`manage-moodle-boost-union.py`](../scripts/boost-union/manage-moodle-boost-union.py)
supports catalog discovery, settings and resource inventories, reviewed
settings/resource changes, and settings backups. It also uploads files through
Moodle's standard draft-upload endpoint. Requires Python 3.10+; no extra
Python dependencies.

The CLI uses the plugin-neutral
[`shared/moodle-transport.py`](../scripts/shared/moodle-transport.py) directly,
not the qbank adapter. Keep the `scripts/` directory layout when copying it:
the shared transport and course-manager write-policy helper are sibling
dependencies. Plugin prefixes and write policy remain in the CLI adapters.

## Coverage and prerequisites

Install the current `local_bosonanceboostunion` with export and resource services and its required Boost Union theme version
on the intended Moodle site. The initial plugin targets Moodle 5.3 and Boost
Union v5.3-r3. Test upgrades on staging.

- Look, Feel, Content, Functionality, Accessibility and snippet configuration:
  discover native settings, inspect choices/types, preview and apply patches.
- Settings overview and native managers: `pages` returns administration links.
- Resource inventories and supported operations are discovered using `resources`.
- File settings accept private draft IDs. Uploading files does not assign
  them to a theme setting until a separate reviewed patch is applied.

Create a restricted Moodle external service with:

```text
local_bosonanceboostunion_get_catalog
local_bosonanceboostunion_configure
local_bosonanceboostunion_export_settings
local_bosonanceboostunion_get_resources
local_bosonanceboostunion_manage_resource
```

Authorise a dedicated **site administrator** with the plugin's required
capabilities. Enable **Can upload files** on that service to use `upload`.
Enable REST and web services in Moodle. Manager writes must separately be
enabled in the plugin controls; they default to disabled. Do not expose
administrator tokens to students or frontend code.

Configure credentials without putting the token in command-line arguments,
URLs, source files or committed configuration:

```bash
export MOODLE_URL=https://moodle.example
read -rs -p "Moodle token: " MOODLE_TOKEN; printf '\n'
export MOODLE_TOKEN
```

For remote writes (including draft uploads), explicitly allow the exact
hostname:

```bash
export MOODLE_WRITE_HOSTS=moodle.example
```

Remote writes require HTTPS on port 443. HTTP is accepted only for loopback
development sites; loopback writes do not need the hostname allowlist.
Redirects are refused and TLS certificate verification remains enabled.
`--url` and `--timeout` are global options, placed **before** the command.

## Read operations

Run commands from this repository's root:

```bash
python3 -B scripts/boost-union/manage-moodle-boost-union.py list
python3 -B scripts/boost-union/manage-moodle-boost-union.py pages
python3 -B scripts/boost-union/manage-moodle-boost-union.py show theme_boost_union/scss

python3 -B scripts/boost-union/manage-moodle-boost-union.py list \
  --section theme_boost_union_look --search scss

python3 -B scripts/boost-union/manage-moodle-boost-union.py catalog \
  --page-size 100 --output boost-union-catalog.json
```

`list` prints names, input shapes, writable/native-only status and labels,
without dumping current values. `catalog`, `show` and `pages` print JSON.
All read commands accept `--output` for JSON files. Catalog/list also accept
`--search` and an exact `--section` name obtained from `pages`.

All settings pages are fetched automatically, with duplicate, incomplete
pagination and metadata-drift checks. `total` is the server's full settings
count; `matched` is the filtered result count. The catalog includes native
descriptions, defaults, choices, current values, URLs and course-override
flags. Descriptions can contain HTML and request-specific links.

Output files are created exclusively with private permissions (`0600` on
POSIX), never overwritten. Catalog/review/result files may contain sensitive
site settings: keep them outside version control.

## Preview, review, apply and verify

Create a UTF-8 JSON patch using exact names and value shapes from the catalog:

```json
{
  "settings": [
    {"name": "theme_boost_union/scss", "value": "body { color: #222; }"},
    {"name": "theme_boost_union/scsspre", "value": "$primary: #245c98;"}
  ]
}
```

```bash
python3 -B scripts/boost-union/manage-moodle-boost-union.py preview \
  --file boost-union-patch.json --output boost-union-review.json

# Read the review's payload and preview.changes before proceeding.
python3 -B scripts/boost-union/manage-moodle-boost-union.py apply \
  --review boost-union-review.json --backup-confirmed \
  --output boost-union-applied.json
```

`preview` does not write settings. `apply` is an explicit write command and
requires confirmation of an independent current database and moodledata
backup. It submits the payload and hash from the saved review, **not** a
silently refreshed preview, then reads settings back and checks the native
saved values and requested flags. Successful output contains `verified: true`.

The review is URL- and payload-bound locally; the server additionally binds
it to the administrator, current theme configuration and file contents.
Stale previews fail. Review again into a **new** file if relevant state has
changed. Do not edit a saved review to substitute a different patch.

Patch constraints are inherited from the plugin: 1-1000 unique theme settings,
maximum 1 MiB, no unknown fields, no core/third-party settings, no forced
settings. Use:

| Catalog `input` | Patch `value` |
| --- | --- |
| `scalar` | String or integer; selects must use exact choice keys |
| `choice-list` | Array of multiselect choice keys; `[]` clears |
| `choice-map` | Object mapping multicheckbox keys to `0`/`1`; omitted choices are unchecked |
| `timestamp` | Non-negative integer Unix timestamp; `0` clears |
| `draft-item-id` | Positive integer draft ID owned by the token user |
| `native-editor` | Not API writable |

Checkbox controls use native string/integer values, **not** JSON booleans.
For selects with course-override support, add `"courseoverride": true` or
`false` to that setting change. Omission preserves its existing flag.
Each change may specify `"action":"set"` (the default), `"action":"reset"`
or `"action":"clear"`. Reset restores the native default and default course
override; clear removes stored files only. Reset and clear have no `value` and
cannot specify `courseoverride`. The same generic patch path handles all supported types; there are no
exam/course-specific settings assumptions.

## Upload and assign files

```bash
# Default: inspect files locally; no upload.
python3 -B scripts/boost-union/manage-moodle-boost-union.py upload --file logo.png

# Explicitly upload to the administrator's private draft area.
python3 -B scripts/boost-union/manage-moodle-boost-union.py upload \
  --file logo.png --apply --output logo-draft.json

# Multiple files share one newly created draft area, for supported controls.
python3 -B scripts/boost-union/manage-moodle-boost-union.py upload \
  --file first.scss --file second.scss --apply --output snippets-draft.json
```

Use the returned `draftitemid` as the value in a new patch, for example:

```json
{"settings":[{"name":"theme_boost_union/logo","value":123456789}]}
```

Replace the example ID with the actual returned ID, then preview and apply
normally. Draft IDs are not saved file IDs or portable identifiers: use the
same administrator and site. Native file constraints apply. Multiple-file
uploads are sequential, not atomic; failed uploads can leave private drafts.
Moodle cleans stale drafts. This CLI does not delete drafts or construct
empty draft areas.

## Reset and clear files

These commands produce ordinary saved settings reviews; neither applies:

```bash
python3 -B scripts/boost-union/manage-moodle-boost-union.py reset \
  --name theme_boost_union/scss --output reset-review.json
python3 -B scripts/boost-union/manage-moodle-boost-union.py clear-file \
  --name theme_boost_union/logo --output clear-review.json
python3 -B scripts/boost-union/manage-moodle-boost-union.py apply \
  --review clear-review.json --backup-confirmed
```

Repeat `--name` to combine settings into one atomic batch. File reset and
clear result in an empty stored-file area.

## Settings backup and restore

```bash
# Omit --name to export all API-writable settings, or repeat it for a selection.
python3 -B scripts/boost-union/manage-moodle-boost-union.py backup \
  --name theme_boost_union/logo --name theme_boost_union/scss --output settings-backup.json
python3 -B scripts/boost-union/manage-moodle-boost-union.py restore-preview \
  --file settings-backup.json --output restore-review.json
# Inspect the complete review, then explicitly apply it:
python3 -B scripts/boost-union/manage-moodle-boost-union.py apply \
  --review restore-review.json --backup-confirmed
```

Backup files contain sensitive settings and base64-encoded native files. They
are private `0600` JSON, never overwritten. The export covers **settings and
their complete stored file areas only**, including uploaded snippet files:
it does not back up menus, flavours, individual snippet enabled/order records,
recommendations, course assignments, the Moodle database or all
moodledata. An independent database and moodledata backup remains mandatory.
Native-only/read-only settings are listed in `excluded`. A forced course
override is also excluded while the writable setting value remains backed up.
The backend limits
each file to 8 MiB and the snapshot to 32 MiB of file contents; select smaller
groups if needed. No draft copies are created by export.

Restore requires an exact theme version match and validates the whole
document, names, writable types, file names, root-only paths, sizes and
SHA256 before uploading. Backups can contain subdirectories, but restore
rejects them instead of silently flattening paths. It creates private drafts owned by the token user,
then previews one atomic settings batch. Empty file areas become clear actions.
Use the **same administrator and site** for preview and apply, before drafts
expire. Preview may create drafts but never changes theme configuration.
Partial failures or review-file creation errors report known draft IDs to
inspect; interrupted uploads may also have an unknown orphan draft. Applying a
review never generates a fresh preview.

## Resources

```bash
python3 -B scripts/boost-union/manage-moodle-boost-union.py resources menus
python3 -B scripts/boost-union/manage-moodle-boost-union.py resources menuitems --page-size 200
python3 -B scripts/boost-union/manage-moodle-boost-union.py resources flavours
python3 -B scripts/boost-union/manage-moodle-boost-union.py resources snippets
python3 -B scripts/boost-union/manage-moodle-boost-union.py resources recommendations
```

Each paginated inventory includes the server's `schema` with operations and
native fields. Use that schema and the native UI to construct a patch; fields
and optional flags are validated by the server, not guessed by the CLI.
For example, after checking the available native menu location values:

```json
{"resource":"menus","action":"create","id":0,"fields":{"title":"Example","location":[1]}}
```

```bash
python3 -B scripts/boost-union/manage-moodle-boost-union.py resource-preview \
  --file menu-patch.json --output menu-review.json
python3 -B scripts/boost-union/manage-moodle-boost-union.py resource-apply \
  --review menu-review.json --backup-confirmed --output menu-result.json
```

Resource reviews have a separate document type. The server verifies the
saved plan hash and the CLI checks identity and inventory after apply where
possible. `after` is a planned native projection; `saved` is the actual
committed record (or null for deletion). Recommendation `autofix` is a potentially consequential native
operation: inspect the recommendation first and explicitly set `"confirm":true`
in that single resource patch; the normal backup-confirmed apply is also
required. Never assume a settings backup covers resource records or autofix
side effects.

## Slider

```bash
python3 -B scripts/boost-union/manage-moodle-boost-union.py slider-list
python3 -B scripts/boost-union/manage-moodle-boost-union.py slider-set 1 \
  --caption "Welcome" --content-file slide.html --image-draft 123456789 \
  --alt "Campus" --link https://example.org --enabled yes --order 1 --interval 5000 \
  --output slider-review.json
python3 -B scripts/boost-union/manage-moodle-boost-union.py apply \
  --review slider-review.json --backup-confirmed
python3 -B scripts/boost-union/manage-moodle-boost-union.py slider-disable 1 \
  --output disable-review.json
```

Indices are 1–6. All slider-set options are optional but at least one is
required. HTML content is read as UTF-8. Upload an image first using `upload`
and substitute its actual draft ID. Enabling a slide without an existing or
new image is rejected: Boost Union hides slides without images. These
commands produce normal settings reviews; `slider-disable` also requires a
separate `apply`.

## Failure handling

- Preview is not an SCSS compilation or visual certification. Native
  write-time validation still runs on apply, including colour syntax.
- Database write failures roll back the batch. Post-write callback failures
  happen after commit and explicitly report that settings were saved.
- Network failures during apply may leave its outcome unknown. Inspect
  Moodle before retrying; the CLI does not retry writes automatically.
- Read-back or result-file errors after apply do **not** undo saved settings.
- Avoid concurrent native edits; native editors do not honour the manager's
  lock. Keep independent backups. Moodle's normal config history may store
  values even though the plugin audit event stores setting names only.

## Tests and local validation

The normal test runner includes the focused CLI/transport tests:

```bash
python3 -B tests/test-manage-moodle-boost-union.py
```

For real REST checks, prepare a **fresh, disposable local Moodle site** with
its own database prefix and data/cache directories. Install the theme from
the sibling `moodle-theme_boost_union` checkout into that site's
`public/theme/boost_union`, and the sibling plugin into
`public/local/bosonanceboostunion`, then complete the native Moodle upgrade
on that isolated site. Configure its restricted service as above.
Do not install test plugins, enable writes or run smoke tests on a valued
shared/production site.

```bash
export MOODLE_URL=http://127.0.0.1:8098
# Set MOODLE_TOKEN privately for the disposable site's administrator.
python3 -B scripts/boost-union/test-moodle-boost-union-api.py \
  --allow-local-test-writes
```

The smoke test exercises the CLI over real HTTP: paginated
catalog, filtered list, show, manager links, preview, apply/read-back,
course-override and multiple-choice shapes, stale and invalid-input
rejections, native colour normalisation/validation, single/multiple binary
draft uploads, native logo assignment, backup/restore, clear/reset, slider
reviews, resource inventories, menu/item creation, ordering and reparenting,
Flavour image creation/clearing, snippet lifecycle/ordering and recommendation
mute/unmute. Moodle PHPUnit separately verifies guarded native autofixes.
It restores the tested original non-file patch settings on success. A test logo,
slider changes and private drafts remain, and failures can leave intermediate state: discard the entire
isolated test site afterwards. It refuses non-loopback hosts and an existing
logo; the confirmation flag is mandatory.

Run the updated smoke test only after installing the matching backend version.

The 0.2.0 validation passed 114 Python CLI/shared-transport tests, 35 Moodle
tests (209 assertions), and 86 real CLI checks on a disposable Moodle 5.3.1
installation using the local Boost Union checkout. A separate complete
586-setting/two-file backup and reviewed restore passed native writes and
read-back verification. The shared running Moodle installation was not modified.
