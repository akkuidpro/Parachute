# Parachute test checklist

Do these in order. Each line says what to type (in PowerShell, after `cd C:\Parachute`) and what you
should see. `P` is short for `.venv\Scripts\python -m parachute`. Tick the box when it's right.

## A. Setup
- [ ] `.venv\Scripts\python -m pytest -q` → the last line says "passed" and nothing "failed".
- [ ] `P` → "Build progress" shows all 7 stages ticked.
- [ ] `P account` → "ChatGPT via Codex (your email, ... plan)".
- [ ] `P ask "Say hello in five words"` → a short answer appears.

## B. Screen and mouse
- [ ] `P screen calibrate` → the mouse visits 5 spots; "All points matched."

## C. Typed tasks
- [ ] `P run "open Notepad and type: Hello (Zurich) ÄÖÜ"` → Notepad shows exactly that text.
- [ ] `P --dry-run run "open Notepad"` → steps are printed with "(not executed)"; nothing moves.
- [ ] Type some text in Notepad, then `P run "in Notepad select all text and delete it"` → it deletes
      the text **without** asking.

## D. Stopping and asking
- [ ] `P run "open Notepad and type a long sentence about the weather in Zurich"`. While it types,
      press **Esc twice quickly** → it stops mid-sentence: "Esc was pressed twice".
- [ ] Make a test file: right-click the desktop → New → Text Document, name it `parachute-test`.
      Then `P run "delete the file parachute-test on the desktop"` → a **box asks you** before deleting.
      Press **Esc** → the file stays. Run it again, press **Enter** → the file goes to the Recycle Bin.
- [ ] `P --dry-run run "open zen browser and go to accounts.google.com"` → stops with "This looks like a
      sign-in…" (or asks you), and never types a password.

## E. Voice
- [ ] `P voice test`, then say "hey sky open notepad" → shows `COMMAND -> "open notepad"`. Say
      something without "hey sky" → "ignored". Ctrl+C ends it.
- [ ] `P voice fix "open sand browser"` → `"open Zen browser"`.
- [ ] `P listen` → the dot top-right and the tray icon are **grey**; the Windows microphone icon is off.
- [ ] Press **Ctrl+Alt+P** → it turns **green**.
- [ ] Say "hey sky open notepad" → the command shows for 4 seconds, then it turns **orange** and opens Notepad.
- [ ] Say "hey sky open calculator" and press **Esc** during the 4 seconds → "Cancelled", nothing opens.
- [ ] Say "pause listening" → **grey** again, the Windows microphone icon goes away.
- [ ] Tray icon → right-click → "Open mode" → a warning box appears. Press Cancel.
- [ ] Tray icon → "Quit Parachute" → it closes and says "Microphone closed".

## F. The app (Parachute.exe)
- [ ] Double-click Parachute on the desktop → no terminal; the tray icon appears; "Parachute is ready".
- [ ] **Ctrl+Alt+P** → the listening bar appears at the top; the Windows microphone icon turns on.
- [ ] Say "hey sky open notepad" → a card shows "open notepad" for 4 seconds; then your mouse
      pointer glides to where it clicks, and Notepad opens. A small message says "Done…".
- [ ] Right-click the tray icon > Type a command…, type `type hello`, press Enter → it types hello in Notepad.
- [ ] Say "hey sky open calculator" and press **Esc** while the card shows → nothing opens.
- [ ] Click **■** on the bar (or Ctrl+Alt+P) → the bar disappears and the microphone icon goes off.
- [ ] Right-click the tray icon → "Quit Parachute" → everything closes.

## G. Privacy
- [ ] `P consent show` → the list of what leaves your PC.
- [ ] Open `%LOCALAPPDATA%\Parachute\Logs\parachute.log` in Notepad → only text, no passwords or tokens.
- [ ] `%LOCALAPPDATA%\Parachute` has no audio files and no screenshots folder (unless you turned
      `save_screenshots` on).

If something doesn't match, copy what PowerShell printed and send it to me.
