"""End-to-end example against Notepad — the whole loop, one target.

    python examples/notepad_demo.py                    # read-only walk
    python examples/notepad_demo.py --control "File"   # ... then act and diff

Five steps, in the order you should learn them:

    1. wins                find the window, get its hwnd
    2. tree                read the structure; every line ends with its actions
    3. pick a control      the ones with a non-empty {pattern} set can be acted on
    4. act                 by name, or by --aid once you know the AutomationId
    5. read the DIFF       changed / added / removed — the evidence

Nothing is touched before step 4, and step 4 only runs when you pass --control.
Notepad is left open on purpose; it is an empty buffer, closing it costs nothing.

Windows only. Run it with a Python that can import uiautomation, e.g. from the
repository root:

    python examples\\notepad_demo.py
"""
import argparse
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = os.path.join(os.path.dirname(HERE), 'uia_host.py')
TREE_LINE = re.compile(r"^\s+(\w+) '(.*)' \[[^\]]*\] \{(.*)\}$")


def run(*args):
    """Run one uia_host.py command and print its transcript."""
    print('\n$ uia_host.py ' + ' '.join(str(a) for a in args))
    p = subprocess.run([sys.executable, HOST] + [str(a) for a in args],
                       capture_output=True, text=True, errors='replace')
    out = (p.stdout or '').rstrip()
    print(out or '(no stdout)')
    print('# exit=%d' % p.returncode)
    return out, p.returncode


def find_notepad(timeout=6.0):
    """Poll `wins` until a Notepad window shows up; return its hwnd."""
    deadline = time.time() + timeout
    while True:
        out, _ = run('wins')
        for line in out.splitlines():
            if line.startswith('#'):
                continue
            parts = line.split()
            if len(parts) > 2 and parts[0].lstrip('-').isdigit() and 'Notepad' in line:
                return parts[0]
        if time.time() >= deadline:
            return None
        time.sleep(0.5)


def actable(tree_out):
    """(type, name, patterns) for every control that exposes at least one action."""
    rows = []
    for line in tree_out.splitlines():
        m = TREE_LINE.match(line)
        if m and m.group(3).strip() not in ('', '-'):
            rows.append((m.group(1), m.group(2), m.group(3)))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--control', default=None,
                    help='control name to act on; omit to stay read-only')
    ap.add_argument('--aid', default=None,
                    help='act by AutomationId instead of name (survives localisation)')
    ap.add_argument('--no-launch', action='store_true',
                    help='do not start Notepad; expect one already open')
    a = ap.parse_args()

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')   # console codepage may not cover titles
        except Exception:
            pass

    if not a.no_launch:
        print('# starting notepad.exe')
        subprocess.Popen(['notepad.exe'])

    # 1. wins
    hwnd = find_notepad()
    if hwnd is None:
        print('no Notepad window found — start it yourself and add --no-launch')
        return 2
    target = 'hwnd:' + hwnd
    print('# target = %s' % target)

    # 2. tree
    tree_out, rc = run('tree', target, '--interactive', '--limit', '120')
    if rc:
        print('tree failed; giving up rather than guessing')
        return rc

    # 3. what can be acted on
    rows = actable(tree_out)
    print('\n# %d actable controls:' % len(rows))
    for typ, name, pat in rows[:10]:
        print('#   %-10s %-30r {%s}' % (typ, name, pat))

    if not a.control:
        if rows:
            typ, name, pat = rows[0]
            print('\n# read-only run. To act on the first one:')
            print('#   python examples/notepad_demo.py --control %r' % name)
            print('# Notepad is left open; close it when you are done.')
        return 0

    # 4. act
    extra = ['--aid', a.aid] if a.aid else []
    act_out, rc = run('act', target, a.control, *extra)
    if rc:
        print('# act failed — nothing was changed that we know of; exit=%d' % rc)
        return rc

    # 5. read the DIFF
    changed = re.search(r'^DIFF changed=(\d+) added=(\d+) removed=(\d+)$', act_out, re.M)
    if 'NO_CHANGE' in act_out:
        print('\n# NO_CHANGE: the action was delivered and nothing observable moved.')
        print('# That is not proof of failure — the effect may be outside this window.')
    elif changed:
        total = sum(int(g) for g in changed.groups())
        print('\n# %d observable differences. Those lines are the evidence.' % total)

    print('# Notepad is left open; close it when you are done.')
    return 0


if __name__ == '__main__':
    sys.exit(main() or 0)
