"""The intentionally small public command-line interface."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from network_fmri import pipeline
from network_fmri.curation import apply_curation
from network_fmri.stages.decisions import generate_decisions, validate_decisions, verify_decisions
from network_fmri.config import WorkflowConfig
from network_fmri.qa.freesurfer import (
    generate_surface_review, surface_fingerprints, validate_surface_review,
)
from network_fmri.processing import ProcessingManager
from network_fmri.mriqc import prepare_mriqc_review
from network_fmri.records import build_index
from network_fmri.reviews import ReviewMigrator
from network_fmri.study import StudyManager


def get_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="network-fmri")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pipeline", help="plan, submit, or inspect the fixed workflow")
    publish = commands.add_parser("publish", help="publish committed study data to Oak")
    publish.add_argument("config", type=Path)
    publish.add_argument("--index", type=Path)
    publish.add_argument("--group")
    records = commands.add_parser("records", help="build the disposable dashboard index")
    record_commands = records.add_subparsers(dest="records_command", required=True)
    records_build = record_commands.add_parser("build")
    records_build.add_argument("config", type=Path)
    records_build.add_argument("--output", required=True, type=Path)
    records_publish = record_commands.add_parser(
        "publish", help="rebuild the shared index audited at Oak, without copying or pushing datasets")
    records_publish.add_argument("config", type=Path)
    records_publish.add_argument("--index", required=True, type=Path)
    records_publish.add_argument("--group")
    reviews = commands.add_parser("reviews", help="migrate verified human reviews")
    review_commands = reviews.add_subparsers(dest="review_command", required=True)
    scan_migration = review_commands.add_parser("migrate-scan")
    scan_migration.add_argument("config", type=Path)
    scan_migration.add_argument("--source-manifest", required=True, type=Path)
    scan_migration.add_argument("--source-bids-dir", required=True, type=Path)
    scan_migration.add_argument("--mriqc-dir", required=True, type=Path)
    surface_migration = review_commands.add_parser("migrate-surfaces")
    surface_migration.add_argument("config", type=Path)
    surface_migration.add_argument("--source-manifest", required=True, type=Path)
    surface_migration.add_argument("--source-anatomical-derivative", required=True, type=Path)
    surface_migration.add_argument("--anatomical-derivative", required=True, type=Path)
    study = commands.add_parser("study", help="create or verify the MechaBABS input study")
    study_commands = study.add_subparsers(dest="study_command", required=True)
    study_init = study_commands.add_parser("init")
    study_init.add_argument("config", type=Path)
    study_init.add_argument("--pilot-subject")
    processing = commands.add_parser("processing", help="plan, advance, or inspect MechaBABS")
    processing_commands = processing.add_subparsers(dest="processing_command", required=True)
    processing_run = processing_commands.add_parser("run-mriqc", help="run through MRIQC merge and stop at scan review")
    processing_run.add_argument("config", type=Path)
    processing_run.add_argument("--pilot-subject")
    processing_run.add_argument("--poll-seconds", type=int, default=300)
    processing_all = processing_commands.add_parser("run", help="advance processing to each manual review gate")
    processing_all.add_argument("config", type=Path)
    processing_all.add_argument("--pilot-subject")
    processing_all.add_argument("--poll-seconds", type=int, default=300)
    processing_plan = processing_commands.add_parser("plan")
    processing_plan.add_argument("config", type=Path)
    processing_plan.add_argument("--pilot-subject")
    processing_status = processing_commands.add_parser("status")
    processing_status.add_argument("config", type=Path)
    processing_status.add_argument("--pilot-subject")
    output_review = processing_commands.add_parser("review-output", help="record final output approval or correction request")
    output_review.add_argument("config", type=Path)
    output_review.add_argument("--pilot-subject")
    output_review.add_argument("--subject", required=True)
    output_review.add_argument("--decision", required=True, choices=("approved", "needs-correction"))
    output_review.add_argument("--reviewer", required=True)
    output_review.add_argument("--notes", default="")
    surface_qc = processing_commands.add_parser("prepare-surface-qc", help="generate FSQC evidence from merged surfaces")
    surface_qc.add_argument("config", type=Path)
    surface_qc.add_argument("--pilot-subject")
    derivative = processing_commands.add_parser(
        "review-derivative",
        help="build dashboard review companions for a named fMRIPrep derivative (not the campaign)")
    derivative.add_argument("config", type=Path)
    derivative.add_argument("--pilot-subject")
    derivative.add_argument("--source", required=True,
                            help="fMRIPrep-<name>, unregistered in the study (ZIP or plain BIDS layout)")
    derivative.add_argument("--source-root", type=Path,
                            help="read-only source folder outside the working study "
                                 "(default: <durable sibling>/derivatives/fMRIPrep-<name>)")
    derivative.add_argument("--surface-evidence", required=True,
                            help="registered derivatives/FreeSurfer-...+review dataset with reviewed ribbons")
    derivative.add_argument("--subject", action="append",
                            help="review only these subjects (repeatable; default: configured cohort)")
    processing_review = processing_commands.add_parser("prepare-review")
    processing_review.add_argument("config", type=Path)
    processing_review.add_argument("--pilot-subject")
    processing_advance = processing_commands.add_parser("advance")
    processing_advance.add_argument("config", type=Path)
    processing_advance.add_argument("--pilot-subject")
    processing_advance.add_argument(
        "--stage", required=True, choices=("mriqc", "anatomical", "fmriprep")
    )
    decisions = commands.add_parser("decisions", help="validate reviewed scan decisions")
    decision_commands = decisions.add_subparsers(dest="decision_command", required=True)
    for name in ("generate", "validate"):
        decision = decision_commands.add_parser(name)
        decision.add_argument("bids_dir", type=Path)
        decision.add_argument("--approval-dataset", type=Path)
        if name == "generate":
            decision.add_argument("--mriqc-dir", type=Path)
            decision.add_argument("--output", type=Path)
        else:
            decision.add_argument("--manifest", type=Path)
    surfaces = commands.add_parser("surfaces", help="validate reviewed FreeSurfer surfaces")
    surface_commands = surfaces.add_subparsers(dest="surface_command", required=True)
    for name in ("generate", "validate", "checkout", "submit-corrections", "cancel-corrections"):
        surface = surface_commands.add_parser(name)
        surface.add_argument("config", type=Path)
        surface.add_argument("--pilot-subject")
        if name == "generate":
            surface.add_argument("--anatomical-derivative", required=True, type=Path)
        elif name == "checkout":
            surface.add_argument("--output", required=True, type=Path)
            surface.add_argument("--subject", required=True, nargs="+")
            surface.add_argument("--kind", choices=("wm", "pial", "wm-pial"), required=True)
            surface.add_argument("--reviewer", required=True)
            surface.add_argument("--reason", required=True)
    curate = commands.add_parser("curate", help="apply approved drop decisions")
    curate.add_argument("bids_dir", type=Path)
    curate.add_argument("--manifest", type=Path)
    curate.add_argument("--validator-image", required=True, type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["-h"], ["--help"]):
        get_parser().print_help()
        return 0
    if args and args[0] == "pipeline":
        return pipeline.main(args[1:])
    if args and args[0] == "_stage":
        return pipeline.stage_main(args[1:])
    parsed = get_parser().parse_args(args)
    if parsed.command == "records":
        config = WorkflowConfig.load(parsed.config)
        if parsed.records_command == "publish":
            from network_fmri.publication import publish_index, require_published
            if config.mechababs is None:
                raise ValueError("workflow configuration is missing [mechababs]")
            require_published(config.mechababs.study_dir, config.mechababs.durable_sibling,
                              raw_slot=config.mechababs.raw_slot)
            result = publish_index(config, parsed.index, group=parsed.group)
        else:
            result = build_index(config, parsed.output)
        print(json.dumps(result, sort_keys=True))
        return 0
    if parsed.command == "publish":
        from network_fmri.publication import publish_study
        from network_fmri.provenance import activate_git_annex
        activate_git_annex()
        print(json.dumps(publish_study(WorkflowConfig.load(parsed.config), index=parsed.index, group=parsed.group), sort_keys=True))
        return 0
    if parsed.command == "reviews":
        config = WorkflowConfig.load(parsed.config)
        if config.mechababs is None:
            raise ValueError("workflow configuration is missing [mechababs]")
        study = config.mechababs.study_dir
        installed_raw = study / "sourcedata" / config.mechababs.raw_slot
        migrator = ReviewMigrator()
        if parsed.review_command == "migrate-scan":
            manifest = study / "code/network_fmri/scan_decisions.tsv"
            result = migrator.migrate_scan(
                parsed.source_manifest,
                installed_raw=installed_raw,
                mriqc_derivative=parsed.mriqc_dir,
                regenerate=lambda raw, mriqc: generate_decisions(
                    raw, mriqc_dir=mriqc, output=manifest
                ),
                validate_source=lambda: verify_decisions(
                    parsed.source_bids_dir, parsed.source_manifest
                ),
                approve=lambda: validate_decisions(installed_raw, manifest=manifest),
                save_approval=lambda stage: pipeline.save_stage_result(study, stage),
            )
        else:
            result = migrator.migrate_surface(
                parsed.source_manifest,
                installed_raw=installed_raw,
                anatomical_derivative=parsed.anatomical_derivative,
                regenerate=lambda _raw, derivative: generate_surface_review(config, derivative),
                validate_source=lambda: validate_surface_review(
                    config, parsed.source_manifest, allow_legacy=True
                ),
                approve=lambda: validate_surface_review(config),
                save_approval=lambda stage: pipeline.save_stage_result(
                    study, stage, config=config
                ),
                source_fingerprints=surface_fingerprints(
                    config, parsed.source_anatomical_derivative
                ),
            )
        print(json.dumps({
            "approved": result.approved, "manifest": str(result.manifest),
            "mismatch_report": str(result.mismatch_report), "rows": result.rows,
        }, sort_keys=True))
        return 0
    if parsed.command == "study":
        config = WorkflowConfig.load(parsed.config)
        if parsed.pilot_subject:
            config = pipeline.pilot_config(config, parsed.pilot_subject)
        if config.mechababs is None:
            raise ValueError("workflow configuration is missing [mechababs]")
        result = StudyManager(
            config.mechababs, config.paths.bids_dir, config.paths.freesurfer_license
        ).initialize(
            subjects=config.subjects
        )
        for key in (
            "study_id", "raw_dataset_id", "raw_commit", "study_dir", "campaign_dir", "created",
        ):
            print(f"{key}\t{getattr(result, key)}")
        return 0
    if parsed.command == "processing":
        config = WorkflowConfig.load(parsed.config)
        if getattr(parsed, "pilot_subject", None):
            config = pipeline.pilot_config(config, parsed.pilot_subject)
        if parsed.processing_command == "review-derivative":
            # Deliberately independent of the campaign plan; see docs/dashboard-records.md.
            from network_fmri.derivative_review import review_derivative
            result = review_derivative(config, parsed.source, surface_evidence=parsed.surface_evidence,
                                       subjects=[s.removeprefix("sub-") for s in parsed.subject or ()],
                                       source_root=parsed.source_root)
            print(json.dumps(result, sort_keys=True))
            return 2 if result["state"] == "output-checks-failed" else 0
        manager = ProcessingManager(config)
        if parsed.processing_command == "plan":
            for stage in manager.plan():
                print(f"{stage.stage}\t{stage.state}\t{stage.application}")
        elif parsed.processing_command == "run-mriqc":
            from network_fmri.handoff import run_mriqc

            result = run_mriqc(config, interval=parsed.poll_seconds)
            print(json.dumps(result, sort_keys=True))
            return 2 if result["state"] == "evidence-error" else 0
        elif parsed.processing_command == "run":
            from network_fmri.handoff import run_processing

            result = run_processing(config, interval=parsed.poll_seconds)
            print(json.dumps(result, sort_keys=True))
            return 2 if result['state'] == 'output-checks-failed' else 0
        elif parsed.processing_command == "review-output":
            from network_fmri.output_review import record_review
            print(record_review(config, parsed.subject, parsed.decision, parsed.reviewer, parsed.notes))
        elif parsed.processing_command == "prepare-surface-qc":
            from network_fmri.surface_evidence import prepare_surface_evidence
            from network_fmri.surface_qc import prepare_surface_qc
            print(prepare_surface_qc(config, prepare_surface_evidence(config)))
        elif parsed.processing_command == "prepare-review":
            result = prepare_mriqc_review(config)
            for key in ("evidence_dir", "source_dataset", "source_commit", "input_commit", "archives", "created"):
                print(f"{key}\t{getattr(result, key)}")
        elif parsed.processing_command == "status":
            status = manager.status()
            for stage in status.stages:
                print(f"{stage.stage}\t{stage.state}\t{stage.application}")
            for job in status.jobs:
                print("job\t" + json.dumps(job, sort_keys=True))
        else:
            result = manager.advance(parsed.stage)
            action = "advanced" if result.advanced else "complete"
            print(f"{result.stage}\t{action}\t{result.previous_state}")
        return 0
    if parsed.command == "decisions":
        if parsed.decision_command == "generate":
            options = {
                name: value for name, value in {
                    "mriqc_dir": parsed.mriqc_dir, "output": parsed.output,
                }.items() if value is not None
            }
            result = generate_decisions(parsed.bids_dir, **options)
        else:
            options = {"manifest": parsed.manifest} if parsed.manifest is not None else {}
            result = validate_decisions(parsed.bids_dir, **options)
        approval_dataset = getattr(parsed, "approval_dataset", None)
        pipeline.save_stage_result(approval_dataset or parsed.bids_dir, result)
        return 0
    if parsed.command == "surfaces":
        config = WorkflowConfig.load(parsed.config)
        if parsed.pilot_subject:
            config = pipeline.pilot_config(config, parsed.pilot_subject)
        if parsed.surface_command in {"checkout", "submit-corrections", "cancel-corrections"}:
            from network_fmri.surface_corrections import checkout_corrections, submit_corrections, cancel_corrections
            if parsed.surface_command == "checkout":
                result = checkout_corrections(config, parsed.output, parsed.subject, parsed.kind,
                                              parsed.reviewer, parsed.reason)
            elif parsed.surface_command == "cancel-corrections":
                result = cancel_corrections(config)
            else:
                result = submit_corrections(config)
            print(json.dumps(result, default=str, indent=2))
            return 0
        result = (
            generate_surface_review(config, parsed.anatomical_derivative)
            if parsed.surface_command == "generate"
            else validate_surface_review(config)
        )
        review_dataset = (
            config.mechababs.study_dir
            if getattr(config, "mechababs", None) is not None
            else config.paths.bids_dir
        )
        pipeline.save_stage_result(review_dataset, result, config=config)
        return 0
    manifest = parsed.manifest or parsed.bids_dir / "code" / "network_fmri" / "scan_decisions.tsv"
    result = apply_curation(parsed.bids_dir, manifest, parsed.validator_image)
    pipeline.save_stage_result(parsed.bids_dir, result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
