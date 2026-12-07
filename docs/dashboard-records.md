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
run these steps in order:

```bash
# 1. In a compute allocation, once per source.
uv run --frozen network-fmri processing review-derivative workflow.toml \
  --source fMRIPrep-<name> --surface-evidence FreeSurfer-8.2.0+<campaign>+review \
  [--subject s03 ...]
# 2. Copy the new companions to Oak, share them, and install the shared index.
uv run --frozen network-fmri publish workflow.toml --group <group> \
  --index <shared records.sqlite>
```

Step 1 reads the source read-only from the Oak study,
`<durable sibling>/derivatives/fMRIPrep-<name>`, which is also where the index
inventories and publication audits it. The source must not be registered in the
study; the campaign stages review registered derivatives. It must be in
per-subject ZIP layout (`sub-<id>_*.zip`) or plain BIDS layout (`sub-<id>/` with
top-level HTML reports). The command never reads the campaign plan, never
registers the source, and never writes into it. It requires a clean working study,
runs the campaign's output checks and pinned fmriprepviz, then creates
`derivatives/fMRIPrep-<name>+review` and `derivatives/fmriprepviz-0.1.0-<name>` as
new DataLad datasets. It saves both before moving them into the study, and then
registers both with one study commit; nothing else is added to the working study.
It refuses existing folders. If the checks find issues, it saves and registers
only the `+review` dataset, skips rendering and exits with code 2.

In step 2 the named sources remain untracked folders in the Oak study.
`publish` checks only the Oak study's tracked state after pushing, so it completes:
it applies `--group` permissions to the Oak study's tracked tree and registered
datasets, including the new companions, then installs the index. Untracked Oak
folders, such as the named sources, are never re-permissioned. To rebuild only the
index later, use `records publish` (see
[rebuilding the shared index](#rebuilding-the-shared-index)).

Both receipts (`code/network_fmri/fmriprep-evidence.json` and
`registration-qc.json`) record `review_kind: "named-derivative"`,
`active_campaign: false`, `source_project` (always `derivatives/fMRIPrep-<name>`),
`source_layout`, `source_key`,
`source_dataset_id`, `source_commit` and `source_raw_commit` (null without `.git`),
software versions, and `source_manifest`. The manifest,
`code/network_fmri/source-manifest.json` in the `+review` dataset, lists the
SHA256 and size of every source file the review read. A source with a
`sourcedata/raw` pin must match the study's raw commit. A
`sourcedata/FreeSurfer-8.2.0` pin must match the reviewed reconstruction;
the receipt then records `reconstruction.verified: true`. If the surface
receipt's `source_project` is now a compatibility symlink, its target must stay in
the study, be registered, and match the receipt's dataset id and commit; the proof
then adds `named_project` and `resolved_project`. Without that pin, it still
renders and records `reconstruction.verified: false`: the ribbon is not proven to
be the reconstruction fMRIPrep used.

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
| `reconstruction_verified` | Named reviews: `true` only if every render's ribbon is proven to be fMRIPrep's reconstruction; null without a render or for campaign reviews |
| `reviews`, `registrations` | `[{path, status}]` for each `+review` and `fmriprepviz-` companion |

To show one derivative, take its entry and keep findings whose `evidence_path`
starts with one of its `reviews[].path` or `registrations[].path` followed by `/`.
Do not filter by finding type alone: every derivative writes
`fmriprep-output-check` and `registration-output` findings for the same subject
entity. A companion folder under `derivatives/` that is a compatibility symlink to a
sibling dataset is skipped, and a receipt naming such a symlink as its source is
filed under the symlink's target, so each dataset appears once.

Findings from named reviews also carry `source_project`, `source_key`,
`source_layout`, `active_campaign: false` and `source_manifest_sha256` in
`evidence_json`; `source_project` matches the entry's, with any compatibility
symlink replaced by its target. Their `registration-output` findings add
`reconstruction_verified`; mark overlays where it is `false`, because their
ribbon may not match the source's T1w space. Campaign findings are unchanged.
Named renders add no `fmriprepviz` stage attempts, so campaign attempt numbers and
history stay fixed.

Dataset roots are `artifacts` rows with `kind = 'dataset:<key>'` and a
study-relative `path`. A registered dataset's key is its DataLad id. A named
source is never registered. It is keyed `<id>@<source_project>`, or
`unversioned@<source_project>` without Git, and its root row's `path` is
`source_project`. The index inventories it at
`<durable sibling>/<source_project>`, where publication audits it: from Git when
its HEAD is one of `source_commits`, or else from the review's manifest, where a
file counts as available only at its recorded size. If the folder is gone or is a
link, or a Git source has moved to a commit no review recorded, the entry's
`dataset_key` is null and the source has no root row. The six archives that v3
shares with v2 therefore get distinct artifact ids, and every v2 id is unchanged.
Publication records archive members in `archived_inputs` for ZIP sources only;
plain BIDS files are already listed
individually.

## Rebuilding the shared index

`network-fmri records publish workflow.toml --index <shared records.sqlite> --group
<group>` rebuilds the index from the working study and audits it against the
configured Oak copy. It copies and pushes nothing. Because the index is built from
the working study, it first applies `publish`'s checks to it: no uncommitted or
untracked changes, and every registered derivative and the raw dataset at its
registered commit. It then refuses unless the Oak study is at the working study's
commit, has no tracked edits, and holds those datasets at the same commits.
Untracked Oak folders, such as named sources, are allowed. `publish --index` uses
the same rebuild after copying datasets.

Both record the provenance keys of the 2026-10-15 index:

| Key | Source |
|---|---|
| `source_index_sha256`, `source_index_built_at` | The unaudited build, before the Oak audit |
| `publication_manifest_sha256` | SHA256 of `code/network_fmri/publication/file-locations.json` |
| `historical_sidecars_recovered`, `sidecar_recovery_base` | `fieldmap_sidecar_recovery` in `publication/availability-audit.json` |

The 1,112 recovered sidecar locations live in the committed `file-locations.json`,
so a rebuild restores them through `artifact_locations`. `os.replace` swaps in the
installed file atomically for readers. The `.publication.lock` beside it serializes
index replacement with other publishers that take the same lock.

## Known gaps

Full file lineage for fieldmap edits, global-signal reports and participant
ingestion remains incomplete. Unrecorded history is shown explicitly. Use the
[surface review procedure](surface-review.md) before approving fMRIPrep; design
matrices and model approval belong to the analysis package.
