"""Offline checks for build inputs and extraction of release assets."""
import hashlib
import io
import json
from pathlib import Path
import runpy
import tarfile
import urllib.request

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_compose_separation():
    services = yaml.safe_load((ROOT/'compose.yaml').read_text())['services']
    api, runner = services['api'], services['runner']
    assert 'build' not in api and 'build' not in runner
    assert runner['image'].startswith('ghcr.io/relev-ai/fireproject-runner:')
    assert api['image'].startswith('ghcr.io/relev-ai/fireproject-api:')
    assert runner['devices'] == ['/dev/kvm','/dev/net/tun']
    assert runner['privileged'] and not api.get('privileged')
    assert api['read_only'] and api['cap_drop'] == ['ALL']
    assert api['ports'][0].startswith('127.0.0.1:')
    assert not runner.get('ports')
    assert not set(api['networks']).intersection(runner['networks'])
    assert 'FP_ADMIN_TOKEN' not in runner['environment']
    assert 'control:/run/fireproject-runner:ro' in api['volumes']
    assert 'disks:/data' in runner['volumes']
    assert not any('disks:' in v for v in api['volumes'])


def test_release_assets(tmp_path, monkeypatch):
    destination = tmp_path/'assets'
    monkeypatch.setenv('ASSETS_DIR', str(destination))
    monkeypatch.setenv('FC_VERSION','1.19.0')
    for key in ('FC_SHA256','KERNEL_SHA256','KERNEL_KEY'):
        monkeypatch.delenv(key,raising=False)
    bundle = io.BytesIO()
    with tarfile.open(fileobj=bundle,mode='w:gz') as archive:
        for name in ('jailer','firecracker'):
            info = tarfile.TarInfo('release/'+name+'-v1.19.0-x86_64')
            info.size = len(name)
            archive.addfile(info,io.BytesIO(name.encode()))
    digest = hashlib.sha256(bundle.getvalue()).hexdigest()
    prefix = 'firecracker-ci/20260201-test/'
    kernel = prefix + 'x86_64/vmlinux-6.12.3'
    def response(url,timeout):
        if 'api.github.com' in url:
            return io.BytesIO(json.dumps({'assets':[{'name':'firecracker-v1.19.0-x86_64.tgz','digest':'sha256:'+digest}]}).encode())
        if url.endswith('.tgz'):
            return io.BytesIO(bundle.getvalue())
        if url.endswith('firecracker-ci/'):
            return io.BytesIO(f'<Result xmlns="urn:s3"><Prefix>{prefix}</Prefix></Result>'.encode())
        if url.endswith('vmlinux-'):
            return io.BytesIO(f'<Result xmlns="urn:s3"><Key>{kernel}</Key><Key>{prefix}x86_64/vmlinux-6.9.9</Key></Result>'.encode())
        assert url.endswith(kernel)
        return io.BytesIO(b'\x7fELFkernel')
    monkeypatch.setattr(urllib.request,'urlopen',response)
    runpy.run_path(str(ROOT/'deploy/fetch.py'))
    assert (destination/'jailer').read_bytes() == b'jailer'
    assert (destination/'firecracker').stat().st_mode & 0o111
    assert kernel in json.loads((destination/'manifest.json').read_text())
    monkeypatch.setenv('ASSETS_DIR',str(tmp_path/'bad'))
    monkeypatch.setenv('FC_SHA256','0'*64)
    with pytest.raises(ValueError, match='Unexpected SHA256'):
        runpy.run_path(str(ROOT/'deploy/fetch.py'))
