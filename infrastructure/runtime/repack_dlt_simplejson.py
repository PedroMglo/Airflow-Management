"""Reviewable packaging-only candidate; never modifies installed environments.

The official simplejson implementation is unchanged. This is a downstream wheel,
not an unmodified official release. Runtime approval and audit are independent.
"""
import argparse
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

ROOT=Path(__file__).resolve().parents[2]


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def payload(path):
    with zipfile.ZipFile(path) as archive:
        return {name:archive.read(name) for name in archive.namelist() if '.dist-info/' not in name and not name.endswith('/')}


def build(output):
    policy=json.loads((ROOT/'infrastructure/runtime/dlt-packaging.json').read_text())
    if urlsplit(policy['source_url']).hostname!='files.pythonhosted.org':raise ValueError('Official PyPI source required')
    output=Path(output);output.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (output/'build.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        receipt=output/'provenance.json'
        if receipt.exists():
            value=json.loads(receipt.read_text())
            if value['source_sha256']!=policy['source_sha256'] or sha(output/value['filename'])!=value['sha256']:
                raise ValueError('Existing artifact differs; retain for review')
            return value
        source=output/policy['source_filename']
        if not source.exists():
            with urlopen(policy['source_url'],timeout=60) as response:data=response.read()
            if hashlib.sha256(data).hexdigest()!=policy['source_sha256']:raise ValueError('Source checksum mismatch')
            with source.open('xb') as stream:stream.write(data)
        if sha(source)!=policy['source_sha256']:raise ValueError('Source checksum mismatch')
        env=os.environ|{'SOURCE_DATE_EPOCH':str(policy['source_date_epoch'])}
        unpacked=output/'unpacked'
        if unpacked.exists():raise ValueError('Incomplete packaging operation; retain for recovery')
        subprocess.run([sys.executable,'-m','wheel','unpack',str(source),'--dest',str(unpacked)],check=True,env=env)
        package=unpacked/('dlt-'+policy['upstream_version'])
        info=package/('dlt-'+policy['upstream_version']+'.dist-info')
        metadata=info/'METADATA'
        original=metadata.read_bytes()
        header,separator,body=original.partition(b'\n\n')
        if not separator:raise ValueError('Unexpected metadata separator')
        lines=header.splitlines(keepends=True)
        removed=[line for line in lines if line.lower().startswith(b'requires-dist: orjson')]
        if len(removed)!=3 or any(i+1<len(lines) and lines[i+1][:1] in (b' ',b'\t') for i,line in enumerate(lines) if line in removed):
            raise ValueError('Unexpected upstream metadata; no automatic patch')
        version=('Version: '+policy['upstream_version']).encode()
        if sum(line.rstrip(b'\r\n')==version for line in lines)!=1:raise ValueError('Unexpected version metadata')
        updated=[]
        for line in lines:
            if line in removed:continue
            if line.rstrip(b'\r\n')==version:
                line=line.replace(version,('Version: '+policy['packaging_version']).encode(),1)
            updated.append(line)
        metadata.write_bytes(b''.join(updated)+separator+body)
        info.rename(package/('dlt-'+policy['packaging_version']+'.dist-info'))
        subprocess.run([sys.executable,'-m','wheel','pack',str(package),'--dest-dir',str(output)],check=True,env=env)
        wheel=output/('dlt-'+policy['packaging_version']+'-py3-none-any.whl')
        before=payload(source);after=payload(wheel)
        if before!=after:raise ValueError('Library payload changed; artifact must not be approved')
        digest=hashlib.sha256()
        for name,data in sorted(before.items()):digest.update(name.encode()+b'\0'+hashlib.sha256(data).digest())
        value={'upstream_name':'dlt','upstream_version':policy['upstream_version'],'packaging_version':policy['packaging_version'],
            'source_sha256':policy['source_sha256'],'filename':wheel.name,'sha256':sha(wheel),
            'library_payload_sha256':digest.hexdigest(),'library_payload_files':len(before),'library_payload_identical':True,
            'removed_requires_dist':[v.decode().strip() for v in removed],'wheel_tool':policy['wheel_tool'],
            'source_date_epoch':policy['source_date_epoch'],'production_approved':False,
            'required_runtime_environment':{'DLT_USE_JSON':'simplejson'},
            'audit_mapping':'Audit dlt code as the verified upstream version; never silently skip the local packaging version'}
        receipt.write_text(json.dumps(value,indent=2)+'\n')
        return value


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(build(args.output),indent=2))
