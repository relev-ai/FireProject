"""Contract tests with in-process guest doubles, not hardware virtualization.

Run without pytest: python -m unittest discover -s tests -p test_vm_gateway.py -v
"""
import io
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
from fireproject.guest import create_guest_app
from fireproject.management import create_management_app
from fireproject.registry import ProjectRegistry
from fireproject.vm_gateway import VMGateway, Unavailable, seed_archive, admin_vm_path
from fireproject.vm_protocol import GUEST_TOKEN

ADMIN = {'Authorization': 'Bearer test-admin-secret'}
YAML = 'id: smoke\nsteps:\n  - id: one\n    run: python\n    args: ["-c", "print(42)"]\n'


class FakeRunner:
    """Independent real guest apps, mocked VM lifecycle, recorded guest paths."""
    def __init__(self, base):
        self.base = base
        self.clients = {}
        self.calls = []
        self.offline = False
        self.online=set()

    def control(self, runtime_id, op):
        if self.offline:
            raise Unavailable('Runner unavailable')
        if op in ('start','start-internet') and runtime_id not in self.clients:
            if op=='start-internet': self.online.add(runtime_id)
            else: self.online.discard(runtime_id)
            directory = self.base / runtime_id
            guest = create_guest_app(directory / 'projects', directory / 'state')
            self.clients[runtime_id] = TestClient(guest).__enter__()
        elif op == 'stop' and runtime_id in self.clients:
            self.clients.pop(runtime_id).__exit__(None, None, None)
        return {'state': 'running' if runtime_id in self.clients else 'stopped' if (self.base/runtime_id).exists() else 'new',
                'runtime_id': runtime_id, 'backend': 'firecracker', 'vcpu': 2, 'memory_mib': 2048,
                'disk_bytes': 10*1024**3, 'persistent': True, 'network': 'internet' if runtime_id in self.online else 'offline', 'graceful': True}

    def request(self, runtime_id, method, path, body=b'', content_type='application/json', timeout=3650):
        self.calls.append((runtime_id, method, path))
        if self.offline or runtime_id not in self.clients:
            raise Unavailable('VM stopped')
        response = self.clients[runtime_id].request(method, path, content=body, headers={
            'Authorization': 'Bearer '+GUEST_TOKEN, 'Content-Type': content_type})
        return response.status_code, response.json()

    def close(self):
        for client in self.clients.values():
            client.__exit__(None, None, None)
        self.clients.clear()


class VMGatewayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.src = self.base/'projects'
        self.src.mkdir()
        self.registry = ProjectRegistry(self.src, self.base/'hoststate')
        self.runner = FakeRunner(self.base/'mock-vms')
        self.gateway = VMGateway(self.registry, self.runner)
        self.client = TestClient(create_management_app(self.registry, 'test-admin-secret', gateway=self.gateway)).__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.runner.close()
        self.temp.cleanup()

    def register(self, project_id):
        response = self.client.post('/admin/api/v1/projects', headers=ADMIN, json={
            'id':project_id,'name':project_id.title(),'path':project_id,'create_directory':True})
        self.assertEqual(response.status_code,201,response.text)
        return '/admin/api/v1/projects/'+project_id

    def start(self, path):
        response=self.client.post(path+'/vm/start',headers=ADMIN)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['state'],'running')
        return response.json()

    def key(self,path,permissions=None):
        response=self.client.post(path+'/keys',headers=ADMIN,json={'name':'test-key','permissions':permissions})
        self.assertEqual(response.status_code,201,response.text)
        return {'Authorization':'Bearer '+response.json()['api_key']}

    def test_isolation_seed_scope_and_persistence(self):
        aa,bb=self.register('alpha'),self.register('beta')
        (self.src/'alpha'/'seed.txt').write_text('original')
        (self.src/'alpha'/'skip').symlink_to('/etc/passwd')
        # A legacy store is migrated without mutating its original DB or content.
        legacy = self.registry.project_service('alpha')
        legacy.create_pipeline(YAML)
        self.registry._services.clear()
        # Verify the gateway cannot accidentally execute on the host.
        self.registry.project_service=lambda *_: self.fail('unexpected host execution')
        ak,bk=self.key(aa),self.key(bb)
        self.assertEqual(self.client.get(aa+'/files',headers=ADMIN).status_code,409)
        self.assertEqual(self.client.post(aa+'/vm/start',headers=ak).status_code,401)
        self.assertEqual(self.start(aa)['skipped_entries'],1)
        self.start(bb)
        self.assertNotEqual(self.registry.runtime_id('alpha'),self.registry.runtime_id('beta'))
        self.assertEqual(self.client.get('/api/v1/files/content?path=seed.txt',headers=ak).json()['content'],'original')
        self.assertEqual(self.client.get('/api/v1/files/content?path=seed.txt',headers=bk).status_code,404)
        self.assertEqual(self.client.get('/api/v1/files/content?path=skip',headers=ak).status_code,404)
        self.assertEqual(self.client.get(aa+'/pipelines/smoke',headers=ADMIN).status_code,200)
        created=self.client.patch('/api/v1/files/content',headers=ak,json={'path':'inside.txt','expected_version':0,'content':'guest only'})
        self.assertEqual(created.status_code,200,created.text)
        self.assertFalse((self.src/'alpha'/'inside.txt').exists())
        self.assertEqual(self.client.get('/api/v1/files/content?path=inside.txt',headers=bk).status_code,404)
        job=self.client.post(aa+'/pipelines/smoke/runs',headers=ADMIN,json={'inputs':{},'wait_timeout_seconds':10})
        self.assertEqual(job.status_code,200,job.text)
        self.assertEqual(job.json()['status'],'succeeded')
        self.assertIn('42',job.json()['steps']['one']['stdout'])
        self.assertEqual(self.client.delete(aa,headers=ADMIN).status_code,409)
        self.assertEqual(self.client.post(aa+'/vm/stop',headers=ADMIN).status_code,200)
        self.assertEqual(self.client.get(aa+'/files',headers=ADMIN).status_code,503)
        self.start(aa)
        self.assertEqual(self.client.get('/api/v1/files/content?path=inside.txt',headers=ak).json()['content'],'guest only')
        self.assertEqual(self.client.get(aa+'/jobs/'+job.json()['id'],headers=ADMIN).json()['status'],'succeeded')
        self.assertEqual((self.src/'alpha'/'seed.txt').read_text(),'original')

    def test_permissions_fail_closed_and_registry_only(self):
        path=self.register('alpha')
        token=self.key(path,['pipelines:list','files:read'])
        self.start(path)
        self.assertEqual(self.client.get('/api/v1/pipelines',headers=token).status_code,200)
        self.assertEqual(self.client.get('/api/v1/pipelines/',headers=token).status_code,200)
        self.assertEqual(self.client.post('/api/v1/pipelines/',headers=token,json={'yaml':YAML}).status_code,403)
        self.assertEqual(self.client.get('/api/v1/tree',headers=token).status_code,200)
        self.assertEqual(self.client.patch('/api/v1/files/content',headers=token,json={'path':'x','expected_version':0,'content':'x'}).status_code,403)
        self.assertEqual(self.client.post('/api/v1/pipelines',headers=token,json={'yaml':YAML}).status_code,403)
        self.assertEqual(self.client.get(path+'/keys',headers=token).status_code,401)
        self.assertEqual(self.client.post('/internal/seed',headers=ADMIN).status_code,404)
        self.assertEqual(self.client.get(path+'/vm',headers=token).status_code,401)
        self.client.patch(path,headers=ADMIN,json={'enabled':False})
        self.assertEqual(self.client.get('/api/v1/tree',headers=token).status_code,401)
        self.assertEqual(self.client.get(path+'/files',headers=ADMIN).status_code,403)
        self.assertFalse(any('/keys' in p for _,_,p in self.runner.calls))

    def test_runner_unavailable_never_falls_back(self):
        path=self.register('alpha');self.runner.offline=True
        self.registry.project_service=lambda *_: self.fail('unexpected local service')
        self.assertEqual(self.client.get(path+'/vm',headers=ADMIN).json()['state'],'unavailable')
        self.assertEqual(self.client.post(path+'/vm/start',headers=ADMIN).status_code,503)
        self.assertEqual(self.client.get(path+'/files',headers=ADMIN).status_code,409)
        self.assertEqual(self.client.delete(path,headers=ADMIN).status_code,409)

    def test_runtime_identity_not_reused(self):
        path=self.register('alpha');original=self.registry.runtime_id('alpha')
        self.assertEqual(self.client.delete(path,headers=ADMIN).status_code,200)
        self.register('alpha')
        self.assertNotEqual(self.registry.runtime_id('alpha'),original)

    def test_guest_seed_rejects_traversal_and_no_second_import(self):
        directory=self.base/'test-guest'
        app=create_guest_app(directory/'projects',directory/'state')
        with TestClient(app) as guest:
            data=io.BytesIO()
            with tarfile.open(fileobj=data,mode='w') as archive:
                item=tarfile.TarInfo('../outside');item.size=1;archive.addfile(item,io.BytesIO(b'x'))
            auth={'Authorization':'Bearer '+GUEST_TOKEN}
            self.assertEqual(guest.post('/internal/seed',content=data.getvalue(),headers=auth).status_code,400)
            self.assertFalse((directory/'outside').exists())
            folder=self.src/'plain';folder.mkdir();(folder/'a').write_text('good')
            seed,skipped=seed_archive(folder)
            self.assertEqual(skipped,0)
            self.assertEqual(guest.post('/internal/seed',content=seed,headers=auth).status_code,200)
            (folder/'a').write_text('changed')
            again,_=seed_archive(folder)
            self.assertEqual(guest.post('/internal/seed',content=again,headers=auth).status_code,200)
            self.assertEqual((directory/'projects'/'workspace'/'a').read_text(),'good')


if __name__ == '__main__':
    unittest.main()
