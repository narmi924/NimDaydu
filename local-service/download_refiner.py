"""Install the selected acoustic refiner and record it for the local service."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile

import httpx

from nimdaydu.config import ROOT
from nimdaydu.refinement import REFINER_CHOICE, REFINERS, selected_refiner
from nimdaydu.nano import MODEL_DIR, NanoRefiner, require_nano_cpu, supports_nano

RELEASE = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models'


def install_parakeet(name):
    folder, sha256 = REFINERS[name]
    directory = ROOT / 'models'
    directory.mkdir(exist_ok=True)
    if not (directory / folder / 'tokens.txt').exists():
        archive = directory / f'{folder}.tar.bz2'
        temporary = archive.with_suffix('.part')
        digest = hashlib.sha256()
        with httpx.stream('GET', f'{RELEASE}/{folder}.tar.bz2', follow_redirects=True, timeout=120) as response:
            response.raise_for_status()
            with temporary.open('wb') as output:
                for chunk in response.iter_bytes(1024 * 1024):
                    output.write(chunk); digest.update(chunk)
        if digest.hexdigest() != sha256:
            temporary.unlink()
            raise RuntimeError(f'{name} archive SHA256 differs from the tested release. Re-run setup.')
        temporary.replace(archive)
        with tarfile.open(archive) as source:
            for member in source.getmembers():
                if not (directory / member.name).resolve().is_relative_to(directory.resolve()):
                    raise ValueError('Unsafe model archive path')
            source.extractall(directory, filter='data')
        archive.unlink()
        if not (directory / folder / 'tokens.txt').exists():
            raise RuntimeError('Incomplete model archive')

def sha256_file(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def fetch_verified(url, dest, expected):
    with httpx.stream('GET', url, follow_redirects=True, timeout=120) as response:
        response.raise_for_status()
        with dest.open('wb') as output:
            for chunk in response.iter_bytes(1024 * 1024):
                output.write(chunk)
    if sha256_file(dest) != expected:
        raise ValueError(f'Unexpected SHA256 for {dest.name}.')


def install_nano():
    require_nano_cpu()
    from backports import zstd
    manifest = json.loads((ROOT / 'local-service/native/nano/dependencies.json').read_text())
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    runtime = MODEL_DIR / 'runtime'
    runtime.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=MODEL_DIR) as folder:
        temp = Path(folder)
        for name, digest in manifest['weights'].items():
            target = MODEL_DIR / name
            if target.is_file() and sha256_file(target) == digest:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            url = f"https://huggingface.co/{manifest['repo']}/resolve/{manifest['revision']}/{name}"
            partial = temp / target.name
            fetch_verified(url, partial, digest)
            partial.replace(target)
        for dll, info in manifest['runtime'].items():
            target = runtime / dll
            if target.is_file() and sha256_file(target) == info['dll_sha256']:
                continue
            archive = temp / info['package']
            fetch_verified('https://repo.msys2.org/mingw/ucrt64/' + archive.name, archive, info['sha256'])
            partial = temp / dll
            with zstd.open(archive, 'rb') as stream, tarfile.open(fileobj=stream, mode='r|') as package:
                for member in package:
                    if member.name == 'ucrt64/bin/' + dll and member.isfile():
                        with package.extractfile(member) as source, partial.open('wb') as out:
                            shutil.copyfileobj(source, out)
                        break
                else:
                    raise ValueError(f'Missing {dll} in {archive.name}.')
            if sha256_file(partial) != info['dll_sha256']:
                raise ValueError(f'Unexpected contents for {dll}.')
            partial.replace(target)
    # A failed load must leave the previously selected recognizer usable.
    NanoRefiner().close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choices = [*REFINERS, 'nano-int8'] if os.name == 'nt' else list(REFINERS)
    parser.add_argument('--refiner', choices=choices)
    requested = parser.parse_args().refiner
    name = requested or selected_refiner(default='nano-int8' if supports_nano() else 'parakeet-v3')
    if name == 'nano-int8':
        install_nano()
    else:
        install_parakeet(name)
    if requested or not REFINER_CHOICE.exists():
        with tempfile.NamedTemporaryFile(mode='w', dir=REFINER_CHOICE.parent, delete=False, encoding='utf-8') as out:
            json.dump({'refiner': name}, out)
        Path(out.name).replace(REFINER_CHOICE)
    print(f'Second-pass recognizer ready: {name}', flush=True)


if __name__ == '__main__':
    main()
