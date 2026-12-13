from __future__ import annotations

import configparser
import sys
import tempfile
import time
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from backtest import experts
from manager_node_runtime.live_audit import LiveAuditController
from manager_node_runtime.live_audit_helpers import normalize_request
from tests import PROJECT_ROOT
from tests.manager_node.live_audit_fixtures import FakeOwner, LiveAuditTestBase, request


class LiveAuditTerminalTests(LiveAuditTestBase, unittest.TestCase):
    def test_active_pipeline_is_paused_and_only_that_pipeline_is_resumed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            owner, controller = self._controller(Path(temp), "running")
            controller.start(request())
            state = self._wait(controller)
            self.assertEqual(state["status"], "completed")
            self.assertEqual((owner.pause_calls, owner.resume_calls), (1, 1))

    def test_the_node_publishes_unfiltered_material_and_lets_the_manager_judge(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            owner, controller = self._controller(Path(temp), "idle")
            owner.portfolio_detail = lambda *_args: {"portfolio": {"id": 9, "members": [{
                "variant_key": "balanced", "candidate_id": "de40", "symbol": "DE40",
                "lot": .03, "units": 3,
            }]}}
            controller._broker_volume_rules = lambda: {"de40": (.1, .1)}
            now = datetime.now(timezone.utc)
            base = {
                "strategy": "real", "symbol": "DE40", "side": "buy", "open_time": now,
                "close_time": now, "open_price": 100.0, "close_price": 100.0, "profit": 1.0,
            }
            controller._extract_real = lambda *_args: (
                [{**base, "volume": .1}, {**base, "volume": .3}], {"DE40": 1.0},
                {"login": "111", "native_report": {"filename": "real.html", "native_terminal_report": True},
                 "history_detail": {}},
            )
            controller.start(request())
            state = self._wait(controller)

        self.assertEqual(state["status"], "completed")
        payload = state["last_payload"]
        self.assertEqual([trade["volume"] for trade in payload["real_trades"]], [.1, .3])
        self.assertEqual(
            [member["candidate_id"] for member in payload["selected_members"]], ["de40"],
        )
        self.assertEqual(payload["volume_rules"]["de40"], {"volume_min": .1, "volume_step": .1})
        self.assertEqual(payload["symbol_points"], {"DE40": 1.0})
        self.assertIsNone(state.get("last_result"))

    def test_pipeline_already_paused_by_user_stays_paused(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            owner, controller = self._controller(Path(temp), "paused")
            controller.start(request())
            state = self._wait(controller)
            self.assertEqual(state["status"], "completed")
            self.assertEqual((owner.pause_calls, owner.resume_calls), (0, 0))
            self.assertEqual(owner.state["status"], "paused")

    def _assert_restore_login(self, state: dict, owner, initialize_calls: list, launches: list,
                              closed_gracefully: list) -> None:
        self.assertEqual(state["status"], "completed")
        self.assertEqual(len(initialize_calls), 2)
        self.assertEqual(set(initialize_calls[0]), {"path", "timeout"})
        self.assertEqual(set(initialize_calls[1]), {"path", "timeout", "login", "server"})
        self.assertEqual(initialize_calls[1]["path"], "C:\\IC\\terminal64.exe")
        self.assertEqual(initialize_calls[1]["login"], 333)
        self.assertEqual(initialize_calls[1]["server"], "CapitalPoint-Live")
        self.assertNotIn("password", initialize_calls[1])
        # Solo el arranque con el INI es manual. La reapertura normal la hace
        # initialize(path=...) para no competir con una segunda instancia MT5.
        self.assertEqual(len(launches), 1)
        self.assertIn("KeepPrivate = 1", launches[0][1] or "")
        self.assertIn("Login = 333", launches[0][1] or "")
        self.assertIn("Password = restore-secret", launches[0][1] or "")
        self.assertEqual(closed_gracefully, [set(), set(), set()])
        restore = state["terminal_restore"]
        self.assertEqual(len(restore), 1)
        self.assertEqual(restore[0]["terminal"], "MT5_IC_1")
        self.assertEqual((restore[0]["login"], restore[0]["server"]), ("333", "CapitalPoint-Live"))
        self.assertTrue(restore[0]["restored"])
        self.assertTrue(restore[0]["password_persisted"])
        self.assertTrue(restore[0]["reopened_without_password"])
        self.assertEqual(state["last_payload"]["terminal_restore"], restore)
        self.assertNotIn("tester-secret", str(state))
        self.assertNotIn("restore-secret", str(state))
        # La restauración precede a la reanudación: el pipeline no puede reabrir
        # el terminal en la cuenta real.
        self.assertEqual((owner.pause_calls, owner.resume_calls), (1, 1))
        self.assertTrue(any("MT5_IC_1 → 333 (CapitalPoint-Live)" in line for line in state["log_lines"]))

    def test_the_terminal_is_left_on_the_configured_restore_account_and_the_result_proves_it(self) -> None:
        # El auditor loguea la cuenta real con initialize(login=...) y MT5 recuerda
        # la última cuenta del terminal: sin restaurar, el siguiente backtest del
        # pipeline probaría cada estrategia contra la cuenta real.
        with tempfile.TemporaryDirectory() as temp:
            owner, controller = self._controller(Path(temp), "running")
            initialize_calls: list[dict[str, object]] = []
            launches: list[tuple[str, str | None]] = []
            closed_gracefully: list[set[int]] = []

            class FakeMt5:
                @staticmethod
                def initialize(**kwargs) -> bool:
                    initialize_calls.append(dict(kwargs))
                    return True

                @staticmethod
                def account_info() -> SimpleNamespace:
                    return SimpleNamespace(login=333, server="CapitalPoint-Live", currency="EUR")

                @staticmethod
                def terminal_info() -> SimpleNamespace:
                    return SimpleNamespace(connected=True)

                @staticmethod
                def shutdown() -> None:
                    pass

            self._remember_on_extraction(controller)
            controller._terminal_pids_for_path = lambda _path: set()
            controller._launch_terminal = lambda path, config_path=None: (
                launches.append((
                    path, config_path.read_text(encoding="utf-8") if config_path else None,
                )) or {101}
            )
            controller._close_terminal_pids_gracefully = closed_gracefully.append
            with unittest.mock.patch.dict(sys.modules, {"MetaTrader5": FakeMt5}):
                controller.start(request())
                state = self._wait(controller)
        self._assert_restore_login(
            state, owner, initialize_calls, launches, closed_gracefully,
        )

    def test_a_terminal_left_on_another_account_is_reported_without_hiding_the_result(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            _owner, controller = self._controller(Path(temp), "idle")
            attempts = 0

            class RefusingMt5:
                @staticmethod
                def initialize(**_kwargs) -> bool:
                    nonlocal attempts
                    attempts += 1
                    return attempts == 1

                @staticmethod
                def account_info() -> SimpleNamespace:
                    return SimpleNamespace(login=333, server="CapitalPoint-Live")

                @staticmethod
                def terminal_info() -> SimpleNamespace:
                    return SimpleNamespace(connected=True)

                @staticmethod
                def last_error() -> tuple[int, str]:
                    return -6, "Authorization failed"

                @staticmethod
                def shutdown() -> None:
                    pass

            self._remember_on_extraction(controller)
            controller._terminal_pids_for_path = lambda _path: set()
            controller._launch_terminal = lambda _path, _config_path=None: {101}
            controller._close_terminal_pids_gracefully = lambda _pids: None
            with unittest.mock.patch.dict(sys.modules, {"MetaTrader5": RefusingMt5}):
                controller.start(request())
                state = self._wait(controller)

        self.assertEqual(state["status"], "completed")
        # Un rechazo real falla los dos intentos: la reapertura del primero y ya
        # el arranque del segundo. Se reporta igual, con los dos por delante.
        self.assertEqual(attempts, 3)
        self.assertFalse(state["terminal_restore"][0]["restored"])
        self.assertFalse(state["terminal_restore"][0]["password_persisted"])
        self.assertFalse(state["terminal_restore"][0]["reopened_without_password"])
        self.assertIn("Authorization failed", state["terminal_restore"][0]["error"])
        self.assertIn("intento 1: ", state["terminal_restore"][0]["error"])
        self.assertIn("intento 2: ", state["terminal_restore"][0]["error"])
        self.assertIn("no quedó en la cuenta configurada 333", state["progress_text"])

    def test_the_same_terminal_is_only_restored_once(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            controller = LiveAuditController(FakeOwner("idle"), Path(temp))
            for section in ("Terminal.2", "Terminal.2", "Terminal.3"):
                controller._remember_real_account_terminal(
                    "9", section,
                    {"name": section, "mt5_path": rf"C:\IC\{section}\terminal64.exe"},
                )
            controller._remember_real_account_terminal(
                "9", "Terminal.9", {"name": "sin ruta", "mt5_path": ""},
            )
            touched = controller.real_account_terminals["9"]

        self.assertEqual([row["section"] for row in touched], ["Terminal.2", "Terminal.3"])

    def test_tester_launch_ini_requests_saving_the_tester_password(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _owner, controller = self._controller(root, "idle")
            payload = request()
            today = datetime.now(timezone.utc)
            path = controller._write_tester_template(payload, {}, root, today - timedelta(days=7), today)
            template = configparser.ConfigParser(interpolation=None)
            template.optionxform = str
            template.read(path, encoding="utf-8")
            with unittest.mock.patch.multiple(experts, REPORT_DIR=root, CONFIG_DIR=root):
                launch_ini, _ = experts.create_ini("Example.ex5", 1, template)
            generated = configparser.ConfigParser(interpolation=None)
            generated.optionxform = str
            generated.read(launch_ini, encoding="utf-8")

        self.assertEqual(dict(generated["Common"]), {
            "Login": payload["tester_login"], "Password": payload["tester_password"],
            "Server": payload["tester_server"], "KeepPrivate": "1",
        })

    def test_single_terminal_verifies_the_open_session_without_reopening_it(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _owner, controller = self._controller(root, "idle")
            profile = {"name": "Principal", "mt5_path": "C:/Vantage/terminal64.exe", "data_dir": str(root)}
            mt5 = unittest.mock.Mock()
            payload = {**request(), "use_multiterminal": False}
            mt5.account_info.return_value = SimpleNamespace(login=222, server=payload["tester_server"])
            mt5.terminal_info.return_value = SimpleNamespace(connected=True)
            controller._login_terminal = unittest.mock.Mock(return_value=(mt5, "Terminal.1", profile, {42}))
            controller._close_terminal_pids_gracefully = unittest.mock.Mock()
            controller._verify_tester_terminals = unittest.mock.Mock()
            controller._update = unittest.mock.Mock()
            sets = [root / "a.set", root / "b.set"]
            for path in sets:
                path.write_text("StartLots=0.01", encoding="utf-8")
            terminals = controller._prepare_tester_terminals(payload, sets)

        self.assertEqual(terminals.profiles, [("Terminal.1", profile)])
        self.assertTrue(terminals.validations[0]["verified"])
        controller._login_terminal.assert_called_once()
        controller._verify_tester_terminals.assert_not_called()
        mt5.shutdown.assert_called_once()
        controller._close_terminal_pids_gracefully.assert_called_once_with({42})

    def test_tester_login_is_confirmed_independently_in_every_selected_terminal(self) -> None:
        controller = LiveAuditController(FakeOwner("idle"), Path(tempfile.gettempdir()))
        initialized: list[str] = []
        closed: list[set[int]] = []

        class FakeMt5:
            @staticmethod
            def initialize(**kwargs) -> bool:
                initialized.append(str(kwargs["path"]))
                return True

            @staticmethod
            def account_info() -> SimpleNamespace:
                return SimpleNamespace(login=222, server="IC-Demo")

            @staticmethod
            def terminal_info() -> SimpleNamespace:
                return SimpleNamespace(connected=True)

            @staticmethod
            def shutdown() -> None:
                pass

        controller._terminal_pids = lambda: set()
        controller._close_terminal_pids_gracefully = closed.append
        profiles = [
            ("Terminal.2", {"name": "MT5_IC_1", "mt5_path": r"C:\IC1\terminal64.exe"}),
            ("Terminal.3", {"name": "MT5_IC_2", "mt5_path": r"C:\IC2\terminal64.exe"}),
        ]
        with unittest.mock.patch.dict(sys.modules, {"MetaTrader5": FakeMt5}):
            rows = controller._verify_tester_terminals(request(), profiles)

        self.assertEqual(initialized, [r"C:\IC1\terminal64.exe", r"C:\IC2\terminal64.exe"])
        self.assertEqual(closed, [set(), set()])
        self.assertTrue(all(row["verified"] for row in rows))
        self.assertEqual({row["login"] for row in rows}, {"222"})
        self.assertEqual({row["server"] for row in rows}, {"IC-Demo"})

    def test_tester_login_explicitly_switches_an_initialized_terminal(self) -> None:
        calls: list[tuple[int, str, str]] = []

        class FakeMt5:
            current_login = 111

            @classmethod
            def account_info(cls) -> SimpleNamespace:
                return SimpleNamespace(login=cls.current_login, server="IC-Demo")

            @staticmethod
            def terminal_info() -> SimpleNamespace:
                return SimpleNamespace(connected=True)

            @classmethod
            def login(cls, login: int, *, password: str, server: str, timeout: int) -> bool:
                calls.append((login, password, server))
                cls.current_login = login
                return True

        result = LiveAuditController._activate_account(
            FakeMt5, "222", "tester-secret", "IC-Demo", .01,
        )

        self.assertEqual(calls, [(222, "tester-secret", "IC-Demo")])
        self.assertEqual(result, ("222", "IC-Demo", True, None))

    def test_main_journal_capture_keeps_only_new_lines_and_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data_dir = root / "terminal-data"
            journal = data_dir / "logs" / "20260829.log"
            journal.parent.mkdir(parents=True)
            journal.write_bytes(b"\xff\xfe" + "old line\r\n".encode("utf-16-le"))
            profiles = [("Terminal.2", {
                "name": "MT5_IC_1", "data_dir": str(data_dir),
                "mt5_path": r"C:\IC1\terminal64.exe",
            })]
            snapshot = LiveAuditController._main_journal_snapshot(profiles)
            with journal.open("ab") as handle:
                handle.write(
                    "222: authorized on IC-Demo; tester-secret\r\n".encode("utf-16-le")
                )
            validations = [{
                "section": "Terminal.2", "terminal": "MT5_IC_1", "login": "222",
                "server": "IC-Demo", "connected": True, "verified": True, "error": None,
            }]
            controller = LiveAuditController(FakeOwner("idle"), root / "runtime")
            output_dir = root / "audit-logs"
            controller._capture_main_journals(
                profiles, snapshot, output_dir, validations, request()
            )
            captured = (output_dir / "main_journal_MT5_IC_1.txt").read_text(encoding="utf-8")

        self.assertNotIn("old line", captured)
        self.assertIn("222: authorized on IC-Demo", captured)
        self.assertNotIn("tester-secret", captured)
        self.assertIn("[REDACTED]", captured)
        self.assertTrue(validations[0]["journal_captured"])
        self.assertTrue(validations[0]["journal_login_seen"])
        self.assertTrue(validations[0]["journal_server_seen"])

    def test_no_terminal_is_ever_force_killed_outside_the_graceful_close(self) -> None:
        # `taskkill /F` mata MT5 antes de que guarde su configuración y le borra
        # la cuenta. El terminal vuelve a abrirse sin sesión, el Strategy Tester
        # se queda en «not synchronized with trade server» y NINGÚN backtest
        # genera informe: el 2026-08-21 el auditor mató así el terminal del
        # pipeline (`tester_pids`) y dejó dos días de discovery puntuando 0
        # supervivientes. El único uso legítimo es el último recurso dentro de
        # `_close_terminal_pids_gracefully`, para los que ignoran WM_CLOSE.
        # La auditoria vive repartida en varios modulos; la guarda los revisa
        # todos para que dividir el fichero no la apague en silencio.
        # El sondeo de cuentas (`live_account*.py`) también abre y cierra
        # terminales: fuera de la guarda, su `taskkill /F` dejaba abierta la
        # terminal restaurada de RoboForex el 2026-11-30.
        runtime = PROJECT_ROOT / "manager_node_runtime"
        modules = sorted(
            [*runtime.glob("live_audit*.py"), *runtime.glob("live_account*.py")]
        )
        self.assertGreaterEqual(len(modules), 2, msg=str(modules))
        sources = {path.name: path.read_text(encoding="utf-8") for path in modules}
        source = "\n".join(sources.values())
        # El único uso permitido es el último recurso del cierre ordenado, para
        # los terminales que ignoran WM_CLOSE.
        fallback = "self._close_terminal_pids(pids & self._terminal_pids())"
        calls = [
            f"{name}:{number}: {line.strip()}"
            for name, text in sources.items()
            for number, line in enumerate(text.splitlines(), start=1)
            if "self._close_terminal_pids(" in line and fallback not in line
        ]
        self.assertEqual(
            calls, [],
            msg=(
                "Estas llamadas fuerzan el cierre del terminal fuera de "
                "`_close_terminal_pids_gracefully` y le borran la cuenta "
                f"guardada; usar el cierre ordenado: {calls}"
            ),
        )
        # Y el último recurso sigue existiendo: sin él, un terminal colgado
        # bloquearía la auditoría para siempre.
        self.assertIn(fallback, source)

    def test_without_the_multiterminal_checkbox_everything_uses_the_principal(self) -> None:
        # El uso 105 de AXI quedó NO COMPARABLE porque dos sets de XAUUSD
        # cayeron en terminales cuya caché de ticks empezaba el 10.07, con el
        # periodo arrancando el 10.05. Desmarcada la casilla, el uso entero
        # —cuenta real, tester, informe nativo y restauración— pasa por la
        # principal, que es la primera habilitada del broker activo.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _owner, controller = self._controller(root, "idle")
            controller.owner.config.update(
                project_dir=str(root), settings_file="ui_settings.ini",
            )
            lines = ["[Multiterminal]", "enabled=1", "workers=10", ""]
            for index, (name, enabled) in enumerate(
                (("MT5_AXI_0", False), ("MT5_AXI_1", True), ("MT5_AXI_2", True)), 1,
            ):
                path = root / name / "terminal64.exe"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("", encoding="utf-8")
                lines += [
                    f"[Terminal.{index}]", f"name={name}",
                    f"enabled={1 if enabled else 0}", f"mt5_path={path}", "",
                ]
            (root / "ui_settings.ini").write_text("\n".join(lines), encoding="utf-8")

            every = [section for section, _p in controller._terminal_profiles(include_disabled=True)]
            self.assertEqual(every, ["Terminal.1", "Terminal.2", "Terminal.3"])
            self.assertEqual(len(controller._tester_terminal_pool("Terminal.3", {}, 6)), 3)

            controller.single_terminal_audit = True
            self.assertEqual(
                [s for s, _p in controller._terminal_profiles()], ["Terminal.2"],
            )
            self.assertEqual(
                [s for s, _p in controller._terminal_profiles(include_disabled=True)], ["Terminal.2"],
            )
            self.assertEqual(
                [s for s, _p in controller._tester_terminal_pool("Terminal.3", {}, 6)], ["Terminal.2"],
            )

    def test_the_multiterminal_checkbox_arrives_in_the_request(self) -> None:
        payload = request()
        self.assertIs(normalize_request(payload)["use_multiterminal"], False)
        payload["use_multiterminal"] = True
        self.assertIs(normalize_request(payload)["use_multiterminal"], True)

    def test_the_user_can_stop_an_audit_and_it_is_not_counted_as_a_failure(self) -> None:
        # Detener es para cuando la configuración salió mal. Lo que no puede
        # es dejar las terminales en la cuenta real ni el pipeline pausado, ni
        # publicarse como una avería del auditor.
        import threading

        with tempfile.TemporaryDirectory() as temp:
            owner, controller = self._controller(Path(temp), "running")
            running = threading.Event()

            def blocking_tester(*_args):
                running.set()
                while not controller.stop_requested:
                    time.sleep(0.01)
                return ([], [], {}, [], {})

            controller._run_tester = blocking_tester
            controller.start(request())
            self.assertTrue(running.wait(10))
            stopping = controller.stop("9")
            self.assertIn("Deteniendo", stopping["progress_text"])
            state = self._wait(controller)

        self.assertEqual(state["status"], "stopped")
        self.assertEqual(state["status_label"], "DETENIDA")
        self.assertIsNone(state["error"])
        self.assertEqual((owner.pause_calls, owner.resume_calls), (1, 1))

    def test_stopping_without_an_audit_in_flight_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            _owner, controller = self._controller(Path(temp), "idle")
            with self.assertRaisesRegex(ValueError, "ninguna auditoría en curso"):
                controller.stop("9")

    def test_missing_tick_quality_is_published_for_the_manager_to_judge(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            owner, controller = self._controller(Path(temp), "running", quality=None)
            controller.start(request())
            state = self._wait(controller)
            self.assertEqual(state["status"], "completed")
            self.assertEqual(state["last_payload"]["qualities"], [])
            self.assertIsNone(state.get("last_result"))
            self.assertEqual((owner.pause_calls, owner.resume_calls), (1, 1))


if __name__ == "__main__":
    unittest.main()
