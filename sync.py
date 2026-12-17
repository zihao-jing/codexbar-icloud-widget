import os, sys, json, hashlib, traceback, datetime as dt, math, time, subprocess as sp, concurrent.futures as cf, tempfile
from pathlib import Path
os.umask(0o077)
home = Path.home()
base = Path(__file__).resolve().parent
cloud = home / 'Library/Mobile Documents'
drive = cloud / 'com~apple~CloudDocs'
docs = cloud / 'iCloud~dk~simonbs~Scriptable/Documents'
names = ['Codex', 'Claude', 'AGY Gemini', 'AGY 3P', 'ZenMux', 'Ali Plan', 'Volc Plan']
groups = {'codex': [0], 'claude': [1], 'antigravity': [2, 3], 'zenmux': [4], 'alibabatokenplan': [5], 'doubao': [6]}

def atomic(p, body, compare=True):
    if compare and p.exists():
        try:
            if p.read_text() == body:
                return
        except OSError:
            pass
    with tempfile.NamedTemporaryFile(mode='w', dir=p.parent, delete=False, encoding='utf-8') as f:
        f.write(body)
    try:
        os.replace(f.name, p)
    finally:
        Path(f.name).unlink(missing_ok=True)

def sync_file(p, body, synced):
    key = str(p)
    digest = hashlib.sha256(body.encode('utf-8')).hexdigest()
    if p.exists() and synced.get(key) == digest:
        return
    atomic(p, body, compare=True)
    synced[key] = digest

def head(p, size=280):
    with p.open('rb') as f:
        return f.read(size).decode('utf-8', 'ignore')

def log_err(context, exc):
    ts = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime())
    print(f'[{ts}] {context}: {exc!r}', file=sys.stderr)
    traceback.print_exception(type(exc), exc, exc.__traceback__, file=sys.stderr)

def stamp(t):
    if not t:
        return None
    return int(dt.datetime.fromisoformat(t.replace('Z', '+00:00')).timestamp())

def claude_reset(window, updated):
    import re
    from zoneinfo import ZoneInfo
    text = (window.get('resetDescription') or '').split('·')[0].strip()
    match = re.fullmatch(
        r'Resets?\s+(?:([a-z]+)\s+(\d{1,2})(?:\s+at|,)?\s+)?'
        r'(\d{1,2})(?::([0-5]\d))?\s*(am|pm)?\s*\(([^)]+)\)', text, re.I)
    if not match:
        return None
    month, day, hour, minute, period, zone = match.groups()
    try:
        now = dt.datetime.fromtimestamp(updated, ZoneInfo(zone))
        hour = int(hour)
        if period:
            if not 1 <= hour <= 12:
                return None
            hour = hour % 12 + (12 if period.lower() == 'pm' else 0)
        target = now.replace(hour=hour, minute=int(minute or 0), second=0, microsecond=0)
        if month:
            m = 'jan feb mar apr may jun jul aug sep oct nov dec'.split().index(month[:3].lower()) + 1
            year = now.year + (m < now.month)
            target = target.replace(year=year, month=m, day=int(day))
        elif target < now:
            target += dt.timedelta(days=1)
        delta = target.timestamp() - updated
        if 0 <= delta <= window['windowMinutes'] * 60 + 300:
            return int(target.timestamp())
    except (ValueError, KeyError, TypeError):
        pass
    return None


def collect(p):
    try:
        cmd = [os.getenv('CODEXBAR_BIN', 'codexbar'), 'usage', '--provider', p, '--json']
        if p == 'claude':
            cmd += ['--source', 'cli']
        r = sp.run(cmd, stdout=sp.PIPE, stderr=sp.DEVNULL, stdin=sp.DEVNULL, timeout=52, start_new_session=True)
        if r.returncode:
            return {}
        x = json.loads(r.stdout)[0]
        if x['provider'] != p or x.get('error'):
            return {}
        u = x['usage']
        updated = stamp(u.get('updatedAt')) or int(time.time())
        rows = {}

        def take(idx, w):
            if not w:
                return
            dur = w.get('windowMinutes')
            v = w.get('usedPercent')
            if not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
                return
            key = {300: 'h', 10080: 'w', 43200: 'm', 44640: 'm', 40320: 'm', 41760: 'm'}.get(dur)
            if not key:
                return
            reset = stamp(w.get('resetsAt'))
            if not reset and p == 'claude':
                reset = claude_reset(w, updated)
            rows.setdefault(idx, {'at': updated, 'stale': False})[key] = [round(v, 6), reset]
            if key == 'm':
                rows[idx]['monthMinutes'] = dur
        if p in ('antigravity', 'doubao'):
            for extra in u.get('extraRateWindows') or []:
                key = extra.get('id', '')
                for (prefix, i) in [('antigravity-quota-summary-gemini-', 2), ('antigravity-quota-summary-3p-', 3), ('doubao-agent-', 6)]:
                    if key.startswith(prefix) and i in groups[p]:
                        take(i, extra.get('window'))
        else:
            for k in ('primary', 'secondary', 'tertiary'):
                take(groups[p][0], u.get(k))
        return rows
    except Exception:
        return {}

def main():
    now = int(time.time())
    cache = base / 'data.json'
    data = json.loads(cache.read_text()) if cache.exists() else {'at': 0, 'rows': [{} for _ in names]}
    if not 0 <= now - data['at'] < 285:
        for row in data['rows']:
            row['stale'] = True
        with cf.ThreadPoolExecutor(3) as pool:
            for result in pool.map(collect, groups):
                for (i, row) in result.items():
                    data['rows'][i] = row
        data['at'] = now
    body = json.dumps(data, separators=(',', ':'), allow_nan=False)
    atomic(cache, body)
    state = {'checked': int(time.time()), 'fetched': data['at'], 'fresh': [names[i] for (i, r) in enumerate(data['rows']) if not r.get('stale', True)], 'widget': 'pending', 'drive': 'pending'}
    script = (base / 'AI Usage.js').read_text()

    def when(t):
        return time.strftime('%m/%d %H:%M', time.localtime(t))
    lines = ['AI USAGE    ' + when(data['at']), '已用比例  ·  后方为重置时间', '']
    for (name, r) in zip(names, data['rows']):
        lines.append(name + ('  ·  旧数据' if r.get('stale') else ''))
        for (k, label) in [('h', '5 小时'), ('w', '7 天'), ('m', '月额度')]:
            if k in r:
                (v, t) = r[k]
                pct = '<0.1' if 0 < v < 0.1 else '>99.9' if 99.9 < v < 100 else f'{v:g}' if v == int(v) else f'{v:.1f}'
                lines.append(f'{label}   {pct}%' + ('    ' + when(t) if t else ''))
        lines.append('上次读取 ' + when(r['at']) if r.get('stale') and r.get('at') else '')
        lines.append('')
    synced_path = base / 'synced.json'
    try:
        synced = json.loads(synced_path.read_text()) if synced_path.exists() else {}
        if not isinstance(synced, dict):
            synced = {}
    except (OSError, ValueError):
        synced = {}
    synced_before = dict(synced)

    if drive.is_dir():
        out = drive / 'AI Usage'
        drive_err = None
        try:
            out.mkdir(exist_ok=True)
        except OSError as e:
            drive_err = type(e).__name__
            log_err(f'drive mkdir {out}', e)
        if drive_err is None:
            package = dict(always_run_in_app=False, icon=dict(color='teal', glyph='chart-bar'), name='AI Usage', script=script, share_sheet_inputs=[])
            drive_files = [
                (out / 'ai-usage-v1.json', body),
                (out / '用量.txt', '\n'.join(lines)),
                (out / 'AI Usage.js', script),
                (out / 'AI Usage.scriptable', json.dumps(package, ensure_ascii=False)),
            ]
            for path, content in drive_files:
                try:
                    sync_file(path, content, synced)
                except OSError as e:
                    drive_err = drive_err or type(e).__name__
                    log_err(f'drive write {path}', e)
        state['drive'] = 'ok' if drive_err is None else drive_err

    folder = docs.parent
    if folder.is_dir():
        widget_err = None
        try:
            docs.mkdir(exist_ok=True)
        except OSError as e:
            widget_err = type(e).__name__
            log_err(f'widget mkdir {docs}', e)
        if widget_err is None:
            try:
                sync_file(docs / 'ai-usage-v1.json', body, synced)
            except OSError as e:
                widget_err = type(e).__name__
                log_err(f'widget write {docs / "ai-usage-v1.json"}', e)
            target = docs / 'AI Usage.js'
            try:
                # A recorded digest means this file is ours; only read an unknown file's header.
                if str(target) in synced or not target.exists() or 'AIUsageWidget-v1' in head(target):
                    sync_file(target, script, synced)
                else:
                    widget_err = widget_err or 'name conflict'
            except OSError as e:
                widget_err = widget_err or type(e).__name__
                log_err(f'widget write {target}', e)
        state['widget'] = 'ok' if widget_err is None else widget_err

    if synced != synced_before:
        try:
            atomic(synced_path, json.dumps(synced, indent=2, ensure_ascii=False))
        except OSError as e:
            log_err(f'write {synced_path}', e)
    atomic(base / 'status.json', json.dumps(state))
if __name__ == '__main__':
    main()
