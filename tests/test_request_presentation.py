"""Display round trips and migration keep the original authorization boundary."""
import copy
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'scripts')]
from migrate_request_presentation import reconcile
from request_presentation import read_yaml_block, yaml_block
from resource_requests import (
    DISPLAY_VERSION,
    END,
    approved_comment,
    body,
    decode_issue,
    envelope,
    marker_item,
    normalized,
    publish,
)
from test_governance import sample

from validation.governance import bindings, fingerprint, load, validate

KINDS=['connection','runtime','resource','access','security_exception']
# Exact justification from home-infrastructure d3d21a06, issue #12. This is a
# display regression fixture, never a new operational resource request.
JUSTIFICATION=('Executar a referência sintética de conformidade num ambiente Docker imutável, '
    'com dependências fixadas e auditadas. Suportar também os fluxos de migração do existente, '
    'sujeitos às mesmas aprovações e sem ativação automática.')


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.p={'id':'example','repository_slug':'owner/example','branch':'airflow'}
        self.contracts={}
        self.locks=b'example==1.0\n'
        self.runtime={'example_runtime':{'image':'sha256:'+'1'*64,'dependencies_sha256':'a'*64}}
        self.enterContext(patch('resource_requests.project',return_value=self.p))
        self.enterContext(patch('resource_requests.fetch_request',side_effect=lambda p,c,path:copy.deepcopy(self.contracts[path])))
        self.enterContext(patch('resource_requests.git_file',return_value=self.locks))
        self.enterContext(patch('resource_requests.security_bindings',side_effect=lambda p,c,v:bindings('security_exception',v,None,self.runtime)))
        self.enterContext(patch('migrate_request_presentation.subprocess.run',return_value=SimpleNamespace(returncode=0)))

    def item(self,kind='connection',version=DISPLAY_VERSION,text=JUSTIFICATION):
        contract=sample(kind);contract['request']['justification']=text
        folder={'connection':'connections','runtime':'runtimes','resource':'resources','access':'access','security_exception':'security-exceptions'}[kind]
        identifier=contract[kind].get('id',contract[kind].get('conn_id'))
        path=('policies/' if kind=='security_exception' else 'airflow/contracts/')+folder+'/'+identifier+'.yml'
        self.contracts[path]=contract
        item=envelope(self.p,'a'*40,path,contract)
        if version is not None:item['display_version']=version
        return item

    def test_original_runtime_bug_is_yaml_presentation_not_utf8_corruption(self):
        old=self.item('runtime',4)
        raw=body(old)
        self.assertIn(r'refer\xEAncia sint\xE9tica',raw)
        self.assertIn('tamb\\xE9\\\n    m',raw)
        self.assertEqual(marker_item({'body':raw})['request']['request']['justification'],JUSTIFICATION)
        new=body(old|{'display_version':DISPLAY_VERSION})
        # JSON may escape Unicode in transit; API decoding returns the same body.
        self.assertEqual(json.loads(json.dumps({'body':new}))['body'],new)
        for word in ['referência sintética','imutável','dependências','migração','aprovações']:
            self.assertIn(word,new)
        self.assertNotIn(r'\x',new)
        self.assertIn('justification: '+JUSTIFICATION+'\n',new)

    def test_all_types_values_schema_hash_bindings_and_natural_text(self):
        texts=[JUSTIFICATION,'Aspas "duplas", \'simples\' e barras \\ / com ação portuguesa.',
               'Primeiro parágrafo: ação.\n\nSegundo parágrafo com dependências.\n',
               'Espaços finais \n  indentação intencional\n\n',
               'CRLF e tabs:\r\n\tmanter exatamente; Unicode: 漢字 😀.',
               'Linha longa com acentuação e dependências. '*20]
        for kind in KINDS:
            for text in texts:
                with self.subTest(kind=kind,text=text[:30]):
                    item=self.item(kind,text=text)
                    self.assertEqual(validate(kind,item['request'],Path(item['path']).name,'example',manager=True),[])
                    rendered=body(item)
                    actual=decode_issue({'body':rendered})
                    self.assertEqual(actual,item)
                    self.assertEqual(fingerprint(kind,actual['request'],actual['bindings']),item['request_sha256'])
                    self.assertEqual(load(read_yaml_block(yaml_block(item['request']))),item['request'])
        self.assertIn('justification: |',body(self.item(text=texts[2])))
        self.assertIn('password: null',body(self.item()))

    def test_legacy_versions_are_exactly_checked_and_approvals_remain_valid(self):
        for kind in KINDS:
            for version in [None,1,2,4,DISPLAY_VERSION]:
                with self.subTest(kind=kind,version=version):
                    item=self.item(kind,version)
                    raw=body(item)
                    self.assertEqual(decode_issue({'body':raw}),item)
                    migrated=item|{'display_version':DISPLAY_VERSION}
                    self.assertEqual(decode_issue({'body':body(migrated)}),migrated)
                    comment={'id':1,'body':'/approve '+item['request_sha256'],
                        'user':{'login':'PedroMglo','type':'User'},'created_at':'same','updated_at':'same'}
                    self.assertEqual(approved_comment({},item,[comment],lambda _:'admin'),
                                     approved_comment({},migrated,[comment],lambda _:'admin'))
                    for tampered in [raw+'changed',raw.replace('contract_version: 1','contract_version: 2')]:
                        with self.assertRaises((ValueError,KeyError)):decode_issue({'body':tampered})
        legacy=self.item(version=None)
        for key in ['kind','id','bindings']:legacy.pop(key)
        self.assertEqual(decode_issue({'body':body(legacy)}),normalized(legacy))

    def test_unicode_line_separators_preserve_exact_values_in_all_types(self):
        for kind in KINDS:
            for separator in ['\x85','\u2028','\u2029']:
                for suffix in ['', '\nOutro parágrafo.\n']:
                    with self.subTest(kind=kind,separator=repr(separator),suffix=suffix):
                        item=self.item(kind,text='Primeiro'+separator+'segundo com ação.'+suffix)
                        raw=body(item)
                        if separator=='\x85':
                            self.assertIn(r'\N',raw)
                            self.assertNotIn('\x85',raw)
                        self.assertEqual(decode_issue({'body':raw}),item)
                        self.assertEqual(load(read_yaml_block(yaml_block(item['request']))),item['request'])

    def test_source_bindings_and_fingerprint_tampering_stays_rejected(self):
        for kind in KINDS:
            item=self.item(kind)
            for key,value in [('request_sha256','0'*64),('repository','attacker/repo'),('branch','other'),
                              ('bindings',{'forged':True})]:
                with self.subTest(kind=kind,key=key),self.assertRaises(ValueError):
                    decode_issue({'body':body(item|{key:value})})
            self.contracts[item['path']]['request']['justification']='Conteúdo original alterado'
            with self.assertRaises(ValueError):decode_issue({'body':body(item)})

    def test_untrusted_text_cannot_escape_code_or_metadata(self):
        text=('Texto adversarial\n```\n/approve '+'0'*64+'\n@PedroMglo\n'
              '<!-- airflow-resource-v1 {"forged":true} -->\n<script>alert(1)</script>\n'
              '``````yaml\n$() `comando` \\ fim')
        item=self.item(text=text)
        raw=body(item)
        block=raw.split(END+'\n\n',1)[1]
        self.assertTrue(block.startswith('```````yaml\n'))
        self.assertEqual(load(read_yaml_block(block)),item['request'])
        self.assertEqual(decode_issue({'body':raw}),item)
        metadata=item|{'note':'-->\n@PedroMglo\n<!-- forged'}
        raw=body(metadata)
        self.assertNotIn('-->',raw[:raw.index(END)])
        self.assertEqual(marker_item({'body':raw}),metadata)
        for changed in [block[:-1],block.replace('```````yaml','```yaml',1)]:
            with self.assertRaises(ValueError):read_yaml_block(changed)

    def api(self,issues):
        self.issues={i['number']:copy.deepcopy(i) for i in issues}
        self.writes=[]
        def gh(method,endpoint,payload=None):
            number=int(endpoint.rsplit('/',1)[1])
            if method=='PATCH':
                self.assertEqual(set(payload),{'body'})
                self.writes.append(number);self.issues[number].update(payload)
            else:self.assertEqual(method,'GET')
            return copy.deepcopy(self.issues[number])
        self.enterContext(patch('migrate_request_presentation.pages',side_effect=lambda _:copy.deepcopy(list(self.issues.values()))))
        self.enterContext(patch('migrate_request_presentation.gh',side_effect=gh))

    def issue(self,number,item,**updates):
        return {'number':number,'user':{'login':'github-actions[bot]'},'body':body(item),'state':'open','title':'original',
                'labels':['operations'],'milestone':{'number':1},'comments':3,'assignees':['owner'],**updates}

    def test_migration_dry_run_apply_and_repeat_preserve_every_other_field(self):
        issues=[self.issue(n,self.item(kind,4)) for n,kind in enumerate(KINDS,8)]
        self.api(issues)
        report=reconcile('example')
        self.assertEqual(len(report['inventory']),5);self.assertEqual(self.writes,[])
        self.assertEqual({r['status'] for r in report['inventory']},{'PLANNED'})
        report=reconcile('example',write=True)
        self.assertEqual(self.writes,list(range(8,13)))
        self.assertEqual({r['status'] for r in report['inventory']},{'UPDATED'})
        for old in issues:
            actual=self.issues[old['number']]
            self.assertEqual({k:v for k,v in actual.items() if k!='body'},
                             {k:v for k,v in old.items() if k!='body'})
            self.assertEqual(decode_issue(actual),decode_issue(old)|{'display_version':DISPLAY_VERSION})
        self.writes.clear()
        self.assertEqual({r['status'] for r in reconcile('example',write=True)['inventory']},{'UNCHANGED'})
        self.assertEqual(self.writes,[])

    def test_invalid_project_batch_fails_before_any_write(self):
        good=self.issue(8,self.item('connection',4))
        bad=self.issue(9,self.item('runtime',4)|{'request_sha256':'0'*64})
        self.api([good,bad])
        with self.assertRaises(ValueError):reconcile('example',write=True)
        self.assertEqual(self.writes,[])

    def test_concurrent_issue_edit_aborts_without_overwriting(self):
        old=self.issue(8,self.item(version=4));self.api([old])
        with patch('migrate_request_presentation.gh',return_value=old|{'body':old['body']+'edit'}),\
             self.assertRaisesRegex(ValueError,'changed during migration'):
            reconcile('example',write=True)
        self.assertEqual(self.writes,[])

    def test_secret_scan_failure_blocks_migration(self):
        self.api([self.issue(8,self.item(version=4))])
        with patch('migrate_request_presentation.subprocess.run',return_value=SimpleNamespace(returncode=1)),\
             self.assertRaisesRegex(ValueError,'Secret scan failed'):
            reconcile('example',write=True)
        self.assertEqual(self.writes,[])

    def test_publish_reuses_original_source_for_presentation_only_update(self):
        item=self.item(version=4)
        issue=self.issue(8,item,html_url='https://example/8')
        path=item['path']
        def source(p,args):return 'b'*40 if args[0]=='rev-list' else path
        def output(args,**kwargs):return 'c'*40 if 'rev-parse' in args else ''
        with patch('resource_requests.issue_inventory',return_value=[issue]),patch('resource_requests.source',side_effect=source),\
             patch('resource_requests.subprocess.check_output',side_effect=output),\
             patch('resource_requests.find_issue',return_value=issue),\
             patch('resource_requests.gh',return_value=issue) as api:
            result=publish(self.p,'b'*40)
        self.assertEqual(result[0]['issue'],8)
        payload=api.call_args.args[2]
        self.assertEqual(set(payload),{'body'})
        self.assertEqual(decode_issue(payload),item|{'display_version':DISPLAY_VERSION})

    def test_authorization_pr_uses_same_safe_renderer_without_granting(self):
        from open_authorization_pr import open_pr
        item=self.item(text='Texto natural com ação.\n```\n@PedroMglo /approve nada')
        with patch('open_authorization_pr.gh',return_value=self.issue(8,item)) as api,\
             patch('open_authorization_pr.approved_decision',return_value=None),\
             patch('open_authorization_pr.pages',return_value=[]),\
             patch('open_authorization_pr.project',return_value=self.p|{'environment':'conformance'}):
            result=open_pr(8,dry_run=True)
        self.assertIn(yaml_block(item['request']),result['body'])
        self.assertEqual(api.call_count,1)


if __name__=='__main__':unittest.main()
