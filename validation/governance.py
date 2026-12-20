"""Five fixed administrative contracts. No execution engine or provider registry.

Canonical identity excludes commit/path and includes resolved runtime lock content.
Connections retain the original v1 hash during the directory migration.
"""
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker

from .connections import (
    POSTGRES_CLIENT_CERTIFICATE,
    certificate_only,
    public_connection,
    request_hash,
    validate_request,
)
from .https_egress import https_proxy_binding, private_endpoint_binding

ROOT=Path(__file__).resolve().parents[1]
FOLDERS={'connections':'connection','runtimes':'runtime','resources':'resource','access':'access'}
KINDS=(*FOLDERS.values(),'security_exception')
DEPENDENCY_AUDIT_EVIDENCE=re.compile(r'docs/evidence/DEPENDENCY-AUDIT-[A-Z0-9_-]+\.json')


class StrictLoader(yaml.SafeLoader):
    """Reject duplicate YAML keys before JSON Schema sees the mapping."""


def mapping(loader,node,deep=False):
    result={}
    for key_node,value_node in node.value:
        key=loader.construct_object(key_node,deep=deep)
        if not isinstance(key,str) or key in result:
            raise ValueError('Contract mapping keys must be unique strings')
        result[key]=loader.construct_object(value_node,deep=deep)
    return result


StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,mapping)


def load(text):
    return yaml.load(text,Loader=StrictLoader)


def identity(kind,value):
    return value[kind]['conn_id' if kind=='connection' else 'id']


def validate(kind,value,filename,project_id,*,manager=False,now=None):
    if kind not in KINDS:return ['Unsupported contract type']
    schema=json.loads((ROOT/'contracts/v1'/(kind+'.schema.json')).read_text())
    errors=[('/'.join(map(str,e.path))+': schema rule '+str(e.validator))
            for e in Draft202012Validator(schema,format_checker=FormatChecker()).iter_errors(value)]
    if errors:return errors
    item=value[kind]
    if filename!=identity(kind,value)+'.yml':errors.append('Filename must match the resource ID')
    if value['request']['project_id']!=project_id:errors.append('Wrong project scope')
    if any(not dag.startswith(project_id+'.') for dag in value['request']['required_by']):
        errors.append('required_by must contain only this project DAG IDs')
    if kind=='connection':errors.extend(validate_request(value,filename,project_id))
    elif kind=='security_exception':
        if not manager:errors.append('Security exceptions are manager-only')
        expires=datetime.fromisoformat(item['expires_at'])
        if expires <= (now or datetime.now(UTC)):errors.append('Security exception has expired')
    elif kind=='resource' and not item['pool'].startswith(project_id.replace('-','_')+'_'):
        errors.append('Pool must belong to this project namespace')
    return errors


def bindings(kind,value,read_bytes,runtimes=None,*,administrative=None,environment=None):
    """Resolve immutable artifacts without executing consumer dependency files."""
    result={}
    if kind=='connection' and administrative is not None:
        from .external_postgres import external_postgres_binding

        effective=public_connection(value,administrative)
        if effective!=value['connection']:result['connection']=effective
        if certificate_only(value, administrative):
            result['authentication'] = POSTGRES_CLIENT_CERTIFICATE
        external = external_postgres_binding(
            value, administrative, connection=effective, environment=environment
        )
        if endpoint := private_endpoint_binding(value, administrative, connection=effective):
            if external is not None:
                raise ValueError('A Connection may bind only one PostgreSQL transport')
            result['private_endpoint'] = endpoint
        if external is not None:
            result['external_postgres'] = external
    if kind=='access' and administrative is not None:
        if value[kind]['type']=='volume':
            request=value[kind]
            registered=administrative.get('volumes',{}).get(value['request']['project_id'],{}).get(request['volume'])
            if registered and registered.get('name',request['volume'])!=request['volume']:
                result['volume']={k:registered[k] for k in ('name','mount_path','mode')}
        else:
            proxy = https_proxy_binding(value, administrative)
            endpoint = private_endpoint_binding(value, administrative)
            if proxy is not None and endpoint is not None:
                raise ValueError('A network access may bind only one transport')
            if proxy is not None:
                result['https_proxy'] = proxy
            if endpoint is not None:
                result['private_endpoint'] = endpoint
    if kind=='runtime' and value[kind]['dependencies_file']:
        path=value[kind]['dependencies_file']
        content=read_bytes(path)
        result['dependencies_sha256']=hashlib.sha256(content).hexdigest()
    if kind=='security_exception':
        runtime_id=value[kind]['runtime_id']
        if not runtimes or runtime_id not in runtimes:
            raise ValueError('Security exception requires an effective immutable runtime binding')
        result['runtime']=runtimes[runtime_id]
        if value[kind].get('policy_id')=='IMAGE-SECURITY':
            if not administrative or not administrative.get('image_audit'):
                raise ValueError('Image exception requires the trusted image audit binding')
            result['image_audit']=administrative['image_audit']
        if value[kind].get('policy_id')=='DEPS-SECURITY' and administrative and 'dependency_audit' in administrative:
            result['dependency_audit']=administrative['dependency_audit']
    return result


def image_audit_binding(audit, read_bytes):
    """Bind every match and the raw report identity from trusted manager evidence."""
    path=audit.get('validation','')
    if not re.fullmatch(r'docs/evidence/[A-Z0-9_-]+\.json',path):
        raise ValueError('Expected manager-owned image evidence path')
    evidence=json.loads(read_bytes(path))['image_audit']
    report=evidence['raw_report_sha256']
    matches=evidence['matches']
    if (not re.fullmatch('[a-f0-9]{64}',report) or not isinstance(matches,list)
            or not matches or len(matches)!=audit.get('image_audit_matches')):
        raise ValueError('Image audit identity or match count differs')
    # Sorting retains duplicate findings/locations, without depending on order.
    normalized=sorted(json.dumps(v,sort_keys=True,separators=(',',':')) for v in matches)
    return {'report_sha256':report,'findings_sha256':hashlib.sha256(
        json.dumps(normalized,separators=(',',':')).encode()).hexdigest(),'matches':len(matches)}


def fingerprint(kind,value,resolved=None):
    if kind=='connection' and not resolved:return request_hash(value)  # Original literal identity preserved.
    return request_hash({'contract':value,'bindings':resolved or {}})


def historical_production_dependency_exception(audit, digest):
    # This pre-existing decision predates dependency report bindings. Freeze its
    # identity so catalogue entries cannot create more report-less exceptions.
    historical = 'a54a88b6c48f84873da0c59eded8d67c51eeea719a76821ab74f26340bd2fab9'
    return digest == historical == audit.get('production_security_exception_sha256')


def dependency_audit_binding(audit, runtime, read_bytes):
    """Bind the reviewed report and exact findings for this image and lock."""
    lock = runtime['dependencies_sha256']
    image = runtime['image']
    if (not isinstance(lock, str) or not re.fullmatch('[a-f0-9]{64}', lock)
            or not isinstance(image, str) or not re.fullmatch('sha256:[a-f0-9]{64}', image)):
        raise ValueError('Dependency report requires an immutable image and lock')
    catalogue = audit.get('dependency_audit_reports')
    report_sha = catalogue.get(lock) if isinstance(catalogue, dict) else None
    path = audit.get('validation', '')
    if not isinstance(report_sha, str) or not re.fullmatch('[a-f0-9]{64}', report_sha):
        raise ValueError('No reviewed dependency report for the exact lock')
    if not isinstance(path, str) or not DEPENDENCY_AUDIT_EVIDENCE.fullmatch(path):
        raise ValueError('Expected manager-owned dependency evidence path')
    evidence_bytes = read_bytes(path)
    evidence = json.loads(evidence_bytes)
    reports = evidence.get('reports') if isinstance(evidence, dict) else None
    if not isinstance(reports, list) or not all(isinstance(report, dict) for report in reports):
        raise ValueError('Invalid dependency audit evidence')
    selected = [report for report in reports if report.get('report_sha256') == report_sha]
    findings = audit['audit_findings']
    if (evidence.get('image') != image or len(selected) != 1
            or selected[0].get('dependencies_sha256') != lock
            or not isinstance(findings, list) or not findings or selected[0].get('findings') != findings):
        raise ValueError('Dependency report identity or findings differ')
    return {'path': path, 'report_sha256': report_sha, 'evidence_sha256': hashlib.sha256(evidence_bytes).hexdigest()}


def resolve_security_bindings(value, runtimes, read_manager_file, *, audit=None):
    exception = value['security_exception']
    runtime = runtimes[exception['runtime_id']]
    policy = exception.get('policy_id')
    environment = exception.get('environment')
    administrative = None
    if policy == 'IMAGE-SECURITY' or (policy == 'DEPS-SECURITY' and environment in {'development', 'production'}):
        if audit is None:
            audit = json.loads(read_manager_file('policies/runtime-images.json'))['images'][runtime['image']]
        if policy == 'IMAGE-SECURITY':
            administrative = {'image_audit': image_audit_binding(audit, read_manager_file)}
        elif not (environment == 'production' and historical_production_dependency_exception(
                audit, fingerprint('security_exception', value, {'runtime': runtime}))):
            administrative = {'dependency_audit': dependency_audit_binding(audit, runtime, read_manager_file)}
    return bindings('security_exception', value, None, runtimes, administrative=administrative)


def discover_security(project_id,runtimes,*,environment=None):
    """Manager-only exceptions, bound to the exact selected immutable runtimes."""
    result=[]
    folder=ROOT/'policies/security-exceptions'
    if not folder.exists():return result
    for path in sorted(folder.iterdir()):
        if path.name=='.gitkeep':continue
        if path.is_symlink() or not path.is_file() or path.suffix!='.yml' or path.stat().st_size>32768:
            raise ValueError('Security exceptions must be regular <=32KiB YAML files')
        value=load(path.read_text())
        if value.get('request',{}).get('project_id')!=project_id:continue
        exception=value.get('security_exception',{})
        # An exception for an older runtime/environment must never transfer to
        # a new candidate or block its independent validation. Selected expired
        # exceptions are still rejected by the unchanged validator below.
        if exception.get('runtime_id') not in runtimes:continue
        if environment is not None and exception.get('environment')!=environment:continue
        errors=validate('security_exception',value,path.name,project_id,manager=True)
        if errors:raise ValueError(path.name+': '+'; '.join(errors))
        resolved=resolve_security_bindings(value,runtimes,lambda name:(ROOT/name).read_bytes())
        result.append({'kind':'security_exception','id':identity('security_exception',value),
            'contract':value,'bindings':resolved,'request_sha256':fingerprint('security_exception',value,resolved),
            'path':str(path.relative_to(ROOT))})
    return result


def discover(root,project_id,*,manager=False,runtimes=None,environment=None):
    root=Path(root)
    if (root/'airflow').is_dir():root=root/'airflow'
    found={}
    folders=[(root/'contracts'/folder,kind) for folder,kind in FOLDERS.items()]
    folders.append((root/'connections','connection'))  # v1 legacy alias
    if (root/'contracts').is_dir():
        unknown={p.name for p in (root/'contracts').iterdir() if p.name!='.gitkeep'}-set(FOLDERS)
        if unknown:raise ValueError('Unknown consumer contract folders: '+', '.join(sorted(unknown)))
    def read_bytes(path):
        file=root.parent/path
        if file.is_symlink() or not file.is_file():raise ValueError('Dependency file must be a regular immutable source file')
        return file.read_bytes()
    for folder,kind in folders:
        if not folder.exists():continue
        for path in sorted(folder.iterdir()):
            if path.name=='.gitkeep':continue
            if path.is_symlink() or not path.is_file() or path.suffix!='.yml' or path.stat().st_size>32768:
                raise ValueError('Contracts must be regular <=32KiB <id>.yml files')
            value=load(path.read_text())
            if manager and kind=='security_exception' and value.get('request',{}).get('project_id')!=project_id:
                continue
            errors=validate(kind,value,path.name,project_id,manager=manager)
            if errors:raise ValueError(path.name+': '+'; '.join(errors))
            effective_runtimes=runtimes or {record['id']:{'image':record['contract']['runtime']['image'],**record['bindings']} for record in found.values() if record['kind']=='runtime'}
            policy=None
            if manager and kind in ('connection','access'):
                from resource_requests import authority
                policy=authority(environment)
            resolved=bindings(kind,value,read_bytes,effective_runtimes,administrative=policy,environment=environment)
            digest=fingerprint(kind,value,resolved)
            key=kind+':'+identity(kind,value)
            record={'kind':kind,'id':identity(kind,value),'contract':value,'bindings':resolved,'request_sha256':digest,
                    'path':str(path.relative_to(root.parent)) if kind!='security_exception' else str(path.relative_to(ROOT))}
            if key in found:
                if found[key]['request_sha256']!=digest:raise ValueError('Conflicting legacy/new contracts: '+key)
                continue  # Identical aliases are one request, never a new approval.
            found[key]=record
    result=list(found.values())
    if manager:
        effective_runtimes=runtimes or {v['id']:{'image':v['contract']['runtime']['image'],**v['bindings']} for v in result if v['kind']=='runtime'}
        result.extend(discover_security(project_id,effective_runtimes,environment=environment))
    return result
