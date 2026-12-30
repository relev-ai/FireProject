/* FireProject Studio: dependency graph editor and administrator terminal multiplexer.
   Deliberately no framework/CDN dependency; all network calls go through the app API. */
(() => {
'use strict';
const $ = id => document.getElementById(id);
const el=(tag,cls='',txt='')=>{const n=document.createElement(tag);if(cls)n.className=cls;n.textContent=txt;return n;};
const state={ctx:null,steps:[],selected:null,locations:new Map(),viewOnly:false,jobId:null,job:null,edit:false,inputs:{},connecting:null};
let currentJobPoll=null;let terminalAllowed=false;
function message(m){$('graph-message').textContent=m;}
function find(id){return state.steps.find(s=>s.id===id);}
function dependsOn(start, target, seen=new Set()){
 if(start===target)return true;
 if(seen.has(start))return false;
 seen.add(start);
 return (find(start)?.depends_on||[]).some(dep=>dependsOn(dep,target,seen));
}
function connect(source,target){
 if(source===target||dependsOn(source,target)){message('No se permite conectar: la relación crearía un ciclo.');return false;}
 const node=find(target);if(!node)return false;
 node.depends_on=[...new Set([...(node.depends_on||[]),source])];
 message('✓ Conectados: '+source+' → '+target);return true;
}
function boardPoint(event){const b=$('graph-board'),r=b.getBoundingClientRect();return {x:event.clientX-r.left+b.scrollLeft,y:event.clientY-r.top+b.scrollTop};}
function previewConnection(source,e){const p=state.locations.get(source);if(!p)return;
 const pt=boardPoint(e),x=p.x+215,y=p.y+43;
 const svg=$('graph-edges');let line=svg.querySelector('.graph-connecting');
 if(!line){line=document.createElementNS('http://www.w3.org/2000/svg','path');line.classList.add('graph-connecting');svg.append(line);}
 const mid=Math.max(40,Math.abs(pt.x-x)*.45);
 line.setAttribute('d',`M ${x} ${y} C ${x+mid} ${y}, ${pt.x-mid} ${pt.y}, ${pt.x} ${pt.y}`);
}
function clearPreview(){document.querySelector('#graph-edges .graph-connecting')?.remove();}

function pos(s,i){let p=state.locations.get(s.id);if(!p){p={x:70+(i%3)*285,y:110+Math.floor(i/3)*195};state.locations.set(s.id,p);}return p;}
function edges(){const svg=$('graph-edges');svg.replaceChildren();for(const s of state.steps){for(const dep of s.depends_on||[]){const a=state.locations.get(dep),b=state.locations.get(s.id);if(!a||!b)continue;const path=document.createElementNS('http://www.w3.org/2000/svg','path');const x1=a.x+215,y1=a.y+43,x2=b.x,y2=b.y+43;const mid=Math.max(55,Math.abs(x2-x1)*.50);path.setAttribute('d',`M ${x1} ${y1} C ${x1+mid} ${y1}, ${x2-mid} ${y2}, ${x2} ${y2}`);path.setAttribute('stroke','#8982d6');path.setAttribute('stroke-width','2.3');path.setAttribute('fill','none');svg.append(path);}}}
function stepLabel(s){return s.script!==undefined?'⌘ Script Bash · '+s.script.split('\n')[0]:s.pipeline!==undefined?'◇ Pipeline · '+(s.pipeline||'Selecciona un pipeline…'):s.commandDraft||[s.run,...(s.args||[])].filter(x=>x!=null).join(' ');}
function nodeStatus(id){if(!state.job)return '';if(state.job.steps?.[id])return state.job.steps[id].returncode===0?'success':'failed';if(state.job.status==='running'){return (state.job.current_step===id||String(state.job.current_step||'').startsWith(id+'.'))?'running':'';}if(state.job.status==='failed'&&state.job.current_step===id)return 'failed';return '';}
function render(){const host=$('graph-nodes');host.replaceChildren();state.steps.forEach((s,i)=>{const p=pos(s,i);const n=el('div','graph-node'+(state.selected===s.id?' active':'')+' '+nodeStatus(s.id));n.style.left=p.x+'px';n.style.top=p.y+'px';n.append(el('b','',s.name||s.id),el('small','',stepLabel(s)));if(state.job?.steps?.[s.id])n.append(el('div','node-status','✔ Finalizado · '+state.job.steps[s.id].returncode));else if(nodeStatus(s.id)==='running')n.append(el('div','node-status','◉ Ejecutando…'));const input=el('span','graph-port in');input.title='Entrada de dependencia';
const output=el('span','graph-port out');output.title='Arrastrar una conexión desde aquí';
output.onpointerdown=e=>{if(state.viewOnly)return;e.preventDefault();e.stopPropagation();
 state.connecting={source:s.id,pointerId:e.pointerId};output.setPointerCapture(e.pointerId);previewConnection(s.id,e);
 message('Arrastra la conexión a la entrada de otro nodo y suelta.');};
output.onpointermove=e=>{if(state.connecting?.pointerId!==e.pointerId)return;previewConnection(s.id,e);};
output.onpointerup=e=>{if(state.connecting?.pointerId!==e.pointerId)return;
 const target=document.elementFromPoint(e.clientX,e.clientY)?.closest('.graph-node');
 const port=document.elementFromPoint(e.clientX,e.clientY)?.closest('.graph-port.in');
 const to=target?.dataset.stepId;state.connecting=null;clearPreview();
 if(port&&to&&connect(s.id,to)){render();}else if(!port){message('Conexión cancelada. Suelta sobre el puerto izquierdo de otro nodo.');}
};
output.onpointercancel=()=>{state.connecting=null;clearPreview();};
n.dataset.stepId=s.id;n.append(input,output);
let down=null;n.onpointerdown=e=>{if(e.target.closest('button')||state.viewOnly)return;state.selected=s.id;down={x:e.clientX,y:e.clientY,origX:p.x,origY:p.y};n.setPointerCapture(e.pointerId);renderInspector();};n.onpointermove=e=>{if(!down)return;p.x=Math.max(8,down.origX+e.clientX-down.x);p.y=Math.max(25,down.origY+e.clientY-down.y);n.style.left=p.x+'px';n.style.top=p.y+'px';edges();};n.onpointerup=()=>{down=null;};n.onclick=e=>{if(e.target.closest('button'))return;state.selected=s.id;renderInspector();host.querySelectorAll('.graph-node').forEach(z=>z.classList.remove('active'));n.classList.add('active');};host.append(n);});edges();renderInspector();}
function field(parent,label,value,onchange,multi=false){const l=el('label','',label),input=document.createElement(multi?'textarea':'input');input.value=value||'';input.disabled=state.viewOnly;input.oninput=e=>onchange(e.target.value);l.append(input);parent.append(l);return input;}
function inspectorDeps(parent,s){const deps=el('div');deps.append(el('strong','','Depende de'));for(const other of state.steps.filter(x=>x.id!==s.id)){const label=el('label','check'),cb=document.createElement('input');cb.type='checkbox';cb.checked=!!s.depends_on?.includes(other.id);cb.disabled=state.viewOnly;cb.onchange=()=>{if(cb.checked){if(!connect(other.id,s.id)){cb.checked=false;return;}}else s.depends_on=(s.depends_on||[]).filter(x=>x!==other.id);render();};label.append(cb,document.createTextNode(other.name||other.id));deps.append(label);}parent.append(deps);}
function renderInspector(){
 const host=$('graph-inspector');host.replaceChildren();const s=find(state.selected);
 if(!s){
  host.append(el('h3','','Contratos y paralelismo'),el('p','','Define entradas, salidas y cuántas ramas independientes pueden ejecutarse a la vez.'));
  if(!state.ctx||state.viewOnly)return;
  const spec=state.ctx.getSchema(), max=field(host,'Máximo de pasos paralelos (1–32)',String(spec.max_parallel_steps||1),v=>{if(/^\d+$/.test(v)&&+v>=1&&+v<=32)spec.max_parallel_steps=+v;});max.type='number';max.min=1;max.max=32;
  function jsonMapping(label,key){const ed=field(host,label,JSON.stringify(spec[key]||{},null,2),v=>{try{const o=JSON.parse(v);if(!o||Array.isArray(o)||typeof o!=='object')throw Error();spec[key]=o;ed.style.borderColor='';}catch{ed.style.borderColor='#d8565f';}},true);ed.rows=8;ed.spellcheck=false;}
  jsonMapping('Inputs · JSON Schema simplificado','inputs');jsonMapping('Outputs · nombre, tipo y referencia from','outputs');
  host.append(el('p','','Ejemplo de input: {"year":{"type":"integer","required":true}}'));
  host.append(el('p','','Ejemplo de output: {"total":{"type":"number","from":"${{ steps.calc.outputs.total }}"}}'));
  return;
 }
 host.append(el('h3','',s.name||s.id),el('p','','Configura este paso sin salir del grafo.')); 
 field(host,'Nombre visible',s.name||s.id,v=>{s.name=v;renderNodesOnly();});
 field(host,'ID del paso',s.id,v=>{if(!/^[A-Za-z][A-Za-z0-9_-]*$/.test(v)||state.steps.some(x=>x!==s&&x.id===v))return;const old=s.id;s.id=v;state.selected=v;for(const item of state.steps)item.depends_on=(item.depends_on||[]).map(d=>d===old?v:d);state.locations.set(v,state.locations.get(old));state.locations.delete(old);renderNodesOnly();});
 const kind=el('label','step-kind','Tipo de paso'),sel=document.createElement('select');
 for(const [key,label] of [['run','Ejecutable + argumentos'],['script','Script Bash completo'],['pipeline','Invocar otro pipeline']])sel.add(new Option(label,key));
 sel.value=s.script!==undefined?'script':s.pipeline!==undefined?'pipeline':'run';sel.disabled=state.viewOnly;
 sel.onchange=()=>{const type=sel.value;delete s.script;delete s.pipeline;delete s.commandDraft;
  if(type==='script'){s.script='set -euo pipefail\n\necho "Hola desde Bash"';delete s.run;delete s.args;}
  if(type==='pipeline'){s.pipeline='';delete s.run;delete s.args;s.inputs={};}
  if(type==='run'){s.run='python';s.args=['--version'];}
  render();};kind.append(sel);host.append(kind);
 if(sel.value==='script'){
   const editor=field(host,'Script Bash · admite variables, funciones, pipes, condiciones y bucles',s.script||'',v=>{s.script=v;renderNodesOnly();},true);
   editor.rows=12;editor.spellcheck=false;editor.style.minHeight='230px';
   host.append(el('p','','Se ejecuta con bash --noprofile --norc -c y dentro del proyecto.'));
 }else if(sel.value==='pipeline'){
   const l=el('label','','Pipeline existente'),picker=document.createElement('select');picker.disabled=state.viewOnly;
   picker.add(new Option('Selecciona un pipeline…',''));
   if(s.pipeline)picker.add(new Option(s.pipeline,s.pipeline));picker.value=s.pipeline||'';
   const bridge=window.FIREPROJECTStudioConnect;
   bridge?.getPipelines?.().then(data=>{if(!picker.isConnected)return;
     const original=picker.value;picker.replaceChildren(new Option('Selecciona un pipeline…',''));
     (data.pipelines||[]).filter(x=>x.id!==state.ctx?.pipelineId).forEach(x=>picker.add(new Option(x.id+(x.visibility==='internal'?' · Interno':''),x.id)));
     picker.value=original;
   }).catch(()=>{});
   picker.onchange=()=>{s.pipeline=picker.value;renderNodesOnly();};l.append(picker);host.append(l);
   const values=field(host,'Inputs del subpipeline · JSON (opcional)',JSON.stringify(s.inputs||{},null,2),v=>{try{const obj=JSON.parse(v||'{}');if(!obj||Array.isArray(obj)||typeof obj!=='object')throw Error();s.inputs=obj;values.style.borderColor='';}catch{values.style.borderColor='#df6161';}},true);
   host.append(el('p','','Sin mapeo, el pipeline hijo recibe los inputs del padre. Usa la referencia inputs.nombre entre dobles llaves en los valores.'));
 }else{
   field(host,'Ejecutable y argumentos',stepLabel(s),v=>{s.commandDraft=v;renderNodesOnly();});
   host.append(el('p','','Este modo no interpreta Bash. Para scripts multilinea, selecciona Script Bash.'));
 }
 const adv=document.createElement('details'),summary=el('summary','','Configuración avanzada');adv.append(summary);
 field(adv,'Directorio de trabajo',s.cwd||'.',v=>s.cwd=v);
 field(adv,'Timeout (segundos)',String(s.timeout_seconds||60),v=>s.timeout_seconds=Number(v));
 field(adv,'Variables (NOMBRE=valor)',s.envDraft||Object.entries(s.env||{}).map(([k,v])=>k+'='+v).join('\n'),v=>s.envDraft=v,true);
 const cont=el('label','check'),checkbox=document.createElement('input');checkbox.type='checkbox';checkbox.checked=!!s.continue_on_error;checkbox.disabled=state.viewOnly;
 checkbox.onchange=()=>s.continue_on_error=checkbox.checked;cont.append(checkbox,document.createTextNode('Continuar aunque falle'));adv.append(cont);host.append(adv);
 const outputSchema=field(host,'Outputs declarados del paso · JSON',JSON.stringify(s.outputs||{},null,2),v=>{try{const obj=JSON.parse(v||'{}');if(!obj||Array.isArray(obj)||typeof obj!=='object')throw Error();s.outputs=obj;outputSchema.style.borderColor='';}catch{outputSchema.style.borderColor='#d8565f';}},true);
 outputSchema.rows=5;host.append(el('p','','Escribe un JSON en $FIREPROJECT_OUTPUT_FILE desde Bash o Python. Ejemplo: {"result":{"type":"integer"}}.'));
 inspectorDeps(host,s);
 if(!state.viewOnly){const actions=el('div','graph-actions'),del=el('button','danger-ghost','Eliminar paso');
   del.onclick=()=>{state.steps=state.steps.filter(x=>x!==s);state.steps.forEach(x=>x.depends_on=(x.depends_on||[]).filter(y=>y!==s.id));state.selected=null;render();};actions.append(del);host.append(actions);}
 if(state.job?.steps?.[s.id]){const r=state.job.steps[s.id];host.append(el('h3','','Resultado'),el('pre','',r.stdout||'(sin salida)'));
  if(r.stderr)host.append(el('pre','',r.stderr));
  if(r.outputs&&Object.keys(r.outputs).length)host.append(el('h3','','Outputs estructurados'),el('pre','',JSON.stringify(r.outputs,null,2)));
  if(r.steps){const nested=el('details');nested.open=true;nested.append(el('summary','','Pasos del subpipeline'));
   const showNested=(items,parent,level=0)=>{for(const [name,entry] of Object.entries(items||{})){
     const section=el('details');section.style.marginLeft=(level*11)+'px';section.append(el('summary','',name+' · exit '+entry.returncode),el('pre','',entry.stdout||'(sin salida)'));
     if(entry.stderr)section.append(el('pre','',entry.stderr));parent.append(section);if(entry.steps)showNested(entry.steps,section,level+1);}};
   showNested(r.steps,nested);host.append(nested);
  }
 }
}
function renderNodesOnly(){const host=$('graph-nodes');state.steps.forEach((s,i)=>{const n=host.children[i];if(n){n.querySelector('b').textContent=s.name||s.id;n.querySelector('small').textContent=stepLabel(s);}});edges();}
function bindSteps(){if(!state.ctx)return;state.ctx.updateSteps(state.steps);}
function getYaml(){bindSteps();return state.ctx.yaml(state.ctx.readModel());}
let yamlActive=false;
function setEditorTab(yamlMode, sync=true){
 yamlActive=yamlMode;
 $('studio-tab-graph').classList.toggle('active',!yamlMode);
 $('studio-tab-yaml').classList.toggle('active',yamlMode);
 $('studio-tab-graph').setAttribute('aria-selected',String(!yamlMode));
 $('studio-tab-yaml').setAttribute('aria-selected',String(yamlMode));
 $('studio-yaml-panel').hidden=!yamlMode;
 if(yamlMode&&sync&&!state.viewOnly){try{$('studio-yaml-editor').value=getYaml();}catch{$('studio-yaml-editor').value='id: '+(state.ctx?.pipelineId||'new_pipeline')+'\nvisibility: public\nsteps:\n  - id: first\n    script: |\n      echo Hello\n';}}
 if(yamlMode&&state.viewOnly)$('studio-yaml-editor').value=window.FIREPROJECTStudio?.getSnapshot?.()||'';
}
async function applyYaml(){
 if(state.viewOnly)throw Error('El historial es de solo lectura');
 const raw=$('studio-yaml-editor').value;
 const response=await state.ctx.validate(raw);
 const def=response.definition;
 if(state.ctx.pipelineId&&def.id!==state.ctx.pipelineId)throw Error('El YAML debe conservar el ID del pipeline actual');
 if(!state.ctx.pipelineId){state.ctx.pipelineId=def.id;document.getElementById('pipe-id').value=def.id;document.getElementById('graph-pipeline-id').value=def.id;}
 state.ctx.applyDefinition(def);
 state.steps=state.ctx.getSteps();
 $('graph-visibility').value=def.visibility||'public';
 state.selected=state.steps[0]?.id||null;state.locations.clear();render();
 setEditorTab(false,false);message('✓ YAML aplicado al grafo: '+state.steps.length+' pasos');
}
$('studio-tab-yaml').onclick=()=>setEditorTab(true);
$('studio-tab-graph').onclick=()=>{if(!yamlActive)return;applyYaml().catch(e=>message('Error en YAML: '+e.message));};
$('studio-yaml-apply').onclick=()=>applyYaml().catch(e=>message('Error en YAML: '+e.message));
$('studio-yaml-editor').addEventListener('keydown',e=>{if(e.key==='Tab'){e.preventDefault();const a=e.target,start=a.selectionStart;a.setRangeText('  ',start,a.selectionEnd,'end');}});

async function busy(id,fn){const btn=$(id);btn.classList.add('busy');btn.disabled=true;try{return await fn();}finally{btn.classList.remove('busy');const active=!!state.jobId&&!!state.job&&!['succeeded','failed','cancelled','interrupted'].includes(state.job.status);btn.disabled=(id==='graph-run'||id==='graph-run-step')&&active;}}
async function validate(){if(state.viewOnly)return;const y=yamlActive?$('studio-yaml-editor').value:getYaml();
 const response=await state.ctx.validate(y);message('✓ Pipeline válido · '+response.definition.steps.length+' pasos · sin ciclos');return y;}
async function save(){if(state.viewOnly)return;const y=await validate();if(yamlActive)await applyYaml();await state.ctx.save(y);state.ctx.savedId=state.ctx.pipelineId;message('✓ Pipeline guardado');}
function getInputs(){let obj;try{obj=JSON.parse($('graph-inputs').value.trim()||'{}');}catch{throw new Error('Los parámetros no son JSON válido.');}
 if(!obj||typeof obj!=='object'||Array.isArray(obj))throw new Error('Los parámetros deben ser un objeto JSON.');return obj;}
async function run(target=null){if(state.viewOnly)return;const inputs=getInputs();await save();
 const job=await state.ctx.run(state.ctx.pipelineId,target,inputs);state.jobId=job.id;state.job=job;
 $('graph-run').disabled=true;$('graph-run-step').disabled=true;$('graph-stop').disabled=false;
 message('◉ Job '+job.id.slice(0,8)+' iniciado'+(target?' · objetivo: '+target:'')+' · Consultando progreso…');render();monitor();}
function monitor(){if(currentJobPoll)clearInterval(currentJobPoll);if(!state.jobId)return;const refresh=async()=>{const bridge=window.FIREPROJECTStudioConnect;if(!bridge?.getProject())return;try{const r=await bridge.api(bridge.base()+'/jobs/'+encodeURIComponent(state.jobId));state.job=r;$('graph-stop').disabled=['succeeded','failed','cancelled','interrupted'].includes(r.status);render();if(['succeeded','failed','cancelled','interrupted'].includes(r.status)){clearInterval(currentJobPoll);currentJobPoll=null;$('graph-run').disabled=false;$('graph-run-step').disabled=false;message((r.status==='succeeded'?'✓ ':r.status==='failed'?'✕ ':'◌ ')+'Ejecución '+r.status+' · '+(r.error||r.id));}}catch(e){message(e.message);}};refresh();currentJobPoll=setInterval(refresh,1700);}
async function viewJob(id){const b=window.FIREPROJECTStudioConnect;const job=await b.api(b.base()+'/jobs/'+encodeURIComponent(id));const info=job.definition?{definition:job.definition}:await b.getPipeline(job.pipeline_id);state.ctx=null;state.viewOnly=true;state.job=job;state.jobId=id;state.steps=info.definition.steps.map(s=>({...s,name:s.id,depends_on:[...(s.depends_on||[])]}));state.locations.clear();state.selected=null;state.connecting=null;$('graph-title').textContent='Ejecución · '+job.pipeline_id;$('graph-pipeline-id').value=job.pipeline_id;$('graph-pipeline-id').disabled=true;for(const x of ['graph-add','graph-duplicate','graph-auto-layout','graph-check','graph-run-step','graph-run','graph-save'])$(x).hidden=true;$('graph-stop').disabled=['succeeded','failed','cancelled','interrupted'].includes(job.status);$('graph-modal').showModal();mountTerminal();setEditorTab(false);render();monitor();}
function open(ctx){state.ctx=ctx;state.steps=ctx.steps;state.viewOnly=false;state.job=null;state.jobId=null;state.connecting=null;state.selected=state.steps[0]?.id||null;state.locations.clear();for(const x of ['graph-add','graph-duplicate','graph-auto-layout','graph-check','graph-run-step','graph-run','graph-save'])$(x).hidden=false;$('graph-title').textContent='Diseñar pipeline';$('graph-pipeline-id').value=ctx.pipelineId||'';$('graph-pipeline-id').disabled=false;$('graph-pipeline-id').oninput=e=>{ctx.pipelineId=e.target.value.trim();document.getElementById('pipe-id').value=ctx.pipelineId;};$('graph-stop').disabled=true;$('graph-run').disabled=false;$('graph-run-step').disabled=false;$('graph-modal').showModal();mountTerminal();$('graph-visibility').value=document.getElementById('pipe-visibility').value||'public';setEditorTab(false);$('graph-inputs').value='{}';$('graph-params').hidden=true;render();message('Editor preparado. Usa el botón + Paso para crear nodos.');}
function centerGraph(){const board=$('graph-board');if(!state.steps.length){board.scrollTo({left:0,top:0,behavior:'smooth'});return;}const points=state.steps.map((s,i)=>pos(s,i));const minX=Math.min(...points.map(p=>p.x)),maxX=Math.max(...points.map(p=>p.x+215));const minY=Math.min(...points.map(p=>p.y)),maxY=Math.max(...points.map(p=>p.y+100));board.scrollTo({left:Math.max(0,(minX+maxX-board.clientWidth)/2),top:Math.max(0,(minY+maxY-board.clientHeight)/2),behavior:'smooth'});}
function autoLayout(){
 const level=new Map(),stack=new Set();
 function rank(s){if(level.has(s.id))return level.get(s.id);if(stack.has(s.id))return 0;stack.add(s.id);const n=1+Math.max(-1,...(s.depends_on||[]).map(x=>{const dep=find(x);return dep?rank(dep):-1;}));stack.delete(s.id);level.set(s.id,n);return n;}
 state.steps.forEach(rank);
 const counts=new Map();for(const step of state.steps){const column=level.get(step.id)||0,row=counts.get(column)||0;counts.set(column,row+1);state.locations.set(step.id,{x:55+column*290,y:75+row*165});}
 render();centerGraph();message('✓ Grafo organizado por niveles de dependencia.');
}
function duplicateStep(){if(state.viewOnly)return;const original=find(state.selected);if(!original)return message('Selecciona un nodo para duplicarlo.');
 let id=original.id+'_copy',n=2;while(find(id))id=original.id+'_copy'+n++;
 const clone=JSON.parse(JSON.stringify(original));clone.id=id;clone.name=(original.name||original.id)+' (copia)';clone.depends_on=[...(original.depends_on||[])];
 state.steps.push(clone);const p=state.locations.get(original.id)||{x:60,y:80};state.locations.set(id,{x:p.x+35,y:p.y+125});state.selected=id;render();message('✓ Nodo duplicado.');
}
$('graph-auto-layout').onclick=autoLayout;
$('graph-duplicate').onclick=duplicateStep;
document.addEventListener('keydown',async e=>{if(!$('graph-modal').open||state.viewOnly)return;
 const editing=e.target?.closest?.('input,textarea,select,[contenteditable]');if(editing)return;
 if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='s'){e.preventDefault();save().catch(err=>message(err.message));}
 if(e.key==='Delete'&&state.selected){e.preventDefault();const id=state.selected;if(!await (window.FIREPROJECTStudioConnect?.confirm?.('Eliminar paso '+id+'?','Eliminar paso')??Promise.resolve(false)))return;state.steps=state.steps.filter(x=>x.id!==id);state.steps.forEach(x=>x.depends_on=(x.depends_on||[]).filter(y=>y!==id));state.selected=null;render();}
});
$('graph-fit').onclick=centerGraph;
$('graph-settings').onclick=()=>{state.selected=null;render();};
$('graph-visibility').onchange=e=>{document.getElementById('pipe-visibility').value=e.target.value;};
$('graph-add').onclick=()=>{if(state.viewOnly)return;let n=state.steps.length+1,id='step_'+n;while(find(id)){n++;id='step_'+n;}state.steps.push({id,name:'Nuevo script Bash',script:'set -euo pipefail\n\necho "Hola desde Bash"',env:{},cwd:'.',timeout_seconds:60,depends_on:[]});state.selected=id;render();};
$('graph-check').onclick=()=>busy('graph-check',validate).catch(e=>message('Error: '+e.message));
$('graph-save').onclick=()=>busy('graph-save',save).catch(e=>message('Error: '+e.message));
$('graph-run').onclick=()=>busy('graph-run',()=>run()).catch(e=>message('Error: '+e.message));
$('graph-run-step').onclick=()=>{if(!state.selected)return message('Selecciona primero un nodo.');busy('graph-run-step',()=>run(state.selected)).catch(e=>message('Error: '+e.message));};
$('graph-inputs-button').onclick=()=>{$('graph-params').hidden=!$('graph-params').hidden;};
$('graph-params-close').onclick=()=>{$('graph-params').hidden=true;};
$('graph-stop').onclick=async()=>{if(!state.jobId)return message('No hay ejecución activa.');try{const b=window.FIREPROJECTStudioConnect;await b.api(b.base()+'/jobs/'+encodeURIComponent(state.jobId)+'/cancel',{method:'POST'});message('◌ Cancelación solicitada. Esperando confirmación…');}catch(e){message(e.message);}};
$('graph-terminal-open').onclick=()=>{if(!terminalAllowed){message('Terminal deshabilitada: configura FIREPROJECT_ENABLE_TERMINAL=1 y reinicia el servicio.');return;}
 $('terminal-dock').hidden=false;$('terminal-toggle').hidden=true;if(!sessions.size)openTerminal();};
function mountTerminal(){const slot=$('graph-terminal-slot');slot.append($('terminal-dock'),$('terminal-toggle'));}
function unmountTerminal(){document.body.append($('terminal-dock'),$('terminal-toggle'));$('terminal-dock').hidden=true;syncSelection();}
$('graph-close').onclick=()=>{$('graph-modal').close();unmountTerminal();if(currentJobPoll)clearInterval(currentJobPoll);currentJobPoll=null;};
$('graph-modal').addEventListener('close',()=>{unmountTerminal();if(currentJobPoll)clearInterval(currentJobPoll);currentJobPoll=null;});
// Admin-only, token-first WebSocket shell. Each tab owns its own process/session.
const sessions=new Map();let current=null,seq=0;
function tabRender(){const h=$('terminal-tabs');h.replaceChildren();for(const [id,s] of sessions){const b=el('button','terminal-tab'+(id===current?' active':''),s.name+' '+(s.alive?'●':'○'));b.onclick=()=>{current=id;tabRender();display();s.term?.focus();};const x=el('button','terminal-tab','×');x.title='Cerrar consola';x.setAttribute('aria-label','Cerrar '+s.name);x.onclick=()=>{s.ws.close();s.term?.dispose();s.pane?.remove();sessions.delete(id);if(current===id)current=sessions.keys().next().value||null;tabRender();display();};h.append(b,x);}}
const hasXterm=!!window.Terminal&&!!window.FitAddon?.FitAddon;
if(hasXterm){$('terminal-emulator').hidden=false;$('terminal-output').hidden=true;$('terminal-form').hidden=true;}
function resizeTerminal(){
 const s=sessions.get(current);if(!s?.alive)return;
 if(s.term){if(!s.pane.hidden&&!$('terminal-dock').hidden){try{s.fit.fit();}catch{}s.ws.send(JSON.stringify({type:'resize',rows:s.term.rows,cols:s.term.cols}));}}
 else{const out=$('terminal-output'),cols=Math.max(20,Math.min(300,Math.floor(out.clientWidth/8))),rows=Math.max(5,Math.min(200,Math.floor(out.clientHeight/18)));s.ws.send(JSON.stringify({type:'resize',rows,cols}));}
}
function display(){
 if(hasXterm){for(const [id,s] of sessions)if(s.pane)s.pane.hidden=id!==current;requestAnimationFrame(resizeTerminal);return;}
 const out=$('terminal-output');out.textContent=sessions.get(current)?.buffer||'Pulsa + Bash para iniciar una sesión.';out.scrollTop=out.scrollHeight;
}
function createXterm(item){
 const pane=el('div','terminal-pane');$('terminal-emulator').append(pane);item.pane=pane;
 const term=new window.Terminal({fontFamily:'ui-monospace, SFMono-Regular, Consolas, monospace',fontSize:13,scrollback:5000,cursorBlink:true,theme:{background:'#0d1724',foreground:'#e1edf9',cursor:'#57e2c7',selectionBackground:'#36566b'},linkHandler:{activate:()=>{}}});
 const fit=new window.FitAddon.FitAddon();term.loadAddon(fit);term.open(pane);item.term=term;item.fit=fit;
 term.onData(data=>terminalSend(data,item));
 term.onResize(({rows,cols})=>{if(item.alive)item.ws.send(JSON.stringify({type:'resize',rows,cols}));});
 term.attachCustomKeyEventHandler(event=>{
  if(event.type==='keydown'&&(event.ctrlKey||event.metaKey)&&event.shiftKey&&event.key.toLowerCase()==='c'){event.preventDefault();event.stopPropagation();terminalCopySelection();return false;}
  return true;
 });
 term.writeln('Conectando con el entorno…');
}
function openTerminal(){
 const bridge=window.FIREPROJECTStudioConnect;if(!terminalAllowed||!bridge?.getToken()||!bridge?.getProject())return;
 const id=++seq,pid=bridge.getProject(),protocol=location.protocol==='https:'?'wss:':'ws:',ws=new WebSocket(protocol+'//'+location.host+'/admin/ws/terminal/'+encodeURIComponent(pid));
 const item={name:'Bash '+id,ws,buffer:'',alive:false,history:[],historyIndex:0,draft:''};sessions.set(id,item);current=id;
 if(hasXterm)createXterm(item);
 ws.onopen=()=>{if(sessions.has(id)&&bridge.getProject()===pid)ws.send(JSON.stringify({token:bridge.getToken()}));else ws.close();};
 ws.onmessage=e=>{if(!sessions.has(id))return;let data;try{data=JSON.parse(e.data);}catch{return;}
  if(data.type==='ready'){item.alive=true;if(item.term){item.term.clear();item.term.focus();}else{$('terminal-input').focus();item.buffer+='\n[Sesión Bash activa en el proyecto]\n';}resizeTerminal();tabRender();}
  if(data.type==='output'){if(item.term)item.term.write(data.data||'');else{item.buffer+=(data.data||'').replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g,'').replace(/\x07/g,'');if(item.buffer.length>300000)item.buffer=item.buffer.slice(-250000);}}
  if(data.type==='error'){if(item.term)item.term.writeln('\r\n[ERROR] '+data.message);else item.buffer+='\n[ERROR] '+data.message+'\n';}
  if(data.type==='closed'){item.alive=false;tabRender();}
  if(current===id&&!item.term)display();
 };
 ws.onclose=()=>{if(!sessions.has(id))return;item.alive=false;if(item.term)item.term.writeln('\r\n[Sesión cerrada]');else item.buffer+='\n[Sesión cerrada]\n';if(current===id)display();tabRender();};
 tabRender();display();item.term?.focus();
}
$('terminal-new').onclick=()=>{if(sessions.size>=4){message('Máximo 4 consolas simultáneas.');return;}openTerminal();};
$('terminal-hide').onclick=()=>{$('terminal-dock').hidden=true;$('terminal-toggle').hidden=false;};
$('terminal-toggle').onclick=()=>{if(!terminalAllowed)return;$('terminal-dock').hidden=false;$('terminal-toggle').hidden=true;if(!sessions.size)openTerminal();else{display();sessions.get(current)?.term?.focus();if(!hasXterm)$('terminal-input').focus();}};
// Feed keystrokes directly into the PTY. The previous command-line form sent
// text only on Enter, so Tab was sent to an otherwise empty Bash prompt and
// triggered command-list completion (hundreds of candidates). A PTY-backed
// input must stream characters as they are typed.
function terminalSend(data,s=sessions.get(current)){
 if(!s?.alive||!data||s.ws.readyState!==WebSocket.OPEN)return;
 if(s.ws.bufferedAmount>1024*1024)return;
 const chars=Array.from(data);
 for(let i=0;i<chars.length;i+=4096)s.ws.send(JSON.stringify({type:'input',data:chars.slice(i,i+4096).join('')}));
}
function terminalCopySelection(){
 const selection=sessions.get(current)?.term?.getSelection()||window.getSelection()?.toString()||'';
 if(!selection){message('Selecciona primero el texto que quieres copiar.');return;}
 const fallback=()=>{const t=document.createElement('textarea');t.value=selection;t.setAttribute('readonly','');t.style.cssText='position:fixed;left:-10000px;top:0;opacity:0';document.body.append(t);t.select();let ok=false;try{ok=document.execCommand('copy');}catch{}t.remove();if(!ok)message('No se pudo acceder al portapapeles. Selecciona el texto y usa el menú Copiar.');else message('Texto copiado.');};
 if(navigator.clipboard?.writeText&&window.isSecureContext){navigator.clipboard.writeText(selection).then(()=>message('Texto copiado.'),fallback);}else fallback();
}
$('terminal-form').onsubmit=e=>{e.preventDefault();terminalSend('\r');$('terminal-input').focus();};
$('terminal-input').addEventListener('input',e=>{const value=e.target.value;if(value){terminalSend(value);e.target.value='';}});
$('terminal-input').addEventListener('paste',e=>{const value=e.clipboardData?.getData('text/plain');if(value!==undefined){e.preventDefault();terminalSend(value);}});

const terminalResize=$('terminal-resize');if(terminalResize){terminalResize.addEventListener('pointerdown',e=>{e.preventDefault();terminalResize.setPointerCapture(e.pointerId);const dock=$('terminal-dock');const move=ev=>{const h=Math.max(170,Math.min(innerHeight-120,innerHeight-ev.clientY));dock.style.height=h+'px';};terminalResize.addEventListener('pointermove',move);terminalResize.addEventListener('pointerup',()=>{terminalResize.removeEventListener('pointermove',move);try{localStorage.setItem('fireproject-terminal-height',dock.style.height);}catch{}},{once:true});});try{const h=localStorage.getItem('fireproject-terminal-height');if(h)$('terminal-dock').style.height=h;}catch{}}
document.addEventListener('keydown',e=>{
 if($('terminal-dock').hidden)return;
 const live=sessions.get(current);if(!live?.alive)return;
 const key=e.key.toLowerCase();
 // Terminal copy is deliberately Ctrl+Shift+C, regardless of whether the
 // selection is in the output pane or the command input. Ctrl+C remains SIGINT.
 if((e.ctrlKey||e.metaKey)&&e.shiftKey&&key==='c'){e.preventDefault();e.stopPropagation();terminalCopySelection();return;}
});
$('terminal-input').addEventListener('keydown',e=>{
 const live=sessions.get(current);if(!live?.alive)return;
 const key=e.key.toLowerCase();
 if((e.ctrlKey||e.metaKey)&&e.shiftKey&&key==='v'){/* let the browser paste; the paste event forwards it to the PTY */return;}
 if(e.key==='Tab'){e.preventDefault();terminalSend('\t');return;}
 if(e.key==='Enter'){e.preventDefault();terminalSend('\r');return;}
 if(e.key==='Backspace'){e.preventDefault();terminalSend('\x7f');return;}
 if(e.key==='Delete'){e.preventDefault();terminalSend('\x1b[3~');return;}
 if(e.key==='ArrowUp'){e.preventDefault();terminalSend('\x1b[A');return;}
 if(e.key==='ArrowDown'){e.preventDefault();terminalSend('\x1b[B');return;}
 if(e.key==='ArrowRight'){e.preventDefault();terminalSend('\x1b[C');return;}
 if(e.key==='ArrowLeft'){e.preventDefault();terminalSend('\x1b[D');return;}
 if(e.key==='Home'){e.preventDefault();terminalSend('\x01');return;}
 if(e.key==='End'){e.preventDefault();terminalSend('\x05');return;}
 if(e.ctrlKey&&!e.shiftKey&&key==='c'){e.preventDefault();terminalSend('\x03');return;}
 if(e.ctrlKey&&!e.shiftKey&&key==='d'){e.preventDefault();terminalSend('\x04');return;}
 if(e.ctrlKey&&!e.shiftKey&&key==='l'){e.preventDefault();terminalSend('\x0c');return;}
 if(e.ctrlKey&&!e.shiftKey&&key==='z'){e.preventDefault();terminalSend('\x1a');return;}
 // Printable characters are forwarded by the input event. Do not intercept
 // composition/IME or browser shortcuts here.
});
// Drag the horizontal splitter to change console height, keeping the graph usable.
const splitter=$('studio-terminal-splitter'),slot=$('graph-terminal-slot');let splitStart=null;
splitter.addEventListener('pointerdown',e=>{splitStart={y:e.clientY,height:$('terminal-dock').getBoundingClientRect().height};splitter.setPointerCapture(e.pointerId);e.preventDefault();});
splitter.addEventListener('pointermove',e=>{if(!splitStart)return;
 const modal=$('graph-modal'),max=Math.max(150,modal.clientHeight-250);
 slot.style.setProperty('--terminal-height',Math.min(max,Math.max(120,splitStart.height+splitStart.y-e.clientY))+'px');
});
splitter.addEventListener('pointerup',()=>splitStart=null);
splitter.addEventListener('pointercancel',()=>splitStart=null);
splitter.addEventListener('keydown',e=>{if(!['ArrowUp','ArrowDown'].includes(e.key))return;e.preventDefault();const old=parseInt(getComputedStyle($('terminal-dock')).height,10)||260;slot.style.setProperty('--terminal-height',Math.max(120,old+(e.key==='ArrowUp'?25:-25))+'px');});

function syncSelection(){const b=window.FIREPROJECTStudioConnect;const yes=terminalAllowed&&!!b?.getToken()&&!!b?.getProject();$('terminal-toggle').hidden=!yes||!$('terminal-dock').hidden;if(!yes)$('terminal-dock').hidden=true;}
function enableTerminal(enabled){terminalAllowed=enabled;syncSelection();}
if(typeof ResizeObserver!=='undefined')new ResizeObserver(resizeTerminal).observe(hasXterm?$('terminal-emulator'):$('terminal-output'));
function shutdown(){for(const s of sessions.values()){s.ws.close();s.term?.dispose();s.pane?.remove();}sessions.clear();current=null;$('terminal-dock').hidden=true;$('terminal-toggle').hidden=true;}
window.FIREPROJECTStudio={open,viewJob,getSnapshot:()=>state.job?JSON.stringify(state.job.definition,null,2):'',syncSelection,jobUpdate:j=>{if(j.id===state.jobId){state.job=j;if($('graph-modal').open)render();}},enableTerminal,shutdown};
})();
