"""Starter definitions are copied into the guest, never run during creation."""
import yaml
from .errors import InvalidOperation

CATALOG = {
    'bash': ('Bash', 'Runs a command in the project folder.',
             {'comando':'pwd && ls -la'}, {'run':'bash','args':['-c','${{ inputs.comando }}']}),
    'micromamba': ('Micromamba', 'Creates an environment or adds conda-forge packages.',
                   {'entorno':'video','paquetes':'ffmpeg'},
                   {'env':{'NAME':'${{ inputs.entorno }}','PACKAGES':'${{ inputs.paquetes }}'},
                    'script':'''set -euo pipefail
[[ "$NAME" =~ ^[a-zA-Z][a-zA-Z0-9_-]*$ && "$NAME" != base ]] || exit 2
read -r -a specs <<< "$PACKAGES"
(( ${#specs[@]} > 0 )) || exit 2
for spec in "${specs[@]}"; do
  [[ "$spec" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.=+-]*$ ]] || exit 2
done
action=create
if [ -d "$MAMBA_ROOT_PREFIX/envs/$NAME/conda-meta" ]; then action=install; fi
micromamba "$action" -y -n "$NAME" -c conda-forge "${specs[@]}"
micromamba list -n "$NAME"'''}),
    'git': ('Git', 'Inicializa un repositorio si hace falta y muestra los cambios.',
            {}, {'script':'''set -eu
if [ ! -e .git ]; then git init -b main; fi
git status --short --branch'''}),
    'ffmpeg': ('FFmpeg', 'Installs FFmpeg with APT for the whole project.',
               {}, {'script':'''set -eu
sudo apt-get update
sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg
ffmpeg -version'''})
}

def catalogue():
    return [{'id':key,'name':v[0],'description':v[1],'online':key in ('ffmpeg','micromamba')} for key,v in CATALOG.items()]

def validate_selection(names):
    if not isinstance(names,list) or any(not isinstance(n,str) or n not in CATALOG for n in names) or len(set(names))!=len(names):
        raise InvalidOperation('Invalid template selection')
    return names

def definition(key):
    _,description,inputs,step=CATALOG[key]
    return yaml.safe_dump({'id':key,'visibility':'internal','description':description,
        'inputs':{k:{'type':'string','default':v} for k,v in inputs.items()},
        'steps':[{'id':'main','timeout_seconds':1800,**step}]},allow_unicode=True,sort_keys=False)
