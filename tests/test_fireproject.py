"""Integration with real API and pipeline execution, simulated microVMs."""
from unittest.mock import patch
import os

from fastapi.testclient import TestClient
import pytest

import test_vm_gateway as fixtures
from fireproject.management import create_management_app
from fireproject.network import Network, policy

BASE = '/admin/api/v1/projects'
ADMIN = fixtures.ADMIN


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv('FP_VM_ALLOW_INTERNET', 'true')
    fixture = fixtures.VMGatewayTests()
    fixture.setUp()
    try:
        yield fixture
    finally:
        fixture.tearDown()


def create(app, templates, network='offline'):
    result = app.client.post(BASE, headers=ADMIN, json={
        'id': 'media', 'name': 'Media', 'path': 'media', 'create_directory': True,
        'templates': templates, 'network': network})
    assert result.status_code == 201, result.text
    return BASE+'/media'


def run(app, path, key, inputs=None):
    result = app.client.post(path+'/pipelines/'+key+'/runs', headers=ADMIN,
                             json={'inputs': inputs or {}, 'wait_timeout_seconds': 10})
    assert result.status_code == 200, result.text
    return result.json()


def test_templates_round_trip(app):
    path = create(app, ['bash','git','micromamba','ffmpeg'])
    assert app.start(path)['network'] == 'offline'
    pipelines = app.client.get(path+'/pipelines', headers=ADMIN).json()['pipelines']
    assert {p['id'] for p in pipelines} == {'git','bash','micromamba','ffmpeg'}
    assert all(p['visibility'] == 'internal' for p in pipelines)
    assert app.client.get('/api/v1/pipelines', headers=app.key(path)).json()['pipelines'] == []
    job = run(app, path, 'bash', {'comando': 'echo test123'})
    assert job['steps']['main']['stdout'].strip() == 'test123'
    assert run(app, path, 'git')['status'] == 'succeeded'
    assert app.client.delete(path+'/pipelines/git', headers=ADMIN).is_success
    assert app.client.post(path+'/vm/stop', headers=ADMIN).is_success
    app.start(path)
    assert app.client.get(path+'/pipelines/git', headers=ADMIN).status_code == 404
    response = app.client.post(path+'/templates', headers=ADMIN, json={'templates':['git','bash']})
    assert response.json() == {'added':['git'], 'existing':['bash']}


def test_mamba_argv(app, monkeypatch):
    # Exercise the actual YAML, validation, interpolation and Bash logic without a network.
    mamba = app.base/'micromamba'
    mamba.write_text('#!/bin/sh\necho "$@"\n')
    mamba.chmod(0o755)
    monkeypatch.setenv('PATH', str(app.base)+os.pathsep+os.environ['PATH'])
    monkeypatch.setenv('MAMBA_ROOT_PREFIX', str(app.base))
    path = create(app, ['micromamba'])
    app.start(path)
    job = run(app, path, 'micromamba')
    assert job['status'] == 'succeeded', job
    assert 'create -y -n video -c conda-forge ffmpeg' in job['steps']['main']['stdout']
    (app.base/'envs/video/conda-meta').mkdir(parents=True)
    job = run(app, path, 'micromamba', {'packages':'python=3.12 numpy'})
    assert 'install -y -n video -c conda-forge python=3.12 numpy' in job['steps']['main']['stdout']
    for value in ('-f', 'foo && id', 'foo;id', '$(id)'):
        assert run(app, path, 'micromamba', {'packages':value})['status'] == 'failed'


@pytest.mark.parametrize('bad', [['bash','bash'], ['custom']])
def test_bad_templates_create_nothing(app, bad):
    response = app.client.post(BASE, headers=ADMIN, json={
        'id':'bad','name':'Bad','path':'bad','create_directory':True,'templates':bad})
    assert response.status_code == 400
    assert not (app.src/'bad').exists()


def test_policy_change(app):
    path = create(app, [], 'internet')
    assert app.start(path)['network'] == 'internet'
    change = {'network':'offline'}
    assert app.client.patch(path, headers=ADMIN, json=change).status_code == 409
    app.client.post(path+'/vm/stop', headers=ADMIN)
    assert app.client.patch(path, headers=ADMIN, json=change).is_success
    assert app.start(path)['network'] == 'offline'


def test_server_can_deny_internet(app, monkeypatch):
    monkeypatch.setenv('FP_VM_ALLOW_INTERNET','false')
    with TestClient(create_management_app(app.registry, 'test-admin-secret', gateway=app.gateway)) as client:
        project = {'id':'aa','name':'A','path':'aa','create_directory':True}
        assert client.post(BASE,headers=ADMIN,json={**project,'network':'internet'}).status_code == 403
        assert client.post(BASE,headers=ADMIN,json=project).json()['network'] == 'offline'
        assert client.patch(BASE+'/aa',headers=ADMIN,json={'network':'internet'}).status_code == 403
    with patch.object(Network,'run') as command:
        net = Network(11001)
        with pytest.raises(RuntimeError):
            net.attach('one',{})
        command.assert_not_called()


def test_firewall():
    rules = policy([1,4], '1.1.1.1', '443,80', '8.8.8.0/24')
    for subnet in ('10.0.0.0/8','169.254.0.0/16','8.8.8.0/24','172.16.0.0/12'):
        assert rules.index(subnet) < rules.index('tcp dport')
    assert 'iifname "fpvm*" drop' in rules
    assert 'policy drop' in rules
    assert 'iifname "fpvm1" oifname "eth0" ip saddr 10.77.0.6 tcp dport { 80, 443 }' in rules
    assert 'ip saddr 10.77.0.18 ip daddr 1.1.1.1 udp dport 53' in rules
    assert 'fpvm0' not in rules
    for args in [('127.0.0.1','80',''),('1.1.1.1','65536',''),('1.1.1.1','443','bad')]:
        with pytest.raises(ValueError):
            policy([1], *args)


def test_global_deny_overrides_existing_preference(app, monkeypatch):
    path = create(app, [], 'internet')
    monkeypatch.setenv('FP_VM_ALLOW_INTERNET','false')
    gateway = fixtures.VMGateway(app.registry, app.runner)
    assert gateway.status('media')['network'] == 'offline'
    assert gateway.start('media')['network'] == 'offline'
    assert app.client.get(path, headers=ADMIN).json()['network'] == 'internet'
