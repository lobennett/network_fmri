"""Copy committed study datasets to their durable Oak sibling."""
from contextlib import closing
import fcntl
import hashlib
import os
import grp
import stat
from pathlib import Path
import subprocess


def _run(command, runner):
    return runner(tuple(map(str,command)),check=True)


def _git(root,*args,runner):
    return runner(('git',*args),cwd=str(root),check=True,capture_output=True,text=True).stdout.strip()


def _identity(root,runner):
    return _git(root,'config','--file','.datalad/config','--get','datalad.dataset.id',runner=runner)


def share_permissions(root, group, *, skip=()):
    """Apply group access only where needed; never follow dataset symlinks.

    Collaborators may own Git files that already have the correct permissions.
    Changing those unnecessarily fails even though the dataset is shared.
    Permission errors for required changes remain fatal. Paths in ``skip``
    (relative to ``root``) and everything below them are left unchanged.
    """
    skip = {Path(root) / relative for relative in skip}
    gid = grp.getgrnam(group).gr_gid
    def update(path):
        info = path.lstat()
        if info.st_gid != gid:
            os.chown(path, -1, gid, follow_symlinks=False)
            info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            return
        mode = stat.S_IMODE(info.st_mode)
        desired = (mode | stat.S_IRGRP) & ~stat.S_IRWXO
        if stat.S_ISDIR(info.st_mode) or mode & 0o111:
            desired |= stat.S_IXGRP
        if desired != mode:
            os.chmod(path, desired)
    update(Path(root))
    def fail(error):
        raise error
    for directory, folders, files in os.walk(root, onerror=fail, followlinks=False):
        folders[:] = [name for name in folders if Path(directory) / name not in skip]
        for name in folders + files:
            if Path(directory) / name not in skip:
                update(Path(directory) / name)


def publish_dataset(source,target,*,runner=subprocess.run):
    revision = _git(source,'rev-parse','HEAD',runner=runner)
    if (target/'.git').exists():
        if _identity(source,runner) != _identity(target,runner):
            raise RuntimeError(f'dataset identity differs: {target}')
        if _git(target,'status','--porcelain','--untracked-files=normal','--ignore-submodules=all',runner=runner):
            raise RuntimeError(f'destination has uncommitted changes: {target}')
        _run(('git','-C',target,'fetch',source,revision),runner)
        _run(('git','-C',target,'merge','--ff-only',revision),runner)
    else:
        if target.exists() and any(target.iterdir()):
            raise RuntimeError(f'nonempty unregistered destination: {target}')
        _run(('datalad','clone',source,target),runner)
    if _identity(source,runner) != _identity(target,runner) or _git(target,'rev-parse','HEAD',runner=runner) != revision:
        raise RuntimeError(f'published revision differs: {target}')
    # Get this dataset's own content, not repeated BABS input subdatasets.
    _run(('datalad','get','-d',target,target),runner)
    return revision


def publish_behavioral_inputs(source, target, *, runner=subprocess.run):
    """Install and publish only the two pinned canonical behavioral inputs."""
    published = {}
    for relative in ('sourcedata/behavioral/in_scanner', 'sourcedata/behavioral/out_of_scanner'):
        entry = _git(source, 'ls-tree', 'HEAD', '--', relative, runner=runner)
        if not entry:
            continue
        header, path = entry.split('\t', 1)
        mode, kind, revision = header.split()
        if path != relative or mode != '160000' or kind != 'commit':
            raise RuntimeError(f'canonical behavior is not a pinned subdataset: {relative}')
        _run(('datalad', 'get', '-n', '-d', source, source / relative), runner)
        if _git(source / relative, 'rev-parse', 'HEAD', runner=runner) != revision:
            raise RuntimeError(f'behavioral dataset differs from its pin: {relative}')
        # Populate the source so its Oak clone can retrieve annexed behavior too.
        _run(('datalad', 'get', '-d', source / relative, source / relative), runner)
        published[relative] = publish_dataset(source / relative, target / relative, runner=runner)
    return published


def _registered_datasets(study, raw_slot, runner):
    """Registered raw and derivative datasets, each required at its registered commit."""
    roots={}
    for entry in _git(study,'ls-tree','-r','HEAD',runner=runner).splitlines():
        header,relative = entry.split('\t',1)
        path=Path(relative)
        if header.startswith('160000 ') and (relative==f'sourcedata/{raw_slot}'
                or (len(path.parts)==2 and path.parts[0]=='derivatives')):
            revision=header.split()[2]
            if _git(study/path,'rev-parse','HEAD',runner=runner)!=revision:
                raise RuntimeError(f'dataset is not registered at its current commit: {relative}')
            roots[relative]=revision
    return roots


def publish_study(config,*,index=None,group=None,runner=subprocess.run):
    study = config.mechababs.study_dir.resolve()
    destination = config.mechababs.durable_sibling.resolve()
    if destination.is_relative_to(study) or study.is_relative_to(destination):
        raise ValueError('durable sibling must be separate from the working study')
    if _git(study,'status','--porcelain','--untracked-files=normal',runner=runner):
        raise RuntimeError('study has uncommitted changes; publication stopped')
    remote = _git(study, 'remote', 'get-url', '--push', 'oak', runner=runner)
    if Path(remote).resolve() != destination:
        raise RuntimeError('Oak remote does not match the configured durable sibling')
    head = runner(('git', 'rev-parse', '--verify', 'HEAD'), cwd=str(destination), capture_output=True, text=True)
    if head.returncode == 0 and _identity(study, runner) != _identity(destination, runner):
        raise RuntimeError('Oak study dataset identity differs')
    roots=list(_registered_datasets(study,config.mechababs.raw_slot,runner))
    if f'sourcedata/{config.mechababs.raw_slot}' not in roots:
        raise RuntimeError('canonical BIDS subdataset is not registered')
    published={relative:publish_dataset(study/relative,destination/relative,runner=runner) for relative in roots}
    raw_path = f'sourcedata/{config.mechababs.raw_slot}'
    behavior = publish_behavioral_inputs(study / raw_path, destination / raw_path, runner=runner)
    published.update({f'{raw_path}/{path}': revision for path, revision in behavior.items()})
    changed=False
    for relative in roots:
        key=f'submodule.{relative}.datalad-url'
        value=str(destination/relative)
        prior=runner(('git','config','-f','.gitmodules','--get',key),cwd=str(study),capture_output=True,text=True)
        if prior.stdout.strip()!=value:
            runner(('git','config','-f','.gitmodules',key,value),cwd=str(study),check=True)
            changed=True
    if changed:
        _run(('datalad','save','-d',study,'-m','Register durable study datasets','--',study/'.gitmodules'),runner)
    _run(('datalad','push','-d',study,'--to','oak','--data','anything'),runner)
    revision=_git(study,'rev-parse','HEAD',runner=runner)
    if _identity(study,runner)!=_identity(destination,runner) or _git(destination,'rev-parse','HEAD',runner=runner)!=revision:
        raise RuntimeError('Oak study did not reach the published revision')
    if _git(destination,'status','--porcelain','--untracked-files=no',runner=runner):
        raise RuntimeError('Oak study has uncommitted changes after publication')
    if group:
        untracked=_git(destination,'ls-files','-z','--others','--directory',runner=runner).split('\0')
        share_permissions(destination,group,skip=[path.rstrip('/') for path in untracked if path])
    if index:
        publish_index(config, index, group=group, runner=runner)
    return {'study':str(destination),'study_commit':revision,'datasets':published}


def require_published(study, destination, *, raw_slot, runner=subprocess.run):
    """Require a clean working study whose committed datasets Oak holds exactly.

    The working study must pass the same checks as ``publish_study``, because the
    index is built from it. Untracked folders on Oak (unregistered derivatives) are
    allowed; tracked edits, a different study commit, or a registered dataset at
    another commit are not.
    """
    study, destination = Path(study).resolve(), Path(destination).resolve()
    if _git(study, 'status', '--porcelain', '--untracked-files=normal', runner=runner):
        raise RuntimeError('study has uncommitted changes; publication stopped')
    roots = _registered_datasets(study, raw_slot, runner)
    revision = _git(study, 'rev-parse', 'HEAD', runner=runner)
    if _identity(study, runner) != _identity(destination, runner):
        raise RuntimeError('Oak study dataset identity differs')
    if _git(destination, 'rev-parse', 'HEAD', runner=runner) != revision:
        raise RuntimeError('Oak study is not at the working study commit; publish or fast-forward first')
    if _git(destination, 'status', '--porcelain', '--untracked-files=no', '--ignore-submodules=all', runner=runner):
        raise RuntimeError('Oak study has uncommitted tracked changes')
    for relative, commit in roots.items():
        if _git(destination / relative, 'rev-parse', 'HEAD', runner=runner) != commit:
            raise RuntimeError(f'Oak dataset is not at its registered commit: {relative}')
    return revision


def publish_index(config, index, *, group=None, runner=subprocess.run):
    """Build the dashboard index from the working study, audit it at Oak, and install it.

    The unaudited build is recorded as ``source_index_sha256``/``source_index_built_at``.
    The audit records the publication manifest checksum and the fieldmap-sidecar
    recovery from the committed availability audit. ``os.replace`` makes the
    replacement atomic for readers; ``.publication.lock`` serializes it with other
    publishers that take the same lock.
    """
    import sqlite3
    from network_fmri.records import build_index
    from network_fmri.records.publication import add_publication_records
    study = config.mechababs.study_dir.resolve()
    destination = config.mechababs.durable_sibling.resolve()
    cache = study.parent/'.network-fmri-cache'/study.name/'published.sqlite'
    build_index(config, cache)
    with closing(sqlite3.connect(cache)) as db, db:
        built_at = db.execute("SELECT value FROM metadata WHERE key='built_at'").fetchone()[0]
        db.executemany('INSERT OR REPLACE INTO metadata VALUES (?,?)', [
            ('source_index_sha256', hashlib.sha256(cache.read_bytes()).hexdigest()),
            ('source_index_built_at', built_at)])
        add_publication_records(db, destination)
    target = Path(index)
    target.parent.mkdir(parents=True, exist_ok=True)
    with (target.parent/'.publication.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pending = target.with_suffix('.pending')
        command = ['install', '-m', '0640']
        if group:
            command += ['-g', group]
        _run((*command, cache, pending), runner)
        os.replace(pending, target)
    return {'index': str(target), 'study': str(destination), 'source_index_built_at': built_at}
