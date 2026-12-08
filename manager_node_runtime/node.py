from __future__ import annotations

import argparse
import hmac
import json
import mimetypes
import sqlite3
import subprocess
import sys
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from . import guided_batches
from .common import json_bytes, load_json, safe_int, utc_now
from .guided_controller import GuidedControllerMixin
from .live_audit import LiveAuditController
from .universe_service import UniverseControllerMixin
from .node_jobs_api import JobApiMixin
from .node_jobs_pipeline import JobPipelineMixin
from .node_jobs_queue import JobQueueMixin
from .node_jobs_start import JobStartMixin

# Reexportados para que los consumidores (y los parches de los tests) sigan
# encontrandolos en `manager_node_runtime.node`.
from .node_jobs_common import (  # noqa: F401
    ACTIVE_STATUSES,
    CONTROL_LOCK_TIMEOUT,
    RESUMABLE_STATUSES,
)
from .node_settings import (  # noqa: F401
    CLEANUP_STAGES,
    CLEANUP_STAGE_SCRIPTS,
    _load_universe_rows,
    _table_exists,
    _universe_paths,
    agent_terminals,
    build_historical_cleanup_command,
    cleanup_after_run_enabled,
    cleanup_terminal_targets,
    historical_cleanup_scripts,
    memory_path,
    read_settings,
    resolve_generation_mode,
    setting,
    setting_bool,
    stored_run_generation_mode,
)
from .node_commands import (  # noqa: F401
    SCORE_OPTIONS,
    VALUE_OPTIONS,
    build_generation_command,
    build_pipeline_stage_command,
    filter_supported_options,
)
from .node_snapshots import (  # noqa: F401
    FINAL_TICK_RETRYABLE_STATUSES,
    ROBUST_RETRYABLE_STATUSES,
    STAGE_NOTIFICATION_LABELS,
    STAGE_TABLES,
    STATUS_NOTIFICATION_ORDER,
    completed_runs_snapshot,
    database_snapshot,
    format_stage_counts,
    pipeline_stage_pending_count,
    stage_notification_message,
    stage_run_counts,
)


class JobController(
    GuidedControllerMixin,
    UniverseControllerMixin,
    JobQueueMixin,
    JobStartMixin,
    JobPipelineMixin,
    JobApiMixin,
):
    def __init__(self, config: dict[str, Any], config_path: Path) -> None:
        self.config = config
        self.config_path = config_path
        self.runtime_dir = config_path.parent / "runtime" / str(config.get("node_id") or "node")
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.runtime_dir / "state.json"
        self.queue_path = self.runtime_dir / "queue.json"
        self.lock = threading.RLock()
        self.process: subprocess.Popen[str] | None = None
        self.log_handle: Any = None
        self.queue: list[dict[str, Any]] = []
        self.state: dict[str, Any] = {
            "job_id": None, "status": "idle", "pid": None, "started_at": None,
            "finished_at": None, "return_code": None, "request": None, "command": None,
            "log_path": None, "error": None, "pipeline": [], "current_stage": None,
            "completed_stages": [], "stage_return_codes": {}, "current_step_index": None,
        }
        self.pause_requested = False
        # Se leen y escriben FUERA de `self.lock` a proposito: durante una
        # reparacion masiva el bloqueo se queda retenido minutos enteros en
        # `_launch_next_runnable` descartando etapas sin pendientes, y detener o
        # pausar no puede depender de conseguirlo.
        self.stop_requested = False
        if self.state_path.is_file():
            try:
                old = load_json(self.state_path)
                self.state.update(old)
                if self.state.get("status") in {"running", "stopping"}:
                    # El proceso murio con el agente. Si sabemos en que paso iba,
                    # queda como interrumpido y se puede reanudar; si no, no hay
                    # nada que retomar y se deja como antes.
                    resumable = (
                        self.state.get("current_step_index") is not None
                        and bool(self.state.get("pipeline"))
                    )
                    self.state["status"] = "interrupted" if resumable else "unknown_after_restart"
                    self.state["pid"] = None
            except ValueError:
                pass
        if self.queue_path.is_file():
            try:
                stored_queue = json.loads(self.queue_path.read_text(encoding="utf-8"))
                if isinstance(stored_queue, list):
                    loaded = [dict(item) for item in stored_queue if isinstance(item, dict)]
                    self.queue = self._coalesce_manual_history_queue(loaded)
            except ValueError:
                pass
        self._publish_status_snapshot()
        self.live_audits = LiveAuditController(self, self.runtime_dir)
        if self.queue:
            self._schedule_queue_drain()






class NodeHandler(BaseHTTPRequestHandler):
    server: "NodeServer"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stdout.write("[node-http] " + (fmt % args) + "\n")

    def _authorized(self) -> bool:
        expected = str(self.server.controller.config.get("token") or "")
        supplied = self.headers.get("Authorization", "")
        if supplied.lower().startswith("bearer "):
            supplied = supplied[7:]
        return bool(expected) and hmac.compare_digest(supplied.encode(), expected.encode())

    def _send(self, status: int, value: Any) -> None:
        body = json_bytes(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_artifact(self, path: Path) -> None:
        body = path.read_bytes()
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _body(self, maximum: int = 1_000_000) -> dict[str, Any]:
        length = safe_int(self.headers.get("Content-Length"), 0, minimum=0, maximum=maximum)
        if length == 0:
            return {}
        value = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("El cuerpo debe ser un objeto JSON")
        return value

    def _send_live_accounts(self) -> None:
        self._send(200, {
            "snapshot": self.server.controller.live_audits.account_snapshot_state(),
            "observed_at": utc_now(),
        })

    @staticmethod
    def _is_live_account_artifact(path: str) -> bool:
        parts = path.strip("/").split("/")
        return (
            len(parts) == 6
            and parts[:3] == ["api", "v1", "live-accounts"]
            and parts[4] == "artifacts"
        )

    def _send_live_account_artifact(self, path: str) -> None:
        parts = path.strip("/").split("/")
        try:
            self._send_artifact(
                self.server.controller.live_audits.account_snapshot_artifact(
                    urllib.parse.unquote(parts[3]), urllib.parse.unquote(parts[5]),
                )
            )
        except (ValueError, FileNotFoundError):
            self._send(404, {"error": "Informe de cuenta no encontrado"})

    def do_GET(self) -> None:
        if not self._authorized():
            self._send(401, {"error": "No autorizado"})
            return
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/v1/health":
            self._send(200, {"ok": True, "node_id": self.server.controller.config.get("node_id"), "time": utc_now()})
        elif parsed.path.startswith("/api/v1/guided-batches/"):
            try:
                self._send(200, self.server.controller.guided_status(parsed.path.rsplit("/", 1)[-1]))
            except (ValueError, OSError, sqlite3.Error) as exc:
                self._send(400, {"error": str(exc)})
        elif parsed.path == "/api/v1/status":
            self._send(200, self.server.controller.status())
        elif parsed.path == "/api/v1/logs":
            query = urllib.parse.parse_qs(parsed.query)
            self._send(200, self.server.controller.log_tail(safe_int(query.get("lines", [200])[0], 200)))
        elif parsed.path == "/api/v1/runs":
            query = urllib.parse.parse_qs(parsed.query)
            limit = safe_int(query.get("limit", [100])[0], 100, minimum=1, maximum=100)
            offset = safe_int(query.get("offset", [0])[0], 0, minimum=0)
            self._send(200, self.server.controller.runs(limit, offset))
        elif parsed.path == "/api/v1/universe":
            self._send(200, self.server.controller.universe())
        elif parsed.path == "/api/v1/live-audits":
            self._send(200, {"audits": self.server.controller.live_audits.all_states(), "observed_at": utc_now()})
        elif (
            len(parsed.path.strip("/").split("/")) == 7
            and parsed.path.strip("/").split("/")[:3] == ["api", "v1", "live-audits"]
            and parsed.path.strip("/").split("/")[4] == "artifacts"
        ):
            parts = parsed.path.strip("/").split("/")
            try:
                path = self.server.controller.live_audits.artifact_path(
                    urllib.parse.unquote(parts[3]),
                    urllib.parse.unquote(parts[5]),
                    urllib.parse.unquote(parts[6]),
                )
                self._send_artifact(path)
            except (ValueError, FileNotFoundError):
                self._send(404, {"error": "Reporte de auditoría no encontrado"})
        elif parsed.path == "/api/v1/live-accounts":
            self._send_live_accounts()
        elif self._is_live_account_artifact(parsed.path):
            self._send_live_account_artifact(parsed.path)
        elif parsed.path.startswith("/api/v1/live-audits/"):
            audit_key = urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1])
            self._send(200, {"audit": self.server.controller.live_audits.state(audit_key), "observed_at": utc_now()})
        elif parsed.path == "/api/v1/portfolios":
            query=urllib.parse.parse_qs(parsed.query); self._send(200,self.server.controller.portfolios(query.get("scope",["full_history"])[0]))
        elif parsed.path.startswith("/api/v1/portfolios/"):
            query=urllib.parse.parse_qs(parsed.query); portfolio_id=safe_int(parsed.path.rsplit("/",1)[-1],0,minimum=1); self._send(200,self.server.controller.portfolio_detail(portfolio_id,query.get("scope",["full_history"])[0]))
        else:
            self._send(404, {"error": "Ruta no encontrada"})

    def _dispatch_portfolio_post(self, controller) -> tuple[int, Any] | None:
        if self.path == "/api/v1/portfolios/manual-defaults":
            return 200, controller.manual_portfolio_defaults()
        if self.path == "/api/v1/portfolios/manual-history":
            return 202, controller.start_manual_history(self._body())
        if self.path == "/api/v1/portfolios/manual-members":
            return 200, controller.update_manual_portfolio(self._body(50_000_000))
        routes = {
            "/api/v1/portfolios/save": (201, controller.save_portfolio, 50_000_000),
            "/api/v1/portfolios/manual": (201, controller.create_manual_portfolio, 50_000_000),
            "/api/v1/portfolios/alias": (200, controller.set_portfolio_alias, 1_000_000),
            "/api/v1/portfolios/delete": (200, controller.delete_portfolio, 1_000_000),
            "/api/v1/portfolios/exclude": (200, controller.exclude_portfolio_members, 1_000_000),
            "/api/v1/portfolios/requalify": (200, controller.requalify_portfolio_member, 1_000_000),
        }
        route = routes.get(self.path)
        if not route:
            return None
        status, action, maximum = route
        return status, action(self._body(maximum))

    def _dispatch_manual_check_post(self, controller) -> tuple[int, Any]:
        if self.path == "/api/v1/jobs/manual-check":
            return 202, controller.start_manual_check(self._body())
        if self.path == "/api/v1/jobs/manual-check/run-now":
            return 202, controller.start_manual_check(self._body(), allow_queue=False)
        if self.path == "/api/v1/jobs/manual-check/stop":
            check_id = str(self._body().get("check_id") or "")
            return 202, controller.stop_manual_check(check_id)
        return 404, {"error": "Ruta no encontrada"}

    def _dispatch_post(self) -> tuple[int, Any]:
        controller = self.server.controller
        if self.path == "/api/v1/application/restart":
            return 202, self.server.request_application_restart()
        if self.path == "/api/v1/guided-batches":
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= guided_batches.MAX_BODY:
                raise ValueError("Lote demasiado grande o vacío")
            return 202, controller.submit_guided(self._body(guided_batches.MAX_BODY))
        if self.path == "/api/v1/jobs/generation":
            return 202, controller.start(self._body())
        if self.path == "/api/v1/jobs/repair":
            return 202, controller.start_repair(self._body())
        if self.path == "/api/v1/jobs/regression":
            return 202, controller.start_regression(self._body())
        if self.path.startswith("/api/v1/jobs/manual-check"):
            return self._dispatch_manual_check_post(controller)
        if self.path == "/api/v1/jobs/cleanup":
            return 202, controller.start_cleanup()
        if self.path == "/api/v1/jobs/stop":
            return 202, controller.stop()
        if self.path == "/api/v1/jobs/pause":
            return 202, controller.pause()
        if self.path == "/api/v1/jobs/resume":
            return 202, controller.resume()
        if self.path == "/api/v1/jobs/queue/cancel":
            return 200, controller.cancel_queued(str(self._body().get("task_id") or ""))
        if self.path.startswith("/api/v1/live-audits/") and self.path.endswith("/stop"):
            audit_key = urllib.parse.unquote(self.path.strip("/").split("/")[-2])
            return 202, {"audit": controller.live_audits.stop(audit_key)}
        if self.path.startswith("/api/v1/live-audits/") and self.path.endswith("/reports"):
            audit_key = urllib.parse.unquote(self.path.strip("/").split("/")[-2])
            return 200, {"audit": controller.live_audits.replace_reports(audit_key, self._body())}
        if self.path.startswith("/api/v1/live-audits/") and self.path.endswith("/run"):
            portfolio_id = safe_int(self.path.strip("/").split("/")[-2], 0, minimum=1)
            body = self._body()
            body["portfolio_id"] = portfolio_id
            return 202, {"audit": controller.live_audits.start(body)}
        if self.path == "/api/v1/live-accounts/snapshot":
            return 202, {
                "snapshot": controller.live_audits.start_account_snapshot(self._body()),
            }
        if self.path == "/api/v1/live-accounts/snapshot/stop":
            return 200, {
                "snapshot": controller.live_audits.stop_account_snapshot(),
            }
        if self.path == "/api/v1/universe/symbols":
            return 200, controller.update_universe(self._body())
        if self.path in {
            "/api/v1/universe/sync", "/api/v1/universe/history-preview",
            "/api/v1/universe/disable-preview", "/api/v1/universe/disable-no-history",
            "/api/v1/universe/trade-disabled-preview", "/api/v1/universe/disable-trade-disabled",
        }:
            return 200, controller.universe_action(self.path.rsplit("/", 1)[1], self._body())
        if self.path == "/api/v1/jobs/universe-history":
            return 202, controller.start_universe_history()
        portfolio_response = self._dispatch_portfolio_post(controller)
        if portfolio_response is not None:
            return portfolio_response
        return 404, {"error": "Ruta no encontrada"}

    def do_POST(self) -> None:
        if not self._authorized():
            self._send(401, {"error": "No autorizado"})
            return
        try:
            status, value = self._dispatch_post()
            self._send(status, value)
        except (ValueError, RuntimeError, json.JSONDecodeError) as exc:
            self._send(409, {"error": str(exc)})
        except Exception as exc:
            traceback.print_exc()
            self._send(500, {"error": str(exc)})


class NodeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        controller: JobController,
        restart_callback: Callable[[], None] | None = None,
    ) -> None:
        self.controller = controller
        self.restart_callback = restart_callback
        self.controller.application_restart_available = restart_callback is not None
        super().__init__(address, NodeHandler)

    def request_application_restart(self) -> dict[str, Any]:
        callback = self.restart_callback
        if callback is None:
            raise RuntimeError("El reinicio remoto solo esta disponible en la aplicacion integrada")
        with self.controller.lock:
            process = self.controller.process
            process_running = process is not None and process.poll() is None
            status = str(self.controller.state.get("status") or "")
            restartable = status in {"idle", "completed", "failed", "stopped", "paused", "interrupted"}
            if process_running or self.controller.live_audits.is_running() or self.controller.queue or not restartable:
                raise RuntimeError(
                    "No se puede reiniciar la aplicacion con una ejecucion activa o tareas pendientes"
                )
        callback()
        return {"status": "restarting", "message": "Reinicio de la aplicacion solicitado"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nodo remoto para MT5 Autotester Manager")
    parser.add_argument("--config", default="node.json")
    args = parser.parse_args(argv)
    config_path = Path(args.config).expanduser().resolve()
    config = load_json(config_path)
    for key in ("node_id", "project_dir", "token"):
        if not str(config.get(key) or "").strip():
            parser.error(f"Falta {key} en {config_path}")
    host = str(config.get("host") or "0.0.0.0")
    port = safe_int(config.get("port"), 8761, minimum=1, maximum=65535)
    server = NodeServer((host, port), JobController(config, config_path))
    print(f"Nodo {config['node_id']} escuchando en http://{host}:{port}")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
