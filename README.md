# qi-uia

**Read and drive Windows UI through UI Automation — no screenshots, no coordinate guessing.**

`uia_host.py` is a single-file command-line tool. It asks the operating system what
is on screen instead of looking at pixels: every control reports its own name, type,
`AutomationId`, whether it is enabled, which actions it supports, and what its
current value is. Interaction goes through those same accessibility patterns
(`Invoke`, `Select`, `Toggle`, `SetValue`) — the channel screen readers use, an
officially supported API and not a hack.

About 500 lines, one dependency, no build step, no daemon.

> **`act` and `set` drive the real mouse and the real keyboard.** `act` can move the
> physical cursor and click, and can open files or folders; `set` types into a live
> input field. No sandbox, no dry-run, no undo. Read
> [`act` and `set` really act](#act-and-set-really-act) before pointing this at a
> machine that matters.

---

## Why not pyautogui / screenshot + vision model

| | pyautogui | screenshot + vision | this tool |
|---|---|---|---|
| Finding the target | you compute `(x, y)` yourself | model looks at pixels, guesses a box | the control reports name / `AutomationId` |
| Layout, DPI or theme changes | you miss, silently | may or may not recover | unaffected — names do not move |
| Minimized / offscreen / covered window | fails, no pixels to click | fails, the screenshot is black | works; the tree comes from the program, not the compositor |
| Knows a control is disabled | no | only if the model notices a grey pixel | `enabled: false`, before you touch it |
| Knows what can be done with it | no | guesses ("looks like a button") | `pat: [invoke, select]` — asked, not guessed |
| Did the action land? | no answer | another screenshot, another guess | before/after state fingerprint diff |
| Cost per action | ~0 | one or more model calls | 0.2–0.3 s end to end |

The honest division of labour: pixels remain the right answer for games and
canvas-rendered apps. For anything built out of native controls, guessing
coordinates throws away information the program is already publishing.

---

## Install

Windows only — UI Automation is a Windows API, and importing `uiautomation` fails
immediately anywhere else. That failure is intentional; there is no fallback path.

```
pip install -r requirements.txt      # uiautomation>=2.0
python uia_host.py wins
```

### COM must be initialised as STA, in the thread that runs it

Python 3.11 initialises COM as a multi-threaded apartment (MTA), and under MTA
every UIA action call blocks for about 2 seconds — see
[pitfall 1](#1-mta-costs-about-300-per-action-sta-fixes-it). The script sets
`sys.coinit_flags = 2` before importing `uiautomation`, so running it as a script
is fine. If you import it from your own code, do the same in that thread *before*
the import:

```python
import sys
sys.coinit_flags = 2                 # COINIT_APARTMENTTHREADED
import uiautomation as auto          # only after the flag is set
```

For a thread that is already running, initialise explicitly:

```python
import ctypes
ctypes.windll.ole32.CoInitializeEx(None, 0x2)   # COINIT_APARTMENTTHREADED
```

Check which apartment you ended up in — `0` is what you want:

```python
import ctypes
apt, q = ctypes.c_int(), ctypes.c_int()
ctypes.windll.ole32.CoGetApartmentType(ctypes.byref(apt), ctypes.byref(q))
print({0: 'STA', 1: 'MTA', 2: 'NA', 3: 'MAIN'}[apt.value])
```

---

## Commands

`<target>` is `hwnd:123456`, a bare number, a process name, or a substring of the
window title or class. `wins` tells you which of those matches.

| command | what it does | changes anything? |
|---|---|---|
| `wins` | top-level windows: hwnd, pid, class, title, rect | no |
| `tree <target> [--all] [--interactive] [--limit N]` | compact control tree: type, name, rect, and the actions that control supports | no |
| `snap <target>` | state fingerprint as one sorted-JSON line, for before/after comparison | no |
| `act <target> <name> [--aid ID] [--wait MS] [--fast] [--force] [--exact]` | act on a control by name; tries `invoke` → `select` → `toggle` → `click` | **yes** |
| `set <target> <name> <text> [--aid ID] [--wait MS]` | set the value of a value-capable control and read it back | **yes** |
| `probe <target> <name> [--aid ID]` | every property of one control, as JSON | no |

`--read-text` is global and must come **before** the subcommand. It is off by
default; see [pitfall 3](#3-text-controls-report-a-length-not-their-content).

Flags:

- `--interactive` — only controls that expose an action pattern.
- `--all` — keep layout noise (panes, groups, images, scrollbars, title bars).
  Only `tree` reads it.
- `--limit N` — cap the node count (default 600). Do not walk a 5000-node tree
  without a limit.
- `--exact` — exact name match instead of substring.
- `--aid ID` — match by `AutomationId`; the stable way to pin one control down.
- `--wait MS` — wait for the control to appear *and* become enabled, up to MS
  milliseconds (default 0, no waiting). Fixes the classic "fired the action before
  the UI finished drawing" miss.
- `--fast` — fingerprint only the target's subtree. An order of magnitude cheaper,
  but changes outside that subtree are invisible, so a `NO_CHANGE` under `--fast`
  proves nothing.

### Things that bite everyone once

- Argument order is **window first, control second**. Swap them and you get
  `NOT_FOUND <the control name you typed>` — it looks like the control does not
  exist, but you actually asked for a window by that name.
- Title matching is by substring, but `act` often changes the title, so the next
  command needs the new title — or an `hwnd:<n>`.
- `tree --interactive` keeps only controls exposing an action. `Document` nodes
  are not interactive and get filtered out; never conclude "this app exposes no
  text" from an `--interactive` run alone.

---

## Sample output

Abridged, from real runs on Windows 11. `hwnd`, `pid`, `rect` and node counts are
specific to the machine and the session; the shapes are not. Control names follow
your Windows display language: the samples below were captured on a Windows running
in another language and had their names translated to English, which is exactly the
failure mode `--aid` exists for. If a name looks wrong on your machine, take the
AutomationId from `tree` instead of the name.

### `wins`

```
   131802    9142  [Notepad                   ] 'Untitled - Notepad'  rect=[560, 410, 1886, 1431]
   655622    6024  [CabinetWClass             ] 'Downloads'  rect=[-8, -8, 1536, 824]
   262206   11840  [ApplicationFrameWindow    ] 'Calculator'  rect=[0, 0, 0, 0]
# 3 windows
```

Nothing is filtered: a minimized window still appears, with `rect=[0, 0, 0, 0]`.
Rows with negative coordinates sort last, then by title.

### `tree`

Each line ends with the actions that control actually supports — asked from the
object model, not inferred. The last window above is minimized and its tree still
reads fine.

```
# 'Calculator' cls='ApplicationFrameWindow' hwnd=262206 nodes=61 94ms
  Window 'Calculator' [0,0 0x0] {-
    Pane 'Calculator' [0,0 0x0] {-
      Button 'Clear' [0,0 0x0] {invoke}
      Button 'Seven' [0,0 0x0] {invoke}
      Text 'Display' [0,0 0x0] {value,text}
```

Indentation is depth. `{...}` is the set of supported patterns; `-` means none —
you cannot act on that node, so do not try.

### `snap`

Keys are `Type|Name|AutomationId`; values are the control's state — `value`
(length-gated), `toggle`, `expand`, or `enabled` when it has none of those.

```
# snapshot nodes=47
{"ButtonControl|Seven||": "enabled", "Text|Display||": "<1 chars>", ...}
```

Run it twice and diff the strings. `act` does exactly that around every action.

### `act`

```
target: {"type": "ButtonControl", "name": "Seven", "aid": "num7Button", "pat": ["invoke"], "rect": [0, 0, 0, 0]}
ACTION=invoke
DIFF changed=1 added=0 removed=0
  ~ Text|Display||  '<1 chars>' -> '<1 chars>'
```

`ACTION=` is the level that actually fired. `DIFF` is the evidence: `changed` are
properties that differ, `added` are controls that appeared (menus, dialogs, new
pages), `removed` are controls that went away.

When a name is ambiguous the tool says so instead of quietly taking the first:

```
# WARN 'OK' matched 2 controls, taking the first (aid=btnA@-2972,-2909, aid=btnB@-2972,-2869) — use --aid to be precise
```

Read `# WARN` as "this lookup was ambiguous". Either re-run with `--aid`, or
confirm the first one really is the one you meant.

### `set`

```
SET ok=True old='50' now='7'
```

`ok` is a read-back comparison, not "the call did not throw". When it is `False`
both `old` and `now` are printed, so you can tell "nothing was written" from
"something else was written". `set` needs the control to expose a value pattern;
otherwise it prints `NOT_A_VALUE_CONTROL` and writes nothing — it never retries by
typing.

### `probe`

```
{
 "type": "Document",
 "name": "Text editor",
 "aid": "",
 "cls": "RichEditD2DPT",
 "hwnd": 0,
 "rect": [-2, 70, 1924, 1002],
 "enabled": true,
 "offscreen": false,
 "pat": ["value", "text"],
 "text": "<565 chars>",
 "value": "<565 chars>"
}
```

Note `pat: ["value", "text"]`: for a browser's Document node `value` carries only
the URL and the body lives behind `text`, so probe both before declaring the text
unreadable.

`NO_CHANGE` is not failure. It means the action was sent and nothing observed
changed: either it did nothing, or the effect landed outside the window being
watched. Keep those two apart when you report a result.

---

## Three things that cost the most time

### 1. MTA costs about 300× per action; STA fixes it

Python 3.11 initialises COM as a multi-threaded apartment. Under MTA **every**
pattern call (`IInvokePattern::Invoke`, `ITogglePattern::Toggle`,
`ISelectionItemPattern::Select`) blocks for roughly 2 seconds. Same button, same
script, only the apartment differs. Measured 2026-11-14, Windows 11, Python 3.11,
`uiautomation` 2.0.29, a WinForms button, three runs each:

| apartment | `IInvokePattern.Invoke()` | `ITogglePattern.Toggle()` |
|---|---|---|
| MTA (Python default) | 2.018 s / 2.017 s / 2.005 s | 2.007 s |
| STA | 0.006 s / 0.001 s / 0.001 s | 0.006 s |

Property *reads* are fast under both — only action patterns are affected, which is
why "reads fine, clicks take two seconds" is itself the tell. It is not the
`uiautomation` wrapper: calling `pattern.Invoke()` directly, or raw comtypes on
`IUIAutomationInvokePattern`, shows the same split.

End to end, after the fix (warm run, same targets):

| operation | before | after | speed-up |
|---|---|---|---|
| `act` click | 3.64 s | 0.26 s | 14× |
| `act` toggle | 3.47 s | 0.27 s | 13× |
| `act` select list item | 5.66 s | 0.27 s | 21× |
| `set` assign + read back | 2.98 s | 0.25 s | 12× |
| `tree` (read-only) | 0.60 s | 0.60 s | unchanged |

Read-only paths are untouched — more evidence the bottleneck is the action
pattern, not traversal, not the diff. The absolute numbers still include
interpreter startup, which is why a CLI `act` measures ~0.26 s even though the
pattern call itself is 6 ms.

### 2. `uiautomation` sleeps 2 seconds after every action

Every action method in the library (`Invoke`, `Toggle`, `Select`, `Expand`,
`SetValue`, …) ends with a hard `time.sleep(OPERATION_WAIT_TIME)`, and the default
is **2.0 s**, regardless of whether the action finished in 6 ms. That is where a
"2.5 second click" goes: 2.0 of it is sleep, on the assumption that the UI needs
time to settle.

This project sets

```python
auto.OPERATION_WAIT_TIME = 0.05
```

and replaces the blind wait with polling: `wait_change()` retakes the fingerprint
every 50 ms and returns the moment anything differs, giving up after 0.7 s. Most
actions react within 100 ms, so the poll usually ends after a round or two. These
two tricks do not stack with the STA fix — the 14× above *is* the apartment; they
only remove what is left of the fixed cost.

### 3. Text controls report a length, not their content

UIA is a text channel. A screen reader needs whole documents, so `GetValuePattern`
and `GetTextPattern` hand back the raw string — where a screenshot would need OCR
first. Run `snap` once with that enabled and whatever the user is typing lands in
your log file.

So `DocumentControl` and `EditControl` report a length by design:

```
"value": "<565 chars>"
```

`--read-text` (before the subcommand) lowers the gate for that one invocation. It
is a deliberate default, not a missing feature: if you need titles, control names
or state, `tree` already gives you those without ever touching body text.

---

## `act` and `set` really act

These two are not a read-only toy. `act` invokes buttons, opens files, toggles
checkboxes, switches tabs; `set` writes into input fields immediately. There is no
undo, no confirmation prompt, and no dry-run.

- Point it at a machine you are responsible for. What it changes is your call.
- On a shared or someone else's desktop, practise on a throwaway target (Notepad,
  Calculator) until you have watched it work once.
- `act` on a `ListItem` in Explorer **opens the item** — a file launches in its
  default application, a folder gets entered. Use selection semantics when you
  only want a selection.
- `click` is the last fallback level and the only one that moves the physical
  cursor. `invoke` / `select` / `toggle` are pure COM pattern calls: no
  `SendInput`, no `mouse_event`, no `SetCursorPos` anywhere in the library.
- A zero-size rect — a minimized window, a hidden control — makes `click` a
  silent no-op: the library logs `Can not move cursor` to its own log and returns
  without raising, so you get `ACTION=click` followed by `NO_CHANGE`. Restore the
  window, or use a pattern level, before believing the click.
- **But "no input injection in the source" does not mean "the system notices
  nothing".** Measured on the same build: a pure `p.Select()` / `p.Invoke()` resets
  the system idle timer anyway (8922 ms → 2750 ms on a Win32 button; 318875 ms →
  3266 ms on a Chromium tab item), and an action fired at a sleeping display wakes
  it — fully, not for a flash. Those are two separate measurements; neither can be
  derived from the other.
- Prefer `--aid` whenever more than one control could match.

---

## When the tree is empty

`nodes=0` has three very different causes. Check which one it is before writing
anything down:

1. **Genuinely self-rendered** — games, SDL/Unity windows, most Electron apps
   expose no accessibility tree. Another channel is needed (pixels, or the app's
   own API).
2. **UIPI** — the target runs at a higher integrity level than you (Task Manager,
   installers, anything behind a UAC prompt). Its window is enumerable, its
   controls are not. Not a capability gap but a privilege gap. Run at the same
   integrity level.
3. **Wrong container** — the structure lives in a child window. Enumerate child
   hwnds and use `ControlFromHandle`.

`find_target` only scans one level of `root.GetChildren()`, so when a title match
fails, `hwnd:<number>` is the fallback.

And the window class decides nothing on its own: `SDL_app` gave 200 nodes on one
app and 0 on another, `Chrome_WidgetWin_1` gave 110 on one and 0 on another. Run
`tree` and look, do not infer from the class name.

---

## Exit codes

| code | meaning |
|---|---|
| 0 | ok — including `NO_CHANGE`, which means "no evidence", not "failed" |
| 1 | unknown subcommand |
| 2 | target window not found (`NOT_FOUND`) |
| 3 | control not found (`NO_CONTROL`) |
| 4 | the action could not be delivered (`ACTION_FAILED`), the control has no value pattern (`NOT_A_VALUE_CONTROL`), or `set` raised (`SET_FAILED`) |
| 5 | `set` wrote something other than the requested text |

---

## Examples

`examples/notepad_demo.py` runs the whole loop against Notepad: it launches
Notepad, finds it with `wins`, reads the structure with `tree`, lists the controls
that can actually be acted on, and — only if you pass `--control` — performs the
action and prints the `DIFF`:

```bat
python examples\notepad_demo.py                     :: read-only walk
python examples\notepad_demo.py --control "File"    :: ... then act and diff
python examples\notepad_demo.py --control "OK" --aid btnOK
```

The default run touches nothing. `--control` acts by name, `--aid` acts by
AutomationId, and the DIFF lines that follow are what "did it work" looks like:
a list of control keys that changed, appeared or disappeared.

---

## License

MIT — see [LICENSE](LICENSE).
