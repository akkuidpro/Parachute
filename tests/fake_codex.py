"""A stand-in for `codex app-server` speaking the same JSON-RPC lines. Test use only."""

import json
import os
import sys
from pathlib import Path

STATE = Path(os.environ["FAKE_CODEX_STATE"])


def state():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save(s):
    STATE.write_text(json.dumps(s))


def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def main():
    if sys.argv[-1] == "login":
        s = state()
        s["login_home"] = os.environ.get("CODEX_HOME", "")
        s["login_originator_override"] = "CODEX_INTERNAL_ORIGINATOR_OVERRIDE" in os.environ
        if not s.get("login_fails"):
            s["signed_in"] = True
        save(s)
        print("Successfully logged in" if not s.get("login_fails") else "Login cancelled")
        sys.exit(1 if s.get("login_fails") else 0)
    assert sys.argv[-1] == "app-server"
    s = state()
    s["codex_home"] = os.environ.get("CODEX_HOME", "")
    s["saw_api_key"] = "OPENAI_API_KEY" in os.environ
    save(s)
    for line in sys.stdin:
        msg = json.loads(line)
        method, rid, p = msg.get("method"), msg.get("id"), msg.get("params") or {}
        s = state()
        s.setdefault("calls", []).append({"method": method, "params": p})
        save(s)
        if rid is None:
            continue
        if method == "initialize":
            send({"id": rid, "result": {"userAgent": "fake"}})
        elif method == "account/read":
            acct = {"type": "chatgpt", "email": "me@example.com", "planType": "plus"} if s.get("signed_in") else None
            send({"id": rid, "result": {"account": acct, "requiresOpenaiAuth": True}})
        elif method == "account/login/start":
            url = s.get("auth_url", "https://auth.openai.com/oauth/authorize?x=1")
            send({"id": rid, "result": {"type": "chatgpt", "loginId": "L1", "authUrl": url}})
            ok = not s.get("login_fails")
            if ok:
                s["signed_in"] = True
                save(s)
            send({"method": "account/login/completed", "params": {"loginId": "L1", "success": ok, "error": None if ok else "denied"}})
        elif method == "account/logout":
            s["signed_in"] = False
            save(s)
            send({"id": rid, "result": {}})
        elif method == "model/list":
            send({"id": rid, "result": {"data": [
                {"model": "text-only", "inputModalities": ["text"], "hidden": False},
                {"model": "vision-b", "inputModalities": ["text", "image"], "hidden": False},
                {"model": "vision-a", "inputModalities": ["text", "image"], "hidden": False, "isDefault": True},
                {"model": "secret", "inputModalities": ["text", "image"], "hidden": True},
            ]}})
        elif method == "thread/start":
            send({"id": rid, "result": {"thread": {"id": "T1"}}})
        elif method == "turn/start":
            send({"id": rid, "result": {"turn": {"id": "U1", "status": "inProgress"}}})
            if s.get("turn_error"):
                send({"method": "turn/completed", "params": {"threadId": "T1", "turn": {"id": "U1", "status": "failed", "error": s["turn_error"]}}})
            else:
                for d in ["Hello", ", world!"]:
                    send({"method": "item/agentMessage/delta", "params": {"threadId": "T1", "turnId": "U1", "itemId": "i", "delta": d}})
                send({"method": "turn/completed", "params": {"threadId": "T1", "turn": {"id": "U1", "status": "completed"}}})
        else:
            send({"id": rid, "error": {"code": -32601, "message": "unknown"}})


main()
