"""Use the ChatGPT plan through OpenAI's Codex CLI (`codex app-server`).

Parachute starts Codex as a child process and talks JSON-RPC over stdin/stdout
(protocol: github.com/openai/codex, codex-rs/app-server-protocol). Codex does
the ChatGPT sign-in itself and holds the tokens; Parachute never sees them.

Parachute gives Codex its own folder (CODEX_HOME = %LOCALAPPDATA%\\Parachute\\codex)
so it never reuses a Codex login you have elsewhere, and a config.toml there that
keeps credentials in Windows Credential Manager and turns off analytics,
feedback, history, update checks, web search, shell and apps.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from parachute import __version__, paths
from parachute.providers.base import Done, Event, Provider, ProviderError, TextDelta

log = logging.getLogger("parachute.codex")

CODEX_PACKAGE = "@openai/codex@0.179.0"
TEST_COMMAND_ENV = "PARACHUTE_CODEX_CMD"  # JSON list, used by tests only

CODEX_CONFIG = """\
# Written by Parachute. This folder is Parachute's own Codex login, separate from
# any Codex you use yourself. Keys from OpenAI's Codex sample configuration.
cli_auth_credentials_store = "keyring"   # Windows Credential Manager, never auth.json
forced_login_method = "chatgpt"
check_for_update_on_startup = false
web_search = "{web_search}"

[analytics]
enabled = false

[feedback]
enabled = false

[history]
persistence = "none"

[otel]
exporter = "none"
trace_exporter = "none"
metrics_exporter = "none"

[features]
shell_tool = false
apps = false
"""

INSTALL_HINT = (
    "The Codex CLI is not installed. Install Node.js LTS from nodejs.org, open a new PowerShell window, "
    f"and run:  npm install -g {CODEX_PACKAGE}"
)


class CodexError(ProviderError):
    pass


# ------------------------------------------------------------- locating codex


def find_codex(configured: str = "") -> list[str]:
    """The command that starts the Codex CLI, as a list for subprocess."""
    test = os.environ.get(TEST_COMMAND_ENV)
    if test:
        return json.loads(test)
    candidates: list[Path] = []
    if configured:
        candidates.append(Path(configured))
    found = shutil.which("codex")
    if found:
        candidates.append(Path(found))
    if sys.platform == "win32":
        npm = Path(os.environ.get("APPDATA", Path.home())) / "npm"
        candidates += [npm / "codex.cmd", npm / "codex.exe"]
    for c in candidates:
        if not c.exists():
            continue
        if c.suffix.lower() == ".js":
            return [_node(), str(c)]
        if c.suffix.lower() in {".cmd", ".bat", ".ps1"} or c.suffix == "":
            # npm shim: run its codex.js with node directly (avoids cmd.exe quoting)
            js = c.parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
            if js.exists():
                return [_node(), str(js)]
            if c.suffix == "":
                return [str(c)]
            continue
        return [str(c)]
    raise CodexError(INSTALL_HINT)


def _node() -> str:
    node = shutil.which("node")
    if not node:
        raise CodexError("Node.js is not installed or not on PATH. Install Node.js LTS from nodejs.org.")
    return node


WEB_SEARCH = False  # [privacy] web_search; set by providers.select before Codex starts


def codex_config(web_search: bool | None = None) -> str:
    on = WEB_SEARCH if web_search is None else web_search
    # "cached": results from OpenAI's own search index (Codex docs); "disabled": no web at all.
    return CODEX_CONFIG.replace("{web_search}", "cached" if on else "disabled")


def prepare_home() -> Path:
    home = paths.codex_home()
    home.mkdir(parents=True, exist_ok=True)
    cfg = home / "config.toml"
    wanted = codex_config()
    if not cfg.exists() or cfg.read_text(encoding="utf-8") != wanted:
        cfg.write_text(wanted, encoding="utf-8")
    return home


def plaintext_credentials() -> Path | None:
    """Codex's file store, which must not exist with our config."""
    f = paths.codex_home() / "auth.json"
    return f if f.exists() else None


# ------------------------------------------------------------ JSON-RPC client


def codex_env() -> dict[str, str]:
    env = dict(os.environ)
    env["CODEX_HOME"] = str(prepare_home())
    # Never let Codex pick up an API key: this path is the ChatGPT plan only.
    # Never override Codex's identity either: Parachute does not pretend to be another app.
    for k in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE"):
        env.pop(k, None)
    return env


def run_official_login(command: list[str], quiet: bool = False) -> int:
    """Run the Codex CLI's own `codex login` in this console, in Parachute's Codex folder.

    The sign-in is done by the Codex CLI itself, exactly as when you type `codex login`.
    Parachute does not see the browser reply or the tokens.
    """
    if quiet:  # from the app: no console window; Codex opens the browser by itself
        return subprocess.call([*command, "login"], env=codex_env(), cwd=tempfile.gettempdir(),
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return subprocess.call([*command, "login"], env=codex_env(), cwd=tempfile.gettempdir())


class CodexServer:
    """One `codex app-server` child process."""

    def __init__(self, command: list[str], *, request_timeout: float = 30.0):
        env = codex_env()
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            self.proc = subprocess.Popen(
                [*command, "app-server"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                cwd=tempfile.gettempdir(),
                creationflags=flags,
            )
        except OSError as e:
            raise CodexError(f"Could not start the Codex CLI ({e.__class__.__name__}). {INSTALL_HINT}") from None
        self.timeout = request_timeout
        self._seq = 0
        self._lock = threading.Lock()
        self._pending: dict[int, queue.Queue] = {}
        self.events: queue.Queue = queue.Queue()
        self.on_server_request: Callable[[dict], dict | None] | None = None
        self.closed = False
        threading.Thread(target=self._read, daemon=True).start()
        self.request(
            "initialize",
            {"clientInfo": {"name": "parachute", "title": "Parachute", "version": __version__}},
        )
        self.notify("initialized", {})

    def _read(self) -> None:
        assert self.proc.stdout
        for raw in self.proc.stdout:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if "method" in msg and "id" in msg:  # a request from Codex to us
                result = self.on_server_request(msg) if self.on_server_request else None
                if result is None:
                    self._send({"id": msg["id"], "error": {"code": -32601, "message": "Not supported by Parachute"}})
                else:
                    self._send({"id": msg["id"], "result": result})
            elif "method" in msg:
                self.events.put(msg)
            elif "id" in msg:
                q = self._pending.get(msg["id"])
                if q:
                    q.put(msg)
        self.closed = True
        self.events.put({"method": "_closed", "params": {}})
        for q in list(self._pending.values()):
            q.put({"error": {"message": "Codex stopped unexpectedly."}})

    def _send(self, msg: dict) -> None:
        if self.closed or not self.proc.stdin:
            raise CodexError("Codex is not running.")
        data = (json.dumps(msg) + "\n").encode("utf-8")
        with self._lock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except OSError:
                raise CodexError("Lost the connection to Codex.") from None

    def notify(self, method: str, params: dict) -> None:
        self._send({"method": method, "params": params})

    def request(self, method: str, params: dict | None = None, timeout: float | None = None) -> Any:
        with self._lock:
            self._seq += 1
            rid = self._seq
        q: queue.Queue = queue.Queue()
        self._pending[rid] = q
        try:
            msg = {"id": rid, "method": method}
            if params is not None:
                msg["params"] = params
            self._send(msg)
            try:
                reply = q.get(timeout=timeout or self.timeout)
            except queue.Empty:
                raise CodexError(f"Codex did not answer {method} in time.", retryable=True) from None
        finally:
            self._pending.pop(rid, None)
        if "error" in reply:
            message = (reply["error"] or {}).get("message") or "request failed"
            raise CodexError(f"Codex refused {method}: {message}")
        return reply.get("result")

    def next_event(self, timeout: float) -> dict | None:
        try:
            return self.events.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
                self.proc.wait(timeout=3)
            except Exception:
                self.proc.kill()
        self.closed = True

    def __enter__(self) -> "CodexServer":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# ------------------------------------------------------------- account ops


@dataclass
class CodexAccount:
    signed_in: bool
    email: str = ""
    plan: str = ""


def read_account(server: CodexServer) -> CodexAccount:
    res = server.request("account/read", {}) or {}
    acct = res.get("account") or {}
    if acct.get("type") != "chatgpt":
        return CodexAccount(False)
    return CodexAccount(True, email=acct.get("email") or "", plan=str(acct.get("planType") or ""))


def login(
    server: CodexServer,
    *,
    open_browser: Callable[[str], bool] = webbrowser.open,
    on_url: Callable[[str], None] = lambda u: None,
    timeout: float = 300,
) -> CodexAccount:
    res = server.request("account/login/start", {"type": "chatgpt"})
    auth_url, login_id = res.get("authUrl", ""), res.get("loginId")
    if not auth_url.startswith("https://auth.openai.com/"):
        raise CodexError("Codex returned an unexpected sign-in address; stopped for safety.")
    on_url(auth_url)
    open_browser(auth_url)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ev = server.next_event(timeout=1.0)
        if not ev:
            continue
        if ev.get("method") == "_closed":
            raise CodexError("Codex stopped during sign-in.")
        if ev.get("method") != "account/login/completed":
            continue
        p = ev.get("params") or {}
        if p.get("loginId") not in (None, login_id):
            continue
        if not p.get("success"):
            raise CodexError(f"Sign-in did not finish: {p.get('error') or 'cancelled'}.")
        return read_account(server)
    try:
        server.request("account/login/cancel", {"loginId": login_id})
    except CodexError:
        pass
    raise CodexError(f"No sign-in within {int(timeout // 60)} minutes. Nothing was saved.")


def logout(server: CodexServer) -> None:
    server.request("account/logout")


def vision_models(server: CodexServer) -> list[dict]:
    data = (server.request("model/list", {}) or {}).get("data", [])
    models = [m for m in data if "image" in (m.get("inputModalities") or []) and not m.get("hidden")]
    models.sort(key=lambda m: not m.get("isDefault"))
    return models


# --------------------------------------------------------------- errors

RETRYABLE_INFO = {
    "rateLimitExceeded", "serverOverloaded", "internalServerError", "httpConnectionFailed",
    "responseStreamConnectionFailed", "responseStreamDisconnected", "responseTooManyFailedAttempts",
}


def turn_error(error: dict | None) -> ProviderError:
    error = error or {}
    info = error.get("codexErrorInfo")
    key = info if isinstance(info, str) else next(iter(info), "") if isinstance(info, dict) else ""
    detail = str(error.get("message") or "").strip()
    if key == "usageLimitExceeded":
        return CodexError(
            "You have reached your ChatGPT plan's usage limit. It resets after a while; "
            "see ChatGPT > Settings > Usage. Parachute will not switch to paid API billing on its own."
            + (f" ({detail})" if detail else ""),
            code=key,
            stop_provider=True,
        )
    if key == "unauthorized":
        return CodexError("Your ChatGPT sign-in has expired. Run: python -m parachute signin", code=key)
    if key == "modelNotFound":
        return CodexError("That model is not available on your plan. Clear [provider] model or pick another.", code=key)
    if key in RETRYABLE_INFO:
        return CodexError(f"OpenAI is busy or unreachable. Retrying. ({detail or key})", retryable=True, code=key)
    return CodexError(f"The request failed: {detail or key or 'unknown error'}", code=key or "turn_failed")


# --------------------------------------------------------------- provider


class CodexProvider(Provider):
    name = "codex"

    def __init__(self, model: str = "", codex_path: str = "", server_factory: Callable[[], CodexServer] | None = None):
        self._command = None if server_factory else find_codex(codex_path)
        self._factory = server_factory or (lambda: CodexServer(self._command))
        self._server: CodexServer | None = None
        self._model = model
        self._account: CodexAccount | None = None
        self._stopped: ProviderError | None = None

    @property
    def server(self) -> CodexServer:
        if self._server is None or self._server.closed:
            self._server = self._factory()
        return self._server

    def close(self) -> None:
        if self._server:
            self._server.close()
            self._server = None

    def account(self) -> CodexAccount:
        if self._account is None:
            self._account = read_account(self.server)
        return self._account

    def describe(self) -> str:
        a = self.account()
        plan = f", {a.plan} plan" if a.plan else ""
        return f"ChatGPT via Codex ({a.email or 'signed in'}{plan}), model {self._model or 'account default'}"

    def list_models(self) -> list[str]:
        return [m["model"] for m in vision_models(self.server)]

    @property
    def model(self) -> str:
        if not self._model:
            models = self.list_models()
            if not models:
                raise CodexError("Your ChatGPT plan lists no model that can read screenshots.")
            self._model = models[0]
        return self._model

    def stream(self, *, instructions: str, input: list[dict[str, Any]], tools=None, turn_timeout: float = 300) -> Iterator[Event]:
        if self._stopped:
            raise self._stopped
        if not self.account().signed_in:
            raise CodexError("Not signed in to ChatGPT. Run: python -m parachute signin", code="signin_required")
        srv = self.server
        thread = srv.request(
            "thread/start",
            {
                "model": self.model,
                "ephemeral": True,
                "cwd": tempfile.gettempdir(),
                "sandbox": "read-only",
                "approvalPolicy": "never",
                "baseInstructions": instructions
                + " Do not use shell commands, files, web search or other tools unless Parachute offers them.",
            },
        )["thread"]
        items = []
        for item in input:
            content = item.get("content", "")
            if isinstance(content, str):
                items.append({"type": "text", "text": content})
            else:
                for part in content:
                    if part.get("type") in {"input_text", "text"}:
                        items.append({"type": "text", "text": part.get("text", "")})
                    elif part.get("type") in {"input_image", "image"}:
                        items.append({"type": "image", "url": part.get("image_url") or part.get("url")})
        turn = srv.request("turn/start", {"threadId": thread["id"], "input": items, "effort": "low"})["turn"]
        parts: list[str] = []
        deadline = time.monotonic() + turn_timeout
        while time.monotonic() < deadline:
            ev = srv.next_event(timeout=1.0)
            if not ev:
                continue
            method, p = ev.get("method"), ev.get("params") or {}
            if method == "_closed":
                raise CodexError("Codex stopped during the request.", retryable=True, code="codex_closed")
            if p.get("threadId") not in (None, thread["id"]):
                continue
            if method == "item/agentMessage/delta" and p.get("turnId") == turn["id"]:
                parts.append(p.get("delta", ""))
                yield TextDelta(p.get("delta", ""))
            elif method == "turn/completed" and (p.get("turn") or {}).get("id") == turn["id"]:
                t = p["turn"]
                if t.get("status") == "completed":
                    yield Done(text="".join(parts))
                    return
                if t.get("status") == "interrupted":
                    raise CodexError("The request was stopped.", code="interrupted")
                err = turn_error(t.get("error"))
                if err.stop_provider:
                    self._stopped = err
                raise err
        try:
            srv.request("turn/interrupt", {"threadId": thread["id"], "turnId": turn["id"]})
        except CodexError:
            pass
        raise CodexError("ChatGPT did not finish in time.", retryable=True, code="timeout")
