"""Build dashboard review companions for one named fMRIPrep derivative.

The campaign stages (``prepare_fmriprep_review`` and ``prepare_registration_qc``)
review only the configured MechaBABS campaign. This module applies the same
output checks and fmriprepviz rendering to any fMRIPrep derivative in the study's
``derivatives/`` folder, in per-subject ZIP or plain BIDS layout. It never reads
or changes the campaign plan and never writes into the source derivative.
"""
from __future__ import annotations

from importlib import metadata
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

import nibabel as nib

from network_fmri.fmriprep_evidence import (
    RECEIPT as REVIEW_RECEIPT, REPORT_SCHEMA_VERSION, _archive_members, expected_runs,
    inspect_directory, inspect_members,
)
from network_fmri.mriqc import _git, _gitlink, _json, _require_dataset, _sha256
from network_fmri.records.inventory import SOURCE_MANIFEST
from network_fmri.records.native_lineage import file_record, transformation
from network_fmri.registration_qc import (
    RECEIPT as REGISTRATION_RECEIPT, SOFTWARE as FMRIPREPVIZ, VERSION, _reconstruction_proof,
    _registered, extract_boldrefs, extract_directory_boldrefs, render_subject, write_description,
)

MANIFEST = SOURCE_MANIFEST
REVIEW_KIND = "named-derivative"


def source_key(dataset_id: str | None, project: str) -> str:
    """Index key for a reviewed source: DataLad ids alone can repeat (v2 and its clone v3)."""
    return f"{dataset_id or 'unversioned'}@{project}"


def companion_paths(study: Path, project: str) -> tuple[Path, Path, Path]:
    source = study / project
    review = source.with_name(source.name + "+review")
    registration = source.with_name(source.name.replace("fMRIPrep-", f"fmriprepviz-{VERSION}-", 1))
    return source, review, registration


def _software() -> dict:
    return {"network_fmri": metadata.version("network_fmri"), "nibabel": nib.__version__}


def _project(study: Path, name: str, prefix: str) -> str:
    """Normalize ``<name>`` or ``derivatives/<name>`` to a study-relative project path."""
    relative = Path(name)
    if relative.is_absolute():
        try:
            relative = relative.relative_to(study)
        except ValueError:
            raise ValueError(f"derivative must be inside {study / 'derivatives'}: {name}") from None
    if len(relative.parts) == 1:
        relative = Path("derivatives") / relative
    if (len(relative.parts) != 2 or relative.parts[0] != "derivatives"
            or not relative.name.startswith(prefix) or relative.name in {".", ".."}):
        raise ValueError(f"expected derivatives/{prefix}<name>: {name}")
    path = study / relative
    if path.is_symlink() or not path.is_dir():
        raise RuntimeError(f"derivative is not a directory (links are refused): {path}")
    return relative.as_posix()


def _require_study(study: Path, runner) -> None:
    """Untracked folders (such as an unregistered source) are allowed; tracked edits are not."""
    if Path(_git(study, "rev-parse", "--show-toplevel", runner=runner)).resolve() != study:
        raise RuntimeError(f"not a DataLad study: {study}")
    if not _git(study, "config", "--file", ".datalad/config", "--get", "datalad.dataset.id", runner=runner):
        raise RuntimeError(f"missing DataLad dataset identity: {study}")
    if _git(study, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=all", runner=runner):
        raise RuntimeError(f"study has uncommitted tracked changes: {study}")


def _pin(source: Path, commit: str, relative: str, runner) -> str | None:
    try:
        return _gitlink(source, commit, relative, runner=runner)
    except (RuntimeError, subprocess.CalledProcessError):
        return None


def _stat(path: Path) -> list[int]:
    info = path.stat()
    return [info.st_size, info.st_mtime_ns]


def _describe_source(source: Path, project: str, subjects, runner) -> dict:
    """Identify the source and locate each subject without changing it."""
    versioned = (source / ".git").exists()
    if versioned:
        identity = _require_dataset(source, runner=runner)
        commit = _git(source, "rev-parse", "HEAD", runner=runner)
        top = [p for p in _git(source, "ls-tree", "--name-only", commit, runner=runner).splitlines()]
    else:
        identity = commit = None
        top = sorted(p.name for p in source.iterdir())
    zips = [p for p in top if re.fullmatch(r"sub-[A-Za-z0-9]+_.+\.zip", p)]
    layout = "zip" if zips else "bids"
    located = {}
    for subject in subjects:
        if layout == "zip":
            matches = [p for p in zips if p.startswith(f"sub-{subject}_")]
            if len(matches) != 1:
                raise RuntimeError(f"expected one fMRIPrep archive for sub-{subject}")
            path = source / matches[0]
            if not path.is_file():
                raise RuntimeError(f"archive content is unavailable and the source is read-only: {path}")
            located[subject] = matches[0]
        else:
            path = source / f"sub-{subject}"
            if path.is_symlink() or not path.is_dir():
                raise RuntimeError(f"missing fMRIPrep outputs for sub-{subject}: {path}")
            located[subject] = path.name
    return {"project": project, "layout": layout, "dataset_id": identity, "commit": commit,
            "key": source_key(identity, project), "located": located,
            "raw_pin": _pin(source, commit, "sourcedata/raw", runner) if versioned else None,
            "freesurfer_pin": _pin(source, commit, "sourcedata/FreeSurfer-8.2.0", runner) if versioned else None}


class _Manifest:
    """SHA256 of every source file this review read, checked again before saving."""

    def __init__(self, source: Path):
        self.source, self.rows = source, {}

    def add(self, relative: str, digest: str | None = None) -> dict:
        if relative not in self.rows:
            path = self.source / relative
            self.rows[relative] = {"path": relative, "sha256": digest or _sha256(path), "stat": _stat(path)}
        return self.rows[relative]

    def verify(self) -> None:
        for relative, row in self.rows.items():
            if _stat(self.source / relative) != row["stat"]:
                raise RuntimeError(f"source derivative changed during review: {relative}")

    def write(self, root: Path) -> dict:
        path = root / MANIFEST
        path.parent.mkdir(parents=True, exist_ok=True)
        files = [{"path": r["path"], "sha256": r["sha256"], "size": r["stat"][0]}
                 for r in sorted(self.rows.values(), key=lambda row: row["path"])]
        path.write_text(_json({"schema_version": 1, "files": files}))
        return {"path": MANIFEST, "sha256": _sha256(path), "files": len(files)}


def _inspect(info, source, subject, expected, staging, manifest):
    name = info["located"][subject]
    if info["layout"] == "zip":
        with zipfile.ZipFile(source / name) as archive:
            result = inspect_members(_archive_members(archive, subject), subject, expected, staging)
        result.pop("read")
        return result, [manifest.rows[name]]
    result = inspect_directory(source, subject, expected, staging)
    inputs = {relative: manifest.add(relative) for relative in result.pop("read")}
    return result, [inputs[row["path"]] for row in result["evidence"] if row["path"] in inputs]


def _merge(receipts: list[dict]) -> dict:
    artifacts = {row["id"]: row for receipt in receipts for row in receipt["artifacts"]}
    return {"schema_version": 1, "artifacts": list(artifacts.values()),
            "attempts": [row for receipt in receipts for row in receipt["attempts"]],
            "links": [row for receipt in receipts for row in receipt["links"]]}


def _create(staging: Path, runner) -> str:
    staging.mkdir()
    runner(("datalad", "create", "--force", str(staging)), check=True)
    return _git(staging, "config", "--file", ".datalad/config", "--get", "datalad.dataset.id", runner=runner)


def review_derivative(config, name: str, *, surface_evidence: str, subjects=None,
                      runner=subprocess.run) -> dict:
    """Create ``<name>+review`` and ``fmriprepviz-<version>-<suffix>`` beside the source.

    Both outputs are new DataLad datasets registered in the study. Existing folders
    are never reused. Output checks that report issues skip rendering, as in the
    campaign handoff.
    """
    if config.mechababs is None:
        raise ValueError("workflow configuration is missing [mechababs]")
    study = config.mechababs.study_dir.resolve()
    _require_study(study, runner)
    project = _project(study, name, "fMRIPrep-")
    source, review, registration = companion_paths(study, project)
    for destination in (review, registration):
        if destination.exists() or destination.is_symlink():
            raise RuntimeError(f"refusing to write into an existing folder: {destination}")
    subjects = tuple(subjects or config.subjects)
    if not subjects or len(set(subjects)) != len(subjects):
        raise ValueError("expected distinct subjects")
    raw = study / "sourcedata" / config.mechababs.raw_slot
    raw_id = _require_dataset(raw, runner=runner)
    raw_commit = _git(raw, "rev-parse", "HEAD", runner=runner)
    surface_root = study / _project(study, surface_evidence, "FreeSurfer-")
    surface_id, surface_commit = _registered(surface_root, study, runner)
    surface_receipt = json.loads((surface_root / "code/network_fmri/surface-evidence.json").read_text())

    info = _describe_source(source, project, subjects, runner)
    if info["raw_pin"] is not None and info["raw_pin"] != raw_commit:
        raise RuntimeError("derivative inputs differ from the current raw dataset")
    reconstruction = (
        _reconstruction_proof(source, info["commit"], study, surface_receipt, runner)
        if info["freesurfer_pin"] is not None
        else {"verified": False, "reason": "source records no FreeSurfer input pin"}
    )
    manifest = _Manifest(source)
    if info["layout"] == "zip":
        for archive in info["located"].values():
            manifest.add(archive)
    ribbons = {}
    for subject in subjects:
        ribbon = surface_root / f"subjects/sub-{subject}/mri/ribbon.mgz"
        if not ribbon.is_file():
            raise RuntimeError(f"missing reviewed ribbon for sub-{subject}")
        ribbons[subject] = {"path": ribbon.relative_to(surface_root).as_posix(), "sha256": _sha256(ribbon)}
    software = _software()
    common = {
        "review_kind": REVIEW_KIND,
        "active_campaign": False,
        "source_project": project,
        "source_layout": info["layout"],
        "source_key": info["key"],
        "source_dataset_id": info["dataset_id"],
        "source_commit": info["commit"],
        "source_raw_commit": info["raw_pin"],
        "raw_dataset_id": raw_id,
        "raw_commit": raw_commit,
        "subjects": list(subjects),
    }

    with tempfile.TemporaryDirectory(prefix=".derivative-review-", dir=source.parent) as temporary:
        temporary = Path(temporary)
        staging = temporary / "review"
        identity = _create(staging, runner)
        results, evidence = [], []
        for subject in subjects:
            result, inputs = _inspect(info, source, subject, expected_runs(raw, subject, runner=runner),
                                      staging, manifest)
            results.append(result)
            evidence.extend(result["evidence"])
            outputs = {row["path"]: file_record(identity, row, availability="available")
                       for row in result["evidence"]}
            parameters = {"raw_commit": raw_commit, "header_checks_only": True}
            if info["layout"] == "zip":
                receipt = transformation("fmriprep-report-extraction", f"sub-{subject}",
                                         [file_record(info["key"], inputs[0])], list(outputs.values()),
                                         software=software, parameters=parameters)
            else:
                # A copied file derives from the source file at the same path, not the whole tree.
                receipt = _merge([transformation("fmriprep-report-extraction", f"sub-{subject}",
                                                 [file_record(info["key"], row)], [outputs[row["path"]]],
                                                 software=software, parameters=parameters)
                                  for row in inputs])
            path = staging / f"code/network_fmri/lineage/sub-{subject}_fmriprep-evidence.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(_json(receipt))
            evidence.append({"path": path.relative_to(staging).as_posix(), "sha256": _sha256(path)})
        status = "issues" if any(r["issues"] for r in results) else "success"

        rendered = None
        if status == "success":
            rendered = temporary / "registration"
            viz_id = _create(rendered, runner)
            rows, outputs = [], []
            for subject in subjects:
                with tempfile.TemporaryDirectory(prefix="inputs-", dir=temporary) as workspace:
                    workspace = Path(workspace)
                    if info["layout"] == "zip":
                        archive = manifest.rows[info["located"][subject]]
                        refs = extract_boldrefs(source / archive["path"], subject, workspace)
                        inputs = [file_record(info["key"], archive)]
                        row = {"subject": subject, "archive": {"path": archive["path"], "sha256": archive["sha256"]}}
                    else:
                        refs = extract_directory_boldrefs(source, subject, workspace)
                        inputs = [file_record(info["key"], manifest.add(r["path"], r["sha256"])) for r in refs]
                        row = {"subject": subject, "boldrefs": refs}
                    row["ribbon"] = ribbons[subject]
                    rows.append(row)
                    gif, log = render_subject(subject, workspace, surface_root / f"subjects/sub-{subject}",
                                              rendered, runner)
                products = [{"path": p.relative_to(rendered).as_posix(), "sha256": _sha256(p)}
                            for p in (gif, gif.with_suffix(".html"))]
                provenance = transformation(
                    "fmriprepviz", f"sub-{subject}", inputs + [file_record(surface_id, ribbons[subject])],
                    [file_record(viz_id, item, availability="available") for item in products],
                    software={**FMRIPREPVIZ, **software},
                    parameters={"boldrefs": refs, "reconstruction": reconstruction, "n_cuts": 7, "fps": 2})
                lineage_path = rendered / f"code/network_fmri/lineage/sub-{subject}_registration.json"
                lineage_path.parent.mkdir(parents=True, exist_ok=True)
                lineage_path.write_text(_json(provenance))
                outputs.extend(products + [{"path": p.relative_to(rendered).as_posix(), "sha256": _sha256(p)}
                                           for p in (log, lineage_path)])
            outputs.append(write_description(rendered))

        recorded = manifest.write(staging)
        evidence.append({"path": MANIFEST, "sha256": recorded["sha256"]})
        source_manifest = {"path": MANIFEST, "sha256": recorded["sha256"], "files": recorded["files"]}
        (staging / REVIEW_RECEIPT).write_text(_json({
            "report_schema_version": REPORT_SCHEMA_VERSION,
            "inputs": {**common, "source_manifest": source_manifest,
                       "archives": [{"subject": s, **{k: manifest.rows[info["located"][s]][k] for k in ("path", "sha256")}}
                                    for s in subjects] if info["layout"] == "zip" else [],
                       "require_cifti": True, "schema_version": 1},
            "software": software,
            "subjects": results,
            "evidence": evidence,
            "status": status,
        }))
        (staging / "dataset_description.json").write_text(_json({
            "Name": "fMRIPrep reports and output checks", "BIDSVersion": "1.10.0",
            "DatasetType": "derivative", "GeneratedBy": [{"Name": "network_fmri", "Version": software["network_fmri"]}],
            "SourceDatasets": [{"URL": project}],
        }))
        if rendered is not None:
            (rendered / REGISTRATION_RECEIPT).write_text(_json({
                "schema_version": 1, "stage": "fmriprepviz", "status": "success",
                "inputs": {**common, "source_manifest": source_manifest,
                           "review_project": review.relative_to(study).as_posix(),
                           "surface_dataset_id": surface_id, "surface_commit": surface_commit,
                           "software": {**FMRIPREPVIZ, **software}, "subjects": rows,
                           "parameters": {"n_cuts": 7, "fps": 2}},
                "reconstruction": reconstruction, "outputs": outputs}))

        # Inputs must be unchanged before anything becomes visible in the study.
        manifest.verify()
        if info["commit"] is not None and _git(source, "rev-parse", "HEAD", runner=runner) != info["commit"]:
            raise RuntimeError("source derivative changed during review")
        if (_git(raw, "rev-parse", "HEAD", runner=runner) != raw_commit
                or _registered(surface_root, study, runner)[1] != surface_commit
                or any(_sha256(surface_root / r["path"]) != r["sha256"] for r in ribbons.values())):
            raise RuntimeError("review inputs changed during the review")
        runner(("datalad", "save", "-d", str(staging), "-m",
                f"Check outputs of {source.name} (not the active campaign)"), check=True)
        staging.rename(review)
        if rendered is not None:
            runner(("datalad", "save", "-d", str(rendered), "-m",
                    f"Render fmriprepviz for {source.name} (not the active campaign)"), check=True)
            rendered.rename(registration)
    saved = [review] + ([registration] if rendered is not None else [])
    for path in saved:
        runner(("datalad", "save", "-d", str(study), "-m",
                f"Register {path.name} review companion", str(path)), check=True)
    return {"state": "complete" if status == "success" else "output-checks-failed",
            "source_project": project, "source_key": info["key"], "layout": info["layout"],
            "review": str(review), "registration": str(registration) if rendered is not None else None}
