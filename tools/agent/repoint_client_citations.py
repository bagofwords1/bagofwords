"""Keep file:line citations valid after editing a cited file.

app/ai/code_execution/client_profiles.py cites positions such as `mysql_client.py:214`, and
tests check them. After an edit that adds or removes lines above a cited position, this
maps every cited line of every changed file from the base revision to the working tree
(by diffing the two versions) and rewrites the citation. A cited line that was itself
removed or changed is reported and left alone.
Usage (from the repo root): python tools/agent/repoint_client_citations.py [base_ref=origin/main] [--check]"""
import sys, re, subprocess, pathlib, difflib
wt = pathlib.Path(__file__).resolve().parents[2]; base = next((a for a in sys.argv[1:] if not a.startswith('--')), 'origin/main'); check = '--check' in sys.argv
be = wt / 'backend'
CITING = [be / 'app/ai/code_execution/client_profiles.py']
def git(*a): return subprocess.run(['git', '-C', str(wt), *a], capture_output=True, text=True).stdout
changed = {pathlib.Path(p).name: p for p in git('diff', '--name-only', base, '--', 'backend/app').split() if p.endswith('.py')}
maps = {}
def line_map(relpath):
    old = git('show', f'{base}:{relpath}').split('\n'); new = (wt / relpath).read_text().split('\n')
    m = {}
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == 'equal':
            for k in range(i2 - i1): m[i1 + k + 1] = j1 + k + 1
    return m
moved = lost = 0
for citing in CITING:
    # Always start from the base revision's citations, so running this twice is harmless.
    rel = str(citing.relative_to(wt))
    text = git('show', f'{base}:{rel}')
    mask = lambda t: re.sub(r'\b([\w]+\.py):\d+\b', r'\1:N', t)
    if mask(text) != mask(citing.read_text()):
        print(f'NOTE  {rel} differs from {base} beyond its citations; apply those edits again after this run')
    def fix(mo):
        global moved, lost
        name, n = mo.group(1), int(mo.group(2))
        if name not in changed: return mo.group(0)
        if name not in maps: maps[name] = line_map(changed[name])
        new = maps[name].get(n)
        if new is None: lost += 1; print(f'LOST  {name}:{n} (the cited line itself changed)'); return mo.group(0)
        if new != n: moved += 1; return f'{name}:{new}'
        return mo.group(0)
    out = re.sub(r'\b([\w]+\.py):(\d+)\b', fix, text)
    if out != citing.read_text() and not check: citing.write_text(out)
print(f'changed cited files: {sorted(n for n in changed if n in maps)}; citations moved: {moved}; lost: {lost}')
sys.exit(1 if lost else 0)
