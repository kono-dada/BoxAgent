"""Assemble onboarding using the same account, snapshot, listener and send adapters."""
from __future__ import annotations

import shutil
import sqlite3
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path

from boxagent.application.wechat.diagnostics import CheckKind, unavailable
from boxagent.application.wechat.onboarding import (
    Check,
    ConnectionChecks,
    SetupResult,
    WeChatOnboarding,
)
from boxagent.bootstrap.settings import Settings
from boxagent.bootstrap.wechat import (
    WeChatConfig,
    account_candidates,
    account_directory,
    account_root,
    build_wechat_module,
)
from boxagent.bootstrap.wechat_settings import wechat_config
from boxagent.infrastructure.darwin.mach_reader import TaskReadError
from boxagent.infrastructure.wechat.database.capture import capture_passphrase, derive_material
from boxagent.infrastructure.wechat.database.keys import DatabaseKeys
from boxagent.infrastructure.wechat.database.reader import DatabaseReader
from boxagent.infrastructure.wechat.database.snapshot import SnapshotRepository
from boxagent.infrastructure.wechat.listener import DatabaseMessageSource
from boxagent.infrastructure.wechat.probe import (
    ReplicaNotRunning,
    replica_account_roots,
    replica_process,
    replica_uses_account,
)
from boxagent.infrastructure.wechat.replica import check_client, prepare_client


class CurrentAccountUnavailable(RuntimeError):
    def __init__(self) -> None:
        super().__init__('wechat_current_account_unavailable')


def current_account(app: Path) -> Path:
    roots = tuple(dict.fromkeys(path.resolve() for path in account_candidates()))
    if not roots:
        raise CurrentAccountUnavailable()
    try:
        pid, _ = replica_process(app)
        matches = replica_account_roots(pid, roots)
    except (ReplicaNotRunning, TaskReadError, subprocess.SubprocessError) as error:
        raise CurrentAccountUnavailable() from error
    if len(matches) != 1:
        raise CurrentAccountUnavailable()
    return matches[0]


def acquire_keys(app: Path, root: Path | None, *, lldb: Path,
                 cancelled: Callable[[], bool]) -> tuple[Path, dict[str, str]]:
    # Launch this exact executable stopped at entry, before any login KDF.
    # Never wait for an ambiguous process name or terminate the user's client.
    passphrase = capture_passphrase(app, lldb=lldb, cancelled=cancelled, launch=True)
    deadline = time.monotonic() + 30
    last_error: RuntimeError | None = None
    while not cancelled() and time.monotonic() < deadline:
        try:
            candidate = root if root is not None else current_account(app)
        except CurrentAccountUnavailable as error:
            last_error = error
            time.sleep(.2)
            continue
        if (candidate/'session/session.db').is_file():
            try:
                return candidate.resolve(strict=True), derive_material(passphrase, candidate)
            except FileNotFoundError:
                pass  # The login has not created every shard yet.
            except RuntimeError as error:
                if str(error) not in ('wechat_databases_missing', 'wechat_keys_invalid'):
                    raise
                last_error = error  # Initial encrypted pages may still be being created.
        time.sleep(.2)
    if cancelled():
        raise RuntimeError('cancelled')
    raise last_error or RuntimeError('wechat_databases_missing')


def _authenticate(keys: DatabaseKeys) -> None:
    for relative in ('contact/contact.db', 'session/session.db', *keys.messages()):
        keys.key(relative)


def _verify_reading(snapshots: SnapshotRepository) -> None:
    reader = DatabaseReader(snapshots)
    reader.contacts(limit=1)
    reader.sessions(limit=1)


def _verify_listening(snapshots: SnapshotRepository, directory: Path) -> None:
    source = DatabaseMessageSource(snapshots, directory / "listener")
    try:
        source.poll()
        source.poll()
    finally:
        source.close()


def _verify_sending(config: WeChatConfig, *, native_output: Path | None = None) -> Check:
    module = build_wechat_module(config, native_output=native_output)
    outcome = module.send(
        "filehelper", "BoxAgent connection check", request_id="setup-" + uuid.uuid4().hex,
        dry_run=True,
    )
    if outcome.dry_run and not outcome.submitted and not outcome.error_code:
        return {"state": "ready", "code": "wechat_dry_run_only"}
    if outcome.error_code == "NativeExecutorStartupFailed":
        return {"state": "unavailable", "code": "wechat_native_startup_failed"}
    if outcome.error_code in ("outcome_unknown", "preflight_failed"):
        return {"state": "unavailable", "code": "wechat_native_preflight_failed"}
    return {"state": "unavailable", "code": "wechat_open_main_window_or_clear_draft"}


def verify_account(app: Path, root: Path, material: Mapping[str, str], *,
                   lldb: Path, native: bool) -> SetupResult:
    keys = DatabaseKeys(root, material=material)
    _authenticate(keys)
    # Disposable local baselines do not modify the live listener's durable cursor.
    with tempfile.TemporaryDirectory(prefix='boxagent-wechat-check-') as temporary:
        directory = Path(temporary)
        snapshots = SnapshotRepository(keys, directory/'snapshots')
        _verify_reading(snapshots)
        _verify_listening(snapshots, directory)
        result: SetupResult = {
            'client': {'state': 'ready', 'code': ''},
            'reading': {'state': 'ready', 'code': ''},
            'listening': {'state': 'ready', 'code': ''},
            'sending': {'state': 'missing', 'code': 'wechat_native_check_required'},
        }
        if native:
            result["sending"] = _verify_sending(
                WeChatConfig(
                    app=app,
                    db_root=root,
                    key_report=None,
                    key_material=material,
                    data_dir=directory / "native-check",
                    lldb=str(lldb),
                )
            )
        return result


def diagnose_connection(settings: Settings, kind: CheckKind) -> ConnectionChecks:
    try:
        config = wechat_config(settings)
    except ValueError:
        return unavailable(kind, "wechat_keys_invalid")
    try:
        check_client(config.app)
    except FileNotFoundError:
        return unavailable(kind, "wechat_client_missing", state="missing")
    except PermissionError:
        return unavailable(kind, "wechat_permission_denied")
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        code = str(error)
        return unavailable(kind, code if code in {
            "wechat_unsupported_build", "wechat_debug_permission_missing",
            "wechat_replica_signature_invalid",
        } else "wechat_setup_failed")
    try:
        try:
            root = account_root(config)
        except ValueError:
            root = current_account(config.app)
    except CurrentAccountUnavailable:
        return unavailable(kind, "wechat_choose_account")
    except FileNotFoundError:
        return unavailable(kind, "wechat_databases_missing", state="missing")
    except OSError:
        return unavailable(kind, "wechat_permission_denied")
    try:
        if config.key_material is None and (
            config.key_report is None or not config.key_report.is_file()
        ):
            return unavailable(kind, "wechat_keys_missing", state="missing")
        keys = DatabaseKeys(root, config.key_report, material=config.key_material)
        _authenticate(keys)
    except FileNotFoundError:
        return unavailable(kind, "wechat_databases_missing", state="missing")
    except OSError:
        return unavailable(kind, "wechat_permission_denied")
    except ValueError:
        return unavailable(kind, "wechat_keys_invalid")

    if kind == "sending":
        if shutil.which(config.lldb) is None:
            return unavailable(kind, "wechat_debugger_missing", state="missing")
        try:
            pid, _ = replica_process(config.app)
            if not replica_uses_account(pid, root):
                return unavailable(kind, "wechat_account_not_active")
            native_output = account_directory(config, keys.account_id) / "native"
            with tempfile.TemporaryDirectory(prefix="boxagent-wechat-check-") as temporary:
                return {"sending": _verify_sending(
                    replace(config, db_root=root, data_dir=Path(temporary)),
                    native_output=native_output,
                )}
        except ReplicaNotRunning:
            return unavailable(kind, "wechat_open_main_window_or_clear_draft")
        except (ValueError, RuntimeError, OSError, sqlite3.Error, subprocess.SubprocessError):
            return unavailable(kind, "wechat_setup_failed")

    with tempfile.TemporaryDirectory(prefix="boxagent-wechat-check-") as temporary:
        directory = Path(temporary)
        snapshots = SnapshotRepository(keys, directory / "snapshots")
        try:
            _verify_reading(snapshots)
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            return unavailable(kind, "wechat_reading_failed")
        ready: Check = {"state": "ready", "code": ""}
        try:
            _verify_listening(snapshots, directory)
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            return {
                "reading": ready,
                "listening": {"state": "unavailable", "code": "wechat_listening_failed"},
            }
        return {"reading": ready, "listening": ready}


def build_wechat_onboarding() -> WeChatOnboarding:
    return WeChatOnboarding(
        prepare_client, check_client, acquire_keys, verify_account, current_account,
    )
