"""Collect durable study evidence into content-free dashboard records."""

from __future__ import annotations

import csv
import json
import subprocess
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from network_fmri.records.entities import entity_from_path
from network_fmri.records.models import Artifact, Decision, Entity, Finding, StageAttempt
from network_fmri.records.lineage import collect_receipts
from network_fmri.records.native_lineage import collect_native_lineage


class CollectionError(RuntimeError):
    pass


@dataclass(frozen=True)
class RecordSet:
    dataset_id: str
    study_commit: str
    entities: tuple[Entity, ...]
    stage_attempts: tuple[StageAttempt, ...]
    findings: tuple[Finding, ...]
    decisions: tuple[Decision, ...]
    artifacts: tuple[Artifact, ...]
    lineage: tuple[dict, ...] = ()
    derivatives: tuple[dict, ...] = ()


def collect_study(study: Path, runner=subprocess.run, *, raw_slot: str = "raw") -> RecordSet:
    study = Path(study).resolve()
    raw = study / "sourcedata" / raw_slot
    dataset_id = _git(runner, study, ("git", "config", "--file", ".datalad/config", "--get", "datalad.dataset.id"))
    study_commit = _git(runner, study, ("git", "rev-parse", "HEAD"))
    raw_id = _git(runner, raw, ("git", "config", "--file", ".datalad/config", "--get", "datalad.dataset.id"))
    raw_commit = _git(runner, raw, ("git", "rev-parse", "HEAD"))
    entities: dict[str, Entity] = {}
    attempts: list[StageAttempt] = []
    findings: list[Finding] = []
    decisions: list[Decision] = []
    artifacts: list[Artifact] = [
        Artifact("study", ".", kind="dataset", commit=study_commit),
        Artifact("raw", f"sourcedata/{raw_slot}", kind=f"dataset:{raw_id}", commit=raw_commit),
    ]
    _collect_flywheel(study, raw, entities, findings, artifacts)
    for path in sorted(raw.glob('sub-*/ses-*/fmap/*.nii*')):
        if path.name.endswith(('.nii', '.nii.gz')):
            entity = entity_from_path(path.relative_to(raw))
            entities[entity.key] = entity

    for path in sorted(
        path for root in (raw, study)
        for path in root.glob("code/network_fmri/milestones/*.json")
    ):
        value = _json(path, "milestone receipt")
        stage = _required(value, "stage", path)
        attempts.append(StageAttempt(stage, "dataset", 1, str(value.get("status", "unknown"))))
        artifacts.append(Artifact(stage, _relative(path, study), kind="receipt"))

    for path in sorted(raw.glob("code/network_fw2bids/defacing/*.json")):
        value = _json(path, "defacing receipt")
        subject = str(value.get("subject") or path.stem.removeprefix("sub-"))
        entity = Entity("raw", subject=subject)
        entities[entity.key] = entity
        attempts.append(StageAttempt("defacing", f"sub-{subject}", 1, str(value.get("status", "unknown"))))
        artifacts.append(Artifact("defacing", _relative(path, study), entity.key, "receipt"))

    for path in sorted(raw.glob("derivatives/bids-validator/*.json")):
        _json(path, "validator report")
        artifacts.append(Artifact("bids-validator", _relative(path, study), kind="report"))

    for path in sorted((study / "derivatives").glob("**/*.json")):
        if {"sourcedata", "containers", ".git", ".babs"}.intersection(path.relative_to(study / "derivatives").parts):
            continue
        if "mriqc" not in path.as_posix().lower() or not path.name.startswith("sub-"):
            continue
        value = _mriqc_metrics(_json(path, "MRIQC metric"))
        if not value:
            continue
        entity = entity_from_path(path.relative_to(study))
        entities[entity.key] = entity
        findings.append(Finding(
            entity.key, "mriqc", "metric", _relative(path, study),
            json.dumps(value, sort_keys=True, separators=(",", ":")),
        ))

    _collect_decisions(study / "code/network_fmri/scan_decisions.tsv", study, entities, decisions, findings)
    derivatives: dict[str, dict] = {}
    aliases = _derivative_aliases(study)
    for path in sorted(study.glob('derivatives/fMRIPrep-*+review/code/network_fmri/fmriprep-evidence.json')):
        if _top(path, study) in aliases:
            continue
        value = _json(path, 'fMRIPrep output checks')
        inputs = value.get('inputs', {})
        review = _relative(path, study).split('/code/', 1)[0]
        source = _named_source(inputs)
        project = _canonical(inputs.get('source_project') or review.removesuffix('+review'), aliases)
        entry = _derivative(derivatives, project, inputs)
        entry['reviews'].append({'path': review, 'status': value.get('status')})
        for result in value['subjects']:
            entity = Entity('fmriprep', subject=result['subject'])
            entities[entity.key] = entity
            findings.append(Finding(entity.key, 'fmriprep-output-check',
                'error' if result['issues'] else 'information', _relative(path, study),
                json.dumps({'issues': result['issues'], 'runs': result['runs'],
                            'source_commit': inputs.get('source_commit'), **source}, sort_keys=True)))
        artifacts.append(Artifact('fmriprep-evidence', _relative(path, study), kind='receipt'))
    for path in sorted(study.glob('derivatives/fmriprepviz-*/code/network_fmri/registration-qc.json')):
        if _top(path, study) in aliases:
            continue
        value = _json(path, 'registration QC receipt')
        inputs = value['inputs']
        source = _named_source(inputs)
        project = _canonical(inputs['source_project'], aliases)
        if 'source_project' in source:
            source['source_project'] = project
        entry = _derivative(derivatives, project, inputs)
        entry['registrations'].append({'path': _relative(path, study).split('/code/', 1)[0],
                                       'status': value['status']})
        if source:
            verified = value['reconstruction']['verified'] is True
            source['reconstruction_verified'] = verified
            entry['reconstruction_verified'] = verified and entry['reconstruction_verified'] is not False
        for subject in inputs['subjects']:
            if not source:
                # Named derivatives are not campaign attempts; they must not renumber its history.
                attempts.append(StageAttempt('fmriprepviz', f"sub-{subject['subject']}", 1, value['status']))
            entity = Entity('fmriprep', subject=subject['subject'])
            entities[entity.key] = entity
            findings.append(Finding(entity.key, 'registration-output', 'information', _relative(path, study),
                json.dumps({'source_commit': inputs['source_commit'],
                            'source_project': project, **source}, sort_keys=True)))
        artifacts.append(Artifact('fmriprepviz', _relative(path, study), kind='receipt'))
    for path in sorted(study.glob('derivatives/fsqc-*/code/network_fmri/surface-qc.json')):
        value = _json(path, 'FSQC receipt')
        for subject, metrics in value['subjects'].items():
            entity = Entity('anatomical', subject=subject, suffix='surface')
            entities[entity.key] = entity
            attempts.append(StageAttempt('fsqc', f'sub-{subject}', 1, value['status']))
            findings.append(Finding(entity.key, 'surface-qc', 'metric', _relative(path, study),
                json.dumps({'metrics': metrics, 'software': value['inputs']['software'],
                            'source_project': value['inputs']['source_project'],
                            'surface_commit': value['inputs']['surface_commit']}, sort_keys=True)))
        artifacts.append(Artifact('fsqc', _relative(path, study), kind='receipt'))
    from network_fmri.output_review import read_review
    for path in sorted(study.glob('code/network_fmri/output_review/sub-*.json')):
        subject = path.stem.removeprefix('sub-')
        value = read_review(study, subject, runner=runner)
        if value is None:
            continue
        entity = Entity('fmriprep', subject=subject)
        entities[entity.key] = entity
        decisions.append(Decision(entity.key, 'output', value['decision'], value['reviewer'],
                                  value['notes'], value['reviewed_at']))
        findings.append(Finding(entity.key, 'final-output-review', 'information', _relative(path, study),
                                json.dumps(value, sort_keys=True)))
        artifacts.append(Artifact('output-review', _relative(path, study), entity.key, 'receipt'))
    exclusions = study / "code/network_fmri/analysis_exclusions.tsv"
    if not exclusions.exists():
        exclusions = raw / "code/network_fmri/analysis_exclusions.tsv"
    _collect_exclusions(exclusions, study, entities, decisions)
    _collect_surfaces(study / "code/network_fmri/surface_review.tsv", study, entities, decisions)
    correction = study / "code/network_fmri/surface-correction.json"
    if correction.exists():
        value = _json(correction, "surface correction")
        evidence = {key: value.get(key) for key in ("phase", "campaign", "revision", "kind", "reason", "reviewer")}
        for subject in value.get("edited_subjects", []):
            entity = Entity("anatomical", subject=subject, suffix="surface")
            entities[entity.key] = entity
            findings.append(Finding(entity.key, "surface-correction", "information",
                                    _relative(correction, study), json.dumps(evidence, sort_keys=True)))
        artifacts.append(Artifact("anatomical", _relative(correction, study), kind="receipt"))

    for path in sorted(raw.glob("**/*_desc-truncation.json")):
        value = _json(path, "behavior truncation")
        try:
            counts = {key: value[key] for key in (
                "NTestTrialsExpected", "NTestTrialsRetained", "FractionTestTrialsDropped",
                "ScanDurationSeconds", "NScanTestTrialsDropped", "FractionScanTestTrialsDropped",
            )}
        except KeyError as error:
            raise CollectionError(f"malformed behavior truncation: {path}") from error
        entity = replace(entity_from_path(path.relative_to(raw)), datatype="func", suffix="bold")
        entities[entity.key] = entity
        findings.append(Finding(
            entity.key, "behavior-truncation", "metric", _relative(path, study),
            json.dumps(counts, sort_keys=True, separators=(",", ":")),
        ))
    errors = raw / "sourcedata/events_qc/conversion_errors.tsv"
    for row in _tsv(errors, "event errors", required=("subject", "session", "task", "run")):
        entity = _row_entity(row)
        entities[entity.key] = entity
        # The producer's message/source_path can contain behavioral content or private paths.
        findings.append(Finding(entity.key, "event-error", "error", _relative(errors, study), "{}"))
    return RecordSet(
        dataset_id, study_commit, tuple(sorted(entities.values(), key=lambda item: item.key)),
        tuple(attempts), tuple(findings), tuple(decisions), tuple(artifacts),
        collect_receipts(study) + collect_native_lineage(raw, raw_id),
        tuple(derivatives[key] for key in sorted(derivatives)),
    )


_NAMED_FIELDS = ('source_project', 'source_key', 'source_layout', 'active_campaign')


def _named_source(inputs: dict) -> dict:
    """Extra finding fields for a named-derivative review; campaign findings stay unchanged."""
    if inputs.get('review_kind') != 'named-derivative':
        return {}
    return {**{key: inputs[key] for key in _NAMED_FIELDS},
            'source_manifest_sha256': inputs['source_manifest']['sha256']}


def _derivative_aliases(study: Path) -> dict[str, str]:
    """Map each compatibility symlink under derivatives/ to the sibling dataset it names."""
    root = study / 'derivatives'
    if not root.is_dir():
        return {}
    aliases = {}
    for path in root.iterdir():
        target = path.resolve() if path.is_symlink() else None
        if target and target.parent == root and target.is_dir() and (target / '.git').exists():
            aliases[_relative(path, study)] = _relative(target, study)
    return aliases


def _top(path: Path, study: Path) -> str:
    return '/'.join(path.relative_to(study).parts[:2])


def _canonical(project: str, aliases: dict[str, str]) -> str:
    """Study-relative project path with a compatibility symlink replaced by its target."""
    top, _, rest = project.partition('/')
    head, _, tail = rest.partition('/')
    target = aliases.get(f'{top}/{head}')
    return project if target is None else '/'.join(filter(None, (target, tail)))


def _derivative(derivatives: dict, project: str, inputs: dict) -> dict:
    """One entry per source project, keyed by its canonical (non-symlink) path."""
    named = inputs.get('review_kind') == 'named-derivative'
    entry = derivatives.setdefault(project, {
        'source_project': project, 'review_kind': 'campaign', 'source_key': None,
        'source_layout': 'zip', 'source_dataset_id': None, 'source_commits': [],
        'reconstruction_verified': None,
        'source_manifest_sha256': None, 'reviews': [], 'registrations': [],
    })
    if named:
        entry.update(review_kind='named-derivative', source_key=inputs['source_key'],
                     source_layout=inputs['source_layout'],
                     source_manifest_sha256=inputs['source_manifest']['sha256'])
    entry['source_dataset_id'] = entry['source_dataset_id'] or inputs.get('source_dataset_id')
    if inputs.get('source_commit'):
        entry['source_commits'] = sorted(set(entry['source_commits']) | {inputs['source_commit']})
    return entry


def _collect_flywheel(study, raw, entities, findings, artifacts):
    receipts = {}
    captured = {}
    for root in (raw, study):
        for path in sorted(root.glob("code/network_fw2bids/selection/*.json")):
            value = _json(path, "Flywheel inventory")
            subject = _required(value, "subject", path)
            try:
                timestamp = datetime.fromisoformat(_required(value, "captured_at", path))
                if timestamp.utcoffset() is None:
                    raise ValueError("timezone is missing")
            except (TypeError, ValueError) as error:
                raise CollectionError(f"invalid Flywheel capture time: {path}") from error
            if subject not in captured or timestamp > captured[subject]:
                receipts[subject] = (path, value)
                captured[subject] = timestamp
    # A receipt captured during conversion takes precedence over a later audit.
    for path in sorted(raw.glob("code/network_fw2bids/conversion/*.json")):
        value = _json(path, "conversion receipt").get("selection")
        if value is not None:
            receipts[_required(value, "subject", path)] = (path, value)
    for subject, (path, value) in receipts.items():
        if value.get("schema_version") != 1 or value.get("snapshot_kind") not in {"current_inventory", "conversion_selection"}:
            raise CollectionError(f"unsupported Flywheel inventory: {path}")
        context = {key: value.get(key) for key in ("snapshot_kind", "captured_at", "project", "project_id")}
        for index, row in enumerate(value.get("acquisitions", [])):
            entity = Entity("flywheel", subject=subject, session=str(row.get("session", "")).removeprefix("ses-"),
                            acquisition=row.get("acquisition_id") or f"acquisition-{index}", suffix="dicom")
            entities[entity.key] = entity
            findings.append(Finding(entity.key, "flywheel-acquisition", "information", _relative(path, study),
                                    json.dumps({**row, **context}, sort_keys=True)))
        artifacts.append(Artifact("flywheel-selection", _relative(path, study), kind="receipt"))


def _collect_decisions(path, study, entities, decisions, findings):
    for row in _tsv(path, "scan decisions", required=("subject", "decision")):
        entity = _row_entity(row)
        entities[entity.key] = entity
        fields = ("flags", "tr_count", "original_tr_count", "fd_mean", "fd_perc", "fd_thres", "dvars_std",
                  "observed_echoes", "missing_echoes", "behavioral_status", "event_status",
                  "approval_required", "approved", "recommendation", "recommendation_rationale")
        evidence = {key: row[key] for key in fields if row.get(key)}
        findings.append(Finding(entity.key, "scan-review", "review" if row.get("flags") else "metric",
                                _relative(path, study), json.dumps(evidence, sort_keys=True)))
        decisions.append(Decision(
            entity.key, "preprocessing", row["decision"], row.get("reviewer") or None,
            row.get("reason_detail") or row.get("reason_code") or None,
            row.get("reviewed_at") or None,
        ))


def _collect_exclusions(path, study, entities, decisions):
    for row in _tsv(path, "analysis exclusions", required=("subject", "analysis_scope", "reason_code")):
        entity = _row_entity(row)
        entities[entity.key] = entity
        decisions.append(Decision(
            entity.key, row["analysis_scope"], "exclude", row.get("reviewer") or None,
            row.get("reason_detail") or row.get("reason_code") or None, row.get("reviewed_at") or None,
        ))


def _collect_surfaces(path, study, entities, decisions):
    for row in _tsv(path, "surface review", required=("subject", "approved")):
        entity = Entity("anatomical", subject=row["subject"].removeprefix("sub-"), suffix="surface")
        entities[entity.key] = entity
        decisions.append(Decision(
            entity.key, "surface", row["approved"], row.get("reviewer") or None,
            row.get("notes") or None, row.get("reviewed_at") or None,
        ))


def _row_entity(row: dict[str, str]) -> Entity:
    def value(name, prefix=""):
        item = (row.get(name) or "").strip()
        return item.removeprefix(prefix) or None
    run = value("run", "run-")
    return Entity(
        "raw", value("subject", "sub-"), value("session", "ses-"), row.get("datatype") or "func",
        value("task", "task-"), str(int(run)) if run and run.isdigit() else run,
        value("acquisition"), value("echo"), value("suffix") or "bold",
    )


def _tsv(path: Path, label: str, *, required: tuple[str, ...]):
    if not path.exists():
        return []
    try:
        with path.open(newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t", strict=True)
            fields = tuple(reader.fieldnames or ())
            if any(field not in fields for field in required):
                raise ValueError("missing required columns")
            return list(reader)
    except (OSError, UnicodeError, csv.Error, ValueError) as error:
        raise CollectionError(f"malformed {label}: {path}") from error


def _json(path: Path, label: str) -> dict:
    try:
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            raise TypeError("expected object")
        return value
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError) as error:
        raise CollectionError(f"malformed {label}: {path}") from error


def _required(value: dict, key: str, path: Path) -> str:
    item = value.get(key)
    if not isinstance(item, str) or not item:
        raise CollectionError(f"malformed milestone receipt: {path}")
    return item


def _git(runner, root: Path, command: tuple[str, ...]) -> str:
    try:
        return str(runner(command, cwd=str(root), check=True, capture_output=True, text=True).stdout).strip()
    except (OSError, subprocess.CalledProcessError) as error:
        raise CollectionError(f"cannot read DataLad identity: {root}") from error


def _relative(path: Path, study: Path) -> str:
    return path.relative_to(study).as_posix()


def _mriqc_metrics(value: dict) -> dict[str, int | float]:
    prefixes = (
        "aor", "aqi", "cjv", "cnr", "dvars_", "efc", "fber", "fd_", "fwhm_",
        "gcor", "gsr_", "icvs_", "inu_", "qi_", "rpve_", "size_", "snr",
        "spacing_", "summary_", "tpm_overlap_", "tsnr", "wm2max",
    )
    return {
        key: metric for key, metric in value.items()
        if isinstance(metric, (int, float)) and not isinstance(metric, bool)
        and key.startswith(prefixes)
    }
