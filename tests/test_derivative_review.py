"""Named fMRIPrep derivatives get review companions without becoming the campaign."""
from contextlib import closing
import grp
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
from types import SimpleNamespace
import uuid
import zipfile

import nibabel as nib
import numpy as np
import pytest

from tests.test_mriqc_evidence import git, init, save

CAMPAIGN = 'derivatives/fMRIPrep-25.2.7-rc1+full+network-v2'
CLONE = 'derivatives/fMRIPrep-25.2.7-rc1+full+network-v3'
PLAIN = 'derivatives/fMRIPrep-26.0.0.dev145+full+discovery-coreg-session'
SURFACE = 'derivatives/FreeSurfer-8.2.0+network-v2+review'
RUN = 'sub-s03/ses-01/func/sub-s03_ses-01_task-rest_run-1'
SOURCE_ID = '41f9df05-8db5-4a17-9c02-e9816c1fd225'


def bold(volumes=5):
    image = nib.Nifti1Image(np.zeros((2, 2, 2, volumes), dtype='float32'), np.eye(4))
    image.header.set_zooms((1, 1, 1, 1.49))
    image.header.set_xyzt_units('mm', 'sec')
    return gzip.compress(image.to_bytes())


def cifti(volumes=5):
    axes = (nib.cifti2.SeriesAxis(0, 1.49, volumes),
            nib.cifti2.BrainModelAxis.from_mask(np.ones(3, dtype=bool), name='CortexLeft'))
    return nib.Cifti2Image(np.zeros((volumes, 3), dtype='float32'),
                           header=nib.cifti2.Cifti2Header.from_axes(axes)).to_bytes()


def outputs(volumes=5):
    """One subject's fMRIPrep outputs, relative to the derivative root."""
    return {
        'sub-s03_anat.html': b'<html>anat</html>',
        'sub-s03_ses-01_func.html': b'<html>func</html>',
        RUN + '_space-T1w_desc-preproc_bold.nii.gz': bold(volumes),
        RUN + '_space-fsLR_den-91k_bold.dtseries.nii': cifti(),
        RUN + '_desc-confounds_timeseries.tsv': b'framewise_displacement\n' + b'0\n' * 5,
        RUN + '_desc-confounds_timeseries.json': b'{}',
        RUN + '_space-T1w_boldref.nii.gz': b'reference',
        'sub-s03/figures/sub-s03_ses-01_desc-coreg_bold.svg': b'<svg/>',
    }


class Runner:
    """DataLad and fmriprepviz stand-ins; Git runs for real."""

    def __init__(self, study):
        self.study, self.calls = study, []

    def __call__(self, command, **kwargs):
        command = tuple(map(str, command))
        self.calls.append(command)
        if command[0] == 'datalad' and command[1] == 'create':
            init(Path(command[-1]), str(uuid.uuid4()))
            return SimpleNamespace(stdout='', returncode=0)
        if command[0] == 'datalad' and command[1] == 'save':
            root = Path(command[command.index('-d') + 1])
            if root == self.study:
                for target in map(Path, command[command.index('-m') + 2:]):
                    git(root, 'update-index', '--add', '--cacheinfo',
                        f'160000,{git(target, "rev-parse", "HEAD")},{target.relative_to(root)}')
                git(root, 'commit', '-qm', 'register')
            else:
                save(root)
            return SimpleNamespace(stdout='', returncode=0)
        if command[0] == 'fmriprepviz':
            output = Path(command[command.index('-o') + 1])
            output.write_bytes(b'GIF89a')
            output.with_suffix('.html').write_text('<html>viewer</html>')
            return SimpleNamespace(returncode=0)
        if command[0] == 'datalad':
            raise AssertionError(f'unexpected DataLad call: {command}')
        return subprocess.run(command, **kwargs)


def register(study, root):
    git(study, 'update-index', '--add', '--cacheinfo',
        f'160000,{git(root, "rev-parse", "HEAD")},{root.relative_to(study)}')
    git(study, 'commit', '--allow-empty', '-qm', f'register {root.name}')


def snapshot(root):
    return {p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in sorted(root.rglob('*')) if p.is_file() and '.git' not in p.relative_to(root).parts}


def untracked(study):
    return git(study, 'status', '--porcelain', '--untracked-files=normal', '--ignore-submodules=all')


@pytest.fixture
def study(tmp_path, monkeypatch):
    """A study with a registered campaign; its unregistered clone and a plain run sit on Oak."""
    import network_fmri.processing as processing

    def forbidden(*args, **kwargs):
        raise AssertionError('the named-derivative command must not read the campaign plan')
    monkeypatch.setattr(processing.ProcessingManager, 'plan', forbidden)
    root = tmp_path / 'study'
    init(root, 'study-id')
    save(root)
    raw = root / 'sourcedata/raw'
    init(raw, 'raw-id')
    (raw / 'sub-s03/ses-01/func').mkdir(parents=True)
    (raw / 'sub-s03/ses-01/func/sub-s03_ses-01_task-rest_run-1_bold.nii.gz').write_bytes(bold())
    (raw / 'sub-s03/ses-01/func/sub-s03_ses-01_task-rest_run-1_bold.json').write_text(
        json.dumps({'RepetitionTime': 1.49}))
    raw_commit = save(raw)
    reconstruction = root / 'derivatives/FreeSurfer-8.2.0+network-v2'
    init(reconstruction, 'reconstruction-id')
    (reconstruction / 'sub-s03_FreeSurfer.zip').write_bytes(b'reconstruction')
    reconstruction_commit = save(reconstruction)
    surface = root / SURFACE
    init(surface, 'surface-id')
    (surface / 'subjects/sub-s03/mri').mkdir(parents=True)
    (surface / 'subjects/sub-s03/mri/ribbon.mgz').write_bytes(b'ribbon')
    (surface / 'code/network_fmri').mkdir(parents=True)
    (surface / 'code/network_fmri/surface-evidence.json').write_text(json.dumps({
        'source_dataset_id': 'reconstruction-id', 'source_dataset_commit': reconstruction_commit,
        'source_project': reconstruction.relative_to(root).as_posix()}))
    save(surface)
    campaign = root / CAMPAIGN
    init(campaign, SOURCE_ID)
    with zipfile.ZipFile(campaign / 'sub-s03_fMRIPrep-25.2.7-rc1+full.zip', 'w') as stream:
        for name, data in outputs().items():
            stream.writestr('fMRIPrep-25.2.7-rc1+full/' + name, data)
    save(campaign)
    for relative, commit in (('sourcedata/raw', raw_commit), ('sourcedata/FreeSurfer-8.2.0', reconstruction_commit)):
        git(campaign, 'update-index', '--add', '--cacheinfo', f'160000,{commit},{relative}')
        (campaign / relative).mkdir(parents=True)  # Uninstalled input subdatasets, as BABS leaves them.
    git(campaign, 'commit', '-qm', 'pin inputs')
    for path in (raw, reconstruction, surface, campaign):
        register(root, path)
    # Like v3: a clone of the campaign's Git history, untracked in the Oak study.
    oak = tmp_path / 'oak'
    clone = oak / CLONE
    clone.parent.mkdir(parents=True)
    git(root, 'clone', '-q', str(campaign), str(clone))
    git(clone, 'config', 'user.name', 'Test')
    git(clone, 'config', 'user.email', 'test@example.org')
    (clone / 'CHANGELOG.md').write_text('seed reruns\n')
    git(clone, 'add', 'CHANGELOG.md')
    git(clone, 'commit', '-qm', 'v3')
    plain = oak / PLAIN
    for name, data in outputs().items():
        (plain / name).parent.mkdir(parents=True, exist_ok=True)
        (plain / name).write_bytes(data)
    (plain / 'sub-s03/attempts/sub-s03/figures').mkdir(parents=True)
    (plain / 'sub-s03/attempts/sub-s03/figures/old.svg').write_text('<svg>stale</svg>')
    (plain / 'sub-s03/log').mkdir()
    (plain / 'sub-s03/log/run.toml').write_text('log')
    (plain / 'dataset_description.json').write_text('{}')
    config = SimpleNamespace(subjects=('s03',), mechababs=SimpleNamespace(
        study_dir=root, raw_slot='raw', durable_sibling=oak, campaign='network-v2'))
    return config, Runner(root)


def test_zip_clone_review_records_source_and_never_touches_it(study):
    from network_fmri.derivative_review import review_derivative
    from network_fmri.fmriprep_evidence import RECEIPT
    from network_fmri.registration_qc import RECEIPT as VIZ
    config, runner = study
    root = config.mechababs.study_dir
    clone = config.mechababs.durable_sibling / CLONE
    before, status = snapshot(clone), git(clone, 'status', '--porcelain')
    folders = {p.name for p in (root / 'derivatives').iterdir()}
    result = review_derivative(config, CLONE, surface_evidence=SURFACE, runner=runner)
    assert result['state'] == 'complete' and result['layout'] == 'zip'
    assert snapshot(clone) == before and git(clone, 'status', '--porcelain') == status
    # Only the registered companions are added, so publish and the campaign stages stay unblocked.
    assert {p.name for p in (root / 'derivatives').iterdir()} - folders == {
        Path(result['review']).name, Path(result['registration']).name}
    assert untracked(root) == ''
    review, viz = Path(result['review']), Path(result['registration'])
    assert review.name == 'fMRIPrep-25.2.7-rc1+full+network-v3+review'
    assert viz.name == 'fmriprepviz-0.1.0-25.2.7-rc1+full+network-v3'
    ids = {git(path, 'config', '--file', '.datalad/config', '--get', 'datalad.dataset.id') for path in (review, viz)}
    assert len(ids) == 2 and SOURCE_ID not in ids
    receipt = json.loads((review / RECEIPT).read_text())
    inputs = receipt['inputs']
    assert inputs['active_campaign'] is False and inputs['review_kind'] == 'named-derivative'
    assert inputs['source_project'] == CLONE and inputs['source_commit'] == git(clone, 'rev-parse', 'HEAD')
    assert inputs['source_key'] == f'{SOURCE_ID}@{CLONE}'
    assert inputs['source_raw_commit'] == inputs['raw_commit']
    assert receipt['software']['network_fmri'] and receipt['software']['nibabel']
    assert receipt['status'] == 'success' and receipt['subjects'][0]['issues'] == []
    assert (review / 'sub-s03_anat.html').is_file() and not list(review.rglob('*.nii*'))
    manifest = json.loads((review / inputs['source_manifest']['path']).read_text())
    archive = clone / 'sub-s03_fMRIPrep-25.2.7-rc1+full.zip'
    assert manifest['files'] == [{'path': archive.name, 'size': archive.stat().st_size,
                                  'sha256': hashlib.sha256(archive.read_bytes()).hexdigest()}]
    viz_receipt = json.loads((viz / VIZ).read_text())
    assert viz_receipt['inputs']['active_campaign'] is False
    assert viz_receipt['reconstruction']['tree']  # The clone pins the reviewed reconstruction.
    assert (viz / 'sub-s03/sub-s03_desc-registration.html').is_file()
    tracked = git(root, 'ls-tree', 'HEAD', 'derivatives/').splitlines()
    assert any(line.endswith(review.name) for line in tracked) and any(line.endswith(viz.name) for line in tracked)
    assert not any(line.endswith('\t' + CLONE) for line in tracked)  # The source stays unregistered.
    assert sum(c[:2] == ('datalad', 'save') and c[3] == str(root) for c in runner.calls) == 1
    with pytest.raises(RuntimeError, match='existing folder'):
        review_derivative(config, CLONE, surface_evidence=SURFACE, runner=runner)


def test_plain_bids_review_uses_checksum_manifest_and_ignores_job_folders(study):
    from network_fmri.derivative_review import review_derivative
    from network_fmri.fmriprep_evidence import RECEIPT
    config, runner = study
    plain = config.mechababs.durable_sibling / PLAIN
    before = snapshot(plain)
    result = review_derivative(config, PLAIN.split('/')[1], surface_evidence=SURFACE, runner=runner)
    assert result['state'] == 'complete' and result['layout'] == 'bids'
    assert snapshot(plain) == before
    review = Path(result['review'])
    inputs = json.loads((review / RECEIPT).read_text())['inputs']
    assert inputs['source_dataset_id'] is None and inputs['source_commit'] is None
    assert inputs['source_key'] == f'unversioned@{PLAIN}'
    files = {row['path']: row['sha256'] for row in json.loads((review / inputs['source_manifest']['path']).read_text())['files']}
    for name in (RUN + '_space-T1w_desc-preproc_bold.nii.gz', RUN + '_space-T1w_boldref.nii.gz', 'sub-s03_anat.html'):
        assert files[name] == hashlib.sha256((plain / name).read_bytes()).hexdigest()
    assert not any('attempts' in path or 'log/' in path for path in files)
    assert not (review / 'sub-s03/attempts').exists()
    lineage = json.loads((review / 'code/network_fmri/lineage/sub-s03_fmriprep-evidence.json').read_text())
    from network_fmri.records.lineage import read_receipt
    read_receipt(review / 'code/network_fmri/lineage/sub-s03_fmriprep-evidence.json')
    assert all(link['input'] != link['output'] for link in lineage['links'])
    assert Path(result['registration']).is_dir()


def test_failed_checks_save_review_but_skip_rendering(study):
    from network_fmri.derivative_review import review_derivative
    config, runner = study
    plain = config.mechababs.durable_sibling / PLAIN
    (plain / (RUN + '_space-T1w_desc-preproc_bold.nii.gz')).write_bytes(bold(4))
    result = review_derivative(config, PLAIN, surface_evidence=SURFACE, runner=runner)
    assert result['state'] == 'output-checks-failed' and result['registration'] is None
    assert not any(c[0] == 'fmriprepviz' for c in runner.calls)
    assert not (config.mechababs.study_dir / 'derivatives/fmriprepviz-0.1.0-26.0.0.dev145+full+discovery-coreg-session').exists()


@pytest.mark.parametrize('name', ['../outside', 'derivatives/MRIQC-24.0.2+network-v2', CLONE + '/sub-s03'])
def test_only_fmriprep_folders_in_derivatives_are_accepted(study, name):
    from network_fmri.derivative_review import review_derivative
    config, runner = study
    with pytest.raises((ValueError, RuntimeError)):
        review_derivative(config, name, surface_evidence=SURFACE, runner=runner)


def test_sources_inside_or_registered_in_the_working_study_are_refused(study):
    from network_fmri.derivative_review import review_derivative
    config, runner = study
    root = config.mechababs.study_dir
    shutil.copytree(config.mechababs.durable_sibling / CLONE, root / CLONE, symlinks=True)
    with pytest.raises(RuntimeError, match='dirty'):
        review_derivative(config, CLONE, surface_evidence=SURFACE, runner=runner)
    shutil.rmtree(root / CLONE)
    with pytest.raises(RuntimeError, match='registered in the study'):
        review_derivative(config, CAMPAIGN, surface_evidence=SURFACE, runner=runner)
    assert not list((root / 'derivatives').glob('fMRIPrep-*+review')) + list((root / 'derivatives').glob('fmriprepviz-*'))
    assert untracked(root) == ''


def test_a_failed_save_leaves_no_companion_and_can_be_retried(study):
    from network_fmri.derivative_review import review_derivative
    config, runner = study
    root = config.mechababs.study_dir
    failures = []
    def flaky(command, **kwargs):
        command = tuple(map(str, command))
        if command[:2] == ('datalad', 'save') and 'Render fmriprepviz' in command[command.index('-m') + 1] \
                and not failures:
            failures.append(command)
            raise subprocess.CalledProcessError(1, command)
        return runner(command, **kwargs)
    with pytest.raises(subprocess.CalledProcessError):
        review_derivative(config, CLONE, surface_evidence=SURFACE, runner=flaky)
    assert failures and untracked(root) == ''
    assert not list((root / 'derivatives').glob('*network-v3*'))
    result = review_derivative(config, CLONE, surface_evidence=SURFACE, runner=flaky)
    assert result['state'] == 'complete' and untracked(root) == ''


def test_source_with_another_raw_pin_is_refused(study):
    from network_fmri.derivative_review import review_derivative
    config, runner = study
    clone = config.mechababs.durable_sibling / CLONE
    git(clone, 'update-index', '--add', '--cacheinfo', '160000,' + 'b' * 40 + ',sourcedata/raw')
    git(clone, 'commit', '-qm', 'different raw')
    with pytest.raises(RuntimeError, match='raw dataset'):
        review_derivative(config, CLONE, surface_evidence=SURFACE, runner=runner)
    assert not list((config.mechababs.study_dir / 'derivatives').glob('*network-v3+review'))


def test_plain_report_links_are_refused(study):
    from network_fmri.derivative_review import review_derivative
    config, runner = study
    plain = config.mechababs.durable_sibling / PLAIN
    (plain / 'sub-s03_anat.html').unlink()
    (plain / 'sub-s03_anat.html').symlink_to(plain / 'dataset_description.json')
    with pytest.raises(ValueError, match='link'):
        review_derivative(config, PLAIN, surface_evidence=SURFACE, runner=runner)
    assert not list((config.mechababs.study_dir / 'derivatives').glob('fMRIPrep-*+review'))


def test_plain_derivative_links_are_refused(study):
    from network_fmri.derivative_review import review_derivative
    config, runner = study
    plain = config.mechababs.durable_sibling / PLAIN
    (plain / 'sub-s03/figures/escape.svg').symlink_to('/etc/hosts')
    with pytest.raises(ValueError, match='link'):
        review_derivative(config, PLAIN, surface_evidence=SURFACE, runner=runner)


def index(config, output, monkeypatch):
    import network_fmri.records as records
    stage = SimpleNamespace(stage='fmriprep', application='fMRIPrep-25.2.7-rc1+full', state='complete',
                            project=CAMPAIGN)
    monkeypatch.setattr(records, 'ProcessingManager', lambda *a, **kw: SimpleNamespace(
        status=lambda: SimpleNamespace(stages=[stage], jobs=())))
    return records.build_index(config, output)


TABLES = {
    'entities': '*', 'stage_attempts': '*', 'decisions': 'entity_key,scope,decision,reviewer,reason,reviewed_at',
    'findings': 'entity_key,finding_type,severity,evidence_path,evidence_json',
    'artifacts': 'stage,path,entity_key,kind,commit_hash', 'artifact_versions': '*',
    'artifact_observations': '*', 'processing_attempts': '*', 'lineage_links': '*',
}
# Files of the study dataset itself are observed at its commit, which registration advances.
STUDY_FILES = ("SELECT o.* FROM artifact_observations o JOIN artifact_versions a ON a.id=o.artifact_id "
               "WHERE a.dataset_id='study-id'")


def rows(path):
    with sqlite3.connect(path) as db:
        result = {table: set(db.execute(f'SELECT {columns} FROM {table}')) for table, columns in TABLES.items()}
        result['study_observations'] = set(db.execute(STUDY_FILES))
    return result


def campaign_companions(config):
    """Campaign-stage receipts as prepare_fmriprep_review/prepare_registration_qc write them."""
    root = config.mechababs.study_dir
    commit = git(root / CAMPAIGN, 'rev-parse', 'HEAD')
    for name, receipt, value in (
        (CAMPAIGN + '+review', 'fmriprep-evidence.json', {
            'inputs': {'source_dataset_id': SOURCE_ID, 'source_commit': commit},
            'subjects': [{'subject': 's03', 'issues': [], 'runs': []}], 'status': 'success'}),
        ('derivatives/fmriprepviz-0.1.0-25.2.7-rc1+full+network-v2', 'registration-qc.json', {
            'inputs': {'source_commit': commit, 'source_project': CAMPAIGN, 'subjects': [{'subject': 's03'}]},
            'status': 'success'})):
        path = root / name
        init(path, str(uuid.uuid4()))
        (path / 'code/network_fmri').mkdir(parents=True)
        (path / 'code/network_fmri' / receipt).write_text(json.dumps(value))
        save(path)
        register(root, path)
    (root / 'code/network_fmri/output_review').mkdir(parents=True)
    (root / 'code/network_fmri/scan_decisions.tsv').write_text(
        'subject\tsession\ttask\trun\tdecision\treviewer\n' 'sub-s03\tses-01\trest\t1\tkeep\tR1\n')
    latest = {'stage': 'fmriprepviz', 'scope': 'sub-s03', 'state': 'complete', 'log_path': None,
              'started_at': None, 'finished_at': None, 'input_commit': None, 'output_commit': None,
              'result_branch': None, 'job_id': '123', 'error': None}
    history = root / 'code/network_fmri/processing-history/network-v2.json'
    history.parent.mkdir(parents=True)
    history.write_text(json.dumps({'schema_version': 1, 'attempts': {'a': {
        'id': 'a', 'stage': 'fmriprepviz', 'scope': 'sub-s03', 'application': 'fmriprepviz',
        'latest': latest, 'status': 'complete', 'observations': [latest]}}}))
    git(root, 'add', 'code/network_fmri/scan_decisions.tsv', str(history.relative_to(root)))
    git(root, 'commit', '-qm', 'decisions')


def test_rebuild_keeps_every_campaign_record_and_separates_the_clone(study, tmp_path, monkeypatch):
    from network_fmri.derivative_review import review_derivative
    config, runner = study
    campaign_companions(config)
    before = rows(index(config, tmp_path / 'before.sqlite', monkeypatch)['output'])
    review_derivative(config, CLONE, surface_evidence=SURFACE, runner=runner)
    review_derivative(config, PLAIN, surface_evidence=SURFACE, runner=runner)
    after_path = index(config, tmp_path / 'after.sqlite', monkeypatch)['output']
    after = rows(after_path)
    # Registering the companions advances only the study's own commit.
    before['artifacts'] = {row for row in before['artifacts'] if row[0] != 'study'}
    before['artifact_observations'] -= before['study_observations']
    assert before['study_observations'] and all(
        row[1] == git(config.mechababs.study_dir, 'rev-parse', 'HEAD') for row in after['study_observations'] if row[1])
    for table in TABLES:
        assert before[table] <= after[table], table
    with sqlite3.connect(after_path) as db:
        derivatives = {row['source_project']: row for row in json.loads(
            db.execute("SELECT value FROM metadata WHERE key='fmriprep_derivatives'").fetchone()[0])}
        roots = dict(db.execute("SELECT path,kind FROM artifacts WHERE kind LIKE 'dataset:%'"))
        clone_files = db.execute('SELECT path FROM artifact_versions WHERE dataset_id=?',
                                 (f'{SOURCE_ID}@{CLONE}',)).fetchall()
        findings = [json.loads(value) for value, in db.execute(
            "SELECT evidence_json FROM findings WHERE finding_type='fmriprep-output-check'")]
        registrations = [json.loads(value) for value, in db.execute(
            "SELECT evidence_json FROM findings WHERE finding_type='registration-output'")]
        viz_attempts = db.execute("SELECT COUNT(*) FROM stage_attempts WHERE stage='fmriprepviz'").fetchone()[0]
    assert derivatives[CAMPAIGN]['active'] is True and derivatives[CAMPAIGN]['dataset_key'] == SOURCE_ID
    assert derivatives[CAMPAIGN]['review_kind'] == 'campaign'
    clone = derivatives[CLONE]
    assert clone['active'] is False and clone['dataset_key'] == f'{SOURCE_ID}@{CLONE}'
    assert clone['reviews'][0]['path'] == CLONE + '+review'
    assert clone['registrations'][0]['path'] == 'derivatives/fmriprepviz-0.1.0-25.2.7-rc1+full+network-v3'
    assert derivatives[PLAIN]['source_layout'] == 'bids' and derivatives[PLAIN]['source_commits'] == []
    assert roots[CAMPAIGN] == 'dataset:' + SOURCE_ID
    assert roots[CLONE] == f'dataset:{SOURCE_ID}@{CLONE}'
    assert roots[PLAIN] == f'dataset:unversioned@{PLAIN}'
    assert ('sub-s03_fMRIPrep-25.2.7-rc1+full.zip',) in clone_files
    assert {f.get('source_project') for f in findings} == {None, CLONE, PLAIN}
    assert all(f['active_campaign'] is False for f in findings if 'source_project' in f)
    # The clone pins the reviewed FreeSurfer reconstruction; the plain run records no pin.
    assert derivatives[CLONE]['reconstruction_verified'] is True
    assert derivatives[PLAIN]['reconstruction_verified'] is False
    assert derivatives[CAMPAIGN]['reconstruction_verified'] is None
    assert {(f.get('source_project'), f.get('reconstruction_verified')) for f in registrations} == {
        (CAMPAIGN, None), (CLONE, True), (PLAIN, False)}
    assert viz_attempts == 2  # The campaign render and its saved job; named renders add none.


def test_a_source_that_is_gone_is_not_reported_as_indexed(study, tmp_path, monkeypatch):
    from network_fmri.derivative_review import review_derivative
    config, runner = study
    review_derivative(config, CLONE, surface_evidence=SURFACE, runner=runner)
    (config.mechababs.durable_sibling / CLONE).rename(tmp_path / 'moved')
    output = index(config, tmp_path / 'index.sqlite', monkeypatch)['output']
    with sqlite3.connect(output) as db:
        derivatives = {row['source_project']: row for row in json.loads(
            db.execute("SELECT value FROM metadata WHERE key='fmriprep_derivatives'").fetchone()[0])}
        roots = dict(db.execute("SELECT path,kind FROM artifacts WHERE kind LIKE 'dataset:%'"))
    assert derivatives[CLONE]['dataset_key'] is None and derivatives[CLONE]['source_key'] == f'{SOURCE_ID}@{CLONE}'
    assert CLONE not in roots and f'dataset:{SOURCE_ID}@{CLONE}' not in roots.values()


def test_a_source_with_unreviewed_commits_is_not_indexed(study, tmp_path, monkeypatch):
    from network_fmri.derivative_review import review_derivative
    from network_fmri.records.publication import add_publication_records
    config, runner = study
    oak = config.mechababs.durable_sibling
    review_derivative(config, CLONE, surface_evidence=SURFACE, runner=runner)
    git(oak / CLONE, 'commit', '--allow-empty', '-qm', 'another seed rerun')
    output = index(config, tmp_path / 'index.sqlite', monkeypatch)['output']
    with sqlite3.connect(output) as db:
        add_publication_records(db, oak)  # Must not stop the shared rebuild.
        derivatives = {row['source_project']: row for row in json.loads(
            db.execute("SELECT value FROM metadata WHERE key='fmriprep_derivatives'").fetchone()[0])}
        roots = dict(db.execute("SELECT path,kind FROM artifacts WHERE kind LIKE 'dataset:%'"))
    assert derivatives[CLONE]['dataset_key'] is None and CLONE not in roots


def test_a_rewritten_plain_file_is_not_reported_available(study, tmp_path, monkeypatch):
    from network_fmri.derivative_review import review_derivative
    config, runner = study
    plain = config.mechababs.durable_sibling / PLAIN
    review_derivative(config, PLAIN, surface_evidence=SURFACE, runner=runner)
    (plain / 'sub-s03_anat.html').write_bytes(b'<html>a different report</html>')
    output = index(config, tmp_path / 'index.sqlite', monkeypatch)['output']
    with sqlite3.connect(output) as db:
        availability = dict(db.execute(
            "SELECT a.path, o.availability FROM artifact_versions a JOIN artifact_observations o "
            "ON o.artifact_id=a.id WHERE a.dataset_id=? AND o.availability IN ('available','unavailable')",
            (f'unversioned@{PLAIN}',)))
    assert availability['sub-s03_anat.html'] == 'unavailable'
    assert availability['sub-s03_ses-01_func.html'] == 'available'


def test_publication_audit_skips_plain_outputs_and_keeps_provenance_keys(study, tmp_path, monkeypatch):
    from network_fmri.derivative_review import review_derivative
    from network_fmri.records.publication import add_publication_records
    config, runner = study
    oak = config.mechababs.durable_sibling
    review_derivative(config, CLONE, surface_evidence=SURFACE, runner=runner)
    review_derivative(config, PLAIN, surface_evidence=SURFACE, runner=runner)
    publication = oak / 'code/network_fmri/publication'
    publication.mkdir(parents=True)
    (publication / 'file-locations.json').write_text('{}\n')
    (publication / 'availability-audit.json').write_text(json.dumps(
        {'fieldmap_sidecar_recovery': {'count': 1112, 'base': 'e' * 40}}))
    output = index(config, tmp_path / 'index.sqlite', monkeypatch)['output']
    with sqlite3.connect(output) as db:
        add_publication_records(db, oak)  # Publication audits the sources where they live on Oak.
        metadata = dict(db.execute('SELECT key,value FROM metadata'))
        archived = db.execute('SELECT DISTINCT json_extract(details, "$.dataset_id"), '
                              'json_extract(details, "$.availability") FROM archived_inputs').fetchall()
    assert metadata['publication_manifest_sha256'] == hashlib.sha256(b'{}\n').hexdigest()
    assert metadata['historical_sidecars_recovered'] == '1112'
    assert metadata['sidecar_recovery_base'] == 'e' * 40
    assert archived == [(f'{SOURCE_ID}@{CLONE}', 'archived')]


def mirror_to_oak(root, oak, tmp_path):
    """Make the Oak folder, which holds the untracked named sources, a copy of the study."""
    decisions = root / 'code/network_fmri/scan_decisions.tsv'
    decisions.parent.mkdir(parents=True)
    decisions.write_text('subject\tsession\ttask\trun\tdecision\treviewer\n')
    git(root, 'add', str(decisions.relative_to(root)))
    git(root, 'commit', '-qm', 'decisions')
    git(oak, 'init', '-q')
    git(oak, 'fetch', '-q', str(root), 'HEAD')
    git(oak, 'checkout', '-q', 'FETCH_HEAD')
    for relative in ('sourcedata/raw', CAMPAIGN, SURFACE, 'derivatives/FreeSurfer-8.2.0+network-v2'):
        shutil.rmtree(oak / relative, ignore_errors=True)
        git(tmp_path, 'clone', '-q', str(root / relative), str(oak / relative))
    return decisions


def test_publication_allows_untracked_oak_folders_but_not_tracked_edits(study, tmp_path, monkeypatch):
    import network_fmri.publication as publication
    config, _ = study
    root, oak = config.mechababs.study_dir, config.mechababs.durable_sibling
    mirror_to_oak(root, oak, tmp_path)
    git(root, 'remote', 'add', 'oak', str(oak))
    monkeypatch.setattr(publication, 'publish_dataset', lambda source, target, runner: git(source, 'rev-parse', 'HEAD'))
    monkeypatch.setattr(publication, 'publish_behavioral_inputs', lambda *a, **kw: {})
    def runner(command, **kwargs):
        command = tuple(map(str, command))
        if command[:2] == ('datalad', 'save'):
            git(root, 'add', '.gitmodules')
            git(root, 'commit', '-qm', 'register durable datasets')
            return SimpleNamespace(returncode=0, stdout='')
        if command[:2] == ('datalad', 'push'):
            git(oak, 'fetch', '-q', str(root), 'HEAD')
            git(oak, 'checkout', '-q', 'FETCH_HEAD')
            return SimpleNamespace(returncode=0, stdout='')
        assert command[0] == 'git', command
        return subprocess.run(command, **kwargs)
    assert (oak / CLONE).is_dir() and (oak / PLAIN).is_dir()
    # The named sources and other people's folders are untracked; publish owns only the study.
    untracked = [oak / PLAIN / 'sub-s03_anat.html', oak / 'derivatives/FastSurfer/notes.txt']
    untracked[1].parent.mkdir()
    untracked[1].write_text('collaborator')
    registered = oak / SURFACE / 'subjects/sub-s03/mri/ribbon.mgz'
    for path in untracked + [registered]:
        path.chmod(0o604)
    before = {path: path.stat() for path in untracked}
    result = publication.publish_study(config, runner=runner, group=grp.getgrgid(os.getgid()).gr_name)
    assert result['study_commit'] == git(oak, 'rev-parse', 'HEAD') == git(root, 'rev-parse', 'HEAD')
    for path, info in before.items():
        assert (path.stat().st_mode, path.stat().st_gid) == (info.st_mode, info.st_gid), path
    assert stat.S_IMODE(registered.stat().st_mode) == 0o640
    (oak / 'code/network_fmri/scan_decisions.tsv').write_text('edited on Oak\n')
    with pytest.raises(RuntimeError, match='uncommitted changes after publication'):
        publication.publish_study(config, runner=runner)


def test_index_publication_requires_oak_at_the_working_commit(study, tmp_path, monkeypatch):
    import network_fmri.publication as publication
    config, runner = study
    root = config.mechababs.study_dir
    oak = config.mechababs.durable_sibling  # Already holds the untracked named sources.
    decisions = mirror_to_oak(root, oak, tmp_path)
    assert publication.require_published(root, oak, raw_slot='raw') == git(root, 'rev-parse', 'HEAD')
    # The index is built from the working study, so it must be exactly what Oak holds.
    orphan = root / (CLONE + '+review')
    orphan.mkdir()
    (orphan / 'unregistered').write_text('interrupted review')
    with pytest.raises(RuntimeError, match='uncommitted'):
        publication.require_published(root, oak, raw_slot='raw')
    shutil.rmtree(orphan)
    decisions.write_text(decisions.read_text() + 'sub-s03\tses-01\trest\t1\texclude\tR1\n')
    with pytest.raises(RuntimeError, match='uncommitted'):
        publication.require_published(root, oak, raw_slot='raw')
    git(root, 'checkout', '-q', '--', str(decisions.relative_to(root)))
    git(root / SURFACE, 'commit', '--allow-empty', '-qm', 'ahead of its registration')
    with pytest.raises(RuntimeError, match='uncommitted changes|not registered at its current commit'):
        publication.require_published(root, oak, raw_slot='raw')
    git(root / SURFACE, 'reset', '-q', '--hard', 'HEAD~1')
    assert publication.require_published(root, oak, raw_slot='raw')
    (root / 'README').write_text('new')
    git(root, 'add', 'README')
    git(root, 'commit', '-qm', 'readme')
    with pytest.raises(RuntimeError, match='working study commit'):
        publication.require_published(root, oak, raw_slot='raw')

    monkeypatch.setattr('network_fmri.records.publication.add_publication_records', lambda db, study: None)
    unaudited = []
    def fake_build(config, cache):
        cache.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(cache)) as db, db:
            db.execute('CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute("INSERT INTO metadata VALUES ('built_at','2026-12-02T00:00:00+00:00')")
        unaudited.append(cache.read_bytes())
        return {}
    monkeypatch.setattr('network_fmri.records.build_index', fake_build)
    built = SimpleNamespace(mechababs=SimpleNamespace(study_dir=root, durable_sibling=oak))
    def run(command, **kwargs):
        shutil.copyfile(command[-2], command[-1])
    shared = tmp_path / 'shared/records.sqlite'
    publication.publish_index(built, shared, runner=run)
    with sqlite3.connect(shared) as db:
        metadata = dict(db.execute('SELECT key,value FROM metadata'))
    assert metadata['source_index_built_at'] == '2026-12-02T00:00:00+00:00'
    assert metadata['source_index_sha256'] == hashlib.sha256(unaudited[0]).hexdigest()


def test_compatibility_symlinks_file_under_their_target(study, tmp_path, monkeypatch):
    """The Oct 14 rename left +network-v1 symlinks; a pre-rename receipt names v1."""
    config, _ = study
    campaign_companions(config)
    root = config.mechababs.study_dir
    viz = 'derivatives/fmriprepviz-0.1.0-25.2.7-rc1+full+network-v2'
    receipt = root / viz / 'code/network_fmri/registration-qc.json'
    value = json.loads(receipt.read_text())
    value['inputs']['source_project'] = CAMPAIGN.replace('network-v2', 'network-v1')
    receipt.write_text(json.dumps(value))
    save(root / viz)
    for name in (CAMPAIGN, CAMPAIGN + '+review', viz):
        (root / name.replace('network-v2', 'network-v1')).symlink_to(Path(name).name)
    output = index(config, tmp_path / 'index.sqlite', monkeypatch)['output']
    with sqlite3.connect(output) as db:
        derivatives = json.loads(
            db.execute("SELECT value FROM metadata WHERE key='fmriprep_derivatives'").fetchone()[0])
        findings = db.execute("SELECT finding_type, evidence_path, evidence_json FROM findings WHERE "
                              "finding_type IN ('fmriprep-output-check','registration-output')").fetchall()
    assert [entry['source_project'] for entry in derivatives] == [CAMPAIGN]
    entry, = derivatives
    assert entry['active'] is True
    assert [row['path'] for row in entry['reviews']] == [CAMPAIGN + '+review']
    assert [row['path'] for row in entry['registrations']] == [viz]
    assert len(findings) == 2 and not any('network-v1' in path for _, path, _ in findings)
    assert json.loads(dict((kind, value) for kind, _, value in findings)
                      ['registration-output'])['source_project'] == CAMPAIGN


def test_named_findings_name_the_target_of_a_compatibility_symlink(study, tmp_path, monkeypatch):
    """A named review whose receipts name a symlink files every finding under its target."""
    from network_fmri.derivative_review import review_derivative
    config, runner = study
    root = config.mechababs.study_dir
    result = review_derivative(config, CLONE, surface_evidence=SURFACE, runner=runner)
    alias = CLONE + '-old'
    init(root / CLONE, str(uuid.uuid4()))
    (root / alias).symlink_to(Path(CLONE).name)
    for companion, receipt in ((result['review'], 'fmriprep-evidence.json'),
                               (result['registration'], 'registration-qc.json')):
        path = Path(companion) / 'code/network_fmri' / receipt
        value = json.loads(path.read_text())
        value['inputs']['source_project'] = alias
        path.write_text(json.dumps(value))
        save(Path(companion))
    from network_fmri.records.collect import collect_study
    records = collect_study(root, runner)
    assert [entry['source_project'] for entry in records.derivatives] == [CLONE]
    named = [json.loads(f.evidence_json) for f in records.findings
             if f.finding_type in ('fmriprep-output-check', 'registration-output')]
    assert {(f['source_key'], f['source_project']) for f in named} == {(f'{SOURCE_ID}@{CLONE}', CLONE)}
    assert len(named) == 2
