"""Build or verify the current STAC_BOT Evidence Reader release."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import zipfile

PROJECT = Path(__file__).resolve().parents[1]
RELEASE_NAME = 'stac-evidence-reader-v2-environment-local'
READER_FILES = ('evidence-reader.pt', 'report.json', 'locked-test.json')
PARENT_RELEASE = PROJECT / 'artifacts/releases/stac-native-sft-v1-local'
CHECKPOINT = 'd4548e0a1a985cf606aab4fecf9e677193dae7009211a8a240847791ba49f747'
TOKENIZER = '71d3e89bbf7209be288aee77ca0e1be499dba2ab81896a9290f23cd7ae6aba22'
READER = '3cfce01fbb3f3cf0a497d91f0c48f95f3326f6c66014a9c34b9a5b22e83fd8cb'


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify(root):
    root = root.resolve()
    manifest = json.loads((root / 'release.json').read_text(encoding='utf-8'))
    files = manifest['files_sha256']
    if (manifest.get('release_id') != RELEASE_NAME or manifest.get('answer_mode') != 'evidence_reader'
            or manifest.get('checkpoint_sha256') != CHECKPOINT or manifest.get('tokenizer_sha256') != TOKENIZER
            or manifest.get('evidence_reader_sha256') != READER or files.get('model.pt') != CHECKPOINT
            or files.get('tokenizer.json') != TOKENIZER or files.get('evidence-reader.pt') != READER
            or not all(name in files for name in READER_FILES)):
        raise ValueError(f'Release must contain the pinned Evidence Reader {READER[:12]}, parent and tokenizer')
    for name, expected in files.items():
        path = (root / name).resolve()
        if not path.is_relative_to(root) or sha(path) != expected:
            raise ValueError(f'Release file differs: {name}')
    sources = root / 'src'
    discovered = {p.relative_to(root).as_posix() for p in sources.rglob('*.py')}
    if discovered != {name for name in files if name.startswith('src/') and name.endswith('.py')}:
        raise ValueError('Release source contains missing or untracked Python modules')
    return manifest


def reader_result(archive_path):
    with zipfile.ZipFile(archive_path) as archive:
        members = archive.infolist()
        if sorted(member.filename for member in members) != sorted(READER_FILES):
            raise ValueError('Expected the three files in the Evidence Reader Kaggle result')
        if sum(member.file_size for member in members) > 25 * 1024**2:
            raise ValueError('Evidence Reader result exceeds 25 MiB')
        payloads = {name: archive.read(name) for name in READER_FILES}
    report = json.loads(payloads['report.json'])
    test = json.loads(payloads['locked-test.json'])
    reader_sha = hashlib.sha256(payloads['evidence-reader.pt']).hexdigest()
    required = ('grounded', 'profile', 'environment', 'external', 'source_removed', 'reviewed_refusal')
    results = test['result']
    scores = results['scores']
    if (reader_sha != READER or report.get('recipe') != 'stac-evidence-reader-v2'
            or not report.get('parent_weights_frozen')
            or not report.get('locked_test_used') or test.get('used_for_selection') is not False
            or report['checkpoint_sha256'] != reader_sha or test['checkpoint_sha256'] != reader_sha
            or any(key not in scores or scores[key]['total'] <= 0
                   or scores[key]['passed'] / scores[key]['total'] < 0.8 for key in required)
            or results['contrast_pairs'] <= 0 or results['contrast_pairs_passed'] / results['contrast_pairs'] < 0.8):
        raise ValueError('Evidence Reader result does not match the evaluated checkpoint and release gate')
    return payloads


def build(release, reader_payloads, result_name):
    release.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=release.parent) as temporary:
        stage = Path(temporary) / release.name
        stage.mkdir()
        files = {}
        inputs = {name: PARENT_RELEASE / name for name in ('model.pt', 'tokenizer.json')}
        inputs.update(
            {'pyproject.toml': PROJECT / 'pyproject.toml', 'README.md': PROJECT / 'README.md',
             'data/vietnam-provinces.geojson':
                 PROJECT.parent / 'vn-biodiversity-webgis-UI/public/geo/vietnam-provinces.geojson'}
        )
        for name, payload in reader_payloads.items():
            (stage / name).write_bytes(payload)
            files[name] = sha(stage / name)
        for path in sorted((PROJECT / 'src/stac_bot').rglob('*.py')):
            inputs[path.relative_to(PROJECT).as_posix()] = path
        for name, source in inputs.items():
            if source.is_symlink():
                raise ValueError(f'Symlink in serving package: {name}')
            destination = stage / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            files[name] = sha(destination)
        card = stage / 'MODEL_CARD.md'
        card.write_text(
            (PARENT_RELEASE / 'MODEL_CARD.md').read_text(encoding='utf-8')
            + f'\n## Evidence Reader v2 ({READER[:12]})\n\n'
            'The runtime uses the evaluated reader to select cited evidence. The service resolves '
            'geographic scope and presentation. See locked-test.json for measured results.\n',
            encoding='utf-8',
        )
        files[card.name] = sha(card)
        manifest = {
            'release_id': release.name,
            'kind': 'stac-native-local-release',
            'checkpoint_sha256': CHECKPOINT,
            'tokenizer_sha256': TOKENIZER,
            'source_result': result_name,
            'selection': 'parent',
            'training_executed': False,
            'answer_mode': 'evidence_reader',
            'evidence_reader_sha256': READER,
            'adapter_training_executed': True,
            'files_sha256': files,
        }
        (stage / 'release.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        verify(stage)
        stage.rename(release)


def archive_release(release, destination, manifest):
    entries = {**manifest['files_sha256'], 'release.json': sha(release / 'release.json')}

    def verify_archive(path):
        with zipfile.ZipFile(path) as archive:
            if sorted(archive.namelist()) != sorted(entries):
                raise ValueError('Archive contains missing or unexpected files')
            for name, expected in entries.items():
                with archive.open(name) as stream:
                    if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                        raise ValueError(f'Archive member differs: {name}')

    if destination.exists():
        verify_archive(destination)
        return
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        staged_zip = Path(temporary) / destination.name
        with zipfile.ZipFile(staged_zip, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            for name in entries:
                archive.write(release / name, arcname=name)
        verify_archive(staged_zip)
        os.rename(staged_zip, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--execute', action='store_true', help='Create and verify the release directory and ZIP')
    action.add_argument('--verify', type=Path, help='Check an unpacked release before serving')
    parser.add_argument('--evidence-reader-result', type=Path, help='Kaggle result ZIP for the pinned reader')
    args = parser.parse_args()
    if args.verify:
        if args.evidence_reader_result:
            parser.error('--evidence-reader-result requires --execute')
        manifest = verify(args.verify)
        print('Verified release:', manifest['release_id'], manifest['evidence_reader_sha256'][:12])
        return
    if not args.evidence_reader_result:
        parser.error('--execute requires --evidence-reader-result')
    reader_payloads = reader_result(args.evidence_reader_result)
    release = PROJECT / 'artifacts/releases' / RELEASE_NAME
    if not release.exists():
        build(release, reader_payloads, args.evidence_reader_result.name)
    manifest = verify(release)
    if any(manifest['files_sha256'].get(name) != hashlib.sha256(data).hexdigest()
           for name, data in reader_payloads.items()):
        raise ValueError('Existing release was built from a different Evidence Reader result')
    archive = release.with_suffix('.zip')
    archive_release(release, archive, manifest)
    print(json.dumps({'release': str(release), 'zip': str(archive), 'checkpoint_sha256': CHECKPOINT,
                      'evidence_reader_sha256': READER}, indent=2))


if __name__ == '__main__':
    main()
