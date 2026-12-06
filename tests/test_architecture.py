"""Executable dependency rules for the BoxAgent DDD-style package layout."""

import ast
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src/boxagent"


def imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = ["boxagent", *path.relative_to(PACKAGE).parent.parts]
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                prefix = package[:len(package) - node.level + 1]
                found.append(".".join([*prefix, *(node.module or "").split(".")]))
            else:
                found.append(node.module or "")
    return found


def layer_imports(layer):
    for path in (PACKAGE / layer).rglob("*.py"):
        for imported in imports(path):
            if imported.startswith("boxagent."):
                yield path, imported


class ArchitectureTests(unittest.TestCase):
    def test_settings_root_is_repository_root(self):
        from boxagent.bootstrap.settings import load_settings

        settings = load_settings()
        self.assertEqual(settings.root, ROOT)
        self.assertEqual(settings.default_pet, settings.root / "assets/vrm/models/zome")
        self.assertTrue((settings.default_pet / "pet.json").is_file())

    def test_decision_model_prefers_aliyun_when_workspace_is_configured(self):
        from boxagent.bootstrap.settings import resolve_decision_model

        with patch.dict("os.environ", {"BOXAGENT_PACKAGED": "1", "BOXAGENT_DECISION_MODEL": "",
                                       "TYPESAFE_BASE_URL": "", "TYPESAFE_DEFAULT_MODEL": ""}):
            provider, key, url, model = resolve_decision_model(
                provider="auto", dashscope_key="sk-ali", workspace_id="ws1",
                region="cn-beijing", typesafe_key="ts")
            self.assertEqual((provider, key, model), ("aliyun", "sk-ali", "decision-model"))
            self.assertEqual(url, "https://ws1.cn-beijing.maas.aliyuncs.com/compatible-mode")
            provider, key, url, _ = resolve_decision_model(
                provider="auto", dashscope_key="sk-ali", workspace_id="",
                region="cn-beijing", typesafe_key="ts")
            self.assertEqual((provider, key, url), ("typesafe", "ts", "https://api.typesafe.ai"))
            self.assertEqual(resolve_decision_model(
                provider="typesafe", dashscope_key="sk-ali", workspace_id="ws1",
                region="cn-beijing", typesafe_key="ts")[0], "typesafe")
            with self.assertRaises(ValueError):
                resolve_decision_model(provider="other", dashscope_key="", workspace_id="",
                                       region="", typesafe_key="")

    def test_explicit_preview_remains_selectable_for_frozen_runs(self) -> None:
        from boxagent.bootstrap.settings import resolve_decision_model

        with patch.dict("os.environ", {"BOXAGENT_DECISION_MODEL": "decision-model-preview"}):
            selected = resolve_decision_model(
                provider="aliyun", dashscope_key="fixture", workspace_id="workspace",
                region="ap-southeast-1", typesafe_key="",
            )
        self.assertEqual(selected[2], "https://workspace.ap-southeast-1.maas.aliyuncs.com/compatible-mode")
        self.assertEqual(selected[3], "decision-model-preview")

    def test_volcengine_uses_its_own_key_and_model(self) -> None:
        from boxagent.bootstrap.settings import resolve_decision_model

        with patch.dict("os.environ", {"BOXAGENT_ARK_MODEL": "ep-test"}):
            for key in ("", "ark-fixture"):
                self.assertEqual(
                    resolve_decision_model(provider="volcengine", dashscope_key="ali",
                                           workspace_id="ws", region="cn-beijing",
                                           typesafe_key="ts", ark_key=key),
                    ("volcengine", key, "https://ark.cn-beijing.volces.com/api", "ep-test"),
                )

    def test_explicit_soul_file_overrides_default_persona(self):
        from boxagent.bootstrap.settings import load_settings

        with tempfile.TemporaryDirectory() as directory:
            soul = Path(directory) / "SOUL.md"
            soul.write_text("custom", encoding="utf-8")
            with patch.dict("os.environ", {"BOXAGENT_SOUL_FILE": str(soul)}):
                self.assertEqual(load_settings().soul_file, soul.resolve())

    def test_persona_name_is_loaded_from_soul_file(self):
        from boxagent.agent.harness.persona import load_persona

        with tempfile.TemporaryDirectory() as directory:
            soul = Path(directory) / "SOUL.md"
            soul.write_text("名字：小芽\n\n保持自然简洁。", encoding="utf-8")

            self.assertEqual(load_persona(soul).name, "小芽")

    def test_persona_editor_updates_or_inserts_display_name(self):
        from boxagent.agent.harness.persona import update_persona_name

        self.assertEqual(
            update_persona_name("# 角色\n\n名字：伙伴\n\n保持简洁。", "小芽"),
            "# 角色\n\n名字：小芽\n\n保持简洁。\n")
        self.assertEqual(
            update_persona_name("保持简洁。", "小芽"),
            "名字：小芽\n\n保持简洁。\n")

    def test_data_directory_soul_file_overrides_packaged_default(self):
        from boxagent.bootstrap.settings import load_settings

        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            soul = data / "SOUL.md"
            soul.write_text("名字：小芽", encoding="utf-8")
            with patch.dict("os.environ", {"BOXAGENT_DATA_DIR": str(data)},
                            clear=False):
                self.assertEqual(load_settings().soul_file, soul.resolve())

    def test_legacy_source_packages_do_not_return(self):
        legacy_files = (
            "audio.py", "config.py", "context.py", "deepseek.py", "desktop.py",
            "diagnostics.py", "domain.py", "executor.py", "hotkey.py", "memory.py",
            "memory_window.py", "planner.py", "providers.py", "runtime.py", "voice.py",
        )
        for name in legacy_files:
            self.assertFalse((PACKAGE / name).exists(), name)
        for name in ("features", "harness", "runtime", "ui", "engine", "contracts",
                     "appearance", "pets", "adapters"):
            source = list((PACKAGE / name).rglob("*.py")) if (PACKAGE / name).exists() else []
            self.assertEqual(source, [], f"legacy package {name}: {source}")

    def test_target_packages_and_files_exist(self):
        expected = {
            "application/assistant.py", "application/memory.py",
            "agent/harness/request_builder.py", "agent/harness/request.py",
            "agent/harness/context.py", "agent/harness/instructions.py",
            "agent/harness/persona.py", "agent/harness/executor.py",
            "agent/harness/policies/tools.py", "agent/harness/policies/permissions.py",
            "agent/harness/policies/result.py",
            "agent/runtime/contracts.py", "agent/runtime/models.py",
            "agent/runtime/registry.py",
            "domain/conversation/models.py", "domain/conversation/contracts.py",
            "domain/conversation/service.py", "domain/execution/service.py",
            "domain/environment/models.py", "domain/environment/contracts.py",
            "domain/interaction/contracts.py", "domain/interaction/service.py",
            "domain/memory/models.py", "domain/memory/contracts.py",
            "domain/memory/service.py", "domain/notification/models.py",
            "domain/notification/contracts.py", "domain/notification/service.py",
            "domain/perception/models.py", "domain/perception/service.py",
            "domain/skill/models.py", "domain/skill/contracts.py",
            "domain/skill/service.py", "domain/proactivity/contracts.py",
            "domain/proactivity/lol.py", "application/lol_companion.py",
            "infrastructure/games/lol.py",
            "infrastructure/runtimes/codex/runtime.py",
            "infrastructure/runtimes/codex/app_server.py",
            "infrastructure/runtimes/codex/session.py",
            "infrastructure/runtimes/codex/computer_use.py",
            "infrastructure/runtimes/codex/skills.py",
            "infrastructure/runtimes/qwen/realtime.py",
            "infrastructure/memory/jev_mem/__init__.py",
            "infrastructure/memory/jev_mem/client.py",
            "infrastructure/memory/jev_mem/worker.py",
            "infrastructure/audio/pyaudio.py",
            "infrastructure/perception/qwen_mlx.py",
            "infrastructure/perception/window_summary_worker.py",
            "infrastructure/memory/intent_worker.py",
            "infrastructure/memory/memory_write_worker.py",
            "infrastructure/environment/local_system.py",
            "infrastructure/persistence/jsonl_session_repository.py",
            "infrastructure/persistence/jsonl_context_ledger.py",
            "infrastructure/context/qwen_ledger.py",
            "infrastructure/context/qwen_trace_history.py",
            "domain/context/models.py", "domain/context/contracts.py",
            "domain/context/estimate.py",
            "infrastructure/persistence/json_notification_repository.py",
            "infrastructure/persistence/filesystem_skill_repository.py",
            "interfaces/engine/client.py", "interfaces/engine/protocol.py",
            "interfaces/engine/server.py", "interfaces/engine/supervisor.py",
            "interfaces/desktop/service.py", "interfaces/desktop/engine_bridge.py",
            "interfaces/desktop/pets/vrm.py", "interfaces/desktop/run_records.py",
            "bootstrap/engine.py", "bootstrap/memory.py", "bootstrap/electron.py",
            "bootstrap/electron_launch.py", "entrypoints/desktop_service.py",
            "bootstrap/settings.py", "bootstrap/logs.py", "core/logs.py",
            "entrypoints/engine.py", "entrypoints/desktop.py",
        }
        missing = sorted(path for path in expected if not (PACKAGE / path).is_file())
        self.assertEqual(missing, [])

    def assert_layer_excludes(self, layer, forbidden):
        offenders = []
        for path, imported in layer_imports(layer):
            if any(imported == f"boxagent.{name}" or
                   imported.startswith(f"boxagent.{name}.") for name in forbidden):
                offenders.append(f"{path.relative_to(PACKAGE)} -> {imported}")
        self.assertEqual(offenders, [])

    def test_core_is_independent(self):
        self.assert_layer_excludes(
            "core", {"domain", "agent", "application", "infrastructure",
                     "interfaces", "bootstrap", "entrypoints"})

    def test_domain_does_not_depend_on_outer_layers(self):
        self.assert_layer_excludes(
            "domain", {"agent", "application", "infrastructure", "interfaces",
                       "bootstrap", "entrypoints"})

    def test_agent_does_not_depend_on_implementations_or_delivery(self):
        self.assert_layer_excludes(
            "agent", {"application", "infrastructure", "interfaces", "bootstrap",
                      "entrypoints"})

    def test_application_does_not_depend_on_infrastructure_or_interfaces(self):
        self.assert_layer_excludes(
            "application", {"infrastructure", "interfaces", "bootstrap", "entrypoints"})

    def test_infrastructure_does_not_depend_on_application_or_interfaces(self):
        self.assert_layer_excludes(
            "infrastructure", {"application", "interfaces", "bootstrap", "entrypoints"})

    def test_interfaces_do_not_construct_or_import_infrastructure(self):
        self.assert_layer_excludes("interfaces", {"infrastructure", "bootstrap"})

    def test_subprocesses_are_confined_to_infrastructure_or_engine_interface(self):
        offenders = []
        for path in PACKAGE.rglob("*.py"):
            if "create_subprocess_exec" not in path.read_text(encoding="utf-8"):
                continue
            relative = path.relative_to(PACKAGE)
            allowed = relative.parts[0] == "infrastructure" or relative.parts[:2] == (
                "interfaces", "engine")
            if not allowed:
                offenders.append(str(relative))
        self.assertEqual(offenders, [])

    def test_installed_infrastructure_does_not_import_checkout_scripts(self) -> None:
        offenders = [
            f"{path.relative_to(PACKAGE)} -> {imported}"
            for path in (PACKAGE / "infrastructure").rglob("*.py")
            for imported in imports(path)
            if imported == "scripts" or imported.startswith("scripts.")
        ]
        self.assertEqual(offenders, [])

    def test_production_implementations_are_constructed_in_bootstrap(self):
        concrete = {
            "BoxAgentApplication", "EngineBridge", "VrmAppearance",
            "JsonlSessionStore", "JevMemWorker", "PetCatalog",
            "AgentRuntimeRegistry", "CodexRuntimeHost",
            "TaskExecutor",
            "SkillFileRepository", "SkillService",
            "JsonlContextLedgerStore", "QwenContextRecorder",
            "WindowSummary",
            "LolLiveClient", "LolCompanion", "LolCompanionPolicy",
            "LocalSystemEnvironmentProvider",
        }
        offenders = []
        for path in PACKAGE.rglob("*.py"):
            if path.parent == PACKAGE / "bootstrap":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id in concrete):
                    offenders.append(
                        f"{path.relative_to(PACKAGE)}:{node.lineno}:{node.func.id}")
        self.assertEqual(offenders, [])

    def test_memory_internals_are_composed_only_by_memory_bootstrap(self):
        concrete = {
            "JsonMemoryJobStore", "JevMemWorker", "MemoryContextProvider",
            "MemoryIngestionCoordinator", "MemoryService", "JsonProfileStore",
            "ProfileProjector", "NarrativeProjector",
        }
        offenders = []
        for path in PACKAGE.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id in concrete
                        and path != PACKAGE / "bootstrap" / "memory.py"):
                    offenders.append(
                        f"{path.relative_to(PACKAGE)}:{node.lineno}:{node.func.id}")
        self.assertEqual(offenders, [])

    def test_memory_consumers_do_not_reach_into_module_internals(self):
        consumers = [
            PACKAGE / "application" / "assistant.py",
            PACKAGE / "agent" / "harness" / "executor.py",
            PACKAGE / "domain" / "interaction" / "service.py",
            *list((PACKAGE / "interfaces").rglob("*.py")),
        ]
        forbidden = ("memory.backend", "memory.job_store",
                     ".memory_context_provider", ".memory_service",
                     "memory.ingestion")
        offenders = []
        for path in consumers:
            source = path.read_text(encoding="utf-8")
            for token in forbidden:
                if token in source:
                    offenders.append(f"{path.relative_to(PACKAGE)}:{token}")
        self.assertEqual(offenders, [])

    def test_entrypoints_are_thin(self):
        for name in ("desktop.py", "engine.py"):
            path = PACKAGE / "entrypoints" / name
            self.assertLessEqual(len(path.read_text(encoding="utf-8").splitlines()), 80)
            found = imports(path)
            # 入口只依赖 Bootstrap（架构文档 5.1）；标准库与 AppKit 不受限。
            self.assertFalse(any(
                imported.startswith("boxagent.")
                and not imported.startswith("boxagent.bootstrap")
                for imported in found), found)

    def test_deepseek_is_a_model_profile_not_a_second_runtime(self):
        from boxagent.agent.runtime.registry import AgentRuntimeRegistry
        from boxagent.infrastructure.runtimes.codex.runtime import CodexAgentRuntime

        self.assertFalse((PACKAGE / "infrastructure/runtimes/deepseek.py").exists())
        registry = AgentRuntimeRegistry(
            task_model="codex", deepseek_model="deepseek-flash",
            runtime_factory=CodexAgentRuntime)
        self.assertIsInstance(registry.runtime("deepseek").factory(object()),
                              CodexAgentRuntime)


if __name__ == "__main__":
    unittest.main()
