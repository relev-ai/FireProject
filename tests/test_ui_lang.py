import re, subprocess, pathlib
ACC = re.compile(r'[\u00e1\u00e9\u00ed\u00f3\u00fa\u00fc\u00f1\u00bf\u00a1]')
ES_WORDS = ['tambien', 'tampoco', 'aunque', 'aqui', 'alli', 'ahi', 'algun', 'algunas', 'algunos', 'aquel', 'aquella', 'vosotros', 'nosotros', 'muy', 'pero', 'porque', 'cuando', 'donde', 'quien', 'quienes', 'cual', 'cuales', 'estan', 'estamos', 'estar', 'estara', 'estaban', 'hubo', 'hayan', 'hemos', 'eran', 'fueron', 'seran', 'hacer', 'hacen', 'hasta', 'desde', 'mismo', 'misma', 'puede', 'pueden', 'pueda', 'debe', 'deben', 'debemos', 'pese', 'segun', 'mediante', 'durante', 'mientras', 'luego', 'entonces', 'nunca', 'siempre', 'amenudo', 'usted', 'ustedes', 'senora', 'bueno', 'buena', 'nuevos', 'nuevas', 'viejo', 'vieja', 'antiguo', 'antigua', 'siguiente', 'propio', 'propia', 'propios', 'propias', 'ultimo', 'ultima', 'proxim', 'primero', 'primera', 'vacio', 'vacia', 'lleno', 'llena', 'cierta', 'verdadero', 'verdadera', 'falla', 'fallar', 'fallido', 'correcto', 'correcta', 'exitoso', 'pendiente', 'pendientes', 'listo', 'listos', 'listas', 'preparado', 'preparada', 'activo', 'activa', 'activar', 'desactivar', 'iniciar', 'iniciado', 'detener', 'detenido', 'arrancar', 'arranca', 'arrancando', 'cortar', 'buscado', 'busqueda', 'encontrar', 'encuentra', 'encuentran', 'mostrar', 'ocultar', 'editado', 'escribir', 'escrito', 'leido', 'usar', 'utilizar', 'empezar', 'empieza', 'comenzar', 'comienza', 'terminar', 'finalizar', 'cancelar', 'confirmar', 'aceptar', 'rechazar', 'rechaza', 'seleccion', 'marcar', 'marcado', 'abierto', 'abierta', 'subir', 'bajar', 'enviar', 'enviado', 'mandar', 'pedir', 'solicitar', 'solicita', 'requiere', 'necesita', 'necesario', 'intentar', 'volver', 'vuelve', 'cambiado', 'cambiar', 'transformacion', 'transformar', 'convertir', 'convierte', 'traducir', 'publica', 'diseno', 'documento', 'documentos', 'imagen', 'imagenes', 'formulario', 'pagina', 'paginas', 'instruccion', 'instrucciones', 'advertencia', 'aviso', 'mensaje', 'mensajes', 'etiqueta', 'etiquetas', 'cabecera', 'descripcion', 'descripciones', 'resultado', 'resultados', 'cambios', 'usuario', 'usuarios', 'contrasena', 'permiso', 'permisos', 'claves', 'codigo', 'codigos', 'texto', 'textos']
STRONG = ['salir','obligatorio', 'espacio', 'memoria', 'repositorio', 'comprobar', 'remoto', 'dedicado', 'dedicada', 'administrado', 'administrada', 'rama', 'consola', 'introducir', 'plantilla', 'plantillas', 'paquetes', 'entorno', 'entornos', 'partida', 'partidas', 'historial', 'guardar', 'guardado', 'guardada', 'abrir', 'cerrar', 'eliminar', 'seleccionar', 'selecciona', 'ejecutar', 'buscar', 'acciones', 'resultado', 'salida', 'entrada', 'proyecto', 'proyectos', 'archiv', 'carpeta', 'boton', 'ayuda', 'ventana', 'ventanas', 'pestana', 'pestanas', 'sesion', 'servidor', 'servicio', 'maquina', 'contenedor', 'linea', 'lineas', 'comandos', 'procesos', 'ejecucion', 'concurrencia', 'protegido', 'protegida', 'proteger', 'desproteger', 'importacion', 'coincidencia', 'difieren', 'tamano', 'limites', 'limite', 'excede', 'admite', 'permitido', 'permitida', 'bloqueado', 'denegado', 'deniega', 'faltan', 'existe', 'existen', 'sobrescribe', 'sobrescribir', 'aplica', 'aplicar', 'realiza', 'devuelve', 'devolver', 'registra', 'registrar', 'valida', 'validar', 'calcula', 'genera', 'generar', 'construye', 'modifica', 'modificar', 'elimina', 'renombra', 'protege', 'desprotege', 'usan', 'sirve', 'permite', 'impide', 'reintenta', 'detiene', 'reiniciar', 'levantar', 'apagar', 'caido', 'caida', 'encabezado', 'celdas', 'detras', 'nueva', 'nuevo', 'nombre', 'pantalla', 'casilla', 'menus', 'minimizar', 'visibilidad', 'publica', 'privada', 'guarda', 'carga', 'descarga', 'envia', 'recibe', 'crea', 'borra', 'mueve', 'copia', 'abre', 'cierra', 'edita', 'elimina']
def _mk(ws):
    return [re.compile(r'(?<![a-z0-9_])' + re.escape(w) + r'(?![a-z0-9_])') for w in ws]
PATTERNS = _mk(ES_WORDS)
STRONG_PATTERNS = _mk([w for w in STRONG if w not in ES_WORDS])
def _spanish(line):
    if ACC.search(line): return True
    low = line.lower()
    return sum(1 for p in PATTERNS if p.search(low)) >= 2
def _spanish_strict(line):
    return _spanish(line) or any(p.search(line.lower()) for p in STRONG_PATTERNS)
def test_ui_strings_are_english():
    root = pathlib.Path(__file__).resolve().parent.parent
    bad = []
    for path in sorted((root / 'fireproject').rglob('*')):
        if path.suffix not in ('.py', '.js', '.html'): continue
        if 'xterm' in path.name or 'deps' in path.parts: continue
        strict = path.suffix in ('.js', '.html')
        for i, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            if 'SELECT' in line or 'INSERT INTO' in line: continue
            hit = _spanish_strict(line) if strict else _spanish(line)
            if hit: bad.append(f'{path.relative_to(root)}:{i}: {line.strip()[:90]}')
    assert not bad, 'Spanish text remains:' + chr(10) + chr(10).join(bad[:25])
def test_static_js_parses():
    root = pathlib.Path(__file__).resolve().parent.parent
    for path in sorted((root / 'fireproject' / 'static').glob('*.js')):
        if 'xterm' in path.name: continue
        r = subprocess.run(['node', '--check', str(path)], capture_output=True, text=True)
        assert r.returncode == 0, path.name + chr(10) + r.stderr[:400]
def test_admin_version_injected(tmp_path):
    import tempfile
    from fastapi.testclient import TestClient
    from fireproject.registry import ProjectRegistry
    from fireproject.management import create_management_app
    import fireproject
    base = tmp_path
    (base / 'projects').mkdir(); (base / 'state').mkdir()
    reg = ProjectRegistry(base / 'projects', base / 'state')
    c = TestClient(create_management_app(reg, 'tok-test'))
    body = c.get('/admin').text
    assert ('v' + fireproject.__version__) in body
    assert 'v0.0.0' not in body and 'v0.16.0' not in body
