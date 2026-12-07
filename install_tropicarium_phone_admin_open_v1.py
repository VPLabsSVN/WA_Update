#!/usr/bin/env python3
"""Route WA Connect Open Door commands to physical-only Admin Open on F/E2."""
import argparse
import ast
import os
import shutil
import tempfile
from pathlib import Path
from datetime import datetime

MARK = '# WA_TROPICARIUM_PHONE_ADMIN_OPEN_V1'
HELPERS = '''
# WA_TROPICARIUM_PHONE_ADMIN_OPEN_V1
def _wa_phone_admin_request(cmd, panel_id):
    import hashlib
    payload = cmd.get("payload") or {}
    pos = int(payload.get("panel_position", 0))
    version = int(cmd.get("version", 0))
    if pos not in (0, 2) or version <= 0:
        raise ValueError("invalid admin command target/version")
    raw = payload.get("item_ids")
    if not isinstance(raw, list) or not raw:
        raise ValueError("missing item IDs")
    ids = []
    for value in raw:
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError("invalid item ID")
        iid = int(value)
        if not 1 <= iid <= (10 if pos == 0 else 9) or iid in ids:
            raise ValueError("invalid or duplicate item ID")
        ids.append(iid)
    # Stable ID for repeated delivery of the same backend command.
    rid = "admin-" + hashlib.sha256(
        ("%s|%s|%s|%s" % (panel_id, version, pos, ",".join(map(str, sorted(ids))))).encode()
    ).hexdigest()[:32]
    return pos, ids, {"type": "admin_open" if pos == 0 else "remote_admin_open",
                      "items": ids, "request_id": rid}


def _wa_phone_admin_ack(pos, ids, request, ack):
    expected = "admin_open_ack" if pos == 0 else "remote_admin_open_ack"
    if not isinstance(ack, dict) or ack.get("type") != expected or ack.get("request_id") != request["request_id"]:
        raise RuntimeError("unexpected admin ACK")
    if pos == 2 and (ack.get("panel_type") != "E2" or ack.get("position") != 2
                     or ack.get("inventory_unchanged") is not True):
        raise RuntimeError("E2 admin ACK identity/inventory mismatch")
    rows = ack.get("results") or []
    if not isinstance(rows,list) or sorted(int(r["id"]) for r in rows) != sorted(ids):
        raise RuntimeError("admin ACK results mismatch")
    return rows, ack.get("ok") is True and all(r.get("ok") is True for r in rows)


def _wa_phone_admin_open(self, cmd):
    import socket
    import json
    pos = None
    ids = []
    try:
        pos, ids, request = _wa_phone_admin_request(cmd, BACKEND_PANEL_ID)
        if pos == 2:
            remote = self.remote_panels.get(2) or {}
            if (str(remote.get("panel_type","")).upper() != "E2"
                    or remote.get("callback_ip") != "192.168.1.202"):
                raise RuntimeError("E2 endpoint unavailable")
        target = ("192.168.1.200" if pos == 0 else "192.168.1.202",48556)
        # Existing firmware physical-only command, NOT Modbus purchase pulse.
        # No writes to inventory, LED status, reservations, payment or fiscal.
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
            sock.bind(("192.168.1.100",0))
            sock.settimeout(15.0)
            sock.sendto(json.dumps(request,separators=(",",":")).encode(),target)
            data,addr = sock.recvfrom(65535)
        if addr != target:
            raise RuntimeError("unexpected admin ACK sender")
        ack = json.loads(data.decode())
        print("[PHONE ADMIN OPEN] panel=%s ACK=%s" % (pos,ack),flush=True)
        rows,ok = _wa_phone_admin_ack(pos,ids,request,ack)
        for row in rows:
            self.backend_post_door_event_async(item_id=int(row["id"]),panel_position=pos,
                action="admin_open",success=row.get("ok") is True,error_text=row.get("error"))
        print("[PHONE ADMIN OPEN] panel=%s items=%s success=%s; physical-only" % (pos,ids,ok),flush=True)
    except Exception as exc:
        # No automatic retransmission/fallback to a purchase pulse.
        print("[PHONE ADMIN OPEN] panel=%s items=%s failed: %s: %s" %
              (pos,ids,type(exc).__name__,exc),flush=True)
        try:
            self.backend_post_event_async("remote_admin_open_failed",severity="warning",
                payload={"panel_position":pos,"item_ids":ids,"error":str(exc)[:160]})
        except Exception:
            pass
'''
OLD = '''        elif command_type == "reopen_door":
            item_ids = [int(x) for x in (payload.get("item_ids") or []) if x is not None]
            panel_position = int(payload.get("panel_position", base.PANEL_POSITION) or base.PANEL_POSITION)
            if panel_position == int(base.PANEL_POSITION):
                self.open_doors_sequential(item_ids, pulse_ms=base.DOOR_PULSE_MS, gap_ms=base.DOOR_GAP_MS)
            else:
                try:
                    ack = self._send_remote_message_with_ack(panel_position, {
                        "type": "remote_reopen",
                        "items": item_ids,
                    })
                    print(f"[BACKEND] reopen_door remote ack={ack}")
                except Exception as e:
                    print(f"[BACKEND] reopen_door remote failed: {e}")
'''
NEW = '''        elif command_type == "reopen_door":
            if _rp_target():
                _wa_phone_admin_open(self, cmd)
            else:
                print("[PHONE ADMIN OPEN] target mismatch; command not executed")
'''

def selftest():
    tree=ast.parse(HELPERS)
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in
           ("_wa_phone_admin_request","_wa_phone_admin_ack")]
    env={}
    exec(compile(ast.Module(body=nodes,type_ignores=[]),"<test>","exec"),env)
    make=env["_wa_phone_admin_request"]
    check=env["_wa_phone_admin_ack"]
    for pos,iid,wire,ack_type in ((0,10,"admin_open","admin_open_ack"),
                                  (2,9,"remote_admin_open","remote_admin_open_ack")):
        cmd={"version":123,"payload":{"panel_position":pos,"item_ids":[iid]}}
        p,ids,req=make(cmd,"Tropicarium")
        assert p==pos and ids==[iid] and req["type"]==wire
        assert make(cmd,"Tropicarium")[2]==req
        assert len(req["request_id"])<48
        ack={"type":ack_type,"request_id":req["request_id"],"ok":True,
             "results":[{"id":iid,"ok":True}]}
        if pos==2:
            ack.update(panel_type="E2",position=2,inventory_unchanged=True)
        assert check(p,ids,req,ack)[1]
        try:
            check(p,ids,req,dict(ack,request_id="wrong"))
        except RuntimeError:
            pass
        else:
            raise AssertionError("incorrect request ID accepted")
    for pos,ids in ((0,[11]),(2,[10]),(2,[1,1]),(3,[1]),(0,[])):
        try:
            make({"version":1,"payload":{"panel_position":pos,"item_ids":ids}},"Tropicarium")
        except ValueError:
            pass
        else:
            raise AssertionError("invalid target accepted")
    print("PASS: F/E2 physical admin requests, stable request ID, bounds and ACK validation")

def prepare(root):
    p=root/"Panel_backend_merged.py"
    src=p.read_text(encoding="utf-8")
    if MARK in src:
        raise ValueError("Already installed")
    anchor="# WA_TROPICARIUM_RESERVATION_PAYMENT_V1\n"
    if "# WA_TROPICARIUM_RESERVATION_SIMPLE_V6" not in src or src.count(anchor)!=1:
        raise ValueError("Expected installed Simple V6")
    if src.count(OLD)!=1:
        raise ValueError("Phone open source anchor mismatch; no files modified")
    updated=src.replace(OLD,NEW,1).replace(anchor,HELPERS+"\n"+anchor,1)
    compile(updated,str(p),"exec")
    # Ensure no edits to the installed V6 reservation add-on.
    assert updated.split(anchor,1)[1]==src.split(anchor,1)[1]
    return p,updated

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",default="/home/wa_stopshop_mb/WA/Main_program/Fis")
    modes=parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check",action="store_true")
    modes.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    selftest()
    p,updated=prepare(Path(args.root))
    if args.check:
        print("PASS: deployed command source and compiled candidate. V6 unchanged. No files modified.")
        return
    backup=p.with_name(p.name+".bak_phone_admin_"+datetime.now().strftime("%Y%m%d_%H%M%S"))
    shutil.copy2(p,backup)
    fd,tmp=tempfile.mkstemp(prefix=".phone_admin_",dir=str(p.parent))
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            f.write(updated)
            f.flush()
            os.fsync(f.fileno())
        shutil.copymode(p,tmp)
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    print("SUCCESS: phone admin-open patch installed. Backup:",backup)
    print("V6, inventory and firmware unchanged. No door requests issued.")

if __name__=="__main__":
    main()
