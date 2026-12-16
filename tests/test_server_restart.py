from __future__ import annotations

import asyncio
import time
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import BackgroundTasks

import app.main as main
import app.services.updater as updater
from app.services.miniapp import MiniAppUser


class _SessionContext:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *_args: object) -> None:
        return None


class _SlowBot:
    def __init__(self) -> None:
        self.menu_started = asyncio.Event()
        self.blocker = asyncio.Event()
        self.closed = False

    async def send_message(self, *_args: object, **_kwargs: object) -> None:
        return None

    async def set_chat_menu_button(self, *_args: object, **_kwargs: object) -> None:
        self.menu_started.set()
        await self.blocker.wait()

    async def set_my_commands(self, *_args: object, **_kwargs: object) -> None:
        await self.blocker.wait()

    async def close(self) -> None:
        self.closed = True


async def _idle_loop(_settings: object, _bot: object, stop_event: asyncio.Event) -> None:
    await stop_event.wait()


class ServerStartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_standalone_dangerous_action_requires_registered_passkey(self) -> None:
        user = MiniAppUser(1, "A", "", "a", True)
        with (
            patch.object(main, "miniapp_authenticate", return_value=None),
            patch.object(main, "passkey_count_credentials", new=AsyncMock(return_value=0)),
        ):
            with self.assertRaises(main.HTTPException) as error:
                await main._require_pwa_action_proof(
                    session=object(),
                    user=user,
                    telegram_init_data="",
                    action_proof="",
                    purpose="server:restart",
                )
        self.assertEqual(error.exception.status_code, 428)
        self.assertIn("Passkey", error.exception.detail)

    async def test_slow_telegram_setup_does_not_block_http_readiness(self) -> None:
        bot = _SlowBot()
        fake_settings = SimpleNamespace(
            use_polling=False,
            agent_api_key="",
            agent_api_key_enabled=False,
            validate_security=lambda: [],
            profile_public_url="https://xass.example",
            profile_json_path="profile.json",
            projects_json_path="projects.json",
            site_config_json_path="site.json",
            quotes_json_path="quotes.json",
        )
        config = SimpleNamespace(service_base_url="https://xass.example")
        patches = (
            patch.object(main, "bot_client", bot),
            patch.object(main, "settings", fake_settings),
            patch.object(main, "ensure_data_dirs"),
            patch.object(main, "ensure_profile_exists"),
            patch.object(main, "ensure_projects_exists"),
            patch.object(main, "ensure_site_config_exists"),
            patch.object(main, "ensure_quotes_exists"),
            patch.object(main, "init_db", new=AsyncMock()),
            patch.object(main, "SessionLocal", side_effect=lambda: _SessionContext()),
            patch.object(main, "get_or_create_app_config", new=AsyncMock(return_value=config)),
            patch.object(main, "get_restart_notice", return_value=None),
            patch.object(main, "offline_check_loop", side_effect=_idle_loop),
        )
        for item in patches:
            item.start()
        manager = main.lifespan(None)
        try:
            started = time.perf_counter()
            await manager.__aenter__()
            elapsed = time.perf_counter() - started
            self.assertLess(elapsed, 0.2)
            await asyncio.wait_for(bot.menu_started.wait(), timeout=1)
        finally:
            await manager.__aexit__(None, None, None)
            for item in reversed(patches):
                item.stop()
        self.assertTrue(bot.closed)

    async def test_mini_update_returns_before_scheduled_restart(self) -> None:
        before = SimpleNamespace(full_hash="a", short_hash="aaaa", subject="old")
        after = SimpleNamespace(full_hash="b", short_hash="bbbb", subject="new")
        result = SimpleNamespace(
            ok=True,
            branch="main",
            before=before,
            after=after,
            steps=["git pull"],
            restart_required=True,
            restart_performed=False,
            error=None,
        )
        background = BackgroundTasks()
        user = MiniAppUser(1, "A", "", "a", True)
        with (
            patch.object(main, "run_update", return_value=result),
            patch.object(main, "_require_pwa_action_proof", new=AsyncMock()),
            patch.object(main, "log_admin_action", new=AsyncMock()),
        ):
            payload = await main.mini_run_update(
                background,
                x_xass_action_proof="proof",
                x_telegram_init_data="telegram",
                user=user,
                session=object(),
            )
        self.assertTrue(payload["restart_scheduled"])
        self.assertFalse(payload["restart_performed"])
        self.assertEqual(len(background.tasks), 1)

    async def test_manual_restart_is_scheduled_after_response(self) -> None:
        background = BackgroundTasks()
        user = MiniAppUser(1, "A", "", "a", True)
        with (
            patch.object(main, "_require_pwa_action_proof", new=AsyncMock()),
            patch.object(main, "log_admin_action", new=AsyncMock()),
        ):
            payload = await main.mini_restart(
                background,
                x_xass_action_proof="proof",
                x_telegram_init_data="telegram",
                user=user,
                session=object(),
            )
        self.assertTrue(payload["restart_scheduled"])
        self.assertEqual(len(background.tasks), 1)


class SiteManagementTests(unittest.IsolatedAsyncioTestCase):
    async def test_config_export_snapshot_excludes_credentials(self) -> None:
        config = SimpleNamespace(
            save_mode="SAVE_FULL",
            heartbeat_timeout_minutes=10,
            quiet_hours_enabled=False,
            quiet_hours_start_minute=None,
            quiet_hours_end_minute=None,
            away_mode_enabled=False,
            away_mode_message="",
            away_schedule_enabled=False,
            away_schedule_start_minute=None,
            away_schedule_end_minute=None,
            service_base_url="https://xass.example",
            iphone_shortcut_url="",
            api_key="must-not-leak",
            bot_token="must-not-leak",
        )
        snapshot = main._config_settings_snapshot(config)
        self.assertNotIn("api_key", snapshot)
        self.assertNotIn("bot_token", snapshot)
        self.assertEqual(snapshot["service_base_url"], "https://xass.example")

    async def test_owner_can_save_profile_and_project(self) -> None:
        user = MiniAppUser(1, "A", "", "a", True)
        with tempfile.TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            fake_settings = SimpleNamespace(
                profile_json_path=str(root / "profile.json"),
                profile_backups_dir=str(root / "backups"),
                profile_audit_log_path=str(root / "profile-audit.jsonl"),
                projects_json_path=str(root / "projects.json"),
                site_config_json_path=str(root / "site-config.json"),
                projects_backups_dir=str(root / "project-backups"),
                projects_audit_log_path=str(root / "project-audit.jsonl"),
                profile_public_url="https://xass.example/profile.php",
            )
            profile_payload = main.MiniSiteProfilePayload(
                name="XASS",
                title="Системы, которые остаются живыми.",
                bio="Рабочее описание",
                username="owner",
                telegram_url="https://t.me/owner",
                stack=["Python", "FastAPI"],
                links=[{"label": "GitHub", "url": "https://github.com/example"}],
            )
            project_payload = main.MiniSiteProjectPayload(
                title="XASS",
                description="Control center",
                status="working",
                year_from=2025,
                year_to=2026,
                tags=["Python", "Telegram"],
                featured=True,
            )
            with patch.object(main, "settings", fake_settings):
                saved_profile = await main.mini_site_profile_save(profile_payload, user)
                saved_project = await main.mini_site_project_save(project_payload, user)
                saved_config = await main.mini_site_config_save(
                    main.MiniSiteConfigPayload(accent_color="#123abc", widgets=["music", "projects"]),
                    user,
                )
                snapshot = await main.mini_site(user)
            self.assertTrue(saved_profile["ok"])
            self.assertEqual(saved_profile["profile"]["name"], "XASS")
            self.assertTrue(saved_project["ok"])
            self.assertEqual(saved_project["project"]["status"], "working")
            self.assertEqual(saved_config["site_config"]["accent_color"], "#123abc")
            self.assertEqual(snapshot["site_config"]["widgets"], ["music", "projects"])
            self.assertEqual(snapshot["public_url"], "https://xass.example/profile.php")
            self.assertTrue((root / "profile-audit.jsonl").is_file())
            self.assertTrue((root / "project-audit.jsonl").is_file())


class UpdateStatusTests(unittest.TestCase):
    def test_fast_status_can_skip_release_api(self) -> None:
        settings = SimpleNamespace(update_branch="main")
        with (
            patch.object(updater, "_repo_root"),
            patch.object(updater, "_is_git_repo", return_value=False),
            patch.object(updater, "get_latest_release_notes", side_effect=AssertionError("release API called")),
        ):
            result = updater.get_update_status(settings, include_release_notes=False)
        self.assertFalse(result.has_updates)
        self.assertIsNone(result.release)

    def test_deployment_uses_fast_restart_and_health_gate(self) -> None:
        root = Path(__file__).resolve().parents[1]
        backend_unit = (root / "deploy" / "systemd" / "serverredus-backend.service").read_text(encoding="utf-8")
        agent_unit = (root / "deploy" / "systemd" / "serverredus-agent.service").read_text(encoding="utf-8")
        update_script = (root / "deploy" / "update.sh").read_text(encoding="utf-8")
        windows_workflow = (root / ".github" / "workflows" / "windows-agent.yml").read_text(encoding="utf-8")
        self.assertIn("RestartSec=1s", backend_unit)
        self.assertIn("TimeoutStopSec=10s", backend_unit)
        self.assertIn("After=network.target serverredus-backend.service", agent_unit)
        self.assertIn("bootstrap_server_dependencies.py", update_script)
        self.assertIn("/health", update_script)
        publish_step = windows_workflow.split("- name: Publish installer to XASS server", maxsplit=1)[1]
        publication = publish_step.split("publish-release:", maxsplit=1)[0]
        self.assertNotIn("continue-on-error: true", publication)
        self.assertIn('.incoming-$release_sha', publication)
        self.assertIn("deploy/publish_installer.py", publication)
        self.assertIn("verify_manifest", publication)
        self.assertIn("Published installer checksum mismatch", publication)
        self.assertIn("Installer manifest must remain protected by an issued agent key", publication)

    def test_deployment_backup_does_not_copy_media_or_cancel_remote_work(self) -> None:
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("flock -w 120", workflow)
        self.assertIn("deploy/predeploy_backup.py", workflow)
        self.assertIn("set -euo pipefail", workflow)
        self.assertNotIn("create_snapshot", workflow)
        self.assertIn("git show '${{ github.event.workflow_run.head_sha }}:deploy/update.sh'", workflow)
        self.assertIn("bash \"$verified_update\" '${{ github.event.workflow_run.head_sha }}'", workflow)
        self.assertIn("test \"$(git rev-parse HEAD)\" = '${{ github.event.workflow_run.head_sha }}'", workflow)

    def test_production_and_release_workflows_require_successful_main_checks(self) -> None:
        root = Path(__file__).resolve().parents[1]
        workflows = {
            name: (root / ".github" / "workflows" / name).read_text(encoding="utf-8")
            for name in ("deploy.yml", "windows-agent.yml", "ios.yml")
        }
        for name, workflow in workflows.items():
            with self.subTest(workflow=name):
                self.assertIn("workflows: [Tests and interface contracts]", workflow)
                self.assertIn("github.event.workflow_run.conclusion == 'success'", workflow)
                self.assertIn("github.event.workflow_run.event == 'push'", workflow)
                self.assertIn("github.event.workflow_run.head_branch == 'main'", workflow)
                self.assertIn("github.event.workflow_run.head_repository.full_name == github.repository", workflow)
                expected_ref = "ref: ${{ env.RELEASE_SHA }}" if name == "windows-agent.yml" else "ref: ${{ github.event.workflow_run.head_sha }}"
                self.assertIn(expected_ref, workflow)

        self.assertNotIn("branches: [main]\n    paths:", workflows["windows-agent.yml"])
        self.assertIn("git tag --force agent-latest \"$RELEASE_SHA\"", workflows["windows-agent.yml"])
        self.assertIn("git tag --force ios-latest \"$RELEASE_SHA\"", workflows["ios.yml"])
        self.assertIn("github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'", workflows["windows-agent.yml"])
        self.assertIn("release_sha:", workflows["windows-agent.yml"])
        self.assertIn("github.event.workflow_run.head_sha || inputs.release_sha", workflows["windows-agent.yml"])
        self.assertIn("^[0-9a-f]{40}$", workflows["windows-agent.yml"])
        self.assertIn("Target revision has no successful main checks run", workflows["windows-agent.yml"])
        self.assertIn("Manual publishing requires the exact deployed backend revision", workflows["windows-agent.yml"])
        self.assertNotIn("git diff --name-only", workflows["windows-agent.yml"])

        update_script = (root / "deploy" / "update.sh").read_text(encoding="utf-8")
        self.assertIn('target_revision="${1:-origin/main}"', update_script)
        self.assertIn('git merge --ff-only "$target_revision"', update_script)
        self.assertIn("Target revision is not on origin/main", update_script)

    def test_current_release_documentation_does_not_present_old_ui_or_dependency_pins_as_current(self) -> None:
        root = Path(__file__).resolve().parents[1]
        readme = (root / "README.md").read_text(encoding="utf-8")
        ios_readme = (root / "ios" / "README.md").read_text(encoding="utf-8")
        security = (root / "docs" / "SECURITY_MITIGATIONS.md").read_text(encoding="utf-8")

        self.assertIn("Предыдущий интерфейс XASS для Windows 0.15", readme)
        self.assertIn("Архивный пример браузерного музыкального интерфейса 0.16", readme)
        project = (root / "ios" / "project.yml").read_text(encoding="utf-8")
        version = next(line.split(":", 1)[1].strip().strip('"') for line in project.splitlines()
                       if line.strip().startswith("MARKETING_VERSION:"))
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        self.assertTrue(ios_readme.split("\n\n")[1].startswith("XASS " + version + " "))
        self.assertIn("# Security boundaries in 0.21", security)
        for requirement in ("fastapi==0.142.2", "starlette==1.7.0", "Pillow==12.3.0"):
            self.assertIn(requirement, security)
        self.assertNotIn("A tested Pillow upgrade remains required", security)


if __name__ == "__main__":
    unittest.main()
