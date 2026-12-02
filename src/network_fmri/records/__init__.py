"""Build a disposable dashboard index from canonical study evidence."""

from __future__ import annotations

import sqlite3
import json
import subprocess
from types import SimpleNamespace
from collections import defaultdict
from dataclasses import asdict, replace
from pathlib import Path

from network_fmri.config import WorkflowConfig
from network_fmri.processing import ProcessingManager
from network_fmri.records.collect import collect_study
from network_fmri.records.database import SCHEMA_VERSION, build_database
from network_fmri.records.mechababs import collect_attempts, stage_name
from network_fmri.records.inventory import (
    SOURCE_MANIFEST, inventory_dataset, manifest_inventory, study_datasets,
)
from network_fmri.records.models import Artifact
from network_fmri.records.history import read_history
from network_fmri.records.native_lineage import collect_surface_lineage


def build_index(config: WorkflowConfig, output: Path) -> dict[str, object]:
    if config.mechababs is None:
        raise ValueError("workflow configuration is missing [mechababs]")
    records = collect_study(
        config.mechababs.study_dir, raw_slot=config.mechababs.raw_slot
    )
    study = config.mechababs.study_dir
    datasets = list(study_datasets(study))
    inventories = tuple(inventory_dataset(root, identity) for identity, root in datasets)
    raw_id = next(identity for identity, root in datasets
                  if root == study / 'sourcedata' / config.mechababs.raw_slot)
    surface_lineage = tuple(receipt for identity, root in datasets
                            for receipt in collect_surface_lineage(root, identity, raw_id))
    derivatives, sources = _derivative_roots(study, config.mechababs.durable_sibling,
                                             records.derivatives, datasets)
    inventories += tuple(inventory for _, _, inventory in sources)
    locations = tuple(Artifact("dataset", root.relative_to(study).as_posix(),
                               kind="dataset:" + identity) for identity, root in datasets)
    # A named source sits at its project path in the Oak study, where publication audits it.
    locations += tuple(Artifact("dataset", project, kind="dataset:" + key) for key, project, _ in sources)
    records = replace(records, lineage=records.lineage + inventories + surface_lineage, artifacts=records.artifacts + locations)
    current = ProcessingManager(config).status()
    live_attempts = collect_attempts(SimpleNamespace(status=lambda: current))
    active_projects = {}
    for stage in current.stages:
        root = study / stage.project
        commit = subprocess.check_output(('git', 'rev-parse', 'HEAD'), cwd=root, text=True).strip() if (root / '.git').exists() else None
        active_projects[stage_name(stage)] = {'path': stage.project, 'commit': commit}
    active = active_projects.get('fmriprep', {}).get('path')
    derivatives = [{**entry, 'active': entry['source_project'] == active} for entry in derivatives]
    history, history_lineage = read_history(config.mechababs.study_dir)
    # Live status supersedes the last observation of the same scheduler job.
    current_keys = {(row.stage, row.scope, row.job_id) for row in live_attempts}
    history = tuple(row for row in history if (row.stage, row.scope, row.job_id) not in current_keys)
    records = replace(
        records,
        stage_attempts=_renumber_attempts(records.stage_attempts + history + live_attempts),
        lineage=records.lineage + (history_lineage,),
    )
    database = build_database(output, config.mechababs.study_dir, records,
                              context={'expected_subjects': json.dumps(list(config.subjects)),
                                       'active_projects': json.dumps(active_projects, sort_keys=True),
                                       'fmriprep_derivatives': json.dumps(derivatives, sort_keys=True),
                                       'active_attempts': json.dumps([asdict(row) for row in live_attempts], sort_keys=True)})
    tables = ("entities", "stage_attempts", "findings", "decisions", "artifacts", "artifact_versions", "lineage_links")
    with sqlite3.connect(database) as connection:
        counts = {table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                  for table in tables}
    return {
        "output": str(database), "schema_version": SCHEMA_VERSION,
        "study_commit": records.study_commit, "counts": counts,
    }


def _derivative_roots(study, durable, entries, datasets):
    """Key each reviewed fMRIPrep source; add named sources as index roots.

    A campaign source keeps its registered key. A named source is unregistered and
    lives in the Oak study (for example a clone of the campaign dataset); it is keyed
    ``<dataset-id>@<path>`` so it never shares artifact identities with the original.
    It is indexed where its review read it, only while that folder still holds a
    commit the review recorded (or, without Git, the review's manifest).
    """
    registered = {root.resolve(): identity for identity, root in datasets}
    result, sources = [], []
    for entry in entries:
        key = None
        if entry['review_kind'] == 'named-derivative':
            root = durable / entry['source_project']
            if root.is_dir() and not root.is_symlink():
                if (root / '.git').exists():
                    head = subprocess.check_output(('git', 'rev-parse', 'HEAD'), cwd=root, text=True).strip()
                    if head not in entry['source_commits']:
                        result.append({**entry, 'dataset_key': None})
                        continue
                    key = entry['source_key']
                    inventory = inventory_dataset(root, key)
                else:
                    key = entry['source_key']
                    review = next(row['path'] for row in entry['reviews'])
                    inventory = manifest_inventory(root, key, study / review / SOURCE_MANIFEST)
                sources.append((key, entry['source_project'], inventory))
        else:
            root = study / entry['source_project']
            key = registered.get(root.resolve()) if root.exists() else None
        result.append({**entry, 'dataset_key': key})
    return result, sources


def _renumber_attempts(attempts):
    numbers = defaultdict(int)
    result = []
    for attempt in attempts:
        key = (attempt.stage, attempt.scope)
        numbers[key] += 1
        result.append(replace(attempt, attempt=numbers[key]))
    return tuple(result)
