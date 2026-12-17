"""Account for each inventoried file exactly once. No cleanup permissions originate here."""
import re

from .maintenance import SUPPORTED

PURPOSES = {
    '.': 'root', '.sandbox': 'sandbox', '.sandbox-bin': 'runners', '.sandbox-secrets': 'secrets',
    '.tmp': 'staging', 'ambient-suggestions': 'suggestions', 'archived_sessions': 'archives',
    'attachments': 'attachments', 'backups': 'backups', 'browser': 'browser', 'cache': 'cache',
    'code-review-plugin': 'review', 'computer-use': 'computer', 'computer-use-turn-ended': 'markers',
    'dictation-history': 'dictation', 'generated_images': 'images', 'mcp': 'mcp',
    'mcp-oauth-locks': 'locks', 'memories': 'memories', 'node_repl': 'node', 'pets': 'pets',
    'plans': 'plans', 'plugins': 'plugins', 'process_manager': 'process', 'project-metadata-locks': 'locks',
    'rollout-migrations': 'migrations', 'rules': 'rules', 'sessions': 'sessions', 'skills': 'skills',
    'sqlite': 'database', 'state': 'state', 'thread-writer-locks': 'locks', 'tmp': 'temporary',
    'tools': 'tools', 'vendor_imports': 'imports', 'visualizations': 'outputs', 'desktop-app': 'desktop'
}
PRIVATE = {'secrets', 'browser', 'review', 'computer', 'dictation', 'mcp', 'locks', 'memories',
           'pets', 'process', 'migrations', 'rules', 'skills', 'state', 'imports'}
ROOT_FILES = {'auth.json', 'config.toml', 'AGENTS.md', 'installation_id', 'cap_sid',
              '.codex-global-state.json', '.codex-global-state.json.bak', 'models_cache.json',
              '.personality_migration', '.sandbox_migration', 'chrome-native-hosts.json',
              'chrome-native-hosts-v2.json', 'external_agent_session_imports.json',
              'session_index.jsonl', 'transcription-history.jsonl'}


def retained_reason(name, purpose):
    if name.endswith(('.lock', '.guard')): return 'lock'
    if re.sub(r'-(wal|shm|journal)$', '', name) in SUPPORTED: return 'database'
    if purpose in ('sessions', 'archives') and name.endswith(('.jsonl', '.jsonl.zst')): return 'sessions'
    if purpose in PRIVATE or name in ROOT_FILES or name == 'attachments/pasted-text-attachments.json': return 'private'
    if name.startswith(('tools/windows-uia/flaui-mcp-', 'tools/windows-uia/uiautomation-mcp-')) and name.count('/') >= 3:
        return 'installed'
    if name.startswith('plugins/cache/'): return 'installed'
    if name.startswith('.sandbox/') and name.endswith('.json'): return 'private'
    if name == '.tmp/app-server-remote-plugin-sync-v1' or name == '.tmp/plugins.sha': return 'private'
    return 'unknown'


def summarize(manifest, issues, directories, entries, members):
    rows = {d['name']: dict(d) for d in directories}
    root = {'name': '.', 'files': 0, 'bytes': 0, 'issues': 0}
    rows['.'] = root
    for name, row in rows.items():
        row.update(purpose=PURPOSES.get(name, 'unknown'), reasons={}, unknown=[],
                   recommended=0, manual=0, protected=0, unknown_bytes=0)
    classified = {}
    for entry in entries:
        code = 'recommended' if entry['recommended'] else 'manual' if entry['allowed'] else 'protected'
        for path in members[entry['id']]:
            classified[path] = code, entry['reason']
    for path, info in manifest.items():
        row = rows[path.split('/', 1)[0]] if '/' in path else root
        if row is root:
            row['bytes'] += info[0]
            row['files'] += 1
        if path in classified:
            code, reason = classified[path]
        else:
            reason = 'unsafe' if path in issues else retained_reason(path, row['purpose'])
            code = 'unknown_bytes' if reason == 'unknown' else 'protected'
        row[code] += info[0]
        if code == 'protected':
            row['reasons'][reason] = row['reasons'].get(reason, 0) + info[0]
        elif code == 'unknown_bytes':
            row['unknown'].append({'path': path, 'bytes': info[0]})
    root['issues'] = sum('/' not in p and p not in rows for p in issues)
    for row in rows.values():
        row['unknown'].sort(key=lambda f: (-f['bytes'], f['path']))
    return list(rows.values())
