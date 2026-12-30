"""Declarative dependency-aware pipeline engine. No shell invocation or eval."""
from __future__ import annotations
import asyncio
import copy
import json
import os
import re
import signal
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
import yaml
from .errors import Conflict, Forbidden, InvalidOperation, NotFound
from .storage import Store

ID_PATTERN = re.compile(r'^[a-zA-Z][a-zA-Z0-9_-]{0,63}$')
REF_PATTERN = re.compile(r'\$\{\{\s*(inputs\.[a-zA-Z_][\w-]*|steps\.[a-zA-Z][\w-]*\.(?:stdout|stderr|returncode|json|outputs\.[a-zA-Z_][\w-]*))\s*\}\}')
MAX_CAPTURE = 1024 * 1024

def now():
    return datetime.now(timezone.utc).isoformat()

SUPPORTED_TYPES = {'string', 'integer', 'number', 'boolean', 'object', 'array'}

def _value_matches(value, kind):
    if kind == 'string': return isinstance(value, str)
    if kind == 'boolean': return isinstance(value, bool)
    if kind == 'integer': return isinstance(value, int) and not isinstance(value, bool)
    if kind == 'number': return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == 'object': return isinstance(value, dict)
    if kind == 'array': return isinstance(value, list)
    return False

def _declarations(value, label, allow_from=False):
    if value is None: return {}
    if not isinstance(value, dict): raise InvalidOperation(f'{label} must be a mapping')
    for name, spec in value.items():
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z_][\w-]*', name):
            raise InvalidOperation(f'Invalid {label} name: {name}')
        if not isinstance(spec, dict) or spec.get('type') not in SUPPORTED_TYPES:
            raise InvalidOperation(f'{label}.{name} needs a supported type')
        if 'required' in spec and not isinstance(spec['required'], bool):
            raise InvalidOperation(f'{label}.{name}.required must be a boolean')
        if 'default' in spec and not _value_matches(spec['default'], spec['type']):
            raise InvalidOperation(f'Invalid default for {label}.{name}')
        if 'from' in spec and (not allow_from or not isinstance(spec['from'], str) or not REF_PATTERN.fullmatch(spec['from'])):
            raise InvalidOperation(f'{label}.{name}.from must be a supported reference')
    return value

def _check_inputs(definition, inputs):
    if not isinstance(inputs, dict): raise InvalidOperation('inputs must be an object')
    specs = _declarations(definition.get('inputs'), 'inputs')
    if not specs: return dict(inputs)  # Backward-compatible, undeclared inputs.
    supplied = dict(inputs)
    for name, spec in specs.items():
        if name not in supplied:
            if 'default' in spec: supplied[name] = copy.deepcopy(spec['default'])
            elif spec.get('required', False): raise InvalidOperation(f'Missing required input: {name}')
        elif supplied[name] is None and not spec.get('required', False):
            supplied.pop(name)
        elif not _value_matches(supplied[name], spec['type']):
            raise InvalidOperation(f'Invalid type for input {name}: expected {spec["type"]}')
    return supplied

def validate_pipeline(raw: str):
    try:
        p = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise InvalidOperation(f'Invalid YAML: {exc}')
    if not isinstance(p, dict) or not isinstance(p.get('id'), str) or not ID_PATTERN.fullmatch(p['id']):
        raise InvalidOperation('Pipeline needs a valid id')
    steps = p.get('steps')
    if not isinstance(steps, list) or not steps:
        raise InvalidOperation('steps must be a non-empty list')
    if len(steps) > 100:
        raise InvalidOperation('Maximum 100 steps')
    if p.get('visibility', 'public') not in ('public', 'internal'):
        raise InvalidOperation('visibility must be public or internal')
    _declarations(p.get('inputs'), 'inputs')
    _declarations(p.get('outputs'), 'outputs', allow_from=True)
    if 'max_parallel_steps' in p and (type(p['max_parallel_steps']) is not int or not 1 <= p['max_parallel_steps'] <= 32):
        raise InvalidOperation('max_parallel_steps must be an integer between 1 and 32')
    known = set()
    for step in steps:
        if not isinstance(step, dict) or not isinstance(step.get('id'), str) or not ID_PATTERN.fullmatch(step['id']) or step['id'] in known:
            raise InvalidOperation('Step ids must be valid and unique')
        modes = sum(bool(k in step) for k in ('run', 'script', 'pipeline'))
        if modes != 1:
            raise InvalidOperation('Each step needs exactly one of run, script or pipeline')
        if 'run' in step and (not isinstance(step['run'], str) or not step['run'].strip()):
            raise InvalidOperation('run must be a non-empty executable')
        if 'script' in step:
            if not isinstance(step['script'], str) or not step['script'].strip():
                raise InvalidOperation('script must be a non-empty Bash script')
            if step.get('shell', 'bash') != 'bash':
                raise InvalidOperation('Only Bash scripts are supported')
        if 'pipeline' in step and (not isinstance(step['pipeline'], str) or not ID_PATTERN.fullmatch(step['pipeline'])):
            raise InvalidOperation('pipeline must be a valid pipeline id')
        if 'inputs' in step and ('pipeline' not in step or not isinstance(step['inputs'], dict) or not all(isinstance(k,str) and isinstance(v,(str,int,float,bool)) or v is None for k,v in step['inputs'].items())):
            raise InvalidOperation('Pipeline step inputs must be a mapping of scalar values')
        _declarations(step.get('outputs'), f'step {step["id"]} outputs')
        if 'args' in step and 'run' not in step:
            raise InvalidOperation('args are only supported on run steps')
        if not isinstance(step.get('args', []), list) or not all(isinstance(v, (str,int,float)) for v in step.get('args', [])):
            raise InvalidOperation('args must be a list of scalar values')
        if not isinstance(step.get('env', {}), dict) or not all(isinstance(k, str) and isinstance(v, (str, int, float)) for k,v in step.get('env', {}).items()):
            raise InvalidOperation('env must be a dictionary of scalar values')
        if not isinstance(step.get('timeout_seconds', 60), (int, float)) or not 0 < step.get('timeout_seconds', 60) <= 3600:
            raise InvalidOperation('timeout_seconds must be between 1 and 3600')
        known.add(step['id'])
    # Graph is explicit when depends_on is present. Legacy serial definitions keep
    # their original execution order; graph dependencies are topologically sorted.
    ids = {step['id'] for step in steps}
    explicit = any('depends_on' in step for step in steps)
    for i, step in enumerate(steps):
        deps = step.get('depends_on', [] if explicit or i == 0 else [steps[i-1]['id']])
        if not isinstance(deps, list) or len(set(map(str, deps))) != len(deps) or any(not isinstance(x, str) or x not in ids or x == step['id'] for x in deps):
            raise InvalidOperation(f'Invalid dependencies for {step["id"]}')
        step['depends_on'] = deps
    graph = {s['id']: s['depends_on'] for s in steps}
    permanent, visiting, order = set(), set(), []
    def visit(node):
        if node in visiting:
            raise InvalidOperation('Circular dependency in pipeline')
        if node in permanent:
            return
        visiting.add(node)
        for dep in graph[node]: visit(dep)
        visiting.remove(node)
        permanent.add(node)
        order.append(node)
    for sid in graph: visit(sid)
    p['steps'] = [{s['id']: s for s in steps}[sid] for sid in order]
    # Template outputs may only reference ancestors of the current step. This
    # ensures executing a single target with its prerequisite closure is sound.
    def ancestors(node):
        found = set()
        def walk(n):
            for dep in graph[n]:
                if dep not in found:
                    found.add(dep)
                    walk(dep)
        walk(node)
        return found
    for step in p['steps']:
        allowed = ancestors(step['id'])
        for value in [str(step.get('run', step.get('script', ''))), *map(str, step.get('args', [])), *map(str, step.get('inputs', {}).values()), *map(str, step.get('env', {}).values())]:
            for ref in REF_PATTERN.findall(value):
                if ref.startswith('steps.') and ref.split('.')[1] not in allowed:
                    raise InvalidOperation(f'Step {step["id"]} references {ref} without a dependency path')
    for name, spec in (p.get('outputs') or {}).items():
        ref = REF_PATTERN.fullmatch(spec.get('from',''))
        if not ref or not ref.group(1).startswith('steps.') or ref.group(1).split('.')[1] not in graph:
            raise InvalidOperation(f'Pipeline output {name} needs a valid step reference')
    return p

class _ChildPipelineFailure(Exception):
    def __init__(self, results):
        self.results = results
        super().__init__('Nested pipeline failed')

class PipelineEngine:
    def __init__(self, root: Path, store: Store, allowed_executables: set[str] | None = None, max_job_history: int = 200):
        self.root = Path(root).resolve()
        self.store = store
        # None = unrestricted: the container image/OS defines available executables.
        # An explicit non-empty set remains supported by embedded integrations.
        self.allowed_executables = allowed_executables
        if max_job_history < 1:
            raise ValueError("max_job_history must be >= 1")
        self.max_job_history = max_job_history
        self.prune_jobs()
        self._tasks: dict[str, asyncio.Task] = {}
        self._active_steps: dict[str, set[str]] = {}
        self._processes: dict[str, set[asyncio.subprocess.Process]] = {}

    def put(self, raw: str, create_only=False):
        p = validate_pipeline(raw)
        with self.store.connection() as db:
            existing = db.execute('SELECT id FROM pipelines WHERE id=?', (p['id'],)).fetchone()
            if existing and create_only:
                raise Conflict('Pipeline already exists')
            if existing:
                db.execute('UPDATE pipelines SET yaml=?, updated_at=? WHERE id=?', (raw, now(), p['id']))
            else:
                db.execute('INSERT INTO pipelines (id,yaml,created_at,updated_at) VALUES(?,?,?,?)', (p['id'], raw, now(), now()))
        return {'id': p['id'], 'definition': p}

    def get(self, pipeline_id):
        with self.store.connection() as db:
            row = db.execute('SELECT * FROM pipelines WHERE id=?', (pipeline_id,)).fetchone()
        if not row:
            raise NotFound('Pipeline not found')
        with self.store.connection() as db:
            db.execute('UPDATE pipelines SET last_accessed_at=? WHERE id=?', (now(), pipeline_id))
        definition = validate_pipeline(row['yaml'])
        return {'id': pipeline_id, 'yaml': row['yaml'], 'definition': definition, 'visibility': definition.get('visibility','public'), 'created_at': row['created_at'], 'updated_at': row['updated_at'], 'last_accessed_at': now()}

    def list(self, include_internal=True):
        with self.store.connection() as db:
            rows = db.execute('SELECT id, yaml, created_at, updated_at, last_accessed_at FROM pipelines ORDER BY id').fetchall()
        return {'pipelines': [{'id': r['id'], 'description': (yaml.safe_load(r['yaml']) or {}).get('description',''),
                               'step_count': len((yaml.safe_load(r['yaml']) or {}).get('steps', [])),
                               'created_at': r['created_at'], 'updated_at': r['updated_at'],
                               'visibility': (yaml.safe_load(r['yaml']) or {}).get('visibility','public'),
                               'last_accessed_at': r['last_accessed_at']} for r in rows
                               if include_internal or (yaml.safe_load(r['yaml']) or {}).get('visibility','public') == 'public']}

    def delete(self, pipeline_id):
        with self.store.connection() as db:
            count = db.execute('DELETE FROM pipelines WHERE id=?', (pipeline_id,)).rowcount
        if count == 0:
            raise NotFound('Pipeline not found')
        return {'deleted': True, 'id': pipeline_id}

    def _job(self, job_id):
        with self.store.connection() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row:
            raise NotFound('Job not found')
        result = dict(row)
        result['inputs'] = json.loads(result.pop('inputs_json'))
        result['steps'] = json.loads(result.pop('results_json'))
        result['definition'] = yaml.safe_load(result.pop('pipeline_yaml'))
        result['outputs'] = json.loads(result.pop('outputs_json', None) or '{}')
        result['active_steps'] = json.loads(result.pop('active_steps_json', None) or '[]')
        return result

    def list_jobs(self, limit=200):
        with self.store.connection() as db:
            rows = db.execute('SELECT id FROM jobs ORDER BY created_at DESC LIMIT ?', (limit,)).fetchall()
        return {'jobs': [self._job(row['id']) for row in rows]}

    def prune_jobs(self):
        """Audit retention: completed jobs are never automatically deleted."""
        return None

    def _resolve_definition(self, pipeline_id, stack=()):
        """Freeze referenced definitions before launching a job. Reject missing/cyclic calls."""
        if pipeline_id in stack:
            raise InvalidOperation('Recursive pipeline invocation: ' + ' -> '.join((*stack, pipeline_id)))
        if len(stack) >= 10:
            raise InvalidOperation('Maximum nested pipeline depth (10) exceeded')
        definition = copy.deepcopy(self.get(pipeline_id)['definition'])
        for step in definition['steps']:
            if 'pipeline' in step:
                step['_resolved_pipeline'] = self._resolve_definition(step['pipeline'], (*stack, pipeline_id))
        return definition

    def start(self, pipeline_id, inputs=None, target_step=None, allow_internal=False):
        inputs = {} if inputs is None else inputs
        if not isinstance(inputs, dict):
            raise InvalidOperation('inputs must be an object')
        definition_object = self._resolve_definition(pipeline_id)
        inputs = _check_inputs(definition_object, inputs)
        if definition_object.get('visibility', 'public') == 'internal' and not allow_internal:
            raise Forbidden('Internal pipelines cannot be launched directly with a project token')
        if target_step:
            by_id = {x['id']: x for x in definition_object['steps']}
            if target_step not in by_id:
                raise InvalidOperation('Unknown target step')
            needed = set()
            def collect(node):
                if node in needed: return
                needed.add(node)
                for dep in by_id[node].get('depends_on', []): collect(dep)
            collect(target_step)
            definition_object['steps'] = [step for step in definition_object['steps'] if step['id'] in needed]
            # Partial runs do not promise full-pipeline output contracts.
            definition_object.pop('outputs', None)
        job_id = str(uuid.uuid4())
        snapshot = yaml.safe_dump(definition_object, allow_unicode=True, sort_keys=False)
        with self.store.connection() as db:
            db.execute('INSERT INTO jobs (id,pipeline_id,pipeline_yaml,status,inputs_json,results_json,error,created_at,started_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?)', (job_id, pipeline_id, snapshot, 'queued', json.dumps(inputs), '{}', None, now(), None, None))
        self._tasks[job_id] = asyncio.create_task(self._run(job_id, definition_object, inputs))
        return self._job(job_id)

    def _update(self, job_id, **fields):
        if not fields:
            return
        with self.store.connection() as db:
            db.execute('UPDATE jobs SET '+ ', '.join(f'{key}=?' for key in fields)+' WHERE id=?', (*fields.values(), job_id))

    def _reference(self, ref, inputs, results):
        parts = ref.split('.')
        if parts[0] == 'inputs':
            if parts[1] not in inputs:
                raise InvalidOperation(f'Missing input: {parts[1]}')
            return inputs[parts[1]]
        result = results.get(parts[1])
        if result is None: raise InvalidOperation(f'Missing output from step: {parts[1]}')
        if parts[2] == 'outputs':
            name = parts[3]
            if name not in result.get('outputs', {}):
                raise InvalidOperation(f'Missing declared output: {parts[1]}.{name}')
            return result['outputs'][name]
        if parts[2] == 'json':
            try: return json.loads(result['stdout'])
            except (ValueError, KeyError): raise InvalidOperation('Step stdout is not valid JSON')
        return result[parts[2]]

    def _interpolate(self, value, inputs, results, preserve_type=False):
        if not isinstance(value, str): return value if preserve_type else str(value)
        whole = REF_PATTERN.fullmatch(value)
        if whole:
            result = self._reference(whole.group(1), inputs, results)
            if preserve_type: return result
            return json.dumps(result, ensure_ascii=False) if isinstance(result, (dict,list)) else str(result)
        def resolve(match):
            item = self._reference(match.group(1), inputs, results)
            return json.dumps(item, ensure_ascii=False) if isinstance(item, (dict,list)) else str(item)
        rendered = REF_PATTERN.sub(resolve, value)
        if '${{' in rendered: raise InvalidOperation('Unsupported template expression')
        return rendered

    def _collect_outputs(self, spec, values):
        if not spec: return dict(values)
        result = {}
        for name, declaration in spec.items():
            if name not in values:
                if 'default' in declaration:
                    result[name] = copy.deepcopy(declaration['default'])
                elif declaration.get('required', True):
                    raise InvalidOperation(f'Missing required output: {name}')
                continue
            value = values[name]
            if not _value_matches(value, declaration['type']):
                raise InvalidOperation(f'Invalid output type for {name}: expected {declaration["type"]}')
            result[name] = value
        return result

    def _pipeline_outputs(self, definition, inputs, results):
        output = {}
        for name, spec in (definition.get('outputs') or {}).items():
            output[name] = self._interpolate(spec['from'], inputs, results, preserve_type=True)
        return self._collect_outputs(definition.get('outputs'), output)

    def _interpolate_args(self, values, inputs, results):
        """Omit optional input placeholders that occupy a whole argv element.

        A missing/None/empty input in ``${{ inputs.name }}`` means "no argument".
        Literal empty argv entries and missing inputs within larger strings retain
        their previous behaviour (no implicit shell splitting or substitution).
        """
        args = []
        for value in values:
            placeholder = REF_PATTERN.fullmatch(str(value))
            if placeholder and placeholder.group(1).startswith('inputs.'):
                name = placeholder.group(1).split('.', 1)[1]
                if name not in inputs or inputs[name] is None or inputs[name] == '':
                    continue
            args.append(self._interpolate(value, inputs, results))
        return args

    async def _execute_one(self, job_id, step, inputs, results, prefix, inherited_env, parent_cwd, semaphore):
        sid = step['id']
        env = {**{k: os.environ[k] for k in ('PATH', 'HOME', 'MAMBA_ROOT_PREFIX', 'MAMBA_EXE', 'LANG', 'LC_ALL', 'SYSTEMROOT', 'WINDIR') if k in os.environ},
               **(inherited_env or {}), **{k: self._interpolate(v, inputs, results) for k,v in step.get('env', {}).items()}}
        cwd = ((parent_cwd or self.root) / step.get('cwd', '.')).resolve()
        if not cwd.is_relative_to(self.root) or not cwd.is_dir():
            raise Forbidden('Step working directory outside project or does not exist')
        if 'pipeline' in step:
            child_inputs = {k: self._interpolate(v, inputs, results, preserve_type=True) if v is not None else None
                            for k,v in step['inputs'].items()} if 'inputs' in step else dict(inputs)
            child = step['_resolved_pipeline']
            try:
                invoke = self._execute_steps(job_id, child, _check_inputs(child, child_inputs), prefix+sid+'.', env, cwd, semaphore)
                if 'timeout_seconds' in step:
                    children = await asyncio.wait_for(invoke, timeout=float(step['timeout_seconds']))
                else:
                    children = await invoke
                returncode = 0
            except _ChildPipelineFailure as exc:
                children = exc.results
                returncode = next((v['returncode'] for v in children.values() if v['returncode'] != 0), 1)
            except asyncio.TimeoutError:
                await self._terminate(job_id)
                raise InvalidOperation(f'Subpipeline {prefix}{sid} timed out')
            out = '\n'.join(v.get('stdout','') for v in children.values())[:MAX_CAPTURE]
            err = '\n'.join(v.get('stderr','') for v in children.values())[:MAX_CAPTURE]
            values = self._pipeline_outputs(child, child_inputs, children) if returncode == 0 else {}
            return {'invocation': {'kind':'pipeline', 'pipeline':step['pipeline'], 'inputs':child_inputs, 'cwd':str(cwd.relative_to(self.root))}, 'returncode':returncode, 'stdout':out, 'stderr':err, 'stdout_truncated':False,
                    'stderr_truncated':False, 'pipeline':step['pipeline'], 'steps':children,
                    'outputs':self._collect_outputs(step.get('outputs'), values) if returncode == 0 else {}}
        if 'script' in step:
            run, args = 'bash', ['--noprofile', '--norc', '-c', self._interpolate(step['script'],inputs,results)]
        else:
            run = self._interpolate(step['run'],inputs,results)
            args = self._interpolate_args(step.get('args',[]),inputs,results)
        if self.allowed_executables is not None and run not in self.allowed_executables:
            raise Forbidden(f'Executable not allowed: {run}')
        # Output channel is a per-step temporary JSON file, independent of stdout.
        with tempfile.TemporaryDirectory(prefix='fireproject-outputs-') as scratch:
            output_path = Path(scratch)/'outputs.json'
            env['FIREPROJECT_OUTPUT_FILE'] = env['WKFS_OUTPUT_FILE'] = str(output_path)
            async with semaphore:
                proc = await asyncio.create_subprocess_exec(run,*args,cwd=str(cwd),env=env,
                      stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,
                      start_new_session=(os.name=='posix'))
                self._processes.setdefault(job_id,set()).add(proc)
                try:
                    stdout,stderr = await asyncio.wait_for(proc.communicate(),timeout=float(step.get('timeout_seconds',60)))
                except asyncio.TimeoutError:
                    await self._terminate(job_id)
                    raise InvalidOperation(f'Step {prefix}{sid} timed out')
                except asyncio.CancelledError:
                    await self._terminate_process(proc)
                    raise
                finally:
                    self._processes.get(job_id,set()).discard(proc)
            values={}
            if output_path.exists() and proc.returncode == 0:
                if output_path.stat().st_size > MAX_CAPTURE: raise InvalidOperation(f'Outputs too large: {prefix}{sid}')
                try: values=json.loads(output_path.read_text(encoding='utf-8'))
                except (ValueError,UnicodeError): raise InvalidOperation(f'Invalid JSON outputs in step {prefix}{sid}')
                if not isinstance(values,dict): raise InvalidOperation('Outputs JSON must be an object')
            return {'invocation': {'kind':'script' if 'script' in step else 'executable', 'argv': [run,*args] if 'script' not in step else ['bash','--noprofile','--norc','-c','<script>'], 'script': args[-1] if 'script' in step else None, 'cwd':str(cwd.relative_to(self.root))}, 'returncode':proc.returncode,'stdout':stdout[:MAX_CAPTURE].decode(errors='replace'),
                    'stderr':stderr[:MAX_CAPTURE].decode(errors='replace'),
                    'stdout_truncated':len(stdout)>MAX_CAPTURE,'stderr_truncated':len(stderr)>MAX_CAPTURE,
                    'outputs':self._collect_outputs(step.get('outputs'), values) if proc.returncode==0 else {}}

    async def _execute_one_audited(self, job_id, step, inputs, results, prefix, inherited_env, parent_cwd, semaphore):
        """Capture per-step timings and failed invocations for audit, including exceptions."""
        started = now()
        try:
            result = await self._execute_one(job_id, step, inputs, results, prefix, inherited_env, parent_cwd, semaphore)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            result = {'returncode':1, 'stdout':'', 'stderr':str(exc),
                      'stdout_truncated':False, 'stderr_truncated':False, 'outputs':{},
                      'invocation':{'kind':'unresolved', 'step_spec':{k:v for k,v in step.items() if not k.startswith('_')}}}
        result['started_at'] = started
        result['finished_at'] = now()
        return result

    async def _execute_steps(self, job_id, definition, inputs, prefix='', inherited_env=None, parent_cwd=None, semaphore=None):
        """DAG scheduler. Ready nodes run concurrently up to the configured limit.

        Old definitions remain serial: their default max_parallel_steps is 1.
        A shared semaphore limits running OS processes across nested pipelines.
        """
        inputs = _check_inputs(definition, inputs)
        if semaphore is None:
            semaphore = asyncio.Semaphore(definition.get('max_parallel_steps',1))
        max_ready = definition.get('max_parallel_steps',1)
        by_id = {s['id']:s for s in definition['steps']}
        results = {}
        pending = dict(by_id)
        running = {}
        failed = False
        order = list(by_id)
        try:
            while pending or running:
                while len(running) < max_ready and not failed:
                    ready = next((sid for sid in order if sid in pending and all(d in results for d in by_id[sid]['depends_on'])),None)
                    if ready is None: break
                    step=pending.pop(ready)
                    snapshot = dict(results)
                    running[ready] = asyncio.create_task(self._execute_one_audited(job_id,step,inputs,snapshot,prefix,inherited_env,parent_cwd,semaphore))
                    active = self._active_steps.setdefault(job_id,set())
                    active.add(prefix+ready)
                    self._update(job_id,current_step=prefix+ready,active_steps_json=json.dumps(sorted(active)))
                if not running:
                    if failed: break
                    raise InvalidOperation('Pipeline has unresolved dependencies')
                done,_ = await asyncio.wait(running.values(),return_when=asyncio.FIRST_COMPLETED)
                for sid in [sid for sid in order if sid in running and running[sid] in done]:
                    task=running.pop(sid)
                    active=self._active_steps.setdefault(job_id,set())
                    active.discard(prefix+sid)
                    self._update(job_id,active_steps_json=json.dumps(sorted(active)))
                    try:
                        entry=task.result()
                    except asyncio.CancelledError: raise
                    except Exception as exc:
                        entry={'returncode':1,'stdout':'','stderr':str(exc),'outputs':{},
                               'stdout_truncated':False,'stderr_truncated':False}
                    results[sid]=entry
                    if not prefix:
                        self._update(job_id,results_json=json.dumps(results))
                    # A failure stops scheduling new nodes but lets already running branches finish.
                    if entry['returncode'] != 0 and not by_id[sid].get('continue_on_error',False):
                        failed = True
            if failed:
                raise _ChildPipelineFailure(results)
            return results
        except asyncio.CancelledError:
            for task in running.values(): task.cancel()
            await asyncio.gather(*running.values(),return_exceptions=True)
            raise
        finally:
            # Avoid orphaned scheduled step tasks if an unexpected error occurs.
            for sid, task in running.items():
                self._active_steps.setdefault(job_id,set()).discard(prefix+sid)
                if not task.done(): task.cancel()
            if running: self._update(job_id,active_steps_json=json.dumps(sorted(self._active_steps.get(job_id,set()))))
            if running: await asyncio.gather(*running.values(),return_exceptions=True)

    async def _run(self, job_id, definition, inputs):
        self._active_steps[job_id]=set()
        self._update(job_id, status='running', started_at=now())
        try:
            results = await self._execute_steps(job_id, definition, inputs)
            outputs = self._pipeline_outputs(definition, inputs, results)
            self._update(job_id, status='succeeded', outputs_json=json.dumps(outputs), current_step=None, finished_at=now())
        except _ChildPipelineFailure as exc:
            broken = next(((k,v) for k,v in exc.results.items() if v['returncode'] != 0), None)
            message = (broken[1].get('stderr') if broken else None) or ('Step '+broken[0]+' exited with code '+str(broken[1]['returncode']) if broken else 'Step failed')
            self._update(job_id, status='failed', error=message, current_step=None, finished_at=now())
        except asyncio.CancelledError:
            await self._terminate(job_id)
            self._update(job_id, status='cancelled', current_step=None, finished_at=now())
            raise
        except Exception as exc:
            self._update(job_id, status='failed', error=str(exc), current_step=None, finished_at=now())
        finally:
            self._tasks.pop(job_id, None)
            self._active_steps.pop(job_id, None)
            self._update(job_id,active_steps_json='[]')
            self.prune_jobs()

    async def _terminate_process(self, proc):
        if proc.returncode is not None: return
        try:
            if os.name == 'posix': os.killpg(proc.pid,signal.SIGTERM)
            else: proc.terminate()
            await asyncio.wait_for(proc.wait(),timeout=2)
        except (ProcessLookupError, asyncio.TimeoutError):
            if proc.returncode is None:
                try:
                    if os.name == 'posix': os.killpg(proc.pid,signal.SIGKILL)
                    else: proc.kill()
                except ProcessLookupError: pass
                await proc.wait()

    async def _terminate(self, job_id):
        await asyncio.gather(*(self._terminate_process(proc) for proc in list(self._processes.get(job_id,()))))

    def job(self, job_id):
        return self._job(job_id)

    async def cancel(self, job_id):
        j = self._job(job_id)
        if j['status'] in ('succeeded', 'failed', 'cancelled', 'interrupted'):
            raise Conflict('Job already terminated')
        task = self._tasks.get(job_id)
        if task:
            self._update(job_id, status='cancelling')
            task.cancel()
        else:
            self._update(job_id, status='cancelled', finished_at=now())
            # Do not prune here: callers still need this freshly-cancelled job.
        return self._job(job_id)

    async def wait(self, job_id, timeout_seconds=60):
        if not (0 < timeout_seconds <= 3600):
            raise InvalidOperation('timeout_seconds must be in (0,3600]')
        self._job(job_id)
        task = self._tasks.get(job_id)
        if task:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout_seconds)
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                # Cancellation is a valid job outcome.
                pass
        return self._job(job_id)

    def delete_job(self, job_id):
        self._job(job_id)
        raise Forbidden("Job history is immutable; cancellation is permitted")
