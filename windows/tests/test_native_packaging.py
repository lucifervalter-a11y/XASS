"""Cross-platform installer/source contracts; no Windows build is implied."""
from __future__ import annotations
import importlib.util
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


package = load('native_package', ROOT / 'windows/stage_native_package.py')
host = load('native_host', ROOT / 'windows/native_host.py')


class PackagingTests(unittest.TestCase):
    def test_frozen_dispatch_is_allowlisted_and_does_not_accept_script_paths(self):
        self.assertEqual(set(host.ROLES), {'assistant', 'listener', 'agent-bridge', 'background-agent', 'desktop-music', 'native-updater'})
        self.assertEqual(host.ROLES['listener'], 'background_voice_bridge')
        self.assertEqual(host.ROLES['background-agent'], 'background_agent')
        for args in (['--role', 'unknown'], ['--role', 'assistant', 'arbitrary.py'], ['--health-check', 'extra']):
            with self.subTest(args=args), self.assertRaises(SystemExit), patch('sys.stderr'):
                host.main(args)

    def test_local_voice_and_health_environment_is_offline(self):
        with patch.dict(os.environ, {"HF_HUB_OFFLINE": "0", "HF_HUB_DISABLE_TELEMETRY": "0"}):
            host.local_model_environment()
            self.assertEqual(os.environ["HF_HUB_OFFLINE"], "1")
            self.assertEqual(os.environ["HF_HUB_DISABLE_TELEMETRY"], "1")

    def test_health_check_never_imports_application_roles(self):
        # certifi lazily resolves its CA resource using importlib on the first
        # call. Do this before spying on application-module imports.
        import certifi
        certifi.where()
        with patch.object(host.importlib, 'import_module') as imported, patch.object(host.importlib.util, 'find_spec', return_value=object()):
            result = host.health_check()
        self.assertTrue(result['ok'])
        self.assertTrue(result['tls_verified_context'])
        self.assertFalse(result['whisper_model_bundled'])
        self.assertEqual([call.args[0] for call in imported.call_args_list], list(host.HEALTH_IMPORTS))

    def test_payload_rejects_personal_configs_keys_and_symlinks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ('config.json', '.env', '.env.local', 'secret.key', 'backup.db', 'appearance.json', 'discord-presence.json', 'discord-presence.json.bak', 'config.json.bak', 'runtime.json', 'local-music.json'):
                path = root / name
                path.write_text('private')
                with self.subTest(name=name), self.assertRaises(ValueError):
                    package.safe_files(root)
                path.unlink()
            (root / 'safe.dll').write_bytes(b'safe')
            self.assertEqual(len(package.safe_files(root)), 1)
            try:
                (root / 'link.dll').symlink_to(root / 'safe.dll')
            except OSError:
                return
            with self.assertRaises(ValueError):
                package.safe_files(root)

    def test_certificate_policy_requires_exact_file_and_path(self):
        for location in ('_internal/codex-rejected-cas.pem', 'runtime/_internal/codex-rejected-cas.pem',
                         'other/certifi/cacert.pem', 'unrelated/codex-rejected-cas.pem'):
            with self.subTest(path=location), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                policy = root / location
                policy.parent.mkdir(parents=True)
                policy.write_bytes(b'X' * 906)
                with self.assertRaises(ValueError):
                    package.safe_files(root)

    def test_certifi_public_ca_is_allowed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cert = root / '_internal/certifi/cacert.pem'
            cert.parent.mkdir(parents=True)
            cert.write_text('public trust store')
            self.assertEqual(package.safe_files(root), [cert])
            (root / 'secret.pem').write_text('private')
            with self.assertRaises(ValueError):
                package.safe_files(root)

    def test_pe_header_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'program.exe'
            image = bytearray(256)
            image[:2] = b'MZ'
            struct.pack_into('<I', image, 0x3c, 128)
            image[128:132] = b'PE\0\0'
            struct.pack_into('<H', image, 132, 0x8664)
            path.write_bytes(image)
            package.require_x64_pe(path)
            struct.pack_into('<H', image, 132, 0x14c)
            path.write_bytes(image)
            with self.assertRaises(ValueError):
                package.require_x64_pe(path)

    def test_stage_copies_all_runtime_files_and_records_hashes(self):
        self.assert_staging_channel("native-test")

    def test_stable_stage_preserves_channel_in_all_identity_files(self):
        self.assert_staging_channel("native")

    def assert_staging_channel(self, distribution):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            native, companion, source, licenses = (root / name for name in ('native', 'companion', 'source', 'licenses'))
            for directory in (native, companion / '_internal', source / 'pc_client', licenses):
                directory.mkdir(parents=True)
            image = bytearray(256)
            image[:2] = b'MZ'
            struct.pack_into('<I', image, 0x3c, 128)
            image[128:132] = b'PE\0\0'
            struct.pack_into('<H', image, 132, 0x8664)
            (native / 'Xass.Native.exe').write_bytes(image)
            (native / 'Xass.Native.deps.json').write_text('{}')
            (native / 'Xass.Native.runtimeconfig.json').write_text('{}')
            (native / 'extra-required.dll').write_bytes(b'keep complete native folder')
            (companion / 'XASS.NativeHelper.exe').write_bytes(image)
            (companion / '_internal/python312.dll').write_bytes(b'python fixture')
            (companion / '_internal/build-info.json').write_text(json.dumps({'revision': 'a' * 40, 'distribution': distribution, 'version': '1.0.0'}))
            for name in ('module.py', 'requirements.txt', 'voice-requirements.txt', 'version.json'):
                (source / 'pc_client' / name).write_text('fixture')
            (licenses / 'python-LICENSE.txt').write_text('license fixture')
            (licenses / 'python-dependencies.json').write_text('[]')
            manifest = root / 'manifest.json'
            manifest.write_text(json.dumps({'pc_client_sources': ['module.py'],
                'required_native_files': ['Xass.Native.exe'],
                'required_companion_files': ['XASS.NativeHelper.exe', '_internal/python312.dll']}))
            destination = root / 'payload'
            with patch.object(package, 'ROOT', source), patch.object(package, 'MANIFEST', manifest):
                result = package.stage(native, companion, destination, 'a' * 40, licenses)
                with self.assertRaises(ValueError):
                    package.stage(native, companion, destination, 'a' * 40, licenses)
            indexed = {item['path']: item for item in result['files']}
            self.assertIn('extra-required.dll', indexed)
            self.assertIn('runtime/_internal/python312.dll', indexed)
            self.assertIn('pc_client/module.py', indexed)
            self.assertTrue(result['python_bundled'])
            self.assertFalse(result['whisper_model_bundled'])
            self.assertTrue((destination / 'payload-manifest.json').is_file())
            self.assertEqual(json.loads((destination / 'build-info.json').read_text())['revision'], 'a' * 40)
            marker = json.loads((destination / 'native-install.json').read_text())
            self.assertEqual(marker['revision'], 'a' * 40)
            self.assertEqual(marker['distribution'], distribution)
            for identity in ('build-info.json', 'pc_client/build-info.json', 'runtime/_internal/build-info.json'):
                self.assertEqual(json.loads((destination / identity).read_text())['distribution'], distribution)
            self.assertIn('native-install.json', indexed)
            self.assertEqual((destination / 'build-info.json').read_bytes(), (destination / 'pc_client/build-info.json').read_bytes())

    def test_source_allowlist_accepts_real_numeric_module_and_rejects_paths(self):
        real = json.loads(package.MANIFEST.read_text())["pc_client_sources"]
        package.validate_source_allowlist(real)
        self.assertIn("e2e_crypto.py", real)
        for values in ([], ["a.py", "a.py"], ["../key.py"], ["dir/file.py"], [".env"], ["a-b.py"], [1]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                package.validate_source_allowlist(values)

    def test_manifest_allowlists_source_and_complete_runtime(self):
        manifest = json.loads(package.MANIFEST.read_text())
        sources = manifest['pc_client_sources']
        self.assertEqual(len(sources), len(set(sources)))
        self.assertTrue(all(name.endswith('.py') and '/' not in name for name in sources))
        self.assertTrue({'secret_store.py', 'network_client.py', 'music_bridge.py', 'client_update.py', 'runtime_state.py'} <= set(sources))
        self.assertIn('_internal/python312.dll', manifest['required_companion_files'])
        self.assertTrue({'coreclr.dll', 'Microsoft.ui.xaml.dll', 'Xass.Native.pri'} <= set(manifest['required_native_files']))

    def test_branding_manifest_and_bridge_are_required_in_both_published_roles(self):
        manifest = json.loads(package.MANIFEST.read_text())
        self.assertTrue({'app.manifest', 'assets/xass.ico', 'assets/xass-icon.png', 'bridge.py',
                         'Microsoft.WindowsAppRuntime.dll'} <= set(manifest['required_native_files']))
        self.assertTrue({'_internal/assets/xass.ico', '_internal/assets/xass-icon.png'} <=
                        set(manifest['required_companion_files']))
        project = ET.parse(ROOT / 'windows/Xass.Native/Xass.Native.csproj').getroot()
        self.assertEqual(project.findtext('./PropertyGroup/ApplicationIcon'), r'..\..\pc_client\assets\xass.ico')
        self.assertEqual(project.findtext('./PropertyGroup/ApplicationManifest'), 'app.manifest')
        for option in ('WindowsAppSDKSelfContained', 'SelfContained'):
            self.assertEqual(project.findtext('./PropertyGroup/' + option), 'true')
        content = {entry.get('Link', entry.get('Include')): entry for entry in project.findall('./ItemGroup/Content')}
        for name in ('app.manifest', r'assets\xass.ico', r'assets\xass-icon.png', 'bridge.py'):
            self.assertEqual(content[name].get('CopyToPublishDirectory'), 'PreserveNewest')

    def test_each_required_native_dependency_rejects_an_incomplete_publish(self):
        required = json.loads(package.MANIFEST.read_text())['required_native_files']
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in required:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'fixture')
            package.require_files(root, required)
            for name in required:
                path = root / name
                path.unlink()
                with self.subTest(name=name), self.assertRaises(ValueError):
                    package.require_files(root, required)
                path.write_bytes(b'fixture')

    def test_installer_and_file_properties_follow_the_same_version(self):
        script = (ROOT / 'windows/build_installer.ps1').read_text(encoding="utf-8")
        for value in ('"-p:Version=$Version"', '"-p:FileVersion=$Version.0"', 'VersionInfo.FileVersion',
                      '"$Version.0"', '"/DXassVersion=$Version"', '"$Version+$Revision"',
                      'VersionInfo.ProductVersion', '-p:IncludeSourceRevisionInInformationalVersion=false'):
            self.assertIn(value, script)
        installer = (ROOT / 'windows/packaging/XASS-Native.iss').read_text(encoding="utf-8")
        self.assertIn('#error XassVersion', installer)
        self.assertNotIn('#define XassVersion', installer)
        self.assertIn('VersionInfoVersion={#XassVersion}.0', installer)

    def test_installer_is_separate_per_user_and_preserves_data(self):
        installer = (ROOT / 'windows/packaging/XASS-Native.iss').read_text()
        for contract in ('PrivilegesRequired=lowest', 'UsePreviousAppDir=yes', 'CloseApplications=yes',
                         'DefaultDirName={localappdata}\\Programs\\{#NativeDirectory}', 'recursesubdirs', 'skipifsilent',
                         '#define NativeDirectory "XASS-Native"', '#define NativeDirectory "XASS-Native-Test"',
                         'B4D7E8B9-9C58-4C36-A432-D114393006D8'):
            self.assertIn(contract, installer)
        deletes = installer.split('[InstallDelete]', 1)[1].split('[Icons]', 1)[0]
        self.assertNotIn('Name: "{localappdata}', deletes)
        self.assertNotIn('Name: "{app}\\*', deletes)
        self.assertNotIn('[UninstallDelete]', installer)
        self.assertNotIn('[Registry]', installer)
        self.assertNotIn('B9284FD3-A46F-4DB8-9F1C-FA9144A290B8', installer)

    def test_build_verifies_frozen_dependencies_and_never_downloads_models(self):
        build = (ROOT / 'windows/build_installer.ps1').read_text()
        self.assertIn('test_frozen_catalog.py', build)
        self.assertIn('test_frozen_catalog.py', (ROOT / 'windows/test_installer.ps1').read_text())
        self.assertIn('codex-rejected-cas.pem', build)
        for contract in ('--onedir', '--console', '--health-check', 'native-test', 'voice-requirements.txt', 'stage_native_package.py'):
            self.assertIn(contract, build)
        self.assertNotIn('Invoke-WebRequest', build)
        self.assertNotIn('winget install', build)
        self.assertNotIn('snapshot_download', build)


if __name__ == '__main__':
    unittest.main()
