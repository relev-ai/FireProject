(() => {
'use strict';
const $=id=>document.getElementById(id), elt=(tag,cls='',txt='')=>{const n=document.createElement(tag);if(cls)n.className=cls;n.textContent=txt;return n;};
let token=sessionStorage.getItem('fireproject-admin-token')||'',projects=[],selected=sessionStorage.getItem('fireproject-project')||'',view='home',activePipeline='',activeJob='',pipelineEditing='',steps=[];
let pipelineSchema={max_parallel_steps:1,inputs:{},outputs:{}};
const overviewCache=new Map(), vmStates=new Map(), vmPending=new Set();
let presets=[], onlineAllowed=false, scope='all';
let runtime='local', terminalAvailable=false, homeGeneration=0;
const isolated=()=>runtime==='firecracker';
const vmPath=id=>'/projects/'+encodeURIComponent(id)+'/vm';
const vmLabels={new:'Sin arrancar',stopped:'Detenido',running:'En ejecución',starting:'Arrancando…',stopping:'Deteniendo…',needs_import:'Pendiente de importar',error:'Error de arranque',unavailable:'Runner no disponible',loading:'Consultando…',disabled:'Deshabilitado',local:'Local'};
const vmReady=id=>!isolated()||(projects.find(p=>p.id===id)?.enabled&&vmStates.get(id)?.state==='running');
const slugify=name=>name.normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/[^a-z0-9_-]+/g,'-').replace(/^-+|-+$/g,'').replace(/^[^a-z]+/,'p-').slice(0,64);
async function getServer(){
 const info=await api('/server');runtime=info.runtime||'local';terminalAvailable=!!info.terminal_enabled;
 document.body.dataset.runtime=runtime;
 onlineAllowed=!!info.internet_allowed;
 presets=isolated()?(await api('/templates')).templates:[];
 $('quick-templates').hidden=$('browse-presets').hidden=!isolated();
 $('create-project').elements.internet.disabled=!onlineAllowed;
 $('create-project').elements.internet.defaultChecked=onlineAllowed;
 $('create-project').elements.internet.closest('label').querySelector('small').textContent=onlineAllowed?'Salida filtrada para instalar dependencias.':'Desactivado por la política del servidor.';
 fillPresets('starter-list',true);

 $('brand-version').textContent='v'+info.version;$('header-version').textContent='v'+info.version;
 $('sidebar-runtime-label').textContent=isolated()?'Firecracker':'Modo local';
 $('sidebar-runtime-hint').textContent=isolated()?'Entornos aislados':'Sin aislamiento VM';
 $('sidebar-runtime-dot').className='vm-dot '+(isolated()?'running':'error');
 $('create-vm-note').hidden=!isolated();
 window.FIREPROJECTStudio?.enableTerminal(terminalAvailable&&(!selected||vmReady(selected)));
}
function resetSession(){if($('graph-modal').open)$('graph-close').click();window.FIREPROJECTStudio?.shutdown();$('new-key').hidden=true;$('new-key-value').textContent='';activeJob='';jobListSignature='';jobDetailSignature='';}
async function refreshVM(id){
 if(!isolated())return {state:'running',backend:'local'};
 try{const state=await api(vmPath(id));if(!vmPending.has(id))vmStates.set(id,state);return state;}
 catch(e){const state={state:'unavailable',message:e.message};if(!vmPending.has(id))vmStates.set(id,state);return state;}
}
function statusChip(state){const key=state?.state||'loading',chip=elt('span','vm-status '+key);chip.append(elt('i','vm-dot '+key),document.createTextNode(vmLabels[key]||key));return chip;}
function paintVM(){
 const p=projects.find(x=>x.id===selected), st=vmStates.get(selected)||{state:'loading'},state=p&&!p.enabled?'disabled':st.state;
 $('vm-panel').hidden=!isolated();
 $('dashboard-body').hidden=isolated()&&state!=='running';
 $('vm-offline-empty').hidden=!isolated()||state==='running';
 if(!isolated())return;
 $('vm-status').replaceWith(Object.assign(statusChip({...st,state}),{id:'vm-status'}));
 const messages={new:'Arranca para crear el disco dedicado e importar los archivos de origen.',stopped:'Tu disco y entorno se conservan; puedes volver a arrancar cuando quieras.',running:'La terminal, los archivos y los pipelines se ejecutan dentro de esta microVM.',starting:'Creando o arrancando el entorno. Esto puede tardar unos minutos.',stopping:'Apagando el entorno y conservando el disco.',needs_import:'La VM está encendida pero aún no se ha completado la importación inicial.',unavailable:'Revisa el estado del servicio con docker compose ps runner.',error:'No se pudo arrancar el entorno.',disabled:'Habilita el proyecto en sus ajustes para acceder de nuevo.'};
 $('vm-message').textContent=st.message||messages[state]||'Consultando el runner…';
 $('vm-cpu').textContent=st.vcpu?st.vcpu+' vCPU':'—';
 $('vm-memory').textContent=st.memory_mib?st.memory_mib+' MiB':'—';
 $('vm-disk').textContent=st.disk_bytes?formatSize(st.disk_bytes):'—';
 $('vm-network').textContent=(st.network||p?.network)==='internet'?'Internet filtrado':'Sin red';
 $('vm-start').hidden=state==='running'||state==='stopping';$('vm-start').disabled=!p?.enabled||['starting','unavailable','loading'].includes(state)||vmPending.has(selected);
 $('vm-start').textContent=state==='needs_import'?'Completar importación':state==='error'?'Reintentar':'▶ Arrancar';
 $('vm-stop').hidden=!['running','needs_import','starting'].includes(st.state);$('vm-stop').disabled=vmPending.has(selected);
 $('vm-terminal').hidden=state!=='running';$('dashboard-git-refresh').hidden=st.network!=='internet';
 for(const n of document.querySelectorAll('[data-view]'))if(['files','pipelines','jobs'].includes(n.dataset.view)){
  n.disabled=state!=='running';n.title=n.disabled?'Arranca la microVM para acceder':'';
 }
 window.FIREPROJECTStudio?.enableTerminal(terminalAvailable&&state==='running');$('sidebar-terminal').hidden=!selected;$('sidebar-terminal').disabled=state!=='running';
}
async function lifecycle(id,action){
 if(vmPending.has(id))return;
 if(action==='stop'&&!await askConfirm('La máquina se apagará. Las sesiones y ejecuciones activas se interrumpirán; el disco y los datos guardados se conservan.','Detener microVM'))return;
 const prev=vmStates.get(id)||{};
 vmPending.add(id);vmStates.set(id,{...prev,state:action==='start'?'starting':'stopping'});
 if(view==='home')renderHome();else if(selected===id)paintVM();
 try{
  const result=await api(vmPath(id)+'/'+action,{method:'POST'});
  vmStates.set(id,result);
  if(action==='stop'&&selected===id)resetSession();
  toast(action==='start'?(result.skipped_entries?'MicroVM lista. Se omitieron '+result.skipped_entries+' enlaces o archivos especiales.':'MicroVM lista para trabajar.'):(result.graceful===false?'VM detenida de forma forzada; revisa los datos al arrancar.':'MicroVM detenida; disco conservado.'));
 }catch(e){vmPending.delete(id);await refreshVM(id);toast(e.message,true);}
 finally{vmPending.delete(id);if(view==='home')renderHome();else if(selected===id){paintVM();if(vmReady(id)&&view==='dashboard')await loadDashboard();}}
}
const preferredTheme=localStorage.getItem('fireproject-theme')|| (window.matchMedia?.('(prefers-color-scheme: dark)').matches?'dark':'light');
function setTheme(t){document.body.dataset.theme=t;localStorage.setItem('fireproject-theme',t);$('theme-toggle').innerHTML=t==='dark'?'☀ <span>Modo claro</span>':'☾ <span>Modo oscuro</span>';}
setTheme(preferredTheme);
$('theme-toggle').onclick=()=>setTheme(document.body.dataset.theme==='dark'?'light':'dark');
const terminal=new Set(['succeeded','failed','cancelled','interrupted']);
function toast(message,error=false){const n=$('toast');n.textContent=message;n.classList.toggle('error',error);clearTimeout(toast.timer);toast.timer=setTimeout(()=>n.textContent='',5500);}
function safe(fn){return async(...a)=>{try{await fn(...a);}catch(e){toast(e.message,true);}};}
async function api(path,options={}){const r=await fetch('/admin/api/v1'+path,{...options,headers:{Authorization:'Bearer '+token,'Content-Type':'application/json',...(options.headers||{})},cache:'no-store'});const data=await r.json().catch(()=>({}));if(!r.ok)throw new Error(data.message||data.detail||('Error HTTP '+r.status));return data;}
const base=()=>'/projects/'+encodeURIComponent(selected);
const jsonBody=(obj,method='POST')=>({method,body:JSON.stringify(obj)});
const button=(text,action,cls='subtle')=>{const n=elt('button',cls,text);n.type='button';n.addEventListener('click',safe(action));return n;};
const needProject=()=>{if(selected)return true;toast('Selecciona un proyecto en la parte superior.',true);return false;};
function dialog(id){$(id).showModal();}function close(id){$(id).close();}
function askConfirm(message,title='Confirmar acción'){return new Promise(resolve=>{const d=$('fireproject-confirm');$('fireproject-confirm-title').textContent=title;$('fireproject-confirm-message').textContent=message;$('fireproject-prompt-label').hidden=true;d.returnValue='cancel';d.onclose=()=>resolve(d.returnValue==='ok');d.showModal();});}
function navigate(next){
  if(next==='home'){if(selected)resetSession();selected='';activeJob='';$('project-select').value='';sessionStorage.removeItem('fireproject-project');}
  if(next!=='home'&&!selected){next='home';}
  if(isolated()&&selected&&['files','pipelines','jobs'].includes(next)&&!vmReady(selected)){next='dashboard';toast('Arranca la microVM para trabajar.');}
  view=next;
  $('sidebar').hidden=false;
  for(const n of document.querySelectorAll('[data-view]')){n.hidden=next==='home'&&n.dataset.view!=='home';n.disabled=false;}
  if(next!=='home'&&isolated())paintVM();else if(next==='home'){window.FIREPROJECTStudio?.enableTerminal(false);$('sidebar-terminal').hidden=true;}else{$('sidebar-terminal').hidden=!selected||!terminalAvailable;$('sidebar-terminal').disabled=false;window.FIREPROJECTStudio?.enableTerminal(terminalAvailable);}
  $('project-choice').hidden=next==='home';
  $('crumb').hidden=next==='home';
  $('crumb').textContent=next==='home'?'':(' / '+({dashboard:'Resumen',pipelines:'Pipelines',jobs:'Ejecuciones',access:'Accesos',files:'Archivos'})[next]);
  document.querySelector('.app-layout').classList.toggle('project-mode',next!=='home');
  for(const name of ['home','dashboard','files','pipelines','jobs','access'])$('view-'+name).hidden=name!==next;
  document.querySelectorAll('[data-view]').forEach(n=>n.classList.toggle('active',n.dataset.view===next));
  if(next==='home'){renderHome();refreshHome();}
  if(next==='dashboard')safe(loadDashboard)();
  if(next==='files')window.FIREPROJECTWorkspace?.open();
  if(next==='pipelines')safe(loadPipelines)();
  if(next==='jobs')safe(loadJobs)();
  if(next==='access')safe(loadKeys)();
  window.FIREPROJECTStudio?.syncSelection();
}
$('home-link').onclick=()=>navigate('home');
$('top-logout').onclick=()=>{token='';selected='';sessionStorage.removeItem('fireproject-admin-token');sessionStorage.removeItem('fireproject-project');$('app').hidden=true;$('login').hidden=false;$('admin-token').value='';window.FIREPROJECTStudio?.shutdown();if(jobsSocket){jobsSocket.close();jobsSocket=null;}};
document.querySelectorAll('[data-view]').forEach(n=>n.onclick=()=>{if(n.dataset.view!=='home'&&!needProject())return;navigate(n.dataset.view);});
document.querySelectorAll('[data-close]').forEach(n=>n.onclick=()=>close(n.dataset.close));

async function enter(){
 await getServer();await loadProjects();const wanted=sessionStorage.getItem('fireproject-project')||'';
 selected=projects.some(p=>p.id===wanted)?wanted:'';
 if(selected)await refreshVM(selected);
 $('login-error').hidden=true;$('login').hidden=true;$('app').hidden=false;
 $('project-select').value=selected;navigate(selected?'dashboard':'home');
}
$('login-form').onsubmit=async e=>{e.preventDefault();const submit=$('login-form').querySelector('button');const old=submit.textContent;submit.disabled=true;submit.textContent='Comprobando…';token=$('admin-token').value.trim();try{await enter();sessionStorage.setItem('fireproject-admin-token',token);}catch(err){token='';$('login-error').textContent=err.message||'No se pudo iniciar sesión.';$('login-error').hidden=false;}finally{submit.disabled=false;submit.textContent=old;}};
if(token)enter().catch(()=>{token='';sessionStorage.removeItem('fireproject-admin-token');});
async function loadProjects(){
 projects=(await api('/projects')).projects;overviewCache.clear();const picker=$('project-select'),old=selected;
 picker.replaceChildren(new Option('Selecciona un proyecto',''));for(const p of projects)picker.add(new Option(p.name,p.id));
 selected=projects.some(p=>p.id===old)?old:'';picker.value=selected;renderHome();
}
$('project-select').onchange=safe(async e=>{const next=e.target.value;if(next!==selected)resetSession();selected=next;sessionStorage.setItem('fireproject-project',selected);if(!selected){navigate('home');return;}navigate('dashboard');});
function formatSize(n){if(n==null)return '—';const u=['B','KiB','MiB','GiB','TiB'];let i=0;while(n>=1024&&i<u.length-1){n/=1024;i++;}return (i?n.toFixed(1):String(n))+' '+u[i];}
function shortDate(x){return x?new Date(x).toLocaleString():'Sin datos';}
function gitLabel(g){if(!g)return 'Consultando Git…';if(!g.is_repository)return 'Sin repositorio Git';const b=g.branch||'HEAD';const states={up_to_date_tracking:'Igual que tracking local',ahead_tracking:'Commits pendientes de push',behind_tracking:'Commits pendientes de pull',diverged_tracking:'Ramas divergentes',unknown:'Estado remoto desconocido'};return 'Git · '+b+' · '+(states[g.sync_status]||'Sin referencia remota');}
function openProject(id){if(id!==selected)resetSession();selected=id;sessionStorage.setItem('fireproject-project',id);$('project-select').value=id;activeJob='';navigate('dashboard');}
function editProject(id){const p=projects.find(x=>x.id===id);if(!p)return;if(selected!==id)resetSession();selected=id;
 $('network-setting').hidden=!isolated();
 const canChange=['new','stopped','error'].includes(vmStates.get(id)?.state);
 $('edit-online').checked=onlineAllowed&&p.network==='internet';
 $('edit-online').disabled=!canChange||!onlineAllowed;
 $('network-help').textContent=!canChange?'Detén la máquina para cambiar la red.':!onlineAllowed?'Internet desactivado por el servidor.':'Se aplica al próximo arranque.';
 $('edit-project-name').value=p.name;$('edit-project-description').value=p.description||'';$('edit-toggle-project').textContent=p.enabled?'Deshabilitar proyecto':'Habilitar proyecto';dialog('edit-project-modal');}
function renderHome(){
 const grid=$('project-grid'),filter=$('project-search').value.trim().toLowerCase();grid.replaceChildren();
 $('project-empty').hidden=projects.length>0;
 $('project-overview').hidden=!isolated();$('metric-projects').textContent=projects.length;
 $('metric-running').textContent=projects.filter(p=>vmStates.get(p.id)?.state==='running'&&p.enabled).length;
 $('metric-stopped').textContent=projects.filter(p=>['new','stopped'].includes(vmStates.get(p.id)?.state)).length;
 const notice=$('runtime-notice');notice.hidden=isolated()&&!projects.some(p=>vmStates.get(p.id)?.state==='unavailable');
 notice.textContent=isolated()?'El runner Firecracker no está disponible. Consulta docker compose logs runner.':'Modo local sin aislamiento de máquina virtual. Usa Firecracker para ejecutar código no confiable.';
 const shown=projects.filter(p=>[p.name,p.id,p.description].join(' ').toLowerCase().includes(filter)).filter(p=>scope==='all'||(scope==='running'?vmStates.get(p.id)?.state==='running'&&p.enabled:['new','stopped'].includes(vmStates.get(p.id)?.state)));
 for(const p of shown){
  const state=isolated()?(vmStates.get(p.id)||{state:'loading'}):{state:'local'};
  const card=elt('article','project-card vm-card'),head=elt('div','vm-card-head'),icon=elt('div','vm-card-icon',p.name.slice(0,2).toUpperCase());
  const info=elt('div','vm-card-info');info.append(elt('h3','',p.name),elt('small','',p.id));head.append(icon,info,statusChip(p.enabled?state:{state:'disabled'}));
  const desc=elt('p','vm-card-desc',p.description||'');
  const spec=elt('div','vm-card-spec');
  if(isolated())spec.append(elt('span','',state.vcpu?state.vcpu+' vCPU':'Firecracker'),elt('span','',state.memory_mib?state.memory_mib+' MiB RAM':'Disco persistente'),elt('span','',(state.network||p.network)==='internet'?'Internet filtrado':'Sin red'));
  else spec.append(elt('span','','Runtime local'),elt('span','',p.path));
  const actions=elt('div','vm-card-actions'),edit=button('⋯',()=>editProject(p.id),'subtle vm-more');edit.title='Ajustes de '+p.name;edit.setAttribute('aria-label',edit.title);
  if(isolated()&&p.enabled&&['new','stopped','error','needs_import'].includes(state.state)){
   const start=button(state.state==='needs_import'?'Completar importación':'▶ Arrancar',()=>lifecycle(p.id,'start'),'primary');start.disabled=vmPending.has(p.id);actions.append(start,button('Detalles',()=>openProject(p.id),'subtle'));
  }else{
   const open=button('Abrir proyecto →',()=>openProject(p.id),'primary');actions.append(open);
   if(isolated()&&state.state==='running')actions.append(button('■ Detener',()=>lifecycle(p.id,'stop'),'subtle'));
  }
  if(state.state==='running'&&p.enabled&&isolated()){
    actions.replaceChildren(button('Abrir proyecto →',()=>openProject(p.id),'primary'),button('Terminal',()=>{openProject(p.id);$('vm-terminal').click();},'subtle'));
  }
  actions.append(edit);card.append(head);if(p.description)card.append(desc);card.append(spec,actions);grid.append(card);
 }
 if((scope!=='all'||filter)&&projects.length&&!grid.childElementCount)grid.append(elt('p','placeholder','No hay proyectos que coincidan con la búsqueda.'));
 $('project-summary').hidden=true;
}
async function refreshHome(){
 const gen=++homeGeneration;if(!isolated())return;
 const prev=JSON.stringify([...vmStates]);await Promise.all(projects.map(p=>refreshVM(p.id)));if(view==='home'&&gen===homeGeneration&&prev!==JSON.stringify([...vmStates]))renderHome();
}
$('project-search').addEventListener('input',renderHome);
$('vm-start').onclick=safe(()=>lifecycle(selected,'start'));
$('vm-stop').onclick=safe(()=>lifecycle(selected,'stop'));
$('vm-terminal').onclick=$('sidebar-terminal').onclick=()=>$('terminal-toggle').click();
$('edit-project').onclick=()=>editProject(selected);
$('edit-toggle-project').onclick=safe(async()=>{const p=projects.find(x=>x.id===selected);await api(base(),jsonBody({enabled:!p.enabled},'PATCH'));close('edit-project-modal');await loadProjects();navigate('home');toast('Estado del proyecto actualizado.');});
$('edit-delete-project').onclick=safe(async()=>{if(!await askConfirm('¿Eliminar el registro? Primero detén la VM. El disco se conserva para recuperación administrativa, pero no se volverá a asociar automáticamente a un proyecto nuevo.','Eliminar proyecto'))return;await api(base(),{method:'DELETE'});close('edit-project-modal');await loadProjects();navigate('home');toast('Registro eliminado.');});
$('project-edit-form').onsubmit=safe(async e=>{e.preventDefault();await api(base(),jsonBody({name:$('edit-project-name').value.trim(),description:$('edit-project-description').value,...(isolated()&&!$('edit-online').disabled?{network:$('edit-online').checked?'internet':'offline'}:{})},'PATCH'));close('edit-project-modal');await loadProjects();if(view==='home')navigate('home');else await loadDashboard();toast('Ajustes guardados.');});
$('go-pipelines').onclick=()=>navigate('pipelines');$('go-access').onclick=()=>navigate('access');
$('toggle-project').onclick=safe(async()=>{const p=projects.find(x=>x.id===selected);await api(base(),jsonBody({enabled:!p.enabled},'PATCH'));await loadProjects();toast('Proyecto actualizado.');});
$('delete-project').onclick=safe(async()=>{if(!await askConfirm('¿Eliminar el registro de este proyecto? Los archivos físicos no se borrarán.','Eliminar proyecto'))return;await api(base(),{method:'DELETE'});selected='';await loadProjects();toast('Registro eliminado.');});
function fillPresets(id,starter=false){
 const list=$(id);list.replaceChildren();
 for(const p of presets){
  const row=elt('label','preset'),info=elt('span'),cb=elt('input');
  cb.type='checkbox';cb.name='templates';cb.value=p.id;cb.defaultChecked=starter&&p.id!=='ffmpeg';
  info.append(elt('strong','',p.name),elt('small','',p.description));
  const symbol=elt('span','preset-mark '+p.id,({bash:'>_',git:'git',micromamba:'m',ffmpeg:'▶'})[p.id]);
  row.append(symbol,info,cb);list.append(row);
 }
}
for(const btn of document.querySelectorAll('[data-scope]'))btn.onclick=()=>{
 scope=btn.dataset.scope;document.querySelectorAll('[data-scope]').forEach(x=>x.classList.toggle('chosen',x===btn));renderHome();
};
$('dashboard-settings').onclick=()=>editProject(selected);
$('quick-templates').onclick=$('browse-presets').onclick=()=>{fillPresets('preset-list');dialog('presets');};
$('preset-form').onsubmit=safe(async e=>{
 e.preventDefault();const names=new FormData(e.currentTarget).getAll('templates');
 if(!names.length)return;
 const added=await api(base()+'/templates',jsonBody({templates:names}));
 close('presets');toast('Añadidos: '+added.added.length+' · Ya existían: '+added.existing.length);
 if(view==='dashboard')await loadDashboard();else await loadPipelines();
});
const createForm=$('create-project');
function explainNetwork(){
 $('starter-help').textContent=createForm.elements.internet.checked?'Los pipelines se añaden ahora. Tú decides cuándo ejecutarlos.':'Sin red puedes usar paquetes instalados. Las descargas de APT y Micromamba requieren Internet.';
}
createForm.elements.internet.onchange=explainNetwork;
function setCreateLabel(){createForm.querySelector('button.primary').textContent=isolated()&&createForm.elements.start.checked?'Crear y arrancar':'Crear proyecto';}
createForm.elements.start.onchange=setCreateLabel;
$('show-create').onclick=$('empty-create').onclick=()=>{createForm.reset();explainNetwork();$('create-advanced').open=false;setCreateLabel();$('create-error').hidden=true;dialog('create-modal');createForm.elements.namedItem('name').focus();};
createForm.onsubmit=async e=>{
 e.preventDefault();const f=new FormData(createForm),name=f.get('name').trim(),id=f.get('id').trim()||slugify(name),submit=createForm.querySelector('button.primary');
 submit.disabled=true;
 try{
  if(!/^[a-z][a-z0-9_-]{1,63}$/.test(id))throw new Error('Elige un nombre o identificador válido de al menos 2 caracteres.');
  const body={id,name,path:f.get('path').trim()||id,description:f.get('description').trim(),create_directory:f.has('create_directory'),network:f.has('internet')?'internet':'offline',templates:f.getAll('templates')};
  await api('/projects',jsonBody(body));close('create-modal');await loadProjects();openProject(id);
  if(isolated()&&f.has('start'))await lifecycle(id,'start');
 }catch(e){$('create-error').hidden=false;$('create-error').textContent=e.message;toast(e.message,true);}
 finally{submit.disabled=false;}
};
// All operations stay on the admin API. No project token is exposed to the browser.
async function loadPipelines(){if(!selected)return;const results=(await api(base()+'/pipelines')).pipelines,list=$('pipeline-grid');list.replaceChildren();$('pipeline-empty').hidden=results.length>0;for(const p of results){const tile=elt('article','pipeline-tile');const ico=elt('div','tile-icon','◇'),title=elt('strong','',p.id),muted=elt('small','',`${p.step_count ?? '?'} pasos · Creado: ${new Date(p.created_at).toLocaleDateString()} · Último acceso: ${p.last_accessed_at?new Date(p.last_accessed_at).toLocaleString():'Nunca'}`),foot=elt('div','tile-foot'),actions=elt('div','tile-actions');actions.append(button('◇ Editor visual',async()=>{await editPipeline(p.id);$('pipeline-modal').close();$('open-graph').click();}),button('YAML',async()=>{await editPipeline(p.id);close('pipeline-modal');$('open-graph').click();$('studio-tab-yaml').click();}),button('▶ Ejecutar',()=>openRun(p.id),'primary'));foot.append(elt('span','muted','Pipeline'),actions);const state=elt('span','badge',p.visibility==='internal'?'🔒 Interno':'◉ Visible');foot.prepend(state);
 actions.append(button('Eliminar',async()=>{if(!await askConfirm('¿Eliminar el pipeline '+p.id+'? Los jobs existentes se conservan.','Eliminar pipeline'))return;await api(base()+'/pipelines/'+encodeURIComponent(p.id),{method:'DELETE'});await loadPipelines();toast('Pipeline eliminado');},'danger-ghost'));actions.append(button(p.visibility==='internal'?'Hacer visible':'Marcar interno',async()=>{
   const info=await api(base()+'/pipelines/'+encodeURIComponent(p.id));
   // Keep the YAML definition intact while changing visibility.
   const text=info.yaml.replace(/^visibility:\s*['\"]?(?:public|internal)['\"]?\s*$/m,'');
   const yaml='visibility: '+(p.visibility==='internal'?'public':'internal')+'\n'+text;
   await api(base()+'/pipelines',jsonBody({yaml},'PUT'));await loadPipelines();toast('Visibilidad actualizada');
 }));const more=elt('details','pipeline-advanced');more.append(elt('summary','','Más opciones'),actions.children[1],actions.children[3],actions.children[4]);tile.append(ico,title,elt('p','',p.description||''),muted,foot,more);list.append(tile);}filterPipelines();}
$('new-pipeline').onclick=$('empty-pipeline').onclick=()=>{newPipeline();close('pipeline-modal');$('open-graph').click();};
function newPipeline(){pipelineEditing='';steps=[];pipelineSchema={max_parallel_steps:1,inputs:{},outputs:{}};$('pipe-id').value='';$('pipe-description').value='';$('pipe-visibility').value='public';$('pipe-yaml').value='';$('use-yaml').checked=false;$('pipeline-modal-title').textContent='Nuevo pipeline';$('remove-pipeline').hidden=true;$('builder-status').textContent='';renderSteps();dialog('pipeline-modal');}
const templates={pytest:{name:'Ejecutar tests',run:'python',args:['-m','pytest','tests/']},compile:{name:'Comprobar Python',run:'python',args:['-m','compileall','src/']},ruff:{name:'Revisar código',run:'ruff',args:['check','.']},custom:{name:'Ejecutar comando',run:'python',args:['--version']}};
function newStep(kind='custom'){const t=templates[kind],i=steps.length+1;steps.push({id:'paso_'+i,name:t.name,run:t.run,args:[...t.args],env:{},cwd:'.',timeout_seconds:60,continue_on_error:false});renderSteps();}
document.querySelectorAll('[data-template]').forEach(n=>n.onclick=()=>newStep(n.dataset.template));$('add-command').onclick=()=>newStep('custom');
function renderSteps(){const list=$('builder-steps');list.replaceChildren();$('builder-empty').hidden=steps.length>0;$('step-total').textContent=steps.length?'· '+steps.length:'';steps.forEach((s,i)=>{const card=elt('article','step-card'),head=elt('div','step-head'),label=elt('div');label.append(elt('span','step-number',String(i+1)),elt('strong','',s.name||('Paso '+(i+1))));head.append(label,button('Eliminar',()=>{steps.splice(i,1);renderSteps();},'danger-ghost'));card.append(head);
const fields=elt('div','step-fields');fields.append(field('Nombre del paso',s.name,'Ej. Ejecutar pruebas',v=>{s.name=v;label.querySelector('strong').textContent=v||'Paso '+(i+1);}),field('Comando',s.commandDraft===undefined?commandOf(s):s.commandDraft,'Ej. python -m pytest tests/',v=>{s.commandDraft=v;}));card.append(fields);
const detail=document.createElement('details'),sum=document.createElement('summary');sum.textContent='Configuración avanzada';detail.append(sum);const advanced=elt('div','step-advanced');advanced.append(field('ID interno',s.id,'paso_1',v=>s.id=v),field('Directorio de ejecución',s.cwd||'.','.',v=>s.cwd=v),field('Tiempo límite (segundos)',String(s.timeout_seconds||60),'60',v=>s.timeout_seconds=Number(v)),field('Variables (una por línea)',Object.entries(s.env||{}).map(([k,v])=>k+'='+v).join('\n'),'APP_ENV=test',v=>s.envDraft=v,true));detail.append(advanced);const check=elt('label','check');const box=document.createElement('input');box.type='checkbox';box.checked=!!s.continue_on_error;box.onchange=e=>s.continue_on_error=e.target.checked;check.append(box,document.createTextNode('Continuar aunque falle este paso'));detail.append(check);card.append(detail);list.append(card);});}
function field(title,value,placeholder,change,multiline=false){const l=elt('label','',title),n=document.createElement(multiline?'textarea':'input');n.value=value;n.placeholder=placeholder;n.addEventListener('input',e=>change(e.target.value));l.append(n);return l;}
function commandOf(s){if(s.script!==undefined)return 'bash (script)';if(s.pipeline)return 'pipeline '+s.pipeline;return [s.run,...(s.args||[])].map(a=>/\s/.test(a)?JSON.stringify(a):a).join(' ');}
// Parses basic shell-style argument quoting without invoking a shell. No pipes,
// redirects, expansions or shell features are interpreted or executed.
function splitCommand(line){const args=[];let part='',quote=null,started=false;for(let i=0;i<line.length;i++){const c=line[i];if(quote){if(c===quote){quote=null;continue;}if(c==='\\'&&quote==='"'&&i+1<line.length&&['"','\\'].includes(line[i+1])){part+=line[++i];continue;}part+=c;continue;}if(c==='"'||c==="'"){quote=c;started=true;continue;}if(/\s/.test(c)){if(started){args.push(part);part='';started=false;}continue;}if(c==='\\'&&i+1<line.length&&(line[i+1]===' '||line[i+1]==='"'||line[i+1]==="'")){part+=line[++i];started=true;continue;}part+=c;started=true;}if(quote)throw new Error('Hay unas comillas sin cerrar en el comando.');if(started)args.push(part);return args;}
function model(){
 const id=$('pipe-id').value.trim();if(!/^[A-Za-z][A-Za-z0-9_-]{0,63}$/.test(id))throw new Error('ID de pipeline inválido.');
 if(!steps.length)throw new Error('Añade al menos un paso.');
 const names=new Set();return {id,description:$('pipe-description').value.trim(),visibility:$('pipe-visibility').value,
 max_parallel_steps:pipelineSchema.max_parallel_steps,inputs:pipelineSchema.inputs,outputs:pipelineSchema.outputs,
 steps:steps.map((s,i)=>{
  if(!/^[A-Za-z][A-Za-z0-9_-]{0,63}$/.test(s.id)||names.has(s.id))throw new Error('ID del paso inválido o duplicado: '+s.id);
  names.add(s.id);const step={id:s.id};
  if(s.script!==undefined){step.script=s.script;step.shell='bash';}
  else if(s.pipeline){step.pipeline=s.pipeline;if(s.inputs&&Object.keys(s.inputs).length)step.inputs=s.inputs;}
  else {const args=splitCommand(s.commandDraft===undefined?commandOf(s):s.commandDraft);if(!args.length)throw new Error('El paso '+(i+1)+' no tiene ejecutable.');step.run=args[0];step.args=args.slice(1);}
  const env={};if(s.envDraft!==undefined){for(const line of s.envDraft.split('\n').filter(x=>x.trim())){const k=line.indexOf('=');if(k<1)throw new Error('Variable incorrecta: utiliza NOMBRE=valor');env[line.slice(0,k).trim()]=line.slice(k+1);}}else Object.assign(env,s.env||{});
  if(Object.keys(env).length)step.env=env;
  if(s.cwd&&s.cwd!=='.')step.cwd=s.cwd;
  if(Number(s.timeout_seconds)!==60)step.timeout_seconds=Number(s.timeout_seconds);
  if(s.continue_on_error)step.continue_on_error=true;
  if(s.outputs&&Object.keys(s.outputs).length)step.outputs=s.outputs;
  step.depends_on=[...(s.depends_on||[])];return step;
 })};
}
const yamlStr=x=>JSON.stringify(String(x));
function buildYaml(def){
 const lines=['id: '+yamlStr(def.id)];
 if(def.description)lines.push('description: '+yamlStr(def.description));
 lines.push('visibility: '+yamlStr(def.visibility||'public'));
 if(def.max_parallel_steps)lines.push('max_parallel_steps: '+Number(def.max_parallel_steps));
 if(def.inputs&&Object.keys(def.inputs).length)lines.push('inputs: '+JSON.stringify(def.inputs));
 if(def.outputs&&Object.keys(def.outputs).length)lines.push('outputs: '+JSON.stringify(def.outputs));
 lines.push('steps:');
 for(const s of def.steps){
  lines.push('  - id: '+yamlStr(s.id));
  if('script' in s){lines.push('    script: '+yamlStr(s.script),'    shell: bash');}
  else if(s.pipeline){lines.push('    pipeline: '+yamlStr(s.pipeline));if(s.inputs&&Object.keys(s.inputs).length){lines.push('    inputs:');for(const [k,v] of Object.entries(s.inputs))lines.push('      '+yamlStr(k)+': '+JSON.stringify(v));}}
  else {lines.push('    run: '+yamlStr(s.run));if(s.args?.length){lines.push('    args:');s.args.forEach(a=>lines.push('      - '+yamlStr(a)));}}
  if(s.env&&Object.keys(s.env).length){lines.push('    env:');for(const [k,v] of Object.entries(s.env))lines.push('      '+yamlStr(k)+': '+yamlStr(v));}
  if(s.cwd)lines.push('    cwd: '+yamlStr(s.cwd));if(s.timeout_seconds!==undefined)lines.push('    timeout_seconds: '+s.timeout_seconds);
  if(s.continue_on_error)lines.push('    continue_on_error: true');
  if(s.outputs&&Object.keys(s.outputs).length)lines.push('    outputs: '+JSON.stringify(s.outputs));
  if(s.depends_on?.length){lines.push('    depends_on:');s.depends_on.forEach(d=>lines.push('      - '+yamlStr(d)));}else lines.push('    depends_on: []');
 }return lines.join('\n')+'\n';
}
function fromDefinition(def){return (def.steps||[]).map((s,i)=>({id:s.id,name:s.name||s.id.replace(/_/g,' '),run:s.run,args:[...(s.args||[])],script:s.script,pipeline:s.pipeline,inputs:{...(s.inputs||{})},outputs:{...(s.outputs||{})},env:{...(s.env||{})},cwd:s.cwd||'.',timeout_seconds:s.timeout_seconds||60,continue_on_error:!!s.continue_on_error,depends_on:[...(s.depends_on||((i>0&&!def.steps.some(x=>'depends_on' in x))?[def.steps[i-1].id]:[]))]}));}
$('sync-yaml').onclick=safe(async()=>{$('pipe-yaml').value=buildYaml(model());$('builder-status').textContent='YAML actualizado.';});
$('save-pipeline').onclick=safe(async()=>{if(!needProject())return;const yaml=$('use-yaml').checked?$('pipe-yaml').value:buildYaml(model());const validated=await api(base()+'/pipelines/validate',jsonBody({yaml}));if(pipelineEditing&&pipelineEditing!==validated.definition.id)throw new Error('Cambiar el ID crea un nuevo pipeline. Guarda con el identificador anterior o crea uno nuevo.');await api(base()+'/pipelines',jsonBody({yaml},'PUT'));close('pipeline-modal');await loadPipelines();toast('Pipeline guardado correctamente.');});
async function editPipeline(id){const info=await api(base()+'/pipelines/'+encodeURIComponent(id));pipelineEditing=id;const def=info.definition;$('pipe-id').value=def.id;$('pipe-description').value=def.description||'';$('pipe-yaml').value=info.yaml;$('use-yaml').checked=false;$('pipeline-modal-title').textContent='Editar '+id;$('remove-pipeline').hidden=false;steps=fromDefinition(def);pipelineSchema={max_parallel_steps:def.max_parallel_steps||1,inputs:{...(def.inputs||{})},outputs:{...(def.outputs||{})}};$('pipe-visibility').value=def.visibility||'public';renderSteps();dialog('pipeline-modal');}
$('remove-pipeline').onclick=safe(async()=>{if(!pipelineEditing||!await askConfirm('¿Eliminar este pipeline? Las ejecuciones anteriores se conservan.','Eliminar pipeline'))return;await api(base()+'/pipelines/'+encodeURIComponent(pipelineEditing),{method:'DELETE'});close('pipeline-modal');await loadPipelines();toast('Pipeline eliminado.');});
function openRun(id){
 const offline=vmStates.get(selected)?.network==='offline';
 const needsNetwork=presets.find(item=>item.id===id)?.online;
 $('run-note').textContent=offline&&needsNetwork?'Sin red. Para descargar paquetes, detén la máquina, activa Internet en Ajustes y vuelve a arrancar.':'Puedes seguir el progreso en Ejecuciones.';
 activePipeline=id;$('run-title').textContent='Ejecutar '+id;$('run-inputs').value='{}';$('run-json-details').open=false;dialog('run-modal');prepareRunInputs(id);}
$('confirm-run').onclick=safe(async()=>{let inputs;try{inputs=JSON.parse($('run-inputs').value||'{}');}catch{throw new Error('El JSON de entradas no es válido.');}if(!inputs||Array.isArray(inputs)||typeof inputs!=='object')throw new Error('Los inputs deben ser un objeto JSON.');const job=await api(base()+'/pipelines/'+encodeURIComponent(activePipeline)+'/runs',jsonBody({inputs}));activeJob=job.id;close('run-modal');navigate('jobs');await openJob(activeJob);toast('Ejecución iniciada.');});
let jobListSignature='';
async function loadJobs(){if(!selected)return;const jobs=(await api(base()+'/jobs?limit=200')).jobs;$('jobs-count').textContent=jobs.length+' ejecuciones';const signature=activeJob+'|'+jobs.map(j=>j.id+':'+j.status).join('|');if(signature!==jobListSignature){jobListSignature=signature;const list=$('job-list'),scroll=list.scrollTop;list.replaceChildren();if(!jobs.length)list.append(elt('p','placeholder','Todavía no hay ejecuciones.'));for(const job of jobs){const row=elt('button','job-row'+(job.id===activeJob?' active':'')),info=elt('div','grow');info.append(elt('strong','',job.pipeline_id),elt('small','',new Date(job.created_at).toLocaleString()));row.append(elt('span','badge '+job.status,job.status),info,elt('span','muted','→'));row.onclick=()=>safe(()=>openJob(job.id))();list.append(row);}list.scrollTop=scroll;}if(activeJob&&jobs.some(j=>j.id===activeJob)){const fresh=await api(base()+'/jobs/'+encodeURIComponent(activeJob));const sig=JSON.stringify([fresh.status,fresh.started_at,fresh.finished_at,fresh.error,fresh.steps]);if(sig!==jobDetailSignature){jobDetailSignature=sig;await renderJobDetail(fresh);}}}
let jobDetailSignature='';
async function openJob(id,refreshList=true){activeJob=id;jobDetailSignature='';const j=await api(base()+'/jobs/'+encodeURIComponent(id));await renderJobDetail(j);}
async function renderJobDetail(j){const id=j.id;const target=$('job-detail');const previousScroll=target.scrollTop;const previousDetails=[...target.querySelectorAll('details')].map((d,i)=>({key:d.querySelector('summary')?.textContent||String(i),open:d.open}));const previousFocus=target.contains(document.activeElement)?document.activeElement?.textContent:null;target.replaceChildren(elt('div','eyebrow','RESULTADO DE EJECUCIÓN'),elt('h2','',j.pipeline_id));if(j.inputs&&Object.keys(j.inputs).length){const o=elt('div','step-output');o.append(elt('strong','','Parámetros enviados al pipeline'),elt('pre','',JSON.stringify(j.inputs,null,2)));target.append(o);}if(j.outputs&&Object.keys(j.outputs).length){const o=elt('div','step-output');o.append(elt('strong','','Outputs del pipeline'),elt('pre','',JSON.stringify(j.outputs,null,2)));target.append(o);}
 const statusRow=elt('div','job-detail-actions');statusRow.append(elt('span','badge '+j.status,j.status),button('◇ Ver grafo de ejecución',()=>window.FIREPROJECTStudio?.viewJob(id),'subtle'));target.append(statusRow);const info=elt('div','job-meta');for(const [title,value] of [['ID',j.id],['Inicio',j.started_at||'—'],['Fin',j.finished_at||'—'],['Estado',j.status]]){const cell=elt('div');cell.append(elt('label','',title),elt('span','',value));info.append(cell);}target.append(info);if(j.error)target.append(elt('p','', 'Error: '+j.error));window.FIREPROJECTStudio?.jobUpdate(j);const outputs=j.steps||{};for(const [name,res] of Object.entries(outputs)){const block=elt('div','step-output');block.append(elt('strong','',name+' · salida '+res.returncode));if(res.invocation){const call=elt('details','audit-invocation');call.open=true;call.append(elt('summary','','Comando ejecutado / invocación'),elt('pre','',res.invocation.kind==='script'?res.invocation.script:res.invocation.kind==='pipeline'?('Pipeline '+res.invocation.pipeline+'\nInputs: '+JSON.stringify(res.invocation.inputs,null,2)):res.invocation.kind==='unresolved'?JSON.stringify(res.invocation.step_spec,null,2):(res.invocation.argv||[]).map(x=>JSON.stringify(x)).join(' ')));const pwd=elt('div','muted','Directorio: '+(res.invocation.cwd||'.')+' · '+(res.started_at||'—')+' → '+(res.finished_at||'—'));call.append(pwd);block.append(call);}if(res.outputs&&Object.keys(res.outputs).length)block.append(elt('pre','',JSON.stringify(res.outputs,null,2)));for(const key of ['stdout','stderr']){const detail=document.createElement('details');detail.open=key==='stdout';detail.append(elt('summary','',key+(res[key+'_truncated']?' (truncado)':'')),elt('pre','',res[key]||'(sin contenido)'));block.append(detail);}
 if(res.steps){const nested=elt('details');nested.open=true;nested.append(elt('summary','','Pasos internos · '+res.pipeline));
 const children=(obj,host,depth=0)=>{for(const [child,r] of Object.entries(obj||{})){const box=elt('details');box.style.marginLeft=(depth*14)+'px';box.append(elt('summary','',child+' · exit '+r.returncode));if(r.invocation)box.append(elt('pre','',r.invocation.kind==='script'?r.invocation.script:JSON.stringify(r.invocation,null,2)));box.append(elt('pre','',r.stdout||'(sin salida)'));if(r.stderr)box.append(elt('pre','',r.stderr));host.append(box);if(r.steps)children(r.steps,box,depth+1);}};
 children(res.steps,nested);block.append(nested);}
 target.append(block);}if(!Object.keys(outputs).length)target.append(elt('p','', 'Esperando resultados de los pasos…'));if(!terminal.has(j.status))target.append(button('Cancelar ejecución',async()=>{await api(base()+'/jobs/'+encodeURIComponent(id)+'/cancel',{method:'POST'});await loadJobs();},'danger-ghost'));else target.append(elt('span','muted','Registro conservado permanentemente para auditoría.'));const nextDetails=[...target.querySelectorAll('details')];for(const [i,d] of nextDetails.entries()){const key=d.querySelector('summary')?.textContent||String(i),old=previousDetails.find(x=>x.key===key);if(old)d.open=old.open;}target.scrollTop=previousScroll;if(previousFocus){const el=[...target.querySelectorAll('summary,button')].find(x=>x.textContent===previousFocus);el?.focus({preventScroll:true});}}
$('refresh-jobs').onclick=safe(loadJobs);
$('open-graph').onclick=()=>{window.FIREPROJECTStudio?.open({steps, pipelineId:$('pipe-id').value.trim(),description:$('pipe-description').value.trim(), savedId:pipelineEditing, readModel:()=>model(), yaml:buildYaml, updateSteps:x=>{steps=x;renderSteps();},getSteps:()=>steps,applyDefinition:def=>{steps=fromDefinition(def);$('pipe-id').value=def.id;$('pipe-description').value=def.description||'';$('pipe-visibility').value=def.visibility||'public';pipelineSchema={max_parallel_steps:def.max_parallel_steps||1,inputs:{...(def.inputs||{})},outputs:{...(def.outputs||{})}};renderSteps();},getSchema:()=>pipelineSchema,setSchema:x=>{pipelineSchema=x;}, validate:async y=>api(base()+'/pipelines/validate',jsonBody({yaml:y})), save:async y=>{await api(base()+'/pipelines',jsonBody({yaml:y},'PUT'));pipelineEditing=$('pipe-id').value.trim();await loadPipelines();}, run:async (id,target,inputs={})=>api(base()+'/pipelines/'+encodeURIComponent(id)+'/runs',jsonBody({inputs,target_step:target})), showJob:async id=>{activeJob=id;navigate('jobs');await openJob(id);}, notify:toast});};
const keyPerms=['pipelines:list','pipelines:read','pipelines:run','pipelines:write','pipelines:delete','jobs:read','jobs:cancel','files:read','files:write'];
const keyProfiles={integration:['pipelines:list','pipelines:read','pipelines:run','jobs:read'],readonly:['pipelines:list','pipelines:read','jobs:read'],full:keyPerms};
const kp=$('key-permission-list');
for(const perm of keyPerms){const label=elt('label','check'),input=document.createElement('input');input.type='checkbox';input.value=perm;label.append(input,document.createTextNode(perm));kp.append(label);}
function updateKeyProfile(){const v=$('key-profile').value;kp.hidden=v!=='custom';if(v!=='custom')for(const input of kp.querySelectorAll('input'))input.checked=(keyProfiles[v]||[]).includes(input.value);}
$('key-profile').onchange=updateKeyProfile;updateKeyProfile();
async function loadKeys(){if(!selected)return;const keys=(await api(base()+'/keys')).keys,list=$('key-list');list.replaceChildren();for(const k of keys){const row=elt('div','key-row'),info=elt('div');info.append(elt('strong','',k.name),elt('small','',' ···'+k.suffix+(k.revoked_at?' · Revocado':'')));info.append(elt('small','',k.permissions===null?'Permisos: acceso completo heredado':('Permisos: '+(k.permissions||[]).join(', '))));row.append(info);if(!k.revoked_at)row.append(button('Revocar',async()=>{if(!await askConfirm('¿Revocar este token?','Revocar acceso'))return;await api(base()+'/keys/'+encodeURIComponent(k.id),{method:'DELETE'});await loadKeys();toast('Token revocado.');},'danger-ghost'));list.append(row);}if(!keys.length)list.append(elt('p','placeholder','No hay tokens para este proyecto.'));}
$('create-key').onsubmit=safe(async e=>{e.preventDefault();const res=await api(base()+'/keys',jsonBody({name:$('key-name').value.trim(),permissions:$('key-profile').value==='custom'?[...kp.querySelectorAll('input:checked')].map(x=>x.value):keyProfiles[$('key-profile').value]}));$('new-key').hidden=false;$('new-key-value').textContent=res.api_key;$('key-name').value='';await loadKeys();toast('Token creado. Cópialo antes de salir.');});
$('copy-key').onclick=safe(async()=>{const value=$('new-key-value').textContent;if(!value)throw new Error('No hay token para copiar.');let copied=false;try{if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(value);copied=true;}}catch{}if(!copied){const t=document.createElement('textarea');t.value=value;t.style.cssText='position:fixed;left:-9999px;top:0';document.body.append(t);t.focus();t.select();copied=document.execCommand('copy');t.remove();}if(!copied)throw new Error('No se puede copiar automáticamente desde HTTP; selecciona y copia el token manualmente.');toast('Token copiado.');});
// Studio enhancements: scoped dashboard, command palette, and optional input form.
async function loadDashboard(){
 if(!selected)return;
 const pid=selected, project=projects.find(p=>p.id===pid);
 $('dashboard-title').textContent=project?.name||pid;
 $('dashboard-subtitle').textContent=(project?.description||'Workspace administrado')+' · '+(isolated()?'MicroVM dedicada':(project?.path||''));
 if(isolated()){await refreshVM(pid);if(selected!==pid||view!=='dashboard')return;paintVM();if(vmPending.has(pid)||!vmReady(pid))return;}
 const [overview,pipes,jobs]=await Promise.all([
  api(base()+'/overview'),api(base()+'/pipelines'),api(base()+'/jobs?limit=12')
 ]);
 if(selected!==pid)return;
 const f=overview.files||{}, p=pipes.pipelines||[], j=jobs.jobs||[];
 const quick=$('quick-list');quick.replaceChildren();
 for(const pipe of p.slice(0,6)){
  const run=button(pipe.id,()=>openRun(pipe.id),'quick-run');run.title=pipe.description||pipe.id;run.prepend(elt('span','','▶'));quick.append(run);
 }
 if(!p.length)quick.append(elt('span','muted','Elige una plantilla para empezar.'));
 const values=[String(f.file_count??'—'),formatSize(f.total_bytes),String(p.length),String(j.length)];
 $('dashboard-stats').querySelectorAll('strong').forEach((n,i)=>n.textContent=values[i]);
 const git=$('dashboard-git');git.replaceChildren();
 const g=overview.git||{};
 $('dashboard-git-refresh').hidden=!g.is_repository||(isolated()&&vmStates.get(pid)?.network!=='internet');
 for(const [key,value] of [['Estado',gitLabel(g)],['Rama',g.branch||'—'],['Directorio',isolated()?'/var/lib/fireproject/projects/workspace':project?.path||'—']]){
  const row=elt('div','studio-info-line');row.append(elt('span','',key),elt('strong','',value));git.append(row);
 }
 const activity=$('dashboard-activity');activity.replaceChildren();
 if(!j.length)activity.append(elt('p','muted','Todavía no hay ejecuciones.'));
 for(const job of j.slice(0,7)){
  const item=button(job.pipeline_id+' · '+job.status,()=>{navigate('jobs');return openJob(job.id);},'studio-activity-row');
  item.prepend(elt('span','badge '+job.status,job.status));
  item.append(elt('small','',shortDate(job.created_at)));activity.append(item);
 }
}
$('dashboard-refresh').onclick=safe(loadDashboard);
$('dashboard-git-refresh').onclick=safe(async()=>{await api(base()+'/git/refresh',{method:'POST'});await loadDashboard();toast('Estado remoto actualizado.');});
$('dashboard-jobs-link').onclick=()=>navigate('jobs');
$('dashboard-pipelines-link').onclick=()=>navigate('pipelines');
$('dashboard-new-pipeline').onclick=()=>{navigate('pipelines');newPipeline();close('pipeline-modal');$('open-graph').click();};
$('dashboard-console').onclick=()=>{$('terminal-toggle').click();};
function filterPipelines(){
 const query=$('pipeline-search').value.trim().toLocaleLowerCase();let count=0;
 for(const tile of $('pipeline-grid').children){const match=tile.textContent.toLocaleLowerCase().includes(query);tile.hidden=!match;if(match)count++;}
 $('pipeline-results-count').textContent=count+' visibles';
}
$('pipeline-search').addEventListener('input',filterPipelines);
const paletteItems=[
 ['Ir a proyectos',()=>navigate('home'),'⌂'],
 ['Resumen del proyecto',()=>navigate('dashboard'),'▦'],
 ['Ver pipelines',()=>navigate('pipelines'),'◇'],
 ['Explorar archivos',()=>navigate('files'),'▤'],
 ['Buscar contenido de archivos',()=>{navigate('files');$('ws-search-mode').value='content';$('ws-search-mode').dispatchEvent(new Event('change'));$('ws-search').focus();},'⌕'],
 ['Crear pipeline',()=>{navigate('pipelines');newPipeline();},'＋'],
 ['Ver ejecuciones',()=>navigate('jobs'),'◷'],
 ['Gestionar accesos',()=>navigate('access'),'♙'],
 ['Abrir terminal',()=>$('terminal-toggle').click(),'⌘'],
 ['Cambiar tema',()=>$('theme-toggle').click(),'◐']
];
function closePalette(){$('studio-palette').hidden=true;}
function renderPalette(){const query=$('studio-palette-search').value.trim().toLocaleLowerCase(),list=$('studio-palette-results');list.replaceChildren();
 for(const [name,action,icon] of paletteItems.filter(x=>x[0].toLocaleLowerCase().includes(query))){
  const item=button(icon+'  '+name,()=>{closePalette();if(!selected&&!/proyectos|tema/i.test(name))return toast('Selecciona primero un proyecto.',true);return action();},'studio-palette-item');list.append(item);
 }
 if(!list.children.length)list.append(elt('p','muted','No se encontraron acciones.'));
}
function openPalette(){if(!token)return;$('studio-palette').hidden=false;$('studio-palette-search').value='';renderPalette();$('studio-palette-search').focus();}
$('studio-palette-open').onclick=openPalette;
$('studio-palette-search').addEventListener('input',renderPalette);
$('studio-palette').onclick=e=>{if(e.target.id==='studio-palette')closePalette();};
document.addEventListener('keydown',e=>{
 const el=e.target,typing=el instanceof HTMLElement&&!!el.closest('input,textarea,[contenteditable="true"]');
 if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'){e.preventDefault();$('studio-palette').hidden?openPalette():closePalette();}
 if(e.key==='Escape'&&!$('studio-palette').hidden)closePalette();
 if(!typing&&e.key==='/'&&token&&!$('graph-modal').open){e.preventDefault();openPalette();}
});
function pipelineInputNames(def){const names=new Set();const rx=/\$\{\{\s*inputs\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}/g;
 for(const step of def?.steps||[]){const texts=[step.run,step.script,...(step.args||[]),...Object.values(step.env||{}),...Object.values(step.inputs||{})];for(const val of texts){for(const match of String(val??'').matchAll(rx))names.add(match[1]);}}
 return [...names];
}
async function prepareRunInputs(id){
 const target=$('run-fields');target.replaceChildren(elt('p','muted','Analizando parámetros…'));
 try{const info=await api(base()+'/pipelines/'+encodeURIComponent(id));if(activePipeline!==id)return;
  const specs=info.definition.inputs||{};
  const names=Object.keys(specs).length?Object.keys(specs):pipelineInputNames(info.definition);
  target.replaceChildren();
  if(info.definition.description)target.append(elt('p','muted',info.definition.description));
  if(!names.length){if(!info.definition.description)target.append(elt('p','muted','Este pipeline no necesita parámetros.'));return;}
  const controls=[];
  function sync(){const obj={};for(const [name,input,kind] of controls){let val=input.type==='checkbox'?input.checked:input.value;
    if(input.type!=='checkbox'&&val==='')continue;
    if(kind==='boolean')val=val==='true';
    if(kind==='integer'||kind==='number'){if(!Number.isFinite(Number(val)))continue;val=Number(val);}
    if(kind==='object'||kind==='array'){try{val=JSON.parse(val);}catch{continue;}}
    obj[name]=val;
   }$('run-inputs').value=JSON.stringify(obj,null,2);}
  for(const name of names){const spec=specs[name]||{type:'string',required:false},kind=spec.type||'string';
   const label=elt('label','',({entorno:'Nombre del entorno',paquetes:'Paquetes separados por espacios',comando:'Comando Bash'})[name]||name+' · '+kind+(spec.required?' · obligatorio':''));
   const input=elt('input');input.dataset.runParam=name;input.autocomplete='off';
   if(kind==='boolean'){const select=elt('select');for(const [title,value] of [['Sin enviar',''],['true','true'],['false','false']])select.add(new Option(title,value));select.value=spec.default===undefined?'':String(spec.default);select.dataset.runParam=name;select.onchange=sync;controls.push([name,select,kind]);label.append(select);target.append(label);continue;}
   else if(kind==='integer'||kind==='number'){input.type='number';input.step=kind==='integer'?'1':'any';input.value=spec.default===undefined?'':String(spec.default);}
   else{input.placeholder=spec.required?'Obligatorio':'Opcional · sin valor';input.value=spec.default===undefined?'':(typeof spec.default==='object'?JSON.stringify(spec.default):String(spec.default));}
   input.oninput=sync;input.onchange=sync;controls.push([name,input,kind]);label.append(input);target.append(label);
  }
  sync();
 }catch(e){target.replaceChildren(elt('p','muted','No se pudo cargar la definición: '+e.message));}
}
$('run-json-details').addEventListener('toggle',()=>{if($('run-json-details').open)$('run-inputs').focus();});

window.FIREPROJECTStudioConnect={getToken:()=>token,getProject:()=>selected,base,api,toast,openJob:async id=>{navigate('jobs');await openJob(id);}, getPipeline:async id=>api(base()+'/pipelines/'+encodeURIComponent(id)),getPipelines:async()=>api(base()+'/pipelines'),confirm:askConfirm};
let jobsSocket=null,jobsSocketProject='';
function connectJobsSocket(){
 if(jobsSocket&&jobsSocketProject===selected&&view==='jobs')return;
 if(jobsSocket){jobsSocket.close();jobsSocket=null;}
 if(!token||!selected||view!=='jobs'||!vmReady(selected))return;
 jobsSocketProject=selected;const scheme=location.protocol==='https:'?'wss:':'ws:';
 const ws=new WebSocket(scheme+'//'+location.host+'/admin/ws/jobs/'+encodeURIComponent(selected));jobsSocket=ws;
 ws.onopen=()=>ws.send(JSON.stringify({token}));ws.onmessage=()=>{if(view==='jobs'&&jobsSocket===ws)loadJobs().catch(e=>toast(e.message,true));};
 ws.onclose=()=>{if(jobsSocket===ws)jobsSocket=null;};
}
const originalNavigate=navigate;navigate=function(next){originalNavigate(next);connectJobsSocket();};
setInterval(()=>{if(!token||document.hidden)return;if(isolated()&&view==='home')refreshHome();else if(isolated()&&selected&&!vmPending.has(selected)){const id=selected;refreshVM(id).then(()=>{if(selected!==id)return;paintVM();if(!vmReady(id)&&['files','pipelines','jobs'].includes(view)){resetSession();navigate('dashboard');}});}if(selected&&view==='jobs'&&!jobsSocket&&vmReady(selected))loadJobs().catch(e=>toast(e.message,true));},6000);
})();
