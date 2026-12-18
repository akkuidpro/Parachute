"""Command line entry point: python -m parachute [command]."""

from __future__ import annotations

import argparse
import logging
import os
import platform
import sys
import time
from pathlib import Path

from parachute import __version__, config, logging_setup, paths

# No telemetry from any library we load (faster-whisper uses huggingface_hub).
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("DO_NOT_TRACK", "1")

log = logging.getLogger("parachute")

STAGES = [
    ("1", "Skeleton, config, logging", True),
    ("2", "ChatGPT sign-in and sign-out, API-key fallback", True),
    ("3", "Screen capture and action layer", True),
    ("4", "Agent loop with typed commands", True),
    ("5", "Always-on local listening, wake mode, pause, indicators", True),
    ("6", "Safety features and first-run consent", True),
    ("7", "README and test checklist", True),
]


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m parachute", description="Local voice-and-screen agent for Windows.")
    p.add_argument("--version", action="version", version=f"Parachute {__version__}")
    p.add_argument("--config", type=Path, help="use this config.toml instead of the default one")
    p.add_argument("--dry-run", action="store_true", help="print actions instead of executing them")
    p.add_argument("--debug", action="store_true", help="show detailed diagnostics (no secrets) on screen")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("status", help="show config, paths and build progress (default)")
    c = sub.add_parser("config", help="config file tools")
    c.add_argument("action", choices=["path", "show", "check", "reset"])
    si = sub.add_parser("signin", help="sign in with your ChatGPT account in the browser (through Codex)")
    si.add_argument("--direct", action="store_true", help='use direct "Sign in with ChatGPT" instead of Codex')
    si.add_argument("--new-account", action="store_true", help="with --direct: register again, e.g. to switch accounts")
    si.add_argument("--port", type=int, default=1455, help="loopback port for the browser reply (default 1455)")
    sub.add_parser("signout", help="sign out of ChatGPT and delete the stored tokens")
    ak = sub.add_parser("apikey", help="store or remove an OpenAI API key in Windows Credential Manager")
    ak.add_argument("action", choices=["set", "clear", "status"])
    sub.add_parser("account", help="show sign-in state and which model provider will be used")
    sub.add_parser("models", help="list models available to the active provider")
    sc = sub.add_parser("screen", help="screen tools: info, shot, calibrate")
    sc.add_argument("action", choices=["info", "shot", "calibrate"])
    sc.add_argument("--monitor", type=int, help="1, 2, ... or 0 for all monitors (default from config)")
    sc.add_argument("--save", type=Path, help="with shot: save the screenshot to this file (only when you ask)")
    act = sub.add_parser("act", help="run one action, e.g.: act click x=640 y=400   or   act key keys=ctrl+c")
    act.add_argument("name", help="click, double_click, right_click, move, drag, scroll, type_text, key, wait")
    act.add_argument("params", nargs="*", help="key=value pairs: x= y= x2= y2= amount= text= keys= seconds=")
    act.add_argument("--monitor", type=int)
    run = sub.add_parser("run", help='let the agent do one task, e.g. run "open Notepad and type hello"')
    run.add_argument("task", nargs="+")
    sub.add_parser("agent", help="type tasks one after another (empty line or Ctrl+C to quit)")
    vo = sub.add_parser("voice", help="speech tools: download (once), devices, test, apps, fix")
    vo.add_argument("action", choices=["download", "devices", "test", "apps", "fix"])
    vo.add_argument("text", nargs="*", help='with fix: a sentence to correct, e.g. voice fix "open sand browser"; '
                    'with download: a model name, e.g. voice download large-v3-turbo')
    ap = sub.add_parser("app", help="start the desktop app (pill, cursor, pop-ups, tray) like Parachute.exe")
    ap.add_argument("--restarted", action="store_true", help=argparse.SUPPRESS)
    co = sub.add_parser("consent", help="show what leaves this PC, or withdraw your consent")
    co.add_argument("action", choices=["show", "revoke"])
    sub.add_parser("listen", help="run Parachute with the microphone, tray icon and status dot")
    ask = sub.add_parser("ask", help="send one text prompt to the model (text only, no screen)")
    ask.add_argument("prompt", nargs="+")
    return p


def _load(args: argparse.Namespace) -> tuple[config.Config, Path, bool]:
    cfg, path, created = config.load(args.config)
    if args.dry_run:
        cfg.agent.dry_run = True
    return cfg, path, created


def cmd_status(args: argparse.Namespace) -> int:
    cfg, path, created = _load(args)
    logging_setup.setup(cfg.logging.level, paths.log_file())
    log.info("Parachute %s starting (Python %s, %s)", __version__, platform.python_version(), platform.platform())
    if created:
        log.info("Created default config at %s", path)
    print(f"Parachute {__version__}")
    print(f"  Config : {path}")
    print(f"  Log    : {paths.log_file()}")
    print(f"  Provider: {cfg.provider.kind}" + (f" (local server {cfg.provider.base_url})" if cfg.provider.base_url else ""))
    print(f"  Sign-in: {_signin_line()}")
    print(f"  Listening: {cfg.listening.mode} mode, wake phrase {cfg.listening.wake_phrase!r}, "
          f"starts {'paused' if cfg.listening.start_paused else 'listening'}, pause hotkey {cfg.listening.pause_hotkey}")
    print(f"  Agent  : max {cfg.agent.max_steps} steps, dry run {'ON' if cfg.agent.dry_run else 'off'}")
    print(f"  Privacy: consent {'given' if cfg.privacy.consent_given else 'not given yet'}, "
          f"save screenshots {'on' if cfg.privacy.save_screenshots else 'off'}, audio never saved")
    if sys.platform != "win32":
        print("  Note   : not running on Windows; screen, hotkey and tray features will need Windows.")
    print("\nBuild progress:")
    for num, name, done in STAGES:
        print(f"  [{'x' if done else ' '}] Stage {num}: {name}")
    log.info("Status shown")
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    path = args.config or paths.config_file()
    if args.action == "path":
        print(path)
        return 0
    if args.action == "reset":
        if path.exists():
            backup = path.with_suffix(".toml.bak")
            path.replace(backup)
            print(f"Old config moved to {backup}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(config.default_config_text(), encoding="utf-8")
        print(f"Wrote default config to {path}")
        return 0
    cfg, path, created = _load(args)
    if created:
        print(f"Created default config at {path}")
    if args.action == "check":
        print(f"OK: {path} is valid.")
    else:  # show
        import tomli_w

        print(tomli_w.dumps(cfg.to_dict()))
    return 0


def _auth():
    from parachute.auth.siwc import ChatGPTAuth

    return ChatGPTAuth()


def _signin_line() -> str:
    from parachute.auth.store import StoreError

    try:
        st = _auth().status()
    except StoreError as e:
        return f"unknown ({e})"
    if not st.signed_in:
        return "not signed in" + (f" (registered as {st.email})" if st.email else "")
    usage = "plan usage allowed" if st.plan_usage_enabled else "plan usage NOT allowed"
    return f"signed in as {st.email or 'ChatGPT user'}, {usage}"


def _setup(args: argparse.Namespace) -> config.Config:
    cfg, _, _ = _load(args)
    level = "DEBUG" if args.debug else cfg.logging.level
    logging_setup.setup(level, paths.log_file(), console_level="DEBUG" if args.debug else "WARNING")
    if cfg.provider.base_url:
        from parachute import net

        net.allow_local_server(cfg.provider.base_url)
    return cfg


def _explain_fallback(cfg: config.Config) -> None:
    from parachute.providers.base import ProviderError
    from parachute.providers.select import choose

    try:
        choice = choose(cfg, _auth())
        print(f"Parachute will use this instead: {choice.provider.describe()}", file=sys.stderr)
    except ProviderError:
        print(
            "Set up a fallback instead, either of these:\n"
            "  1. OpenAI API key (billed per use at platform.openai.com):\n"
            "       python -m parachute apikey set   (stored in Windows Credential Manager)\n"
            '       and set  model = "<a model name>"  under [provider] in config.toml\n'
            "  2. Local server on this PC (free, e.g. Ollama or LM Studio):\n"
            '       base_url = "http://127.0.0.1:11434/v1"  and  model = "<local model>"  under [provider]\n'
            "Config file: " + str(paths.config_file()) + "\n"
            "Then check with: python -m parachute account",
            file=sys.stderr,
        )


def _codex_signin(cfg: config.Config) -> int:
    from parachute.providers import codex

    cmd = codex.find_codex(cfg.provider.codex_path)
    with codex.CodexServer(cmd) as server:
        acct = codex.read_account(server)
    if acct.signed_in:
        print(f"Already signed in as {acct.email or 'your ChatGPT account'}" + (f" ({acct.plan})" if acct.plan else "") + ".")
        return 0
    print("Starting the official `codex login` in Parachute's own Codex folder.")
    print("Codex opens OpenAI's sign-in page. Parachute never sees your password or tokens;")
    print("Codex keeps them in Windows Credential Manager.\n")
    code = codex.run_official_login(cmd)
    with codex.CodexServer(cmd) as server:
        acct = codex.read_account(server)
        models = codex.vision_models(server) if acct.signed_in else []
    if not acct.signed_in:
        print(f"\nCodex sign-in did not finish (exit code {code}). Nothing was saved.", file=sys.stderr)
        return 1
    print(f"\nSigned in as {acct.email or 'your ChatGPT account'}" + (f" ({acct.plan} plan)" if acct.plan else "") + ".")
    if codex.plaintext_credentials():
        print("WARNING: Codex wrote auth.json instead of using Credential Manager. Run signout and tell me.", file=sys.stderr)
    if models:
        print("Models that can read screenshots: " + ", ".join(m["model"] for m in models))
    return 0


def cmd_signin(args: argparse.Namespace) -> int:
    cfg = _setup(args)
    if not args.direct:
        return _codex_signin(cfg)
    print("Opening your browser to sign in with ChatGPT.")
    print("Parachute never sees your password: you type it only on OpenAI's page.")

    def show(url: str) -> None:
        print("If the browser does not open, paste this address into it:\n  " + url)

    from parachute.auth.siwc import PlanNotAvailable

    try:
        st = _auth().sign_in(new_account=args.new_account, port=args.port, on_url=show)
    except PlanNotAvailable as e:
        print(f"\n{e}", file=sys.stderr)
        print("\nChatGPT sign-in is not available for Parachute with this account.", file=sys.stderr)
        _explain_fallback(cfg)
        return 1
    print(f"\nSigned in as {st.email or 'your ChatGPT account'}. Tokens are stored in Windows Credential Manager.")
    if not st.plan_usage_enabled:
        print(
            "Note: ChatGPT plan usage was not allowed, so Parachute cannot use your plan for requests.\n"
            "Run signin again and allow it, or set OPENAI_API_KEY to use an API key instead."
        )
    return 0


def _codex_signout(cfg: config.Config) -> bool:
    from parachute.providers import codex

    try:
        cmd = codex.find_codex(cfg.provider.codex_path)
    except codex.CodexError:
        return False
    with codex.CodexServer(cmd) as server:
        if not codex.read_account(server).signed_in:
            return False
        codex.logout(server)
        still = codex.read_account(server).signed_in
    if still:
        print("Codex could not sign out. Try again.", file=sys.stderr)
        return False
    print("Signed out of ChatGPT in Codex; its tokens were deleted from Credential Manager.")
    return True


def cmd_signout(args: argparse.Namespace) -> int:
    cfg = _setup(args)
    codex_was = _codex_signout(cfg)
    was, revoked = _auth().sign_out()
    if not was and codex_was:
        return 0
    if not was:
        print("You were not signed in. Nothing to delete.")
    elif revoked:
        print("Signed out. OpenAI revoked the session and the tokens were deleted from Credential Manager.")
    else:
        print(
            "Tokens deleted from Credential Manager, but OpenAI could not confirm the revocation.\n"
            "To be sure, disconnect Parachute in ChatGPT > Settings."
        )
    return 0


def cmd_apikey(args: argparse.Namespace) -> int:
    import getpass

    from parachute.auth import store
    from parachute.providers.openai_key import ENV_VAR, key_and_source

    _setup(args)
    if args.action == "set":
        key = getpass.getpass("Paste your OpenAI API key (input is hidden), then press Enter: ").strip()
        if not key.startswith("sk-") or len(key) < 20:
            print("That does not look like an OpenAI API key (they start with sk-). Nothing was saved.", file=sys.stderr)
            return 1
        store.save_api_key(key)
        print(f"Saved in Windows Credential Manager. Ends with ...{key[-4:]}.")
        if os.environ.get(ENV_VAR):
            print(f"Note: {ENV_VAR} is also set in this window and takes priority over the stored key.")
        log.info("API key stored in Credential Manager")
    elif args.action == "clear":
        store.delete_api_key()
        print("Removed the API key from Windows Credential Manager.")
        if os.environ.get(ENV_VAR):
            print(f"{ENV_VAR} is still set as an environment variable.")
    else:
        key, source = key_and_source()
        print(f"API key: found in {source}, ends with ...{key[-4:]}" if key else "API key: none")
    return 0


def cmd_account(args: argparse.Namespace) -> int:
    from parachute.providers.base import ProviderError
    from parachute.providers.select import choose

    cfg = _setup(args)
    print(f"ChatGPT (direct): {_signin_line()}")
    try:
        choice = choose(cfg, _auth())
    except ProviderError as e:
        print(f"Model provider: none. {e.message}")
        return 1
    if choice.note:
        print(f"Note: {choice.note}")
    try:
        print(f"Model provider: {choice.provider.describe()}")
    finally:
        choice.provider.close()
    return 0


def cmd_models(args: argparse.Namespace) -> int:
    from parachute.providers.select import choose

    cfg = _setup(args)
    choice = choose(cfg, _auth())
    if choice.note:
        print(f"Note: {choice.note}")
    try:
        for name in choice.provider.list_models():
            print(name)
    finally:
        choice.provider.close()
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    from parachute.providers.base import ProviderError, TextDelta, with_retries
    from parachute.providers.select import choose

    cfg = _setup(args)
    if not _consent(cfg, args):
        return 1
    choice = choose(cfg, _auth())
    if choice.note:
        print(f"Note: {choice.note}", file=sys.stderr)
    prompt = " ".join(args.prompt)
    log.info("ask: sending %d characters of text to %s", len(prompt), choice.provider.name)
    printed = False

    def run() -> None:
        nonlocal printed
        for event in choice.provider.stream(
            instructions="You are Parachute, a helpful assistant on the user's Windows PC. Answer briefly.",
            input=[{"role": "user", "content": prompt}],
        ):
            if isinstance(event, TextDelta):
                printed = True
                print(event.text, end="", flush=True)

    def guarded() -> None:
        if printed:  # never retry once text has been shown; it would repeat
            raise ProviderError("The reply was interrupted. Ask again.")
        run()

    try:
        with_retries(guarded, max_retries=cfg.agent.max_retries)
    finally:
        choice.provider.close()
    print()
    return 0


def _screen(cfg: config.Config):
    from parachute.screen.capture import Screen

    save = paths.data_dir() / "screenshots" if cfg.privacy.save_screenshots else None
    return Screen(max_width=cfg.screen.max_width, save_dir=save)


def cmd_screen(args: argparse.Namespace) -> int:
    from parachute.screen import dpi

    cfg = _setup(args)
    screen = _screen(cfg)
    index = cfg.screen.monitor if args.monitor is None else args.monitor
    if args.action == "info":
        print(f"DPI awareness: {dpi.mode}")
        for m in screen.monitors():
            label = "all monitors" if m.index == 0 else f"monitor {m.index}"
            print(f"  {label:13} {m.width}x{m.height} at ({m.left}, {m.top}), Windows scaling {m.scale:.0%}"
                  + ("   <- agent looks here" if m.index == index else ""))
        return 0
    frame = screen.capture(index)
    if args.action == "shot":
        w, h = frame.size
        print(f"Captured monitor {index}: {frame.monitor.width}x{frame.monitor.height} real pixels, "
              f"model sees {w}x{h}, JPEG {len(frame.jpeg(cfg.screen.jpeg_quality)) // 1024} KB. Kept in memory only.")
        if args.save:
            args.save.write_bytes(frame.jpeg(cfg.screen.jpeg_quality))
            print(f"Saved to {args.save} because you asked.")
        return 0
    # calibrate: move the real cursor to known points of the screenshot and read it back
    from parachute.screen.actions import WindowsInput

    inp = None if cfg.agent.dry_run else WindowsInput()
    w, h = frame.size
    points = [("top-left", 5, 5), ("top-right", w - 6, 5), ("center", w // 2, h // 2),
              ("bottom-left", 5, h - 6), ("bottom-right", w - 6, h - 6)]
    print(f"Moving the mouse on monitor {index}. Watch it reach each spot. Don't touch the mouse.")
    bad = 0
    for name, x, y in points:
        sx, sy = frame.to_screen(x, y)
        if cfg.agent.dry_run:
            print(f"  [dry run] {name:12} image ({x}, {y}) -> screen ({sx}, {sy})")
            continue
        inp.move(sx, sy)
        time.sleep(0.7)
        rx, ry = inp.position()
        ok = abs(rx - sx) <= 1 and abs(ry - sy) <= 1
        bad += not ok
        print(f"  {name:12} image ({x}, {y}) -> screen ({sx}, {sy}); cursor at ({rx}, {ry}) {'OK' if ok else 'MISMATCH'}")
    print("All points matched." if not bad else f"{bad} point(s) did not match. Send me this output.")
    return 0 if not bad else 1


def cmd_act(args: argparse.Namespace) -> int:
    from parachute.screen.actions import ActionError, Executor, parse_action

    cfg = _setup(args)
    data: dict = {"action": args.name, "reason": "manual test"}
    for p in args.params:
        key, sep, value = p.partition("=")
        if not sep:
            print(f"Use key=value, got {p!r}.", file=sys.stderr)
            return 2
        if key in {"x", "y", "x2", "y2", "seconds"}:
            try:
                data[key] = float(value)
            except ValueError:
                print(f"{key} must be a number.", file=sys.stderr)
                return 2
        elif key == "amount":
            try:
                data[key] = int(value)
            except ValueError:
                print("amount must be a whole number.", file=sys.stderr)
                return 2
        else:
            data[key] = value
    screen = _screen(cfg)
    index = cfg.screen.monitor if args.monitor is None else args.monitor
    frame = screen.capture(index)
    w, h = frame.size
    print(f"Screenshot of monitor {index} is {w}x{h}; coordinates are in those pixels.")
    try:
        action = parse_action(data, frame)
    except ActionError as e:
        print(f"Invalid action: {e}", file=sys.stderr)
        return 2
    result = Executor(dry_run=cfg.agent.dry_run).run(action, frame)
    print(result.message)
    return 0 if result.ok else 1


_APPS: list[str] | None = None


def _apps() -> list[str]:
    """App names from the Start menu, read once per run (local only)."""
    global _APPS
    if _APPS is None:
        from parachute.apps import installed_apps

        _APPS = installed_apps()
    return _APPS


def _make_agent(cfg: config.Config, interactive: bool = True):
    from parachute.agent.loop import Agent
    from parachute.providers.select import choose
    from parachute.screen.actions import Executor

    choice = choose(cfg, _auth())
    if choice.note:
        print(f"Note: {choice.note}")
    print(f"Using {choice.provider.describe()}" + ("  (practice run: actions are only printed)" if cfg.agent.dry_run else ""))

    def ask_user(question: str) -> str:
        print(f"\nParachute asks: {question}")
        try:
            return input("Your answer (empty = stop): ")
        except EOFError:
            return ""

    def on_step(n: int, text: str) -> None:
        print(f"  {n:2}. {text}")

    from parachute.safety.guard import confirm_with_enter
    from parachute.safety.killswitch import KillSwitch

    kill = KillSwitch(cfg.safety.kill_switch_window_seconds)
    try:
        kill.start()
    except Exception as e:  # no keyboard hook possible (not Windows)
        log.warning("Kill switch not available: %s", e)
    agent = Agent(
        choice.provider,
        _screen(cfg),
        Executor(dry_run=cfg.agent.dry_run, should_stop=lambda: agent.should_stop(), glide_seconds=0.35),
        monitor=cfg.screen.monitor,
        max_steps=cfg.agent.max_steps,
        max_retries=cfg.agent.max_retries,
        jpeg_quality=cfg.screen.jpeg_quality,
        ask_user=ask_user if interactive else None,
        on_step=on_step,
        hide_console=cfg.agent.minimize_console,
        confirm=confirm_with_enter,
        confirm_risky=cfg.safety.confirm_risky_actions,
        confirm_level=cfg.safety.confirm_level,
        should_stop=lambda: kill.triggered,
    )
    agent.kill = kill
    if cfg.debug.save_failed_task_screenshots:
        agent.debug_dir = paths.log_dir() / "failed-tasks"
    if cfg.privacy.share_app_names:
        from parachute.apps import prompt_list

        agent.apps = prompt_list(_apps())
    return agent, choice.provider


def _run_task(agent, task: str) -> int:
    agent.kill.reset()
    print(f"Task: {task}   (Esc twice or Ctrl+C stops)")
    if agent.hide_console:
        print("This window minimizes while the task runs and comes back when it ends.")
    try:
        result = agent.run(task)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    label = {"done": "Done", "ask_user": "Needs you", "stopped": "Stopped", "failed": "Failed",
             "step_limit": "Step limit"}[result.status]
    if agent.kill.triggered:
        label, result.message = "Stopped", "Esc was pressed twice (kill switch)."
    print(f"{label} after {result.steps} step(s): {result.message}")
    return 0 if result.status == "done" else 1


def _consent(cfg: config.Config, args: argparse.Namespace) -> bool:
    from parachute.safety import consent

    return consent.ensure(cfg, args.config)


def cmd_consent(args: argparse.Namespace) -> int:
    from parachute.safety import consent

    cfg = _setup(args)
    if args.action == "revoke":
        consent.revoke(args.config)
        print("Consent withdrawn. Parachute will show the notice again and send nothing until you agree.")
        return 0
    print(consent.notice(cfg))
    print(f"Consent: {'given' if cfg.privacy.consent_given else 'not given'}.")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cfg = _setup(args)
    if not _consent(cfg, args):
        return 1
    agent, provider = _make_agent(cfg)
    try:
        return _run_task(agent, " ".join(args.task))
    finally:
        provider.close()


def cmd_agent(args: argparse.Namespace) -> int:
    cfg = _setup(args)
    if not _consent(cfg, args):
        return 1
    agent, provider = _make_agent(cfg)
    print("Type a task and press Enter. Empty line or Ctrl+C quits.")
    try:
        while True:
            try:
                task = input("\nparachute> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return 0
            if not task:
                return 0
            _run_task(agent, task)
    finally:
        provider.close()


def cmd_voice(args: argparse.Namespace) -> int:
    from parachute.voice import app, transcribe

    cfg = _setup(args)
    name = cfg.listening.whisper_model
    if args.action == "devices":
        print("Microphones (put the number or part of the name in [listening] microphone):")
        for line in app.list_devices():
            print(line)
        print(f"Parachute uses: {app.describe_device(app.mic_device(cfg.listening.microphone))}")
        return 0
    if args.action == "apps":
        apps = _apps()
        print(f"{len(apps)} apps found in the Start menu (read on this PC; names only):")
        for a in apps:
            print("  " + a)
        from parachute.voice.correct import vocabulary_file

        print(f"\nYour own fixes go in: {vocabulary_file()}")
        return 0
    if args.action == "fix":
        text = " ".join(args.text)
        if not text:
            print('Give a sentence, e.g.: python -m parachute voice fix "open sand browser"', file=sys.stderr)
            return 2
        fixed = app.make_corrector(_apps()).correct(text)
        print(f'"{text}"  ->  "{fixed}"' + ("" if fixed != text else "   (no change)"))
        return 0
    if args.action == "download":
        if args.text:  # voice download large-v3-turbo
            name = args.text[0]
        if transcribe.is_downloaded(name):
            print(f"The speech model '{name}' is already on this PC: {transcribe.model_dir(name)}")
        else:
            print(f"Downloading the speech model '{name}' from Hugging Face (one time, about {transcribe.size_of(name)}).")
            print("Afterwards speech recognition runs offline on this PC. No audio is sent anywhere.")
            path = transcribe.download(name)
            print(f"Done: {path}")
        if name == cfg.listening.wake_model:
            print("This model is used for the quick wake-phrase check.")
        elif name != cfg.listening.whisper_model:
            config.set_value("listening", "whisper_model", name, args.config)
            print(f"Parachute now uses '{name}'. Restart Parachute to use it.")
        return 0
    try:
        return app.voice_test(cfg, _apps())
    except transcribe.TranscriberError as e:
        print(e, file=sys.stderr)
        return 1


def cmd_listen(args: argparse.Namespace) -> int:
    from parachute.voice import app, transcribe

    cfg = _setup(args)
    if not transcribe.is_downloaded(cfg.listening.whisper_model):
        print("The speech model is not on this PC yet. Run once: python -m parachute voice download", file=sys.stderr)
        return 1
    if not _consent(cfg, args):
        return 1
    agent, provider = _make_agent(cfg, interactive=False)
    try:
        return app.listen(cfg, agent, provider, args.config, _apps())
    except transcribe.TranscriberError as e:
        print(e, file=sys.stderr)
        return 1
    finally:
        provider.close()


def cmd_app(args: argparse.Namespace) -> int:
    from parachute.gui.app import main as gui_main

    return gui_main([sys.argv[0]] + (["--restarted"] if getattr(args, "restarted", False) else []))


COMMANDS = {
    "app": cmd_app,
    "consent": cmd_consent,
    "voice": cmd_voice,
    "listen": cmd_listen,
    "run": cmd_run,
    "agent": cmd_agent,
    "screen": cmd_screen,
    "act": cmd_act,
    "config": cmd_config,
    "signin": cmd_signin,
    "signout": cmd_signout,
    "apikey": cmd_apikey,
    "account": cmd_account,
    "models": cmd_models,
    "ask": cmd_ask,
}


def main(argv: list[str] | None = None, guard: bool = False) -> int:
    from parachute import net
    from parachute.auth.siwc import AuthError
    from parachute.auth.store import StoreError
    from parachute.providers.base import ProviderError

    args = _parser().parse_args(argv)
    downloading = args.command == "voice" and getattr(args, "action", "") == "download"
    if not downloading:
        os.environ["HF_HUB_OFFLINE"] = "1"  # speech model is local only
    if guard and not downloading:
        net.install_guard()  # only OpenAI, your local server and this PC from here on
    try:
        return COMMANDS.get(args.command, cmd_status)(args)
    except config.ConfigError as e:
        print(f"Config problem: {e}", file=sys.stderr)
        print("Fix the file, or run: python -m parachute config reset", file=sys.stderr)
        return 2
    except (AuthError, ProviderError, StoreError, net.BlockedHostError) as e:
        print(f"\n{getattr(e, 'message', None) or e}", file=sys.stderr)
        log.warning("Command %s failed: %s", args.command, e)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130
