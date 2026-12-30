"""Resolve upstream assets at build time. Optional independent SHA256 pins."""
import hashlib
import io
import json
import os
import re
import tarfile
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

def get(url):
    with urllib.request.urlopen(url,timeout=120) as r:
        return r.read()

def verify(name,data,expected):
    actual=hashlib.sha256(data).hexdigest()
    if expected and actual!=expected.lower():
        raise ValueError(f'Unexpected SHA256 for {name}')
    manifest[name]=actual

def listing(prefix):
    xml=ET.fromstring(get(bucket+'?list-type=2&delimiter=/&prefix='+prefix))
    if xml.findtext('{*}IsTruncated')=='true':
        raise RuntimeError('Set KERNEL_KEY explicitly for a truncated listing')
    return [element.text for tag in ('Prefix','Key') for element in xml.iter() if element.tag.split('}')[-1]==tag]

out=Path(os.environ.get('ASSETS_DIR', '/assets'))
out.mkdir()
manifest={}
version='v'+os.environ['FC_VERSION']
if not re.fullmatch(r'v\d+\.\d+\.\d+',version):
    raise ValueError('Invalid release version')
name=f'firecracker-{version}-x86_64.tgz'
expected=os.getenv('FC_SHA256')
if not expected:
    release=json.loads(get('https://api.github.com/repos/firecracker-microvm/firecracker/releases/tags/'+version))
    digest = next((a.get('digest') for a in release['assets'] if a['name'] == name), None)
    expected = (digest or '').removeprefix('sha256:')
    if not expected:
        raise ValueError('Specify FC_SHA256')
data=get('https://github.com/firecracker-microvm/firecracker/releases/download/'+version+'/'+name)
verify(name,data,expected)
with tarfile.open(fileobj=io.BytesIO(data),mode='r:gz') as archive:
    for binary in ('firecracker','jailer'):
        asset=next(m for m in archive if m.isfile() and Path(m.name).name==f'{binary}-{version}-x86_64')
        path=out/binary
        path.write_bytes(archive.extractfile(asset).read())
        path.chmod(0o755)
bucket='https://s3.amazonaws.com/spec.ccfc.min/'
key=os.getenv('KERNEL_KEY')
if not key:
    prefix=max(k for k in listing('firecracker-ci/') if re.fullmatch(r'firecracker-ci/\d{8}-[^/]+/',k))
    key=max((k for k in listing(prefix+'x86_64/vmlinux-') if re.search(r'/vmlinux-\d+\.\d+\.\d+$',k)),
            key=lambda k:tuple(map(int,k.rsplit('-',1)[1].split('.'))))
if not re.fullmatch(r'firecracker-ci/[\w.-]+/x86_64/vmlinux-[\d.]+',key):
    raise ValueError('Unexpected kernel key')
kernel=get(bucket+key)
verify(key,kernel,os.getenv('KERNEL_SHA256'))
if not kernel.startswith(b'\x7fELF'):
    raise ValueError('Expected an ELF kernel')
(out/'vmlinux').write_bytes(kernel)
(out/'manifest.json').write_text(json.dumps(manifest,indent=2))
print(manifest)
