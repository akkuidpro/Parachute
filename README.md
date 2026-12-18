# Parachute

Parachute is a helper for your Windows 11 PC. You tell it what to do, by typing or by voice
("hey sky, open Notepad and type hello"), and it does it with the mouse and keyboard while you
watch. It uses your ChatGPT account through OpenAI's Codex app, so you need no API key.

Your voice never leaves your PC. Only the text of a command and screenshots, while a task is
running, go to OpenAI. Section 7 lists exactly what is sent.

> **Unofficial project.** Parachute is an independent hobby project. It is not made by, endorsed by
> or affiliated with OpenAI. "ChatGPT", "Codex" and "OpenAI" are trademarks of OpenAI; Parachute
> only uses OpenAI's own sign-in and the official Codex app. Use it at your own risk: it controls
> your mouse and keyboard.

A full test checklist is in [TESTING.md](TESTING.md).

---

## 1. Install (one time, about 20 minutes)

All commands go into **PowerShell**. Open it with Start, type "PowerShell", press Enter.

1. **Python 3.12**: download "Python 3.12 (64-bit)" from python.org and install it.
   Tick "Add python.exe to PATH". It must be 3.12: some parts don't work on 3.11 yet.
2. **Node.js**: download the "LTS" version from nodejs.org and install it.
   Close PowerShell and open a new one afterwards.
3. **Codex** (OpenAI's app that lets Parachute use your ChatGPT account):
   ```
   npm.cmd install -g @openai/codex@0.179.0
   ```
   Use `npm.cmd`, not `npm`. Plain `npm` is blocked by a PowerShell security setting.
4. **Parachute itself.** Get the code into `C:\Parachute`: either
   `git clone <this repository's URL> C:\Parachute`, or on GitHub click **Code → Download ZIP** and
   unpack it to `C:\Parachute`. Then:
   ```
   cd C:\Parachute
   py -3.12 -m venv .venv
   .venv\Scripts\python -m pip install -r requirements-dev.txt
   ```
5. **Sign in** with your ChatGPT account. Your browser opens OpenAI's page, and you sign in there,
   not in Parachute:
   ```
   .venv\Scripts\python -m parachute signin
   ```
6. **Speech model** (one download of about 480 MB; afterwards speech works offline; the app can
   switch to the better `large-v3-turbo` model later, about 1.6 GB):
   ```
   .venv\Scripts\python -m parachute voice download
   ```
7. **Build the app** (Parachute.exe). This takes a few minutes (add `-RunTests` to run the checks too):
   ```
   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
   ```
   At the end it says "Done". The app is `C:\Parachute\dist\Parachute\Parachute.exe`.
   Right-click it, then **Show more options → Send to → Desktop (create shortcut)**.

## 2. The app

Double-click **Parachute** on your desktop. No terminal opens. A small round icon appears in
the taskbar corner (the tray), and a message says "Parachute is ready".

- Press **Ctrl+Alt+P** to start listening. A **tiny blue line** at the top edge of the screen
  shows that Parachute listens. Press **Ctrl+Alt+P** again to stop: the line goes away and
  **the microphone is fully off.** Parachute starts with listening off.
- The **bar** at the top appears only when you say "hey sky" and while it works, then goes away.
- Say **"hey sky"** and a command: "hey sky, open Notepad and type hello".
- A card shows the command for 4 seconds. Press **Esc** or **Cancel** to stop it.
- While it works, **your own mouse pointer** glides smoothly to every spot it clicks, so you can
  follow it, and the bar says what it's doing.
- Before a longer command runs, Parachute checks that it makes sense and fixes misheard words
  ("dt swiss reels" becomes "dt swiss wheels"). The card then shows what you said in small grey text.
- To type instead of speaking, right-click the tray icon > **Type a command…**.
- When it needs you, a card asks: **Allow** (Enter) or **Don't allow** (Esc), or a question to
  answer.
- **Right-click the tray icon** for typing a command, wake or open mode, settings, "Open log folder" (if something goes wrong, send me parachute.log), signing out
  and quitting.

The first time, the app shows what leaves your PC and asks you to agree. It also downloads the
speech model and signs you in if that wasn't done yet.

## 3. The terminal (for testing and fixing problems)

Everything also works from PowerShell, after `cd C:\Parachute`:

| What you want | Type this |
|---|---|
| Do one task | `.venv\Scripts\python -m parachute run "open Notepad and type hello"` |
| Try a task without doing anything (only prints the steps) | `.venv\Scripts\python -m parachute --dry-run run "open Notepad"` |
| Type several tasks one after another | `.venv\Scripts\python -m parachute agent` |
| Use your voice (terminal version) | `.venv\Scripts\python -m parachute listen` |
| Start the app without the .exe | `.venv\Scripts\python -m parachute app` |
| Is everything set up? | `.venv\Scripts\python -m parachute` |

The first time you start a task, Parachute shows what leaves your PC and asks you to type `yes`.

Further down, `parachute something` is short for `.venv\Scripts\python -m parachute something`.

The terminal `listen` works like the app, with a small coloured dot instead of the bar:
**green** = listening, **grey** = paused (mic off), **orange** = working.

## 4. Staying in control

- **Esc twice quickly** stops a task at once, even in the middle of typing.
- **A box asks you first** before anything important: sending a message or email, buying or paying,
  deleting or moving files, or submitting a form. Press **Enter** to allow it or **Esc** to refuse.
  Normal steps, like typing, deleting text in Notepad, clicking or opening apps, don't ask.
- It **never types passwords, card numbers or keys**. On a sign-in or payment page it stops and
  asks you to do that part yourself.
- If it can't see how to go on, it stops and tells you what it needs.

## 5. Misheard words

Speech recognition sometimes gets names wrong ("sand browser" instead of "Zen browser").
Parachute compares what it heard with the apps on your PC and fixes the name. The preview shows
both: `"open Zen browser" (heard "open sand browser")`. When such a fix works, Parachute remembers
it. You never have to set anything up for this.

To try it without speaking: `.venv\Scripts\python -m parachute voice fix "open sand browser"`

**Better understanding:** right-click the tray icon > **Better speech recognition…**. Parachute
downloads the bigger `large-v3-turbo` speech model once (about 1.6 GB) and restarts. It understands
English and German much better; each command takes a moment longer. Audio still never leaves your PC.
To compare: `.venv\Scripts\python -m parachute voice test` shows what was heard, the language and
how sure the model was.

**When a task fails (debug):** tray icon > **Save screenshots when a task fails**. Then the last 3
screenshots of a failed task, with the clicks marked in red, are saved in the log folder, in
`failed-tasks`. Only on your PC, never sent anywhere. Turn it off the same way.

## 6. Settings in plain words

Right-click the tray icon > **Settings…**: name, what it listens to, when it asks permission,
countdown, microphone, speech model, language, the debug option and sign-out. Name, microphone,
speech model and language restart Parachute by themselves. With the name "sky" you can say
"hey sky", "hello sky", "hi sky" or just "sky".

When it asks permission (Enter allows, Esc refuses):
- **Only for the big things:** paying or ordering, allowing access or installing, sending emails,
  deleting files. Not for add to cart, chat messages, searches or moving files.
- **Only for important actions** (default): also sending any message, moving files and submitting forms.
- **Ask more often:** also clearing text, the Delete key and similar changes.

Always on, in every level: Esc twice stops everything; Parachute never types passwords, card
numbers or tokens; it stops on sign-in and payment screens.

**Talks back** (on by default, switch it off in Settings) lets Parachute say short things out loud with a Windows voice.
**Questions** are answered without touching your PC, as a note that stays until you close it
(× to close, Copy to copy, drag it anywhere). Say "show me that as a note" to pin the last answer.
Hover over the blue line at the top to open a small panel where you can type a command.

Everything is also in the settings file `%APPDATA%\Parachute\config.toml` (for developers):

| Setting | What it does |
|---|---|
| `[listening] wake_phrase = "hey sky"` | The words that start a voice command. |
| `[listening] mode = "wake"` | `"wake"` only reacts after the wake phrase; `"open"` reacts to everything. |
| `[listening] pause_hotkey = "ctrl+alt+p"` | The key that turns listening on and off. |
| `[listening] start_paused = true` | Start with the microphone off. |
| `[listening] confirm_delay_seconds = 4.0` | How long a command is shown before it runs (countdown; Esc or Cancel stops it). |
| `[listening] whisper_model = "small"` | Speech model size. `"medium"` understands better but is slower (run `voice download` again after changing it). |
| `[listening] microphone = ""` | Which microphone. Empty = the Windows default. See `voice devices`. |
| `[screen] monitor = 1` | Which screen Parachute looks at. |
| `[agent] max_steps = 25` | The most steps for one task. |
| `[agent] dry_run = false` | `true` = only print the steps, never do them. |
| `[safety] confirm_level = "important"` | `"big"`, `"important"` or `"strict"` (see above). |
| `[voice] enabled = true` | Spoken replies with a Windows voice. `speed`, `volume`, `name` fine-tune it. |
| `[privacy] web_search = false` | Questions may use OpenAI's own web search. |
| `[safety] confirm_level = "important"` | When the confirmation box appears: `"important"` (default), `"strict"` (asks more often) or `"off"`. |
| `[safety] kill_switch_window_seconds = 0.6` | How fast you have to press Esc twice. |
| `[privacy] share_app_names = true` | Send the names of your Start menu apps, so misheard app names can be fixed. |
| `[privacy] save_screenshots = false` | Keep screenshots on disk (off = never saved). |

If the file gets broken, `.venv\Scripts\python -m parachute config reset` puts back the original
and keeps your old one as `config.toml.bak`.

## 7. What leaves your PC

Sent to OpenAI, **only while a task is running**:
1. The text of your command (typed, or the text of what you said).
2. Screenshots of one monitor (one per step, shrunk), the title of the window in front, and the
   list of steps done so far.
3. The names of your Start menu apps (no paths). You can turn this off in the settings.

Questions (for example "hey sky, is 400 francs a good price for a Fox fork?") are answered
without screenshots and without touching your PC: only the text of the question is sent, and the
answer appears as a note that stays until you close it. Setting "Questions: let ChatGPT look things
up on the web" (off by default) lets OpenAI's own web search be used for questions; Parachute itself
still talks only to OpenAI.

Parachute's spoken replies (Settings, "Talks back", on by default) are made by the Windows voices on
this PC: nothing is downloaded or sent, and the microphone is closed while it speaks.

Never sent: your voice or other audio, screenshots while idle or paused, your files, passwords,
telemetry. Parachute's own network access is blocked for every address except OpenAI's sign-in
and API and a local server, if you set one up. The speech model download happens only once, when you agree to it. Your sign-in is kept in Windows Credential Manager. The log is plain
text with secrets removed: `%LOCALAPPDATA%\Parachute\Logs\parachute.log`.

To read the notice again: `parachute consent show`. To withdraw consent: `parachute consent revoke`.

## 8. Known limits

- **Windows won't let it control some things**: the "Do you want to allow this app to make
  changes" prompts (UAC), windows of programs running as administrator, the lock screen and
  the Ctrl+Alt+Del screen. Do those yourself.
- **The free ChatGPT plan** uses smaller, slower models. They sometimes click the wrong spot,
  say "done" too early or need a second try. Short, clear tasks work best: "open Notepad and
  type hello" works better than a long chain of tasks in one sentence.
- **Plan limits**: when your ChatGPT usage limit is reached, Parachute says so and stops. It
  never switches to paid billing.
- **Speech**: each sentence takes about 2 to 3 seconds to recognise on a normal laptop. Noisy
  rooms make mistakes more likely.
- **One screen at a time**: it works on the monitor set in `[screen] monitor`.
- **Mouse in a corner**: moving the mouse hard into a screen corner also stops an action. This is
  a built-in safety stop.
- **The app takes several hundred MB** on disk, because it contains its own Python, Qt and the speech
  engine. The speech model is stored separately in `%LOCALAPPDATA%\Parachute\whisper`.
- **Windows SmartScreen** may warn the first time you start Parachute.exe, because the exe
  you built yourself is not signed. Click "More info" → "Run anyway".

## 9. Other ways to use a model (optional)

- **OpenAI API key** (you pay per use): `parachute apikey set`, then put a model name in
  `[provider] model`. `parachute apikey clear` removes it.
- **Fully local and free (Ollama)**: install Ollama from ollama.com, run `ollama pull qwen3-vl:8b`,
  then set `[provider] base_url = "http://127.0.0.1:11434/v1"` and `model = "qwen3-vl:8b"`.
  Nothing leaves the PC, but it's slower and less precise.
- **Direct "Sign in with ChatGPT"** (`parachute signin --direct`): only for ChatGPT plans that allow
  apps to use them. Yours doesn't ("A required permission is unavailable"), which is why
  Parachute goes through Codex.

`parachute account` shows which one is in use. `parachute signout` signs out and deletes the
stored sign-in.

---

## For developers

<details>
<summary>All commands</summary>

```
python -m parachute [--config FILE] [--dry-run] [--debug] COMMAND
  status (default)        config path|show|check|reset
  signin [--direct] [--new-account] [--port N]       signout
  apikey set|clear|status account   models   ask "text"
  screen info|shot|calibrate [--monitor N] [--save FILE]
  act NAME key=value...   run "task"   agent
  voice download|devices|test|apps|fix "text"      listen      app
  consent show|revoke
```
</details>

<details>
<summary>How it works</summary>

- **Sign-in through Codex**: `signin` runs the official `codex login` with `CODEX_HOME` set to
  `%LOCALAPPDATA%\Parachute\codex`, separate from any other Codex login. Codex keeps the tokens in
  Credential Manager (`cli_auth_credentials_store = "keyring"`), and Parachute never sees them.
  Parachute talks to `codex app-server` over stdio (JSON-RPC). Analytics, feedback, history, update
  checks, web search, shell and apps are turned off in Parachute's Codex config. Pinned to
  @openai/codex 0.179.0. Parachute never changes Codex's client identity.
- **Direct SIWC**: dynamic registration (`dynamic_agent_client`), PKCE S256, loopback
  `127.0.0.1:1455/auth/callback`, ID token verified, tokens chunked into Credential Manager,
  refresh and revocation (developers.openai.com/siwc).
- **Agent loop**: screenshot (mss, in memory, per-monitor DPI aware) -> model -> one JSON action ->
  validate -> safety checks -> execute (SetCursorPos + pyautogui; text via Unicode SendInput) ->
  next screenshot, up to 25 steps. "done" must be confirmed on a fresh screenshot. The same action
  3 times in a row stops the task.
- **Voice**: sounddevice 16 kHz -> webrtcvad -> faster-whisper (offline, `HF_HUB_OFFLINE`) ->
  wake/open filter -> app-name correction (Start menu names, spelling + sound-alike matching,
  learned fixes in `%APPDATA%\Parachute\vocabulary.txt`) -> 2 s preview -> agent. The microphone is
  closed while paused and while a task runs.
- **App**: PySide6. The bar and cards are frameless always-on-top tool windows; the bar and the
  messages ignore the mouse. All of them are excluded from capture (WDA_EXCLUDEFROMCAPTURE). Worker threads reach the GUI through a
  queued-signal `Invoker`. Packaged with PyInstaller (`packaging/Parachute.spec`, windowed, onedir).
- **Safety**: pynput Esc-twice kill switch (injected keys ignored), confirmation levels in
  `parachute/safety/guard.py`, card/token detection, sign-in/payment title check, consent stored in
  config, a process-wide network guard (Python audit hook on `socket.getaddrinfo`).

Layout:
```
parachute/
  cli.py  config.py  default_config.toml  logging_setup.py  paths.py  net.py  apps.py
  auth/        Sign in with ChatGPT, Credential Manager storage
  providers/   Codex, ChatGPT, API key, local server
  screen/      capture, DPI, actions
  agent/       the step loop
  voice/       mic, VAD, whisper, wake filter, correction, listener, listen app
  ui/          tray icon, status dot, hotkey, Esc
  safety/      kill switch, guards, consent
tests/
```
</details>

## Licence

MIT, see [LICENSE](LICENSE). Third-party packages keep their own licences (see `requirements.txt`);
PySide6 is LGPL, faster-whisper is MIT. Speech models are downloaded from Hugging Face under their
own licences and are not part of this repository.
