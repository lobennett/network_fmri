# Dashboard records

DataLad holds the evidence; SQLite is a disposable, read-only dashboard index.

```bash
uv run --frozen network-fmri records build workflow.toml \
  --output /path/outside/study/records.sqlite
```

`processing run` refreshes the index at
`<study-parent>/.network-fmri-cache/<study-name>/records.sqlite` on each poll and
at review boundaries. An unsuccessful rebuild preserves the last good index and
its timestamp. The dashboard marks snapshots older than 15 minutes as stale.

| Records | Contents |
|---|---|
| Entities and findings | BIDS IDs, MRIQC metrics, behavioral timing evidence |
| Decisions | Separate preprocessing, analysis exclusion, and surface review scopes |
| Stage attempts | Milestones, current jobs, and saved job observations |
| Artifact versions | Dataset ID, relative path, and content hash |
| Lineage | Recorded input/output links and processing details |

The index stores current campaign paths, commits, and job attempts separately from
history. The completion checklist binds fMRIPrep reports and length/TR checks to
that campaign; an older successful job cannot satisfy a new run.

The controller saves observed scheduler transitions under
`code/network_fmri/processing-history/` using DataLad. Rebuilding SQLite preserves
this history. Transitions before observation began remain unknown.

Flywheel audits use the newest capture time across the raw and study datasets.
Selections recorded during conversion take precedence over later inventory audits.

Current file lineage covers conversion, defacing, trimming, and events when their
producer receipts exist. Trimming stores before/after image hashes in the sidecar's
`NetworkFMRITrim` object as part of the existing recoverable file publication.
Unavailable annex objects remain identifiable without downloading them. Historical
files without receipts have unrecorded ancestry; filename similarity creates no link.
Missing images retain SHA256 or MD5 identities from their annex keys so the dashboard
can verify downloads. New conversion, trimming, and event receipts record software
versions; older receipts are not assigned today's versions retroactively.

Publication matches restored MD5 annex files to existing SHA256 receipts only after
verifying both hashes. The index retains the checksum alias and commit; anatomical
previews still require the matching defacing receipt.

The separate `network_dashboard` project serves this index locally. It keeps
analysis exclusions independent of preprocessing and surface approval, and shows
whether the source snapshot is stale. Study content and indexes belong outside
GitHub and public hosting.

Publication verifies fMRIPrep archives and records member paths, sizes and CRCs for
the analysis manifests. Archived inputs require extraction; a pending inventory
does not mean the data are missing. The dashboard separates preprocessing,
task-model and timeseries exclusions and previews the recorded behavior and events.

## Other fMRIPrep derivatives

The campaign stages review only the configured campaign. To show another fMRIPrep
derivative, such as a rerun cloned from the campaign or a plain BIDS discovery run,
build its review companions with:

```bash
uv run --frozen network-fmri processing review-derivative workflow.toml \
  --source fMRIPrep-<name> --surface-evidence FreeSurfer-8.2.0+<campaign>+review \
  [--subject s03 ...]
```

The source must be a folder in the study's `derivatives/`, in per-subject ZIP layout
(`sub-<id>_*.zip`) or plain BIDS layout (`sub-<id>/` with top-level HTML reports).
The command never reads the campaign plan, never registers the source, and never
writes into it. It runs the campaign's output checks and pinned fmriprepviz, then
creates `derivatives/fMRIPrep-<name>+review` and
`derivatives/fmriprepviz-0.1.0-<name>` as new DataLad datasets registered in the
study. It refuses existing folders. If the checks find issues, it saves the
`+review` dataset, skips rendering and exits with code 2.

Both receipts (`code/network_fmri/fmriprep-evidence.json` and
`registration-qc.json`) record `review_kind: "named-derivative"`,
`active_campaign: false`, `source_project`, `source_layout`, `source_key`,
`source_dataset_id`, `source_commit` and `source_raw_commit` (null without `.git`),
software versions, and `source_manifest`. The manifest,
`code/network_fmri/source-manifest.json` in the `+review` dataset, lists the
SHA256 and size of every source file the review read. A source with a
`sourcedata/raw` pin must match the study's raw commit. A
`sourcedata/FreeSurfer-8.2.0` pin must match the reviewed reconstruction;
without one, the receipt records `reconstruction.verified: false`.

### Telling derivatives apart in the index

`metadata.fmriprep_derivatives` is a JSON array with one object per fMRIPrep
source, sorted by `source_project`:

| Field | Meaning |
|---|---|
| `source_project` | Study-relative source path, e.g. `derivatives/fMRIPrep-…-v3` |
| `review_kind` | `campaign` (campaign stages) or `named-derivative` |
| `active` | `true` only when `source_project` equals `active_projects.fmriprep.path` |
| `dataset_key` | Key of the source's files in `artifact_versions.dataset_id`; null if not indexed |
| `source_key` | Key the named review recorded; null for campaign reviews |
| `source_layout` | `zip` or `bids` |
| `source_dataset_id` | DataLad id, or null for a plain folder |
| `source_commits` | Source commits named by its companions; empty without Git |
| `source_manifest_sha256` | Checksum of the review's source manifest (named reviews) |
| `reviews`, `registrations` | `[{path, status}]` for each `+review` and `fmriprepviz-` companion |

To show one derivative, take its entry and keep findings whose `evidence_path`
starts with one of its `reviews[].path` or `registrations[].path` followed by `/`.
Do not filter by finding type alone: every derivative writes
`fmriprep-output-check` and `registration-output` findings for the same subject
entity. A campaign entry may list two companion paths when a compatibility
symlink points at the same dataset.

Findings from named reviews also carry `source_project`, `source_key`,
`source_layout`, `active_campaign: false` and `source_manifest_sha256` in
`evidence_json`. Campaign findings are unchanged. Named renders add no
`fmriprepviz` stage attempts, so campaign attempt numbers and history stay fixed.

Dataset roots are `artifacts` rows with `kind = 'dataset:<key>'` and a
study-relative `path`. A registered dataset's key is its DataLad id. A clone keeps
its original's id, so when registered derivatives at different real paths share
an id, the first path in sort order keeps the bare id and each other is keyed
`<id>@<path>`. An unregistered named source is always keyed `<id>@<path>`, or
`unversioned@<path>` without Git. Its files are inventoried from Git, or from the
review's manifest. The six archives that v3 shares with v2 therefore get distinct
artifact ids, and every v2 id is unchanged. Publication records archive members
in `archived_inputs` for ZIP sources only; plain BIDS files are already listed
individually.

## Rebuilding the shared index

`network-fmri records publish workflow.toml --index <shared records.sqlite> --group
<group>` rebuilds the index from the working study and audits it against the
configured Oak copy. It copies and pushes nothing. It refuses unless the Oak study
is at the working study's commit, has no tracked edits, and holds every registered
derivative and the raw dataset at their registered commits; untracked Oak folders
are allowed. `publish --index` uses the same rebuild after copying datasets.

Both record the provenance keys of the 2026-10-15 index:

| Key | Source |
|---|---|
| `source_index_sha256`, `source_index_built_at` | The unaudited build, before the Oak audit |
| `publication_manifest_sha256` | SHA256 of `code/network_fmri/publication/file-locations.json` |
| `historical_sidecars_recovered`, `sidecar_recovery_base` | `fieldmap_sidecar_recovery` in `publication/availability-audit.json` |

The 1,112 recovered sidecar locations live in the committed `file-locations.json`,
so a rebuild restores them through `artifact_locations`. The installed file is
replaced atomically under the `.publication.lock` beside it.

## Known gaps

Full file lineage for fieldmap edits, global-signal reports and participant
ingestion remains incomplete. Unrecorded history is shown explicitly. Use the
[surface review procedure](surface-review.md) before approving fMRIPrep; design
matrices and model approval belong to the analysis package.
