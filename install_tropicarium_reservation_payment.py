#!/usr/bin/env python3
"""Tropicarium-only supervised reservation payment pilot. No live actions on install."""
import argparse
import ast
import os
from pathlib import Path
import shutil
import tempfile
from datetime import datetime

MARKER = '# WA_TROPICARIUM_RESERVATION_PAYMENT_V1'
PATCH = r'''
# WA_TROPICARIUM_RESERVATION_PAYMENT_V1
# Dedicated reservation-only checkout. Ordinary sales retain their existing flow.
import os as _rp_os
import json as _rp_json
import socket as _rp_socket
import tempfile as _rp_tempfile
import threading as _rp_threading
import time as _rp_time
import uuid as _rp_uuid
from pathlib import Path as _rp_Path
from decimal import Decimal as _rp_Decimal
from datetime import datetime as _rp_datetime, timezone as _rp_timezone

_RP_PATH = _rp_Path(__file__).resolve().with_name('wa_reservation_pending.json')
_RP_LOCK = _rp_threading.RLock()
_RP_CLASS = PanelBackendReservationApp
_RP_OLD_COLLECT = _RP_CLASS.reservation_collect
_RP_OLD_CLAIMED = _RP_CLASS._reservation_collect_claimed
_RP_OLD_READY = _RP_CLASS._check_items_ready_for_payment
_RP_OLD_IDLE = _RP_CLASS._handle_inactivity_timeout
_RP_OLD_CART = _RP_CLASS.start_cart_checkout


def _rp_target():
    return (str(getattr(base, 'PANEL_TYPE', '')).upper() == 'F'
            and int(getattr(base, 'PANEL_POSITION', -1)) == 0
            and str(getattr(base, 'RELAY_IP', '')) == '192.168.1.200'
            and str(RECEIPT_PRINTER_BUSINESS_PREMISE_ID) == 'WAF260005'
            and str(RECEIPT_PRINTER_TAX_NUMBER) == '45966923')


def _rp_prepaid(row):
    # Only authoritative claim-response metadata, never code prefix or LED color.
    return str(row.get('reserved_for') or '').strip().upper() in ('PLA', 'WOLT')


def _rp_payment_outcome(result, minor):
    if not isinstance(result, dict):
        return 'uncertain'
    outcome = result.get('outcome')
    if (outcome == 'committed' and result.get('requested_minor') == minor
            and result.get('delivered_minor') == minor):
        return 'paid'
    # The current TIM wrapper returns these before any commit, or after rollback.
    if (outcome in ('authorization_failed', 'authorization_rejected',
                    'rolled_back', 'dispense_error_rolled_back')
            and result.get('requested_minor') == minor
            and result.get('delivered_minor') == 0):
        return 'not_paid'
    return 'uncertain'


def _rp_save(record, first=False):
    # Atomic write, including file+directory fsync. Active record blocks a new
    # reservation or ordinary checkout after reboot. No automatic replay.
    with _RP_LOCK:
        if first and _RP_PATH.exists():
            raise RuntimeError('pending reservation transaction exists')
        fd, tmp = _rp_tempfile.mkstemp(prefix='.wa_reservation_', dir=str(_RP_PATH.parent))
        try:
            with _rp_os.fdopen(fd, 'w', encoding='utf-8') as fp:
                _rp_json.dump(record, fp, ensure_ascii=False, allow_nan=False)
                fp.flush()
                _rp_os.fsync(fp.fileno())
            if first:
                # Atomic create without replacing an existing pending journal.
                _rp_os.link(tmp, _RP_PATH)
                _rp_os.unlink(tmp)
            else:
                _rp_os.replace(tmp, _RP_PATH)
            fd = _rp_os.open(str(_RP_PATH.parent), _rp_os.O_RDONLY)
            try:
                _rp_os.fsync(fd)
            finally:
                _rp_os.close(fd)
        finally:
            if _rp_os.path.exists(tmp):
                _rp_os.unlink(tmp)


def _rp_update(record, **changes):
    with _RP_LOCK:
        record.update(changes)
        _rp_save(record)


def _rp_archive(record, phase):
    # Never erase unresolved state. Archive only a confirmed no-payment release
    # or fully reconciled collection. The archive is also mode 0600.
    # Completed history does not retain a live claim credential.
    _rp_update(record, phase=phase, claim_token=None)
    target = _RP_PATH.with_name('wa_reservation_' + record['request_id'] + '.json')
    _rp_os.replace(_RP_PATH, target)
    fd = _rp_os.open(str(_RP_PATH.parent), _rp_os.O_RDONLY)
    try:
        _rp_os.fsync(fd)
    finally:
        _rp_os.close(fd)


def _rp_log(message):
    print('[RESERVATION PAYMENT] ' + str(message), flush=True)


def _rp_message(self, key):
    translations = {
        'blocked': {'si':'Transakcija zahteva preverjanje. Obrnite se na podporo.',
                    'en':'Transaction requires review. Please contact support.',
                    'de':'Transaktion muss geprüft werden. Bitte kontaktieren Sie den Support.',
                    'hr':'Transakcija zahtijeva provjeru. Obratite se podršci.'},
        'not_paid': {'si':'Plačilo ni bilo izvedeno. Rezervacija ostane aktivna.',
                     'en':'Payment was not completed. Your reservation remains active.',
                     'de':'Zahlung nicht abgeschlossen. Ihre Reservierung bleibt aktiv.',
                     'hr':'Plaćanje nije dovršeno. Rezervacija ostaje aktivna.'},
        'preflight': {'si':'Prevzem trenutno ni mogoč. Poskusite pozneje.',
                      'en':'Collection is currently unavailable. Try again later.',
                      'de':'Abholung derzeit nicht möglich. Bitte später erneut versuchen.',
                      'hr':'Preuzimanje trenutno nije moguće. Pokušajte kasnije.'},
    }
    lang = str(getattr(self, 'lang', 'en')).lower()
    if lang == 'sl': lang = 'si'
    return translations[key].get(lang, translations[key]['en'])


def _rp_ui_done(self, message=None):
    self._wa_rp_busy = False
    self._checkout_in_progress = False
    self._verified_reservation = None
    self._reservation_claim_token = None
    try:
        screen = self.root.get_screen('reservation')
        screen.ids.reservation_collect_btn.disabled = False
        self.root.get_screen('cart').ids.cart_checkout_btn.disabled = False
        if message is not None:
            screen.ids.reservation_status.text = message
            if self.root.current in ('reservation', 'purchase_confirm'):
                self.root.current = 'reservation'
    except Exception:
        _rp_log('UI reset failed')
    self._reset_inactivity_timer()


def _rp_stop(self, record, reason):
    # Do NOT release a paid/uncertain claim or reopen automatically.
    try:
        _rp_update(record, phase='operator_review', review_reason=str(reason))
    except Exception:
        _rp_log('Could not update pending journal; existing guard retained')
    _rp_log('OPERATOR REVIEW required: ' + str(reason))
    _rp_ui_done(self, _rp_message(self, 'blocked'))


def _rp_release(self, record, reason, message):
    # Only used BEFORE any actuation and after known no-commit or no payment.
    def worker():
        try:
            result = self.reservation_client.release(
                code=record['code'], claim_token=record['claim_token'],
                panel_id=BACKEND_PANEL_ID, released_by='panel', release_reason=reason)
            if not isinstance(result, dict) or result.get('released') is not True:
                raise RuntimeError('claim release not confirmed')
            _rp_archive(record, 'released_no_payment')
        except Exception:
            Clock.schedule_once(lambda dt: _rp_stop(self, record, 'release_not_confirmed'), 0)
            return
        def done(dt):
            try:
                self._set_local_reservation_status(record['code'], 'active')
            finally:
                _rp_ui_done(self, message)
        Clock.schedule_once(done, 0)
    _rp_threading.Thread(target=worker, daemon=True, name='reservation-release').start()


def _rp_e2_exchange(payload, timeout=10.0):
    target = ('192.168.1.202', 48556)
    with _rp_socket.socket(_rp_socket.AF_INET, _rp_socket.SOCK_DGRAM) as sock:
        sock.bind(('192.168.1.100', 0))
        sock.settimeout(timeout)
        sock.sendto(_rp_json.dumps(payload).encode('utf-8'), target)
        data, sender = sock.recvfrom(65535)
    if sender != target:
        raise RuntimeError('unexpected E2 sender')
    reply = _rp_json.loads(data.decode('utf-8'))
    if reply.get('panel_type') != 'E2' or reply.get('position') != 2:
        raise RuntimeError('unexpected E2 panel')
    return reply


def _rp_e2_deliver(record):
    iid = record['item']['id']
    rid = record['request_id']
    reply = _rp_e2_exchange({'type':'remote_purchase', 'items':[iid], 'request_id':rid})
    rows = reply.get('results') or []
    if (reply.get('type') != 'remote_purchase_ack' or reply.get('request_id') != rid
            or reply.get('ok') is not True or len(rows) != 1
            or rows[0].get('id') != iid or rows[0].get('local_id') != iid
            or rows[0].get('ok') is not True or rows[0].get('duplicate') is not False):
        raise RuntimeError('E2 pulse not confirmed')
    state = _rp_e2_exchange({'type':'remote_request_state'}, 3.0)
    items = [it for it in state.get('items', []) if it.get('id') == iid]
    if (state.get('type') != 'panel_update' or len(items) != 1
            or items[0].get('enabled') is not False or items[0].get('status') != 'unavailable'):
        raise RuntimeError('E2 sold-state readback not confirmed')
    # Pulse success is not a verified physical door-open sensor reading.


def _rp_start_fiscal(self, record):
    invoice = record['invoice']
    issued = record['issued']
    item = dict(record['item'])
    total = item['price']
    self._last_invoice_number = invoice
    self._last_issue_datetime_iso = issued
    self._last_purchase_total = total
    contexts = getattr(self, '_receipt_context_by_invoice', None)
    if not isinstance(contexts, dict):
        self._receipt_context_by_invoice = contexts = {}
    contexts[invoice] = {'items':[dict(item)], 'total':total, 'issue_datetime_iso':issued}
    while len(contexts) > 20:
        contexts.pop(next(iter(contexts)))
    self._backend_pending_sales[invoice] = {'items':[dict(item)], 'total':total}
    _rp_update(record, fiscal_started=True)
    def worker():
        try:
            self._worker_send(invoice, issued, [dict(item)])
            result = self._fiscal_results_by_invoice.get(invoice) or {}
            status = str(result.get('status') or 'unknown')
        except Exception:
            status = 'error'
        def done(dt):
            _rp_update(record, fiscal_status=status)
            _rp_finish_if_ready(self, record)
        Clock.schedule_once(done, 0)
    _rp_threading.Thread(target=worker, daemon=True, name='reservation-fiscal').start()


def _rp_finish_if_ready(self, record):
    if record.get('phase') == 'operator_review':
        return
    if not record.get('confirmed'):
        return
    if record.get('payment') == 'paid' and record.get('fiscal_status') is None:
        return
    if record.get('payment') == 'paid' and record.get('fiscal_status') != 'ok':
        _rp_stop(self, record, 'fiscal_confirmation_pending')
        return
    _rp_archive(record, 'completed')
    item = dict(record['item'])
    pos, iid = item['panel_position'], item['id']
    paid = record['payment'] == 'paid'
    self._last_invoice_number = record['invoice'] if paid else ''
    self._last_purchased_items = [dict(item) if paid else dict(item, price=None)]
    self._last_purchased_hidden_id = None
    self._last_purchased_label = None
    self.receipt_available = paid
    self._wa_tropicarium_reopen_context = {
        'invoice': self._last_invoice_number, 'items': ((pos,iid),),
        'expires': _rp_time.monotonic() + 120.0, 'earliest': _rp_time.monotonic(),
    }
    self.cart_entries.clear()
    try:
        self.update_cart_badge()
        self.apply_translations()
    except Exception:
        _rp_log('UI refresh warning')
    _rp_ui_done(self)
    self._show_reservation_success_screen()
    _rp_log('COMPLETED panel=%s item=%s invoice=%s' % (pos, iid, record['invoice']))


def _rp_confirm(self, record):
    def worker():
        try:
            result = self.reservation_client.confirm(
                code=record['code'], claim_token=record['claim_token'],
                panel_id=BACKEND_PANEL_ID, redeemed_by='panel')
            if not isinstance(result, dict) or result.get('confirmed') is not True:
                raise RuntimeError('backend did not confirm collection')
        except Exception:
            Clock.schedule_once(lambda dt: _rp_stop(self, record, 'collection_confirmation_failed'), 0)
            return
        def done(dt):
            self._set_local_reservation_status(record['code'], 'redeemed')
            self.backend_sync_items_async()
            _rp_update(record, confirmed=True)
            _rp_finish_if_ready(self, record)
        Clock.schedule_once(done, 0)
    _rp_threading.Thread(target=worker, daemon=True, name='reservation-confirm').start()


def _rp_deliver(self, record, deadline, expected_screen):
    item = record['item']
    pos, iid = item['panel_position'], item['id']
    # The claim is never made public/available to other buyers. Do not send
    # a late unlock after the customer session has left the payment screen.
    if _rp_time.monotonic() + 15.0 >= deadline or self.root.current != expected_screen:
        _rp_stop(self, record, 'collection_window_ended_before_open')
        return
    current = self._get_panel_item(pos, iid)
    if not current or current.get('enabled') is not True:
        _rp_stop(self, record, 'inventory_changed_before_open')
        return
    _rp_update(record, phase='delivery_attempted')
    def opened(ok):
        if not ok:
            _rp_stop(self, record, 'door_pulse_or_state_uncertain')
            return
        try:
            current = self._get_panel_item(pos, iid)
            if current is not None:
                current['enabled'] = False
                if pos != 0:
                    current['status'] = 'unavailable'
            if pos == 0:
                base.save_items_state(self.items)
            else:
                base.save_remote_panels_state(self.remote_panels)
            _rp_update(record, delivery_ok=True, phase='delivery_acknowledged')
            if record['payment'] == 'paid':
                self.backend_post_event_async('purchase_completed', payload={
                    'invoice_number':record['invoice'], 'issue_datetime_iso':record['issued'],
                    'total':item['price'], 'items':[dict(item)]})
            _rp_confirm(self, record)
        except Exception:
            _rp_stop(self, record, 'inventory_or_confirmation_setup_failed')
    if pos == 0:
        # Fail-closed inventory before energizing; never reset to available on
        # a failed/ambiguous relay operation.
        try:
            current['enabled'] = False
            base.save_items_state(self.items)
            self.open_doors_sequential([iid], pulse_ms=base.DOOR_PULSE_MS,
                gap_ms=base.DOOR_GAP_MS,
                on_complete=lambda rows: opened(any(r.get('id') == iid and r.get('ok') is True for r in rows or [])))
        except Exception:
            _rp_stop(self, record, 'local_delivery_exception')
    else:
        def worker():
            try:
                _rp_e2_deliver(record)
                ok = True
            except Exception as exc:
                _rp_log('E2 delivery: ' + type(exc).__name__)
                ok = False
            Clock.schedule_once(lambda dt: opened(ok), 0)
        _rp_threading.Thread(target=worker, daemon=True, name='reservation-e2').start()


def _rp_claimed(self, code, claim_token, reservation):
    if not _rp_target():
        return _RP_OLD_CLAIMED(self, code, claim_token, reservation)
    if not getattr(self, '_wa_rp_busy', False) or _RP_PATH.exists():
        _rp_log('Unsolicited or duplicate collection callback blocked')
        return
    # Claim callback must be for the session that actually requested it.
    if (code != getattr(self, '_wa_rp_requested_code', None) or not claim_token
            or not isinstance(reservation, dict) or reservation.get('status') != 'claimed'
            or str(reservation.get('code') or '') != code):
        _rp_ui_done(self, _rp_message(self, 'preflight'))
        return
    # 300s requested hold (historical server cap). Use <=240s measured from
    # before the request, additionally limited by the actual reservation expiry.
    deadline = self._wa_rp_claim_start + 240.0
    record = {'request_id':'res-' + _rp_uuid.uuid4().hex, 'phase':'claimed',
              'code':code, 'claim_token':claim_token, 'reserved_for':str(reservation.get('reserved_for') or ''),
              'payment':'prepaid' if _rp_prepaid(reservation) else 'not_started',
              'invoice':None, 'issued':None, 'item':None, 'confirmed':False, 'fiscal_status':None}
    try:
        _rp_save(record, first=True)
    except Exception:
        _rp_log('Cannot create durable transaction journal; no payment or unlock')
        _rp_ui_done(self, _rp_message(self, 'blocked'))
        return
    try:
        if self.root.current != 'reservation':
            raise ValueError('customer left reservation screen')
        for raw_exp in (reservation.get('expires_at'), reservation.get('claim_expires_at')):
            if raw_exp:
                expiry = _rp_datetime.fromisoformat(str(raw_exp).replace('Z','+00:00'))
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=_rp_timezone.utc)
                deadline = min(deadline, _rp_time.monotonic() + (expiry - _rp_datetime.now(_rp_timezone.utc)).total_seconds())
        pos, iid = int(reservation['panel_position']), int(reservation['item_id'])
        if not ((pos == 0 and 1 <= iid <= 10) or (pos == 2 and 1 <= iid <= 9)):
            raise ValueError('unsupported compartment')
        raw = self._get_panel_item(pos, iid)
        if not raw or raw.get('enabled') is not True:
            raise ValueError('compartment not stocked')
        price = _rp_Decimal(str(raw['price']))
        tax = _rp_Decimal(str(raw['tax_pct']))
        if not price.is_finite() or not tax.is_finite() or tax != 0:
            raise ValueError('invalid Tropicarium price or tax')
        if record['payment'] != 'prepaid' and (price <= 0 or price != price.quantize(_rp_Decimal('0.01'))):
            raise ValueError('positive EUR-cent price required')
        item = {'id':iid, 'panel_position':pos, 'label':str(raw.get('label') or iid),
                'price':float(price), 'tax_pct':float(tax)}
        ready, error = _RP_OLD_READY(self, [item])
        if not ready:
            raise ValueError('existing relay readiness check rejected')
        if pos == 2:
            panel = self.remote_panels.get(2) or {}
            if str(panel.get('panel_type','')).upper() != 'E2' or panel.get('callback_ip') != '192.168.1.202':
                raise ValueError('unexpected E2 endpoint')
        _rp_update(record, item=item)
        if record['payment'] == 'prepaid':
            if _rp_time.monotonic() + 20 >= deadline:
                raise ValueError('claim too near expiry')
        else:
            if (_rp_time.monotonic() + 180 >= deadline or not self.payment_ready
                    or self.payment_service is None or getattr(self, '_payment_start_in_progress', False)):
                raise ValueError('insufficient claim time or POS not ready')
            _rp_update(record, invoice=str(base.next_invoice_number()),
                       issued=_rp_datetime.now().strftime('%Y-%m-%dT%H:%M:%S'))
    except Exception as exc:
        _rp_log('Preflight refused: ' + type(exc).__name__)
        _rp_release(self, record, 'reservation_payment_preflight_failed', _rp_message(self, 'preflight'))
        return
    self._verified_reservation = reservation
    self._reservation_claim_token = claim_token
    if record['payment'] == 'prepaid':
        _rp_log('PREPAID ' + record['reserved_for'].strip().upper())
        _rp_deliver(self, record, deadline, 'reservation')
        return
    minor = int(price * 100)
    lines = [f"{self._format_bouquet_name(item)}  {item['price']:.2f}€", f"{self.t('total')}: {item['price']:.2f}€"]
    self._show_payment_message(lines, self.t('please_pay_on_terminal'))
    expected_screen = self.root.current
    # Persist before asking the terminal. If a crash occurs after commit but
    # before its response, the active journal blocks a second charge.
    _rp_update(record, payment='started', phase='payment_started')
    def payment_worker():
        try:
            result = self.payment_service.take_payment(item['price'])
            outcome = _rp_payment_outcome(result, minor)
            _rp_update(record, payment=outcome, phase='payment_result',
                       terminal_outcome=str(result.get('outcome') or '') if isinstance(result, dict) else 'invalid')
            try:
                base.append_payment_terminal_log({'kind':'payment_terminal_result',
                    'invoice_number':record['invoice'], 'issue_datetime_iso':record['issued'],
                    'total':item['price'], 'items':[dict(item)], 'result':result})
            except Exception:
                _rp_log('Ordinary payment log failed; durable reservation record preserved')
        except Exception:
            Clock.schedule_once(lambda dt: _rp_stop(self, record, 'payment_outcome_or_log_uncertain'), 0)
            return
        def done(dt):
            try:
                self.backend_post_event_async('payment_result', payload={
                    'invoice_number':record['invoice'], 'issue_datetime_iso':record['issued'],
                    'total':item['price'], 'result':result})
            except Exception:
                _rp_log('Payment event notification failed')
            _rp_log('invoice=%s terminal=%s' % (record['invoice'], record['terminal_outcome']))
            if outcome == 'not_paid':
                _rp_release(self, record, 'payment_not_completed', _rp_message(self, 'not_paid'))
                return
            if outcome != 'paid':
                _rp_stop(self, record, 'payment_outcome_uncertain')
                return
            try:
                # Actual committed payment must be reported even if delivery fails.
                _rp_start_fiscal(self, record)
                if self.root.current == expected_screen:
                    self._show_payment_message(lines, self.t('payment_approved'))
                _rp_deliver(self, record, deadline, expected_screen)
            except Exception:
                _rp_stop(self, record, 'paid_completion_exception')
        Clock.schedule_once(done, 0)
    _rp_threading.Thread(target=payment_worker, daemon=True, name='reservation-payment').start()


def _rp_collect(self):
    if not _rp_target():
        return _RP_OLD_COLLECT(self)
    screen = self.root.get_screen('reservation')
    if getattr(self, '_wa_rp_busy', False) or getattr(self, '_checkout_in_progress', False):
        return
    if _RP_PATH.exists():
        screen.ids.reservation_status.text = _rp_message(self, 'blocked')
        return
    code = screen.ids.reservation_code_input.text.strip()
    if not code:
        screen.ids.reservation_status.text = self.t('reservation_code_invalid')
        return
    self._wa_rp_busy = True
    self._checkout_in_progress = True
    self._wa_rp_requested_code = code
    self._wa_rp_claim_start = _rp_time.monotonic()
    self._wa_tropicarium_reopen_context = None
    self.receipt_available = False
    self._last_purchased_items = []
    self._cancel_timers()
    screen.ids.reservation_collect_btn.disabled = True
    screen.ids.reservation_status.text = self.t('reservation_collecting')
    def worker():
        try:
            result = self.reservation_client.claim(code=code, panel_id=BACKEND_PANEL_ID,
                                                     claimed_by='panel', hold_seconds=300)
        except Exception:
            Clock.schedule_once(lambda dt: _rp_ui_done(self, self.t('reservation_backend_error')), 0)
            return
        def done(dt):
            if not isinstance(result, dict) or result.get('claimed') is not True:
                _rp_ui_done(self)
                self._reservation_verify_then_collect_invalid(result if isinstance(result, dict) else {})
                return
            self._reservation_collect_claimed(code, str(result.get('claim_token') or ''), result.get('reservation'))
        Clock.schedule_once(done, 0)
    _rp_threading.Thread(target=worker, daemon=True, name='reservation-claim').start()


def _rp_ready(self, items):
    if _rp_target() and (getattr(self, '_wa_rp_busy', False) or _RP_PATH.exists()):
        return False, _rp_message(self, 'blocked')
    return _RP_OLD_READY(self, items)


def _rp_cart(self, *args, **kwargs):
    if _rp_target() and getattr(self, '_wa_rp_busy', False):
        return
    return _RP_OLD_CART(self, *args, **kwargs)


def _rp_idle(self, *args, **kwargs):
    if _rp_target() and getattr(self, '_wa_rp_busy', False):
        return self._reset_inactivity_timer()
    return _RP_OLD_IDLE(self, *args, **kwargs)


_RP_CLASS.reservation_collect = _rp_collect
_RP_CLASS._reservation_collect_claimed = _rp_claimed
_RP_CLASS._check_items_ready_for_payment = _rp_ready
_RP_CLASS.start_cart_checkout = _rp_cart
_RP_CLASS._handle_inactivity_timeout = _rp_idle
_rp_log('V1 installed; Tropicarium-only; PLA/WOLT prepaid; others payment required')
# END WA_TROPICARIUM_RESERVATION_PAYMENT_V1
'''


def assignment(tree, name):
    found = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            try: found.append(ast.literal_eval(node.value))
            except Exception: found.append(None)
    if len(found) != 1:
        raise ValueError(f'{name}: expected one top-level assignment, found {len(found)}')
    return found[0]


def prepare(root):
    p = root / 'Panel_backend_merged.py'
    src = p.read_text(encoding='utf-8')
    base_src = (root / 'Panel.py').read_text(encoding='utf-8')
    tree = ast.parse(src)
    base_tree = ast.parse(base_src)
    if MARKER in src:
        raise ValueError('already installed; use --status')
    for name, value in {'RECEIPT_PRINTER_BUSINESS_PREMISE_ID':'WAF260005',
                        'RECEIPT_PRINTER_TAX_NUMBER':'45966923',
                        'RECEIPT_AUTO_PRINT_ENABLED':False}.items():
        if assignment(tree, name) != value:
            raise ValueError(f'Unexpected {name} (Tropicarium only)')
    if 'WA_TROPICARIUM_CUSTOMER_REOPEN_V1' not in src:
        raise ValueError('Expected Tropicarium reopen patch missing')
    functions = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    base_functions = {n.name for n in ast.walk(base_tree) if isinstance(n, ast.FunctionDef)}
    for node in ast.walk(base_tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            base_functions.update(a.asname or a.name.split('.')[0] for a in node.names)
    required = {'reservation_collect','_reservation_collect_claimed','_reservation_verify_then_collect_invalid',
                '_show_reservation_success_screen','_worker_send','_set_local_reservation_status',
                '_complete_successful_purchase_final_ui','backend_sync_items_async','backend_post_event_async',
                'open_doors_sequential'}
    base_required = {'_check_items_ready_for_payment','_handle_inactivity_timeout','start_cart_checkout',
                     '_show_payment_message','next_invoice_number','append_payment_terminal_log',
                     'save_items_state','save_remote_panels_state','_get_panel_item'}
    missing = (required-functions) | (base_required-base_functions)
    if missing:
        raise ValueError('Missing expected functions: '+', '.join(sorted(missing)))
    # Preserve all earlier overrides, insert before a terminal direct-run guard
    # if present; normal Tropicarium service imports this module via its launcher.
    lines = src.splitlines(keepends=True)
    index = len(lines)
    last = tree.body[-1]
    if isinstance(last, ast.If) and '__name__' in ast.unparse(last.test) and '__main__' in ast.unparse(last.test):
        index = last.lineno-1
    lines.insert(index, '\n'+PATCH+'\n')
    updated = ''.join(lines)
    compile(updated, str(p), 'exec')
    compile(PATCH, '<reservation-patch>', 'exec')
    return p, updated


def self_test():
    # Isolated helpers, no application import, network, terminal or relay access.
    tree = ast.parse(PATCH)
    keep = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in {'_rp_prepaid','_rp_payment_outcome'}]
    ns = {}
    exec(compile(ast.Module(body=keep,type_ignores=[]), '<tests>', 'exec'),ns)
    prepaid = ns['_rp_prepaid']; outcome = ns['_rp_payment_outcome']
    assert all(prepaid({'reserved_for':x}) for x in ('PLA',' pla ','WOLT','wolt'))
    assert not any(prepaid(x) for x in ({},{'reserved_for':'regular'},{'reserved_for':'not_wolt'},{'reserved_for':'WOLT-other'},{'wolt':True},{'code':'PLA123'}))
    def result(o, d): return {'outcome':o,'requested_minor':100,'delivered_minor':d}
    assert outcome(result('committed',100),100) == 'paid'
    assert outcome(result('committed',99),100) == 'uncertain'
    assert outcome(result('partial_commit',50),100) == 'uncertain'
    for o in ('authorization_failed','authorization_rejected','rolled_back','dispense_error_rolled_back'):
        assert outcome(result(o,0),100) == 'not_paid'
    assert outcome(result('dispense_error_rollback_failed',0),100) == 'uncertain'
    assert outcome(None,100) == 'uncertain'
    print('PASS: isolated type and payment-result tests')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',default='/home/wa_stopshop_mb/WA/Main_program/Fis')
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check',action='store_true')
    mode.add_argument('--apply',action='store_true')
    mode.add_argument('--status',action='store_true')
    mode.add_argument('--self-test',action='store_true')
    args=parser.parse_args(); root=Path(args.root)
    self_test()
    if args.self_test: return
    if args.status:
        active=root/'wa_reservation_pending.json'
        print('Patch installed:', MARKER in (root/'Panel_backend_merged.py').read_text(encoding='utf-8'))
        if not active.exists():
            print('No pending reservation transaction'); return
        import json
        row=json.loads(active.read_text(encoding='utf-8'))
        print('Pending reservation requires completion or operator review:')
        for k in ('phase','reserved_for','payment','invoice','issued','terminal_outcome','fiscal_status','delivery_ok','confirmed','review_reason'):
            print(k,':',row.get(k))
        item=row.get('item') or {}
        print('panel:',item.get('panel_position'),'item:',item.get('id'),'price:',item.get('price'))
        print('Do not delete the pending record or repeat payment before reconciliation.')
        return
    if (root/'wa_reservation_pending.json').exists():
        raise SystemExit('Pending reservation exists. Do not install over unresolved transaction.')
    p,updated=prepare(root)
    if args.check:
        print('PASS: deployed source anchors and syntax; no files modified.')
        print('Backend claim duration and real POS/door/FURS behavior still require supervised tests.')
        return
    backup=p.with_name(p.name+'.bak_reservation_payment_'+datetime.now().strftime('%Y%m%d_%H%M%S'))
    shutil.copy2(p,backup); os.chmod(backup,0o600)
    fd,tmp=tempfile.mkstemp(prefix='.reservation_patch_',dir=str(root))
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as fp:
            fp.write(updated); fp.flush(); os.fsync(fp.fileno())
        os.chmod(tmp,p.stat().st_mode & 0o777)
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
    print('SUCCESS: installed supervised Tropicarium reservation-payment pilot.')
    print('Backup:',backup)
    print('No payment, network, door or fiscal request made by installer.')
    print('Restart kiosk only with no active transaction. Test before unattended operation.')

if __name__ == '__main__':
    main()
