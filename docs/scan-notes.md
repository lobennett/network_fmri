# Scan and scientific decisions

This is the scientific and source-data record for the single 46-subject BIDS dataset.
Historical adjudications are evidence, not automatic drops. The current pipeline writes
MRIQC evidence and requires explicit approval in `scan_decisions.tsv` before curation.

| Decision | Current rule |
|---|---|
| Dataset | one final 46-subject BIDS dataset |
| Initial BOLD removal | 7 volumes (10.43 seconds at TR 1.49 seconds) |
| Events | shift by −10.43 seconds and clip onsets outside acquired duration |
| MRIQC motion evidence | echo-2; mean FD ≥0.2 mm for rest; task: mean FD ≥0.2 mm or ≥20% frames at FD ≥0.5 mm |
| Anatomy | more than one T1w or T2w, or no T2w, requires review and an MRIQC recommendation |
| Echoes | a missing echo-1, echo-2, or echo-3 requires review |
| FreeSurfer | standalone FreeSurfer 8.2.0 runs `recon-all` (`-T2 -T2pial` when a T2w exists; sub-s19 adds `-bbr-init-header`); every subject's white and pial surfaces require explicit approval before full fMRIPrep |
| fMRIPrep | one subject across sessions, `--dummy-scans 0`, `--no-submm-recon`, `--project-goodvoxels` |
| Output spaces | `MNI152NLin2009cAsym:res-2 T1w fsnative fsaverage6`, with 91k CIFTI |

## Historical source curation

Scanner localizers and shims, processed images, `run-1_sbref`, `T1w MPRAGE PROMO`, and
known redundant trailing fieldmaps are not BIDS acquisitions. `n01` was a pilot with an
incompatible naming convention. Session `s29/22424` was excluded from the canonical
sample and is preserved under Flywheel subject `qa-reject-s29`.

Four Flywheel sessions formerly filed under another participant were moved to their
canonical subjects: `22752` (s03→s10), `22542` (s19-2→s19), `20210305`
(s29-2→s29), and `20201112` (s43-2→s43). Fieldmap-only containers for s1258, s1391,
and s1445 belong with their functional twin because the fieldmap preceded the first BOLD run.
`s03/ses-13` is intentionally anatomical plus fieldmap only.

The s43/ses-11 task labels were corrected on Flywheel on 2026-08-18; old exports must be
replaced. Ten previously selected duplicate anatomicals are historical candidates for
review, not automatic exclusions: s03/ses-05 T1w; s19/ses-03 T1w and T2w; s29/ses-01
T2w; s1127/ses-01 T1w; s1258/ses-01 T1w; s1270/ses-01 T1w; s1351/ses-08 T1w;
s216/ses-01 T1w; and s1399/ses-02 T2w. MRIQC CJV and CNR were most useful in the
original comparisons; invalid FBER values (−1) must not be ranked.

## Behavioral history

Canonical behavioral sourcedata is organized one file per logical BOLD acquisition. It
preserves raw CSV content and provenance; the runtime pipeline does not infer pairings.

An unrecoverable run has BOLD data but no behavioral CSV in the raw, cleaned, or
canonical sources. These runs remain in BIDS and are recorded in
`behavioral_exceptions.tsv`: s03/ses-01 nBack, s19/ses-02 goNogo, s29/ses-02 goNogo,
s19/ses-11 directedForgettingWFlanker, s1292/ses-04 nBack, s300/ses-08 flanker,
s180/ses-12 shapeMatchingWCuedTS, and s1175/ses-11 cuedTSWFlanker.

LB approved task-first-level exclusions on 2026-10-10 for s03/ses-01 nBack,
s29/ses-02 goNogo, s300/ses-08 flanker, and s1292/ses-04 nBack. Event generation
installs these reviewed rows from the packaged `data/analysis_exclusions.tsv`,
preserving existing exclusions and rejecting conflicting decisions. Imaging stays
available for preprocessing and timeseries analyses. The archived s1292/ses-04
CSV duplicates the file assigned to the separate ses-05 nBack acquisition; it
must not be reused for ses-04. This finding does not establish who caused the
duplication.

LB also provisionally excluded s1134/ses-08 flanker from task-first-level models
on 2026-10-10. Its single omission response is entirely covered by motion-outlier
regressors, making both designs singular. Retain imaging; revisit eligibility
after explicit handling of nonestimable contrasts.

Five false starts were resolved in Flywheel by adding `_qa-reject` to their acquisition
labels. Conversion skips them before assigning run numbers, so the completed acquisition
is `run-1`. The affected scans are s10/ses-01 goNogo,
s29/ses-12 directedForgettingWFlanker, s43/ses-11 stopSignalWDirectedForgetting,
s336/ses-05 goNogo, and s216/ses-05 directedForgetting. Six pairings remain
lower-confidence because only
browser download order distinguished equivalent files: s76/ses-12, s247/ses-12, and
s1175/ses-12. Their canonical provenance remains visible during modeling review.

Twenty-two aborted runs had behavioral onsets beyond acquired BOLD duration. Events keep
trials beginning during acquisition, do not shorten their durations, and record loss
evidence under `sourcedata/events_qc/`.

Out-of-scanner behavior is a finalized DataLad input pinned in the workflow configuration
and installed inside the canonical BIDS dataset. It contains 1,263 raw CSVs from 37 subjects and
137 QA files. Thirty-four subjects have all 36 tasks; s373 has 30, s1314 has 6, and
s1391 has 3. Nine subjects have no out-of-scanner files: s03, s10, s19, s29, s43,
s599, s1057, s1338, and s1481. Its `missing_behavior.tsv` records all 393 absent
subject-task combinations, while `source_manifest.tsv` records hashes and original
paths. Existing QA exclusions remain evidence; no available raw behavior was removed.

## Preprocessing and known limitations

Sub-s19's recon-all adds `-bbr-init-header`, so recon-all's T2w-to-T1w registration
(`bbregister`) starts from the scanner header instead of the default `mri_coreg`
start. In the FreeSurfer 8.2.0 campaign the default start failed silently for s19:
final cost 0.923 and 3.8% gray/white contrast, against 0.022 to 0.075 for the other
44 subjects with a T2w. The T2 sat about 17 mm off the anatomy, `-T2pial` pulled about
a fifth of s19's pial surface off cortex, and fMRIPrep, which starts BOLD-to-anatomy
registration from the FreeSurfer subject's `T2.mgz`, misaligned all 57 of s19's BOLD
runs by 12 to 27 mm. With the header start the registration ended at cost 0.031 and
44.5% contrast, everything before the T2 step was identical, and fMRIPrep reruns
aligned within 0.2 mm. `T2_HEADER_INIT` in `src/network_fmri/freesurfer_app.py` names
the subject and this reason, because that file is the only project code in the
FreeSurfer image. The option is added only when the subject has a T2w. Other
subjects' commands are unchanged. A correction restart does not pass the option:
recon-all skips the T2 registration when `mri/T2.mgz` exists, so a restart keeps the
subject's existing T2 registration. Rebuild s19 from scratch with the option; do not
correct it from a baseline registered with the default start.

The image copies the adapter at build time, so an image built before this setting
runs s19 without the option and still reports success. Rebuild and re-register the
FreeSurfer image from `containers/freesurfer-8.2.0.def` before s19's job. The receipt
written by s19's fresh reconstruction job must record a `command` ending in
`-bbr-init-header`. A later `<campaign>-editN` campaign records an empty `command`
for an unchanged copy of s19 and a restart command without the option for a
correction, so check the campaign that ran the fresh job.

The corrected campaign uses fMRIPrep 25.2.7-rc1 with `--project-goodvoxels`, 91k CIFTI,
and niworkflows 1.15.3. Its BOLD `init_aff` transform is rigid, retaining affine
refinement and N4. The build receipt records the reported fMRIPrep version
`25.2.7.dev5+g7cf086b9b` and image checksum. Original sub-s03 pilot derivatives lack
the good-voxel flag and remain historical references, not the current campaign.
The original affine initializer can misplace the atlas brain weights and severely
distort BOLD-reference contrast. A matched reference test reproduced the failure;
the corrected full s03/ses-09 goNogo run restored its final T1w-reference contrast
(brain median 12 → 1,184). This validates that scan, not every registration in the
sample. Preserve the original pilot provenance and review regenerated outputs.

The BOLD tree is trimmed exactly once before event generation. Sidecars record
`NumberOfVolumesDiscardedByUser: 7`; fMRIPrep must use `--dummy-scans 0`. MRIQC uses
`--fd_thres 0.5`, and the decision generator records `dvars_std` as evidence.

`sub-s1399/ses-12` has BOLD runs without a fieldmap. `sub-s03/ses-13` and
`sub-s297/ses-01` are fieldmap-only sessions. Nine subjects have T2w in a different
session from the retained T1w, so it cannot refine the pial surface. These conditions
remain reviewable evidence in the decisions manifest.
