#!/usr/bin/env python3
"""Read-only preflight for WA dual pricing / reusable business checkout.

Run as the kiosk user in the application's Fis directory. No application
imports, service changes, server requests, invoice DB reads, prints,
payments, configuration writes or credential collection.
--details includes selected pricing/fiscal code excerpts to plan an adapter.
Review output before sharing; secrets-bearing functions are intentionally
omitted, but do not share credentials or customer information.
"""
import argparse
import ast
import hashlib
from pathlib import Path
import re
import sys

FILES=('Panel.py','Panel_backend_merged.py','Fiscalisation.py',
       'receipt_printer.py','wa_invoice_core.py','wa_invoice_lifecycle.py',
       'wa_invoice_delivery.py','wa_b2b_checkout_ui.py','wa_b2b_checkout_bridge.py',
       'wa_b2b_runtime.py','wa_si_company_registry.py','install_wa_b2b_tropicarium.py')
SAFE_KEYS=('PANEL_TYPE','BACKEND_PANEL_ID_OVERRIDE','PANEL_POSITION',
           'PAYMENT_ENABLED','RECEIPT_PRINTER_ENABLED','RECEIPT_PRINTER_VAT_REGISTERED',
           'MACHINE_COUNTRY_CODE','COUNTRY_CODE','RECEIPT_PRINTER_CONNECTION',
           'RECEIPT_PRINTER_PAPER_WIDTH_CHARS')
HOOKS={'checkout_from_detail','start_cart_checkout','cart_items','_start_payment_for_items',
       '_handle_payment_result','_handle_payment_failure','_block_payment_before_start',
       '_worker_send','_country_process_transaction','_worker_send_with_auto_receipt',
       '_build_last_receipt_data','_worker_print_last_receipt','_receipt_printer_config',
       'get_amount_and_tax_entries','build_invoice_payload','send_one_invoice','process_transaction',
       'resend_failed_invoices','read_failed_invoices','write_failed_invoices',
       'append_failed_invoice','append_invoice_log','build_receipt_si','build_receipt_escpos',
       'print_receipt','build_furs_qr_payload','snapshot','buyer_payload','document_data',
       'canonical','paper_bytes','pdf_bytes','install_live','install','build_ui','lookup'}
DETAILS={'cart_items','checkout_from_detail','start_cart_checkout','_start_payment_for_items',
         '_country_process_transaction','_worker_send','_build_last_receipt_data',
         'get_amount_and_tax_entries','build_invoice_payload','process_transaction',
         'read_failed_invoices','write_failed_invoices','append_failed_invoice',
         'append_invoice_log','build_receipt_si','build_receipt_escpos'}
PRICE_CODE=re.compile(r'\b(tax_pct|tax_rate|vat_rate|price|price_cents|tax_entries|tax_percent|rate_pct)\b',re.I)
PRICE_METHOD=re.compile(r'(?:admin.*(?:edit|save)|edit.*(?:item|price)|save.*(?:item|price|config)|load.*(?:items?|config)|(?:item|panel|config).*(?:update|save|load|sync|payload)|(?:backend|remote).*(?:sync|config|items?))',re.I)
# Skip whole functions with possibly sensitive code rather than print
# a partially-redacted credential, URI, certificate, or private key.
SENSITIVE=re.compile(r'(?i)password|passwd|secret|api[_-]?key|authorization|bearer\s|private[_-]?key|BEGIN [A-Z ]*PRIVATE KEY|smtp_user|smtp_pass|://[^\s]+@|https?://|\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b')
MARKERS=('WA_TROPICARIUM_B2B_LIVE_V1','WA_B2B_ADMIN_PREVIEW_V1',
         'WA_TROPICARIUM_CUSTOMER_REOPEN_V1','WA B2B checkout UI V3.2',
         'Candidate v1 supports the confirmed exempt seller only',
         'Only the exempt-seller candidate is supported')

def top_assignments(tree):
    for n in tree.body:
        if isinstance(n,ast.Assign):
            for target in n.targets:
                if isinstance(target,ast.Name):yield target.id,n.value
        elif isinstance(n,ast.AnnAssign) and isinstance(n.target,ast.Name):
            yield n.target.id,n.value

def safe_value(node):
    try:v=ast.literal_eval(node)
    except (ValueError,TypeError,SyntaxError):return '<computed>'
    if type(v) in (bool,int) or v is None:return repr(v)
    if isinstance(v,str) and re.fullmatch(r'[A-Za-z0-9_.\-]{1,60}',v):return repr(v)
    return '<set; value not collected>'

def funcs(tree):
    for n in tree.body:
        if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)):
            yield n.name,n
        if isinstance(n,ast.ClassDef):
            for m in n.body:
                if isinstance(m,(ast.FunctionDef,ast.AsyncFunctionDef)):
                    yield n.name+'.'+m.name,m

def block(src,n):
    lines=src.splitlines()
    return '\n'.join(lines[n.lineno-1:n.end_lineno])

def inspect(root,name,details):
    path=root/name
    if not path.is_file() or path.is_symlink():
        print('MISSING / SKIPPED:',name);return
    raw=path.read_bytes()
    print('\n===',name,'===')
    print('sha256:',hashlib.sha256(raw).hexdigest())
    try:
        src=raw.decode('utf-8-sig')
        tree=ast.parse(src,filename=name)
        compile(tree,name,'exec')
    except (UnicodeError,SyntaxError,ValueError) as e:
        print('SOURCE CHECK FAILED:',type(e).__name__);return
    print('syntax: PASS')
    settings=dict(top_assignments(tree))
    for k in SAFE_KEYS:
        if k in settings:print(k+':',safe_value(settings[k]))
    for k in ('RECEIPT_PRINTER_TAX_NUMBER','RECEIPT_PRINTER_BUSINESS_PREMISE_ID',
              'RECEIPT_PRINTER_ELECTRONIC_DEVICE_ID','TAX_NUMBER',
              'BUSINESS_PREMISE_ID','ELECTRONIC_DEVICE_ID'):
        if k in settings:print(k+': configured (value not collected)')
    smtp_keys=[k for k in settings if k.startswith('MONTHLY_INVOICE_SMTP_')]
    if smtp_keys:print('SMTP config field names only:',', '.join(sorted(smtp_keys)))
    for marker in MARKERS:
        if marker in src:print('marker:',marker)
    selected=[]
    for qual,n in funcs(tree):
        code=block(src,n)
        related=bool(PRICE_CODE.search(code) and PRICE_METHOD.search(qual))
        if n.name in HOOKS or related:
            args=[x.arg for x in n.args.posonlyargs+n.args.args+n.args.kwonlyargs]
            print(f'  {qual}({", ".join(args)}) : {n.lineno}-{n.end_lineno}')
        if details and (n.name in DETAILS or related):
            selected.append((qual,n,code))
    if details:
        for qual,n,code in selected:
            print(f'\n--- {qual}, lines {n.lineno}-{n.end_lineno} ---')
            if SENSITIVE.search(code):
                print('[omitted: sensitive-looking code; use targeted review]')
                continue
            if len(code.splitlines())>250:
                print('[long function; selectively request relevant lines later]')
                continue
            print(code)
        # Extract the literal Kivy AdminEditItemScreen only, not the full
        # KV source (which may contain unrelated terms or configuration).
        if name=='Panel.py' and isinstance(settings.get('KV'),ast.Constant):
            kv=settings['KV'].value
            if isinstance(kv,str):
                lines=kv.splitlines()
                for i,l in enumerate(lines):
                    if re.match(r'^<[^>]*AdminEdit[^>]*>\s*:',l,re.I):
                        end=i+1
                        while end<len(lines) and not re.match(r'^<[^>]+>\s*:',lines[end]):
                            end+=1
                        part='\n'.join(lines[i:min(end,i+180)])
                        print('\n--- Admin edit KV rule ---')
                        if SENSITIVE.search(part):print('[omitted: sensitive-looking code]')
                        else:print(part)
                        if end>i+180:print('[remaining rule omitted]')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path.cwd())
    parser.add_argument('--details',action='store_true',
                        help='Print selected non-sensitive source excerpts.')
    args=parser.parse_args()
    root=args.root.resolve()
    if not root.is_dir() or not (root/'Panel.py').is_file():
        raise SystemExit('STOP: specify the actual kiosk Fis directory.')
    print('=== WA KIOSK READ-ONLY PREFLIGHT V1 ===')
    print('Python:',sys.version.split()[0])
    print('Mode:','DETAILS' if args.details else 'SUMMARY')
    print('No application import, secrets or customer data collection intended.')
    extra=sorted(p.name for p in root.glob('Fiscalisation*.py')
                 if p.name not in FILES)
    for name in (*FILES,*extra):
        inspect(root,name,args.details)
    print('\n=== LOCAL STORAGE CANDIDATES (filenames only) ===')
    for p in sorted(root.iterdir()):
        if p.is_file() and not p.is_symlink() and p.suffix.lower() in ('.json','.db','.sqlite','.sqlite3','.csv'):
            if not SENSITIVE.search(p.name):print(p.name)
    print('\nDONE: read-only source inventory. No production files or services modified.')

if __name__=='__main__':main()
