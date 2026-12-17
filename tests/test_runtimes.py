import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cleaner.files import FileCleanup
from cleaner.runtimes import EXECUTABLES, audit_runtimes, config_references, fingerprint
from cleaner.desktop import desktop_sources, resolve_desktop


class RuntimeCleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        user = patch('cleaner.runtimes.Path.home', return_value=self.root)
        user.start(); self.addCleanup(user.stop)
        self.home = self.root / '.codex'; self.home.mkdir()
        self.local = self.root / 'Local'
        self.runtime = self.local / 'OpenAI/Codex'
        self.install = self.root / 'Installed'
        self.resources = self.install / 'app/resources'
        environment = patch.dict(os.environ, {'LOCALAPPDATA': str(self.local), 'APPDATA': str(self.root / 'Roaming')})
        environment.start(); self.addCleanup(environment.stop)
        self.inventory = {'complete': True, 'processes': [], 'paths': [], 'references': [],
                          'packages': [{'InstallLocation': str(self.install)}]}
        inventory = patch('cleaner.runtimes.system_inventory', side_effect=lambda: self.inventory)
        inventory.start(); self.addCleanup(inventory.stop)
        configuration = patch('cleaner.runtimes.config_references', return_value=([], True))
        configuration.start(); self.addCleanup(configuration.stop)
        for name in (*EXECUTABLES[:4], 'rg.exe'): self.file(self.resources / name, 'new-' + name)
        core_key = fingerprint(self.resources, list(EXECUTABLES[:4]))
        for name in EXECUTABLES[:4]: self.file(self.runtime / 'bin' / core_key / name, 'new-' + name)
        rg_key = fingerprint(self.resources, ['rg.exe'])
        self.file(self.runtime / 'bin' / rg_key / 'rg.exe', 'new-rg.exe')
        bundle = self.resources / 'cua_node'
        for name in ('manifest.json', 'bin/node.exe', 'bin/node_repl.exe'): self.file(bundle / name, 'new-' + name)
        key = fingerprint(bundle, ['manifest.json', 'bin/node.exe', 'bin/node_repl.exe'])
        for name in ('manifest.json', 'bin/node.exe', 'bin/node_repl.exe'):
            self.file(self.runtime / 'runtimes/cua_node' / key / name, 'new-' + name)
        self.file(self.runtime / 'runtimes/cua_node' / key / 'bin/node_modules/fixture/index.js', 'module')
        self.current_codex = self.runtime / 'bin' / core_key / 'codex.exe'
        self.store = SimpleNamespace(home=self.home, current=set(), cli={'path':str(self.current_codex)},
                                     operation=threading.Lock(), worker=None)
        self.service = FileCleanup(self.store)

    def file(self, path, content='old fixture', old=True):
        path.parent.mkdir(parents=True, exist_ok=True); path.write_text(content, encoding='utf-8')
        if old:
            stamp = time.time() - 100 * 86400; os.utime(path, (stamp, stamp))
        return path

    def old(self, name='codex.exe'):
        return self.file(self.runtime / 'bin' / name)

    def test_home_programs_need_older_version_and_verified_successors(self):
        sandbox = self.file(self.home / '.sandbox-bin/codex.exe')
        plugin = self.home / 'plugins/.plugin-appserver'
        for name in EXECUTABLES[:4]: self.file(plugin / name)
        names = ['.sandbox-bin/codex.exe', 'plugins/.plugin-appserver']
        def entries():
            return {e['id']:e for e in self.service.inspect()['entries'] if e['id'] in names}
        with patch('cleaner.runtimes.windows_version',return_value=None):
            self.assertEqual([e['reason'] for e in entries().values()],['runtime_no_version']*2)
        with patch('cleaner.runtimes.windows_version',side_effect=lambda p: (1,) if self.home in p.parents else (2,)):
            self.assertTrue(all(e['allowed'] and not e['recommended'] for e in entries().values()))
            plan = self.service.plan(names)
            self.inventory['references'] = [{'source':'startup','value':str(plugin/'codex.exe')}]
            self.assertTrue(self.execute(plan)['error'])
            self.assertTrue(sandbox.exists())
            self.inventory['references'] = []
            self.file(plugin / 'extra.txt')
            self.assertEqual(entries()[names[1]]['reason'],'runtime_unverified')
            sandbox.write_bytes(self.current_codex.read_bytes())
            self.assertEqual(entries()[names[0]]['reason'],'runtime_current')

    def entry(self, path):
        return next(entry for entry in self.service.inspect()['entries'] if entry['path'] == str(path))

    def execute(self, plan):
        self.service.start(plan['token'])
        deadline = time.monotonic() + 5
        while self.service.progress['running'] and time.monotonic() < deadline: time.sleep(.01)
        self.assertFalse(self.service.progress['running']); self.assertFalse(self.store.operation.locked())
        return self.service.progress

    def test_unused_legacy_and_versioned_files_are_manual_and_current_versions_protected(self):
        wanted = []
        for name in EXECUTABLES:
            if name == 'codex-code-mode-host.exe': continue
            wanted.append(self.old(name))
            wanted.append(self.file(self.local / 'Packages/OpenAI.Codex_fixture/LocalCache/Local/OpenAI/Codex/bin' / name))
        for key, name in (('0123456789abcdef', 'node.exe'), ('abcdef0123456789', 'node_repl.exe')):
            wanted.append(self.file(self.runtime / 'bin' / key / name).parent)
        report = self.service.inspect()
        manual = [entry for entry in report['entries'] if entry['allowed']]
        self.assertEqual({entry['path'] for entry in manual}, {str(path) for path in wanted})
        self.assertTrue(all(not entry['recommended'] and entry['reason'] == 'runtime_unused' for entry in manual))
        self.assertTrue(all('verified replacement' in entry['checks'] for entry in manual))
        retained = [entry for entry in report['entries'] if not entry['allowed']]
        self.assertEqual(len(retained), 3)
        self.assertTrue(all(entry['reason'] == 'runtime_current' for entry in retained))

    def test_process_arguments_startup_tasks_services_and_shortcuts_protect_old_files(self):
        path = self.old()
        for source in ('startup registry', 'scheduled task', 'service', 'shortcut', 'App Paths', 'configuration'):
            self.inventory['references'] = [{'source':source, 'value':f'"{path}" --argument'}]
            entry = self.entry(path)
            self.assertEqual(entry['reason'], 'runtime_referenced', source)
            self.assertIn(source, entry['checks'])
        self.inventory['references'] = []
        self.inventory['processes'] = [{'Name':'codex.exe', 'ExecutablePath':str(path), 'CommandLine':''}]
        self.assertEqual(self.entry(path)['reason'], 'runtime_referenced')
        self.inventory['processes'] = [{'Name':'python.exe', 'ExecutablePath':'python.exe', 'CommandLine':f'wrapper --binary "{path}"'}]
        self.assertEqual(self.entry(path)['reason'], 'runtime_referenced')

    def test_path_and_cleaner_cli_explicitly_protect_old_versions(self):
        path = self.old()
        self.inventory['paths'] = [str(path.parent)]
        self.assertEqual(self.entry(path)['reason'], 'runtime_referenced')
        self.inventory['paths'] = []
        self.store.cli['path'] = str(path)
        self.assertEqual(self.entry(path)['reason'], 'runtime_referenced')
        self.store.cli['path'] = str(self.current_codex)
        self.assertTrue(self.entry(path)['allowed'])

    def test_reference_to_flat_legacy_binary_also_protects_its_helpers(self):
        path = self.old()
        helper = self.old('codex-command-runner.exe')
        self.inventory['references'] = [{'source':'shortcut', 'value':str(path)}]
        self.assertEqual(self.entry(helper)['reason'], 'runtime_referenced')
        self.inventory['references'] = [{'source':'App Paths', 'value':str(self.root) + ';' + str(path.parent)}]
        self.assertEqual(self.entry(helper)['reason'], 'runtime_referenced')

    def test_expanded_environment_json_escaping_and_directory_configuration(self):
        path = self.old()
        values = [str(path).upper().replace('\\', '/'),
                  r'%LOCALAPPDATA%\OpenAI\Codex\bin\codex.exe',
                  r'$env:LOCALAPPDATA\OpenAI\Codex\bin\codex.exe',
                  json.dumps(str(path))]
        for value in values:
            self.inventory['references'] = [{'source':'configuration', 'value':value}]
            self.assertEqual(self.entry(path)['reason'], 'runtime_referenced', value)
        self.file(self.home / 'config.toml', 'path = ' + json.dumps(str(path.parent)))
        with patch('cleaner.runtimes.Path.home', return_value=self.root):
            references, complete = config_references(self.home)
        self.assertTrue(complete)
        self.inventory['references'] = references
        self.assertEqual(self.entry(path)['reason'], 'runtime_referenced')

    def test_incomplete_checks_and_unknown_process_path_fail_closed(self):
        path = self.old()
        self.inventory['complete'] = False
        self.assertEqual(self.entry(path)['reason'], 'runtime_unknown')
        self.inventory['complete'] = True
        self.inventory['processes'] = [{'Name':'codex.exe', 'ExecutablePath':None}]
        self.assertEqual(self.entry(path)['reason'], 'runtime_unknown')
        with self.assertRaises(ValueError): self.service.plan([self.entry(path)['id']])

    def test_missing_or_changed_successor_protects_legacy_executable(self):
        path = self.old()
        helper = self.old('codex-command-runner.exe')
        self.current_codex.write_text('corrupt successor', encoding='utf-8')
        self.assertEqual(self.entry(path)['reason'], 'runtime_unverified')
        self.assertEqual(self.entry(helper)['reason'], 'runtime_unverified')
        self.current_codex.unlink()
        self.assertEqual(self.entry(path)['reason'], 'runtime_unverified')

    def test_unknown_files_in_versioned_directory_and_private_files_are_retained(self):
        directory = self.runtime / 'bin/0123456789abcdef'
        self.file(directory / 'node.exe')
        private = self.file(directory / 'keep-my-data.txt')
        self.assertEqual(self.entry(directory)['reason'], 'runtime_unverified')
        other = self.file(self.runtime / 'bin/keep-private.txt')
        self.assertNotIn(str(other), {entry['path'] for entry in self.service.inspect()['entries']})
        self.assertTrue(private.exists())

    def test_new_reference_after_plan_stops_before_any_deletion(self):
        path = self.old()
        plan = self.service.plan([self.entry(path)['id']])
        self.inventory['references'] = [{'source':'shortcut', 'value':str(path)}]
        result = self.execute(plan)
        self.assertTrue(result['error']); self.assertEqual(result['results'], []); self.assertTrue(path.exists())

    def test_replacement_removed_after_plan_stops_deletion(self):
        path = self.old()
        plan = self.service.plan([self.entry(path)['id']])
        self.current_codex.unlink()
        result = self.execute(plan)
        self.assertTrue(result['error']); self.assertTrue(path.exists())

    def test_manual_deletion_only_removes_selected_old_program(self):
        path = self.old()
        other = self.old('node.exe')
        result = self.execute(self.service.plan([self.entry(path)['id']]))
        self.assertFalse(result['error'], result)
        self.assertEqual(result['results'][0]['status'], 'success')
        self.assertFalse(path.exists()); self.assertTrue(other.exists()); self.assertTrue(self.current_codex.exists())

    def test_recent_old_copy_and_hardlinks_are_retained(self):
        path = self.old()
        os.utime(path, None)
        self.assertEqual(self.entry(path)['reason'], 'recent')
        self.file(path)
        alias = self.root / 'alias'; os.link(path, alias)
        self.assertEqual(self.entry(path)['reason'], 'unsafe')

    def test_stream_runs_system_audit_only_once_after_inventory_is_complete(self):
        path = self.old()
        with patch('cleaner.runtimes.system_inventory', return_value=self.inventory) as audit:
            updates = list(self.service.iter_inspect())
        self.assertEqual(audit.call_count, 1)
        self.assertFalse(updates[0]['complete']); self.assertTrue(updates[-1]['complete'])
        self.assertTrue(next(entry for entry in updates[-1]['entries'] if entry['path'] == str(path))['allowed'])

    def test_cache_and_log_plans_and_execution_skip_unselected_runtime_audits(self):
        self.old()
        log = self.file(self.local / 'Codex/Logs/2026/01/01/old.log')
        cache = self.file(self.root / 'Roaming/Codex/Cache/entry')
        with patch('cleaner.files.desktop_running', return_value=False):
            report = self.service.inspect()
            for path in (log.parent, cache.parent):
                entry = next(entry for entry in report['entries'] if entry['path'] == str(path))
                with patch('cleaner.runtimes.system_inventory', side_effect=AssertionError('Unselected runtimes must not be audited')):
                    result = self.execute(self.service.plan([entry['id']]))
                self.assertFalse(result['error'], result)
                self.assertTrue(all(item['status'] == 'success' for item in result['results']))
        self.assertTrue(self.current_codex.exists())

    def test_runtime_plan_audits_only_selected_runtime_targets(self):
        selected = self.old()
        other = self.old('node.exe')
        entry = self.entry(selected)
        with patch('cleaner.files.audit_runtimes', wraps=audit_runtimes) as audit:
            self.service.plan([entry['id']])
        targets = [target for source in audit.call_args.args[1].values() for target in source['targets']]
        self.assertEqual(targets, ['bin/codex.exe'])
        self.assertTrue(other.exists())


class PrimaryRuntimeCleanupTests(unittest.TestCase):
    file = RuntimeCleanupTests.file
    entry = RuntimeCleanupTests.entry
    execute = RuntimeCleanupTests.execute

    def setUp(self):
        RuntimeCleanupTests.setUp(self)
        self.cache = self.root / '.cache/codex-runtimes'
        self.primary = self.cache / 'codex-primary-runtime'
        self.file(self.primary / 'runtime.json', '{"bundleVersion":"26.1020.11618"}')
        self.file(self.primary / 'dependencies/node/bin/node.exe')
        self.previous = self.cache / 'codex-primary-runtime.previous-2ca63a05-ea39-431b-bd4a-9b8553649e27'
        self.file(self.previous / 'dependencies/python/python.exe')
        self.installation = self.cache / 'codex-runtime-install-e2iYB9'
        self.file(self.installation / 'payload/node/bin/node.exe')
        self.file(self.installation / 'node-runtime.tar.gz')
        (self.installation / 'payload/empty/nested').mkdir(parents=True)
        self.age(self.previous)
        self.age(self.installation)

    def age(self, path, days=100):
        stamp = time.time() - days * 86400
        for child in [*path.rglob('*'), path]: os.utime(child, (stamp, stamp))

    def test_cache_discovery_retains_current_and_only_lists_known_names(self):
        private = self.file(self.cache / 'keep-private/data.txt')
        self.file(self.cache / 'codex-runtime-install-invalid/data.txt')
        sources = desktop_sources(self.home)
        source = next(source for source in sources.values() if source.get('layout') == 'primary-cache')
        self.assertEqual(set(source['targets']), {self.primary.name, self.previous.name, self.installation.name})
        self.assertEqual(self.entry(self.primary)['reason'], 'runtime_current')
        for path in (self.previous, self.installation):
            entry = self.entry(path)
            self.assertTrue(entry['allowed'], entry)
            self.assertFalse(entry['recommended'])
            self.assertEqual(entry['reason'], 'runtime_residue')
            self.assertIn('current runtime installed', entry['checks'])
        self.assertTrue(private.exists())
        key = next(key for key, source in sources.items() if source.get('layout') == 'primary-cache')
        for target in ('../keep-private', 'keep-private', self.previous.name + '/../' + self.primary.name):
            with self.assertRaises(ValueError): resolve_desktop(self.home, f'desktop-app/{key}/{target}')

    def test_cache_references_and_incomplete_audits_block_cleanup(self):
        for source in ('configuration', 'process arguments', 'scheduled task'):
            self.inventory['references'] = [{'source': source, 'value': str(self.previous / 'dependencies/python/python.exe')}]
            self.assertEqual(self.entry(self.previous)['reason'], 'runtime_referenced')
        self.inventory['references'] = []
        self.inventory['paths'] = [str(self.installation / 'payload/node/bin')]
        self.assertEqual(self.entry(self.installation)['reason'], 'runtime_referenced')
        self.inventory['paths'] = []
        self.inventory['processes'] = [{'Name': 'python.exe', 'ExecutablePath': None}]
        self.assertEqual(self.entry(self.previous)['reason'], 'runtime_unknown')
        self.inventory['processes'] = []
        self.inventory['complete'] = False
        self.assertEqual(self.entry(self.installation)['reason'], 'runtime_unknown')

    def test_cache_directory_age_respects_selected_retention(self):
        # Archives/extracted files can be older than a newly created staging folder.
        os.utime(self.installation, None)
        self.assertEqual(self.entry(self.installation)['reason'], 'recent')
        self.age(self.installation, days=15)
        self.assertTrue(self.entry(self.installation)['allowed'])
        for days in (30, 90):
            entry = next(entry for entry in self.service.inspect(days)['entries'] if entry['path'] == str(self.installation))
            self.assertEqual(entry['reason'], 'recent')
        self.age(self.installation)
        os.utime(self.installation / 'payload', None)
        self.assertEqual(self.entry(self.installation)['reason'], 'recent')

    def test_cache_unknown_layout_and_missing_current_manifest_are_retained(self):
        private = self.file(self.previous / 'private.txt')
        self.age(self.previous)
        self.assertEqual(self.entry(self.previous)['reason'], 'runtime_unverified')
        private.unlink()
        (self.primary / 'runtime.json').unlink()
        self.assertEqual(self.entry(self.previous)['reason'], 'runtime_unverified')
        self.assertEqual(self.entry(self.installation)['reason'], 'runtime_unverified')

    def test_cache_rechecks_new_references_before_deletion(self):
        plan = self.service.plan([self.entry(self.installation)['id']])
        self.inventory['references'] = [{'source': 'process', 'value': str(self.installation / 'payload/node/bin/node.exe')}]
        result = self.execute(plan)
        self.assertTrue(result['error'])
        self.assertEqual(result['results'], [])
        self.assertTrue((self.installation / 'node-runtime.tar.gz').exists())

    def test_cache_deletion_only_removes_selected_residue_and_empty_directories(self):
        result = self.execute(self.service.plan([self.entry(self.installation)['id']]))
        self.assertFalse(result['error'], result)
        self.assertTrue(all(item['status'] == 'success' for item in result['results']))
        self.assertFalse(self.installation.exists())
        self.assertTrue((self.primary / 'runtime.json').exists())
        self.assertTrue((self.previous / 'dependencies/python/python.exe').exists())
        self.assertTrue(self.cache.exists())

    def test_cache_hardlinks_and_linked_roots_remain_protected(self):
        os.link(self.installation / 'node-runtime.tar.gz', self.root / 'archive-alias')
        self.assertEqual(self.entry(self.installation)['reason'], 'unsafe')
        with patch('cleaner.desktop.unlinked', return_value=False):
            self.assertFalse(desktop_sources(self.home))
