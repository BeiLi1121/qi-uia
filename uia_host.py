"""qi-uia — a UI Automation host for Windows.

Not screenshots plus a vision model guessing coordinates: let the program
report for itself what a control is called, whether it can be clicked, and what
state it is in right now. Same channel a screen reader uses.

Subcommands (all read-only except act/set, which change things):
  wins                       list top-level windows (with hwnd)
  tree <target> [--all]      compact control tree (only named/interactive by default)
  snap <target>              state fingerprint: name -> key properties, for before/after diff
  act  <target> <name>       act by name (invoke -> select -> toggle -> click, in that order)
  set  <target> <name> <text>  set the value of an input control
  probe <target> <name>      every property of this one control

<target> can be hwnd:123456, a process name, or a title substring.
"""
import sys, json, time, argparse, re

# The COM apartment must be STA (single-threaded apartment). Measured: the same
# button's IInvokePattern.Invoke takes 2.018s under MTA and 0.006s under STA —
# about 300x — and under MTA every action (Invoke/Toggle/Select) is equally slow.
# Python 3.11 initialises COM as MTA by default; that, not the uiautomation library
# and not the diff, is the real source of "actions are slow". This line must come
# before `import uiautomation`.
sys.coinit_flags = 2

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
import uiautomation as auto

# Every action method in uiautomation (Invoke/Toggle/Select/Expand/SetValue…)
# ends with a hard sleep of OPERATION_WAIT_TIME (2.0 seconds by default), whether
# or not the action completed instantly. That is the real culprit for slow actions:
# 2.0 of a 2.5-second click were slept for no reason. Whether things settled is
# decided by polling in wait_change, so this blind wait is not needed and is cut
# to 50 milliseconds.
auto.OPERATION_WAIT_TIME = 0.05

auto.SetGlobalSearchTimeout(3)

# Text-bearing controls (documents, input boxes) report a length only, never their
# content, by default. Reason: UIA is a text channel — screen readers use it to read
# whole documents, so it hands back strings where a screenshot would need OCR first.
# Without this gate, one `snap` run pours whatever the user is typing into the log.
READ_TEXT = False
TEXT_TYPES = {'DocumentControl', 'EditControl'}


def text_value(ctl, raw, limit=80):
    raw = raw or ''
    if ctl.ControlTypeName in TEXT_TYPES and not READ_TEXT:
        return f'<{len(raw)} chars>'
    return raw[:limit]

# These types usually carry no information; folded away by default.
NOISE = {'PaneControl', 'GroupControl', 'ImageControl', 'ThumbControl',
         'ScrollBarControl', 'TitleBarControl', 'CustomControl'}
INTERACTIVE = {'ButtonControl', 'MenuItemControl', 'TabItemControl', 'ListItemControl',
               'EditControl', 'CheckBoxControl', 'RadioButtonControl', 'ComboBoxControl',
               'HyperlinkControl', 'SplitButtonControl', 'TreeItemControl', 'DocumentControl'}


def rect_of(c):
    try:
        r = c.BoundingRectangle
        return [r.left, r.top, r.right, r.bottom]
    except Exception:
        return [0, 0, 0, 0]


def patterns_of(c):
    """Which operations this control supports — the ground truth for "what can it do",
    not a guess."""
    out = []
    for name, getter in (('invoke', 'GetInvokePattern'),
                         ('select', 'GetSelectionItemPattern'),
                         ('value', 'GetValuePattern'),
                         ('toggle', 'GetTogglePattern'),
                         ('expand', 'GetExpandCollapsePattern'),
                         ('text', 'GetTextPattern')):
        try:
            if getattr(c, getter)() is not None:
                out.append(name)
        except Exception:
            pass
    return out


def info(c, with_patterns=True):
    d = {
        'type': c.ControlTypeName,
        'name': (c.Name or ''),
        'aid': (c.AutomationId or ''),
        'cls': (c.ClassName or ''),
        'hwnd': c.NativeWindowHandle,
        'rect': rect_of(c),
        'enabled': bool(c.IsEnabled),
        'offscreen': bool(c.IsOffscreen),
    }
    if with_patterns:
        d['pat'] = patterns_of(c)
    for k, getter in (('value', 'GetValuePattern'), ('toggle', 'GetTogglePattern'),
                      ('expand', 'GetExpandCollapsePattern')):
        try:
            p = getattr(c, getter)()
            if p is not None:
                if k == 'value':
                    d['value'] = text_value(c, p.Value)
                elif k == 'toggle':
                    d['toggle'] = p.ToggleState
                elif k == 'expand':
                    d['expand'] = p.ExpandCollapseState
        except Exception:
            pass
    try:
        p = c.GetSelectionItemPattern()
        if p is not None:
            d['selected'] = bool(p.IsSelected)
    except Exception:
        pass
    # TextPattern: a browser window's Document does not expose body text through
    # `value` (only the URL), but the text is usually reachable through `text`.
    # Skip this and you will conclude "browser pages cannot be read".
    try:
        tp = c.GetTextPattern()
        if tp is not None:
            d['text'] = text_value(c, tp.DocumentRange.GetText(-1))
    except Exception:
        pass
    return d


def find_target(spec):
    """hwnd:123 / process name / title substring -> Control or None"""
    if spec.startswith('hwnd:') or spec.isdigit():
        h = int(spec.split(':', 1)[1] if ':' in spec else spec)
        try:
            return auto.ControlFromHandle(h)
        except Exception:
            return None
    root = auto.GetRootControl()
    wins = root.GetChildren()
    low = spec.lower()
    # exact title first, then substring
    for w in wins:
        try:
            if (w.Name or '') == spec:
                return w
        except Exception:
            pass
    for w in wins:
        try:
            if low in (w.Name or '').lower() or low in (w.ClassName or '').lower():
                return w
        except Exception:
            pass
    return None


def walk(c, depth=0, max_depth=15, limit=600, interactive_only=False,
         keep_noise=False, acc=None, with_patterns=True):
    if acc is None:
        acc = []
    if depth > max_depth or len(acc) >= limit:
        return acc
    try:
        kids = c.GetChildren()
    except Exception:
        return acc
    for k in kids:
        try:
            ct = k.ControlTypeName
            nm = (k.Name or '')
            pat = patterns_of(k) if with_patterns else []
        except Exception:
            continue
        useful = bool(nm.strip()) or bool(pat) or ct in INTERACTIVE
        if interactive_only:
            useful = bool(pat)
        if keep_noise:
            useful = True
        if useful:
            acc.append({'depth': depth + 1, 'ctl': k, 'type': ct, 'name': nm,
                        'pat': pat, 'rect': rect_of(k), 'aid': (k.AutomationId or ''),
                        'cls': (k.ClassName or '')})
        if len(acc) >= limit:
            return acc
        walk(k, depth + 1, max_depth, limit, interactive_only, keep_noise, acc, with_patterns)
    return acc


def cmd_wins():
    root = auto.GetRootControl()
    rows = []
    for w in root.GetChildren():
        try:
            rows.append({'hwnd': w.NativeWindowHandle, 'pid': w.ProcessId,
                         'name': (w.Name or '')[:70], 'cls': (w.ClassName or '')[:40],
                         'rect': rect_of(w)})
        except Exception:
            continue
    rows.sort(key=lambda r: (r['rect'][0] < 0, r['name']))
    for r in rows:
        print(f"{r['hwnd']:>9}  {r['pid']:>6}  [{r['cls'][:26]:26}] {r['name']!r}  rect={r['rect']}")
    print(f'# {len(rows)} windows')


def cmd_tree(spec, interactive_only, keep_noise, limit):
    t = target_window(spec)
    if t is None:
        return 2
    t0 = time.time()
    nodes = walk(t, interactive_only=interactive_only, keep_noise=keep_noise, limit=limit)
    dt = (time.time() - t0) * 1000
    try:
        print(f"# {t.Name!r} cls={t.ClassName!r} hwnd={t.NativeWindowHandle} nodes={len(nodes)} {dt:.0f}ms")
    except Exception:
        print(f'# nodes={len(nodes)}')
    for n in nodes:
        pad = '  ' * n['depth']
        tag = ','.join(n['pat']) if n['pat'] else '-'
        rect = n['rect']
        r = f"[{rect[0]},{rect[1]} {rect[2]-rect[0]}x{rect[3]-rect[1]}]" if rect != [0, 0, 0, 0] else '[no-rect]'
        print(f"{pad}{n['type'].replace('Control','')} {n['name'][:80]!r} {r} {{{tag}}}")
    return 0


def fingerprint(t, limit=800, include_self=False):
    """State fingerprint: compress "what is on this screen and what state each thing
    is in" into a comparable dict. Used for the before/after diff around an action —
    this is where the evidence for "did it work" comes from.

    include_self=True is for subtree-only comparison (--fast): it counts the target
    control itself, otherwise actions that change the control in place (toggling a
    checkbox) are reported as NO_CHANGE."""
    nodes = walk(t, keep_noise=False, limit=limit)
    if include_self:
        try:
            nodes = [{'type': t.ControlTypeName, 'name': (t.Name or ''),
                      'aid': (t.AutomationId or ''), 'ctl': t,
                      'pat': patterns_of(t), 'rect': rect_of(t), 'cls': ''}] + nodes
        except Exception:
            pass
    fp = {}
    for n in nodes:
        key = f"{n['type']}|{n['name']}|{n['aid']}"
        val = None
        try:
            p = n['ctl'].GetValuePattern()
            if p is not None:
                val = text_value(n['ctl'], p.Value)
        except Exception:
            pass
        if val is None:
            try:
                p = n['ctl'].GetTogglePattern()
                if p is not None:
                    val = str(p.ToggleState)
            except Exception:
                pass
        if val is None:
            try:
                p = n['ctl'].GetExpandCollapsePattern()
                if p is not None:
                    val = str(p.ExpandCollapseState)
            except Exception:
                pass
        fp[key] = val if val is not None else ('enabled' if True else '')
    return fp


def cmd_snap(spec):
    t = target_window(spec)
    if t is None:
        return 2
    fp = fingerprint(t)
    print(f'# snapshot nodes={len(fp)}')
    print(json.dumps(fp, ensure_ascii=False, sort_keys=True))


def locate(t, name, exact=False, aid=None, quiet=False):
    """Find a control. aid first (exact, unique), then by name.

    Several candidates are no longer silently resolved to the first one — a WARN
    line reports how many matched and which one was taken, because "clicked, but
    clicked the wrong one" is the most likely silent error in this tool.
    """
    nodes = walk(t, keep_noise=True, limit=3000, with_patterns=False)
    for n in nodes:
        n['pat'] = []
    if not (aid or name):
        return None, None
    if aid:
        ah = [n for n in nodes if (n['aid'] or '').lower() == aid.lower()]
        if ah:
            for n in ah:
                n['pat'] = patterns_of(n['ctl'])
            ah.sort(key=lambda n: 0 if n['pat'] else 1)
            if len(ah) > 1 and not quiet:
                print(f'# WARN aid={aid!r} matched {len(ah)} controls, taking the first')
            return ah[0]['ctl'], info(ah[0]['ctl'])
        if not name:
            return None, None
    hits = []
    for n in nodes:
        nm = n['name']
        if (nm == name) if exact else (name.lower() in nm.lower()):
            hits.append(n)
    if not hits:
        return None, None
    for n in hits:
        n['pat'] = patterns_of(n['ctl'])
    # prefer interactive ones, then the closest name length
    hits.sort(key=lambda n: (0 if n['pat'] else 1, abs(len(n['name']) - len(name))))
    if len(hits) > 1 and not quiet:
        alts = ', '.join(f"aid={h['aid'] or '-'}@{h['rect'][:2]}" for h in hits[:4])
        print(f'# WARN {name!r} matched {len(hits)} controls, taking the first ({alts}) — use --aid to be precise')
    return hits[0]['ctl'], info(hits[0]['ctl'])


def wait_locate(t, name, exact, aid, wait_ms):
    """Wait until the control appears and is usable, or time out. wait_ms=0 is
    equivalent to a plain locate.

    Fixes clicking on emptiness after a fixed delay: an action fired before the UI
    finished drawing used to land on a control that was not yet usable.
    """
    deadline = time.time() + max(wait_ms, 0) / 1000.0
    last = (None, None)
    first = True
    while True:
        ctl, inf = locate(t, name, exact, aid, quiet=not first)
        first = False
        last = (ctl, inf)
        if ctl is not None and inf is not None:
            if inf.get('enabled') and not inf.get('offscreen'):
                return ctl, inf
        if time.time() >= deadline:
            return last
        time.sleep(0.12)



def wait_change(t, ctl, before, fast, timeout=0.7):
    """Poll until the UI settles: return as soon as something changed, waiting at most
    timeout seconds. Faster than a fixed sleep (most actions react within 100ms) and
    steadier than one."""
    grab = (lambda: fingerprint(ctl, limit=250, include_self=True)) if fast \
        else (lambda: fingerprint(t))
    deadline = time.time() + timeout
    while True:
        after = grab()
        if after != before or time.time() >= deadline:
            return after
        time.sleep(0.05)


def target_window(spec):
    """Window only; callers that need a control go through target().
    An empty spec means the caller passed no argument -- never match it against
    every window."""
    if not spec:
        print('NEED_SPEC  hwnd:<id> / <title> / <substring>')
        return None
    t = find_target(spec)
    if t is None:
        print(f'NOT_FOUND {spec}')
    return t


def target(spec, name, exact=False, aid=None, wait_ms=None):
    """Window -> control in one place, so both failure messages exist once.
    wait_ms=None means look once."""
    t = target_window(spec)
    if t is None:
        return None, 2
    if wait_ms is None:
        ctl, inf = locate(t, name, exact, aid)
    else:
        ctl, inf = wait_locate(t, name, exact, aid, wait_ms)
    if ctl is None:
        print(f'NO_CONTROL name={name!r} aid={aid!r}')
        return None, 3
    return (t, ctl, inf), 0


# Patterns to try in order; --force skips them and clicks instead.
ACTIONS = (
    ('invoke', 'GetInvokePattern', 'Invoke'),
    ('select', 'GetSelectionItemPattern', 'Select'),
    ('toggle', 'GetTogglePattern', 'Toggle'),
)


def fire_action(ctl, force):
    """Try each pattern, fall back to a plain click. One table, one try."""
    for label, getter, verb in () if force else ACTIONS:
        try:
            p = getattr(ctl, getter)()
            if p is not None:
                getattr(p, verb)()
                return label
        except Exception as e:
            print(f'{label} failed:', type(e).__name__, str(e)[:80])
    try:
        ctl.Click(simulateMove=False)
        return 'click'
    except Exception as e:
        print('click failed:', type(e).__name__, str(e)[:80])
    return None


def cmd_act(spec, name, exact, force, aid=None, wait_ms=0, fast=False):
    hit, rc = target(spec, name, exact, aid, wait_ms)
    if rc:
        return rc
    t, ctl, inf = hit
    print('target:', json.dumps({k: inf[k] for k in ('type', 'name', 'aid', 'pat', 'rect')},
                                ensure_ascii=False))
    before = fingerprint(ctl, limit=250, include_self=True) if fast else fingerprint(t)
    done = fire_action(ctl, force)
    if done is None:
        print('ACTION_FAILED')
        return 4
    after = wait_change(t, ctl, before, fast)
    changed, added, removed = [], [], []
    for k in before:
        if k in after and after[k] != before[k]:
            changed.append(k)
        elif k not in after:
            removed.append(k)
    added = [k for k in after if k not in before]
    print(f'ACTION={done}')
    print(f'DIFF changed={len(changed)} added={len(added)} removed={len(removed)}')
    for k in changed[:10]:
        print(f'  ~ {k}  {before[k]!r} -> {after[k]!r}')
    for k in added[:10]:
        print(f'  + {k}')
    for k in removed[:10]:
        print(f'  - {k}')
    if not changed and not added and not removed:
        print('NO_CHANGE  # the action was sent, but no observable state change — that is not a failure, it is a lack of evidence')
    return 0


def cmd_set(spec, name, text, exact, aid=None, wait_ms=0):
    hit, rc = target(spec, name, exact, aid, wait_ms)
    if rc:
        return rc
    t, ctl, inf = hit
    try:
        p = ctl.GetValuePattern()
        if p is None:
            print('NOT_A_VALUE_CONTROL')
            return 4
        old = p.Value
        p.SetValue(text)
        deadline = time.time() + 0.5
        while True:
            now = ctl.GetValuePattern().Value
            if now == text or time.time() >= deadline:
                break
            time.sleep(0.05)
        print(f'SET ok={now == text} old={old!r} now={now!r}')
        return 0 if now == text else 5
    except Exception as e:
        print('SET_FAILED', type(e).__name__, str(e)[:120])
        return 4


def cmd_probe(spec, name, aid=None):
    hit, rc = target(spec, name, aid=aid)
    if rc:
        return rc
    t, ctl, inf = hit
    print(json.dumps(inf, ensure_ascii=False, indent=1))
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd')
    ap.add_argument('args', nargs='*')
    ap.add_argument('--all', action='store_true', help='include uninformative Pane/Group controls')
    ap.add_argument('--interactive', action='store_true', help='only controls that expose an action')
    ap.add_argument('--limit', type=int, default=600)
    ap.add_argument('--read-text', action='store_true',
                    help='allow document / input-box body text to be read out (a length is reported by default)')
    ap.add_argument('--exact', action='store_true')
    ap.add_argument('--force', action='store_true', help='skip invoke/select/toggle and click directly (physical click)')
    ap.add_argument('--aid', default=None,
                    help='locate precisely by AutomationId (recommended: several same-named controls no longer resolve to the first one)')
    ap.add_argument('--wait', type=int, default=0,
                    help='wait for the control to appear and become usable, up to N ms (default 0, no waiting)')
    ap.add_argument('--fast', action='store_true',
                    help='diff only the target subtree; an order of magnitude faster (changes outside it are invisible)')
    a = ap.parse_args()

    global READ_TEXT
    READ_TEXT = a.read_text

    spec, name, text = (list(a.args) + ['', '', ''])[:3]
    handlers = {
        'wins': lambda: cmd_wins(),
        'tree': lambda: cmd_tree(spec, a.interactive, a.all, a.limit),
        'snap': lambda: cmd_snap(spec),
        'act': lambda: cmd_act(spec, name, a.exact, a.force, a.aid, a.wait, a.fast),
        'set': lambda: cmd_set(spec, name, text, a.exact, a.aid, a.wait),
        'probe': lambda: cmd_probe(spec, name, a.aid),
    }
    if a.cmd not in handlers:
        print('unknown cmd', a.cmd)
        return 1
    return handlers[a.cmd]()


if __name__ == '__main__':
    sys.exit(main() or 0)
