#!/usr/bin/env python3
"""Install an authenticated-admin-only B2B UI preview, no checkout hooks.
Run from the target kiosk directory. Does not restart services.
"""
import argparse
import ast
import datetime
import os
from pathlib import Path
import shutil
import stat
import tempfile

BEGIN='# BEGIN WA_B2B_ADMIN_PREVIEW_V1'
END='# END WA_B2B_ADMIN_PREVIEW_V1'
BLOCK=BEGIN+'''
def _wa_install_b2b_admin_preview(cls):
    # This is deliberately isolated from checkout, payment and fiscalization.
    from kivy.uix.button import Button
    from kivy.uix.modalview import ModalView
    from kivy.metrics import dp
    import wa_b2b_checkout_ui as ui
    import wa_si_company_registry as registry
    original = cls.goto_admin_panel

    def authorized(app):
        return bool(getattr(app, 'root', None)
                    and app.root.current == 'admin_panel'
                    and app.admin_has_full_privileges()
                    and not getattr(app, '_checkout_in_progress', False)
                    and not getattr(app, '_wa_rp_busy', False))

    def open_preview(app):
        if not authorized(app) or getattr(app, '_wa_b2b_preview_modal', None):
            return
        modal = ModalView(size_hint=(1,1), auto_dismiss=False)
        screen = app.root.get_screen('admin_panel')
        manager = app.root
        widget = None
        def close(*_):
            modal.dismiss(animation=False)
        def nav_changed(_manager, current):
            if current != 'admin_panel':
                close()
        def dismissed(*_):
            if widget is not None:
                widget.dispose()
            manager.unbind(current=nav_changed)
            if getattr(app, '_wa_b2b_preview_modal', None) is modal:
                app._wa_b2b_preview_modal = None
        try:
            widget = ui.build_ui(
                getattr(app, 'lang', 'si'),
                lambda tax: registry.lookup(registry.DEFAULT_DB,tax),
                lambda _buyer: close(), close,
                preview=True, timeout=90,
                background_source=getattr(screen,'bg_image_source',None),
                font_name=getattr(app,'FONT_MAIN',None))
            modal.add_widget(widget)
            modal.bind(on_dismiss=dismissed)
            manager.bind(current=nav_changed)
            app._wa_b2b_preview_modal = modal
            modal.open(animation=False)
        except Exception as exc:
            dismissed()
            print('[WA B2B PREVIEW] open failed:', type(exc).__name__)

    def attach(app):
        screen = app.root.get_screen('admin_panel')
        existing = getattr(screen, '_wa_b2b_preview_button', None)
        if existing is not None:
            existing.disabled = not authorized(app)
            existing.opacity = 1 if authorized(app) else 0
            existing.size_hint_x = 1 if authorized(app) else 0.001
            return
        if not authorized(app):
            return
        parent = screen.ids.admin_back_btn.parent
        button = Button(text='B2B TEST', font_size='22sp',
                        background_normal='', background_color=(.20,.33,.23,1),
                        color=(1,1,1,1))
        button.bind(on_release=lambda *_: open_preview(app))
        parent.add_widget(button)
        screen._wa_b2b_preview_button = button
        print('[WA B2B PREVIEW] authenticated admin test button available')

    def wrapped(app, *args, **kwargs):
        result = original(app, *args, **kwargs)
        try:
            if app.root and app.root.current == 'admin_panel':
                attach(app)
        except Exception as exc:
            print('[WA B2B PREVIEW] admin button not added:', type(exc).__name__)
        return result

    cls.goto_admin_panel = wrapped

try:
    _wa_install_b2b_admin_preview(PanelBackendReservationApp)
    print('[WA B2B PREVIEW] installed; payment and fiscalization untouched')
except Exception as _wa_b2b_preview_exc:
    print('[WA B2B PREVIEW] disabled:', type(_wa_b2b_preview_exc).__name__)
'''+END+'\n\n'

def is_main(node):
    if not isinstance(node,ast.If):return False
    t=node.test
    return (isinstance(t,ast.Compare) and isinstance(t.left,ast.Name)
            and t.left.id=='__name__' and len(t.ops)==1 and isinstance(t.ops[0],ast.Eq)
            and len(t.comparators)==1 and isinstance(t.comparators[0],ast.Constant)
            and t.comparators[0].value=='__main__')

def prepare(root):
    p=root/'Panel_backend_merged.py'
    s=p.read_text(encoding='utf-8')
    if BEGIN in s or END in s:raise ValueError('Preview marker already present')
    tree=ast.parse(s)
    if not any(isinstance(n,ast.ClassDef) and n.name=='PanelBackendReservationApp' for n in tree.body):
        raise ValueError('Expected application class not found')
    guards=[n for n in tree.body if is_main(n)]
    if len(guards)!=1:raise ValueError('Expected exactly one top-level application entrypoint')
    entry=guards[0]
    # Require the known reservation checkout wrapper before the entrypoint.
    if not any(isinstance(n,ast.Assign) and n.lineno<entry.lineno
               and any(ast.unparse(t)=='_RP_CLASS.start_cart_checkout' for t in n.targets)
               and ast.unparse(n.value)=='_rp_cart' for n in tree.body):
        raise ValueError('Expected reservation wrapper missing; nothing changed')
    if 'WA_TROPICARIUM_CUSTOMER_REOPEN_V1' not in s:
        raise ValueError('Expected Tropicarium patch missing; nothing changed')
    base=(root/'Panel.py').read_text(encoding='utf-8')
    if 'id: admin_back_btn' not in base or 'def admin_has_full_privileges(' not in base:
        raise ValueError('Expected admin navigation not found')
    for f in ('wa_b2b_checkout_ui.py','wa_si_company_registry.py'):
        compile((root/f).read_text(encoding='utf-8'),f,'exec')
    lines=s.splitlines(keepends=True)
    updated=''.join(lines[:entry.lineno-1])+BLOCK+''.join(lines[entry.lineno-1:])
    compile(updated,str(p),'exec')
    return p,s,updated

def atomic_write(p,text):
    mode=stat.S_IMODE(p.stat().st_mode)
    fd,tmp=tempfile.mkstemp(prefix='.'+p.name+'.',dir=p.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp,mode)
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    g=parser.add_mutually_exclusive_group(required=True)
    g.add_argument('--check',action='store_true')
    g.add_argument('--apply',action='store_true')
    g.add_argument('--remove',action='store_true')
    a=parser.parse_args()
    root=Path(__file__).resolve().parent
    if a.remove:
        p=root/'Panel_backend_merged.py'
        s=p.read_text(encoding='utf-8')
        if s.count(BEGIN)!=1 or s.count(END)!=1:
            raise SystemExit('Preview markers missing or ambiguous; nothing changed')
        if BLOCK not in s:
            raise SystemExit('Preview block differs from installer; nothing changed')
        updated=s.replace(BLOCK,'',1)
        compile(updated,str(p),'exec')
    else:
        p,s,updated=prepare(root)
    if a.check:
        print('PASS: expected production class, reservation wrapper, admin navigation and syntax. No files modified.')
        return
    if p.read_text(encoding='utf-8')!=s:
        raise SystemExit('Source changed during preparation; nothing changed')
    backup=p.with_name(p.name+'.bak_b2b_preview_'+datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    shutil.copy2(p,backup)
    atomic_write(p,updated)
    print('Backup:',backup.name)
    print('Removed preview.' if a.remove else 'Installed admin-only preview.')
    print('Restart the kiosk during a confirmed idle maintenance window.')
if __name__=='__main__':main()
