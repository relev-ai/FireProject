"""Optional browser smoke with guest doubles. Requires playwright + Chromium.

This never claims to launch a real VM; it checks the actual shipped UI against
the isolated gateway contract. Use scripts/smoke-isolation.py on the KVM host.
"""
import os
import socket
import tempfile
import threading
import time
from pathlib import Path
import uvicorn
from playwright.sync_api import sync_playwright, expect
from test_vm_gateway import FakeRunner, YAML
from fireproject.registry import ProjectRegistry
from fireproject.vm_gateway import VMGateway
from fireproject.management import create_management_app


class BrowserRunner(FakeRunner):
    # For WebSocket testing only: each double guest has its own loopback listener,
    # standing in for a connected Firecracker vsock. No host admin token forwarded.
    def __init__(self, base):
        super().__init__(base)
        self.servers={}
    def tunnel(self, runtime_id):
        if runtime_id not in self.servers:
            sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1];sock.close()
            server=uvicorn.Server(uvicorn.Config(self.clients[runtime_id].app,host='127.0.0.1',port=port,log_level='error'))
            thread=threading.Thread(target=server.run,daemon=True);thread.start()
            for _ in range(100):
                if server.started:break
                time.sleep(.02)
            self.servers[runtime_id]=(server,thread,port)
        return socket.create_connection(('127.0.0.1',self.servers[runtime_id][2]),timeout=10)
    def control(self,runtime_id,op):
        if op=='stop' and runtime_id in self.servers:
            server,thread,_=self.servers.pop(runtime_id);server.should_exit=True;thread.join(timeout=3)
        return super().control(runtime_id,op)
    def close(self):
        for server,thread,_ in self.servers.values():
            server.should_exit=True;thread.join(timeout=3)
        super().close()


def main():
    with tempfile.TemporaryDirectory() as temp:
        base=Path(temp);root=base/'projects';root.mkdir()
        reg=ProjectRegistry(root,base/'state')
        os.environ['FIREPROJECT_ENABLE_TERMINAL']='1'
        runner=BrowserRunner(base/'mock-vms');gateway=VMGateway(reg,runner)
        reg.create_project('analytics','Analytics API','analytics',True,'Procesamiento de datos y servicios de análisis.',network='internet',templates=['bash','git','micromamba'])
        reg.create_project('backend','Backend principal','backend',True,'Servicios internos, validaciones y pruebas.')
        reg.create_project('agents','Agentes','agents',True,'Entorno experimental para agentes y automatización.')
        (root/'analytics'/'README.md').write_text('# Analytics\nDatos de prueba')
        (root/'analytics'/'main.py').write_text('print("hello")\n')
        reg.project_service('analytics').create_pipeline(YAML)
        gateway.start('analytics')
        gateway.start('backend');gateway.stop('backend')
        app=create_management_app(reg,'ui-smoke-token',gateway=gateway)
        sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1];sock.close()
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='error'))
        thread=threading.Thread(target=server.run,daemon=True);thread.start()
        for _ in range(100):
            if server.started:break
            time.sleep(.05)
        try:
            with sync_playwright() as pw:
                browser=pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH') or None,headless=True,args=['--no-sandbox'])
                page=browser.new_page(viewport={'width':1440,'height':1000},color_scheme='light')
                errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
                page.set_default_timeout(6000)
                page.goto(f'http://127.0.0.1:{port}/admin')
                page.locator('#admin-token').fill('ui-smoke-token')
                page.locator('#login-form button').click()
                page.locator('.vm-card').first.wait_for()
                page.locator('.vm-card .vm-status.running').wait_for()
                if os.environ.get('PREVIEW_DIR'):
                    target=Path(os.environ['PREVIEW_DIR']);target.mkdir(parents=True,exist_ok=True)
                    page.wait_for_timeout(300)
                    page.screenshot(path=str(target/'dashboard-preview.png'),full_page=True)
                page.get_by_role('button',name='Abrir proyecto →').first.click()
                page.locator('#vm-status.running').wait_for()
                page.locator('#dashboard-activity').get_by_text('Todavía no hay ejecuciones.').wait_for()
                if os.environ.get('PREVIEW_DIR'):
                    page.screenshot(path=str(target/'project-preview.png'),full_page=True)
                page.locator('#vm-terminal').click()
                page.locator('.xterm-helper-textarea').wait_for(state='attached')
                expect(page.locator('.xterm-rows')).to_contain_text('$',timeout=15000)
                page.keyboard.type("printf 'FIREPROJECT_%s_OK\\n' TERMINAL")
                page.keyboard.press('Enter')
                expect(page.locator('.xterm-rows')).to_contain_text('FIREPROJECT_TERMINAL_OK',timeout=15000)
                if os.environ.get('PREVIEW_DIR'):
                    page.screenshot(path=str(target/'terminal-preview.png'),full_page=True)
                page.locator('#terminal-hide').click()
                page.locator('[data-view=files]').click()
                page.locator('#ws-tree').get_by_text('README.md',exact=True).wait_for()
                page.locator('[data-view=dashboard]').click()
                page.locator('#vm-stop').click();page.locator('#fireproject-confirm-ok').click()
                page.locator('#vm-status.stopped').wait_for()
                assert page.locator('[data-view=files]').is_disabled()
                page.locator('#dashboard-settings').click()
                page.locator('#edit-online').uncheck()
                page.locator('#project-edit-form .primary').click()
                expect(page.locator('#vm-network')).to_have_text('Sin red')
                page.locator('#vm-start').click();page.locator('#vm-status.running').wait_for()
                page.locator('#home-link').click()
                page.locator('#show-create').click()
                page.locator('#create-project input[name=name]').fill('Nuevo sandbox')
                if os.environ.get('PREVIEW_DIR'):
                    page.screenshot(path=str(target/'create-preview.png'))
                page.locator('#create-project input[name=internet]').uncheck()
                expect(page.locator('#starter-help')).to_contain_text('Sin red')
                page.locator('#create-project button.primary').click()
                page.locator('#dashboard-title').get_by_text('Nuevo sandbox',exact=True).wait_for()
                page.locator('#vm-status.running').wait_for()
                expect(page.locator('#quick-list button')).to_have_count(3)
                page.locator('#quick-templates').click()
                page.locator('#preset-list input[value=ffmpeg]').check()
                page.locator('#preset-form .primary').click()
                expect(page.locator('#quick-list button')).to_have_count(4)
                page.locator('[data-view=pipelines]').click()
                expect(page.locator('.pipeline-tile')).to_have_count(4)
                page.locator('.pipeline-tile').filter(has_text='micromamba').get_by_text('▶ Ejecutar').click()
                expect(page.locator('#run-note')).to_contain_text('Sin red')
                expect(page.locator('[data-run-param=paquetes]')).to_have_value('ffmpeg')
                page.locator('[data-close=run-modal]').first.click()
                page.locator('#home-link').click()
                page.set_viewport_size({'width':390,'height':844})
                page.locator('.vm-card').first.wait_for()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+2'), 'Mobile layout overflows'
                page.locator('#show-create').click()
                expect(page.locator('#create-modal')).to_be_visible()
                assert page.locator('#create-modal').evaluate('el => el.scrollWidth <= el.clientWidth + 2'), 'Mobile creation overflows'
                page.locator('#create-advanced summary').click()
                page.locator('#create-project input[name=start]').uncheck()
                expect(page.locator('#create-project button.primary')).to_have_text('Crear proyecto')
                assert not errors, errors
                browser.close()
                print('UI smoke passed (desktop + mobile, start/stop, project creation, file view, interactive xterm + WebSocket relay)')
        finally:
            server.should_exit=True;thread.join(timeout=5);runner.close()


if __name__=='__main__':
    main()
