from __future__ import annotations

import queue
import sys
import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox
from tkinter import ttk as _ttk



BASE_DIR = Path(__file__).resolve().parent.parent
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent


class UBSSeedsImportMixin:
    """Importacion de semillas y revision de duplicados."""

    @staticmethod
    def _import_one_ubs_seed(
        index, source, source_dir, output_dir, without_symbol, errors, skipped_general=None,
        originals=None,
    ) -> str:
        """Normaliza una semilla V6 y la copia o sustituye su version anterior."""
        from run_tests import infer_period_from_set, infer_symbol_from_set
        from ubs.seed_dedup import parse_set_params
        from ubs.seed_metadata import is_general_ubs_set
        from ubs.set_rules import normalize_generated_set_text
        from ubs.set_utils import read_set_with_encoding
        from ubs.strategies import VALID_RUN_STRATEGIES
        from ubs.v6_parameters import UBS_VERSION
        from ubs.version_rules import filter_set_parameters_for_version

        try:
            text, encoding = read_set_with_encoding(source)
            raw_params = parse_set_params(text)
            if is_general_ubs_set(source, raw_params):
                if skipped_general is not None:
                    skipped_general.append(str(source.relative_to(source_dir)))
                return "general"
            filtered, _removed = filter_set_parameters_for_version(text, UBS_VERSION)
            normalized, _found, _missing = normalize_generated_set_text(filtered)

            params = parse_set_params(normalized)
            strategy = str(params.get("Run_Strategy") or "").strip()
            if strategy and strategy not in VALID_RUN_STRATEGIES:
                raise ValueError(f"Run_Strategy={strategy} no soportado por UBS V6")
            symbol = infer_symbol_from_set(source, params) or "UNKNOWN"
            period = infer_period_from_set(source, params) or "UNKNOWN"
            if symbol == "UNKNOWN" or period == "UNKNOWN":
                # Se importa igualmente: el usuario puede rescatarla
                # con "Guardar Symbol/TF". Hasta entonces la pestana
                # Seeds la marca `invalid_seed` y no se evalua.
                without_symbol.append(source.name)

            return UBSSeedsImportMixin._write_ubs_seed(
                index, source, source_dir, output_dir, normalized, encoding,
                symbol, period, originals,
            )
        except Exception as exc:
            errors.append(f"{source.name}: {exc}")
        return ""

    @staticmethod
    def _write_ubs_seed(
        index, source, source_dir, output_dir, normalized, encoding, symbol, period, originals,
    ) -> str:
        """Escribe la seed normalizada en su destino; `copied`/`replaced`/`unchanged`.

        Si ya existe con los mismos parametros no se reescribe: tocar el
        fichero cambia su mtime y el agente la volveria a evaluar sin motivo.
        `originals` recoge, por ruta destino, los parametros de antes del lote
        para poder listar despues que campos cambiaron.
        """
        from ubs.prepare_sets import seed_target
        from ubs.seed_dedup import SeedFingerprint
        from ubs.seed_import_changes import set_param_values
        from ubs.set_utils import read_set_with_encoding, write_set_text

        target = seed_target(output_dir, source.relative_to(source_dir), symbol, period)
        match = index.find_duplicate(SeedFingerprint.from_text(source, normalized, symbol, period))
        replacement = target if target.exists() else (match[0].path if match else None)
        if replacement is not None:
            current_text, _current_encoding = read_set_with_encoding(replacement)
            current_params = set_param_values(current_text)
            if current_params == set_param_values(normalized):
                return "unchanged"
            if originals is not None:
                entry = originals.setdefault(str(replacement), {"old": current_params})
                entry["source"] = str(source)
            write_set_text(replacement, normalized, encoding)
            index.remove_path(replacement)
            index.add(SeedFingerprint.from_text(replacement, normalized, symbol, period))
            return "replaced"

        if originals is not None:
            originals[str(target)] = {"old": None, "source": str(source)}
        write_set_text(target, normalized, encoding)
        # Reindexar con la ruta final para que el resto del lote
        # compare tambien contra lo recien copiado.
        index.add(SeedFingerprint.from_text(target, normalized, symbol, period))
        return "copied"

    @staticmethod
    def _run_ubs_seed_import(q, set_files, source_dir: Path, output_dir: Path) -> None:
        """Indexa el destino, copia el lote normalizado y publica el progreso."""
        from run_tests import infer_period_from_set, infer_symbol_from_set
        from ubs.seed_dedup import SeedDuplicateIndex, SeedFingerprint, parse_set_params
        from ubs.set_rules import normalize_generated_set_text
        from ubs.set_utils import read_set_with_encoding
        from ubs.v6_parameters import UBS_VERSION
        from ubs.version_rules import filter_set_parameters_for_version

        index = SeedDuplicateIndex()
        total = len(set_files)
        counts = {"copied": 0, "replaced": 0, "unchanged": 0}
        originals: dict[str, dict] = {}
        without_symbol: list[str] = []
        skipped_general: list[str] = []
        errors: list[str] = []

        output_dir.mkdir(parents=True, exist_ok=True)

        # Indexar las seeds ya presentes: sin esto el dedup solo compara los
        # ficheros del propio lote y reimporta todo el pool existente.
        existing = sorted(path for path in output_dir.rglob("*.set") if path.is_file())
        for idx, current in enumerate(existing):
            q.put(("index", idx, len(existing), current.name))
            try:
                text, _encoding = read_set_with_encoding(current)
                filtered, _removed = filter_set_parameters_for_version(text, UBS_VERSION)
                normalized, _found, _missing = normalize_generated_set_text(filtered)
                params = parse_set_params(normalized)
                index.add(
                    SeedFingerprint.from_text(
                        current,
                        normalized,
                        infer_symbol_from_set(current, params) or "UNKNOWN",
                        infer_period_from_set(current, params) or "UNKNOWN",
                    )
                )
            except Exception as exc:
                errors.append(f"[indexando] {current.name}: {exc}")

        for idx, source in enumerate(set_files):
            q.put(("progress", idx, total, source.name))
            outcome = UBSSeedsImportMixin._import_one_ubs_seed(
                index, source, source_dir, output_dir, without_symbol, errors,
                skipped_general, originals,
            )
            if outcome in counts:
                counts[outcome] += 1
        changes = UBSSeedsImportMixin._ubs_seed_import_changes(originals, errors)
        q.put(("done", counts, changes, without_symbol, skipped_general, errors))

    @staticmethod
    def _ubs_seed_import_changes(originals: dict[str, dict], errors: list[str]) -> list[dict]:
        """Seeds previas que acabaron el lote con parametros distintos.

        Se compara el estado final con el de antes del lote: si varias seeds
        del lote pisan el mismo destino solo cuenta el resultado final.
        """
        from ubs.seed_import_changes import param_changes, set_param_values
        from ubs.set_utils import read_set_with_encoding

        changes: list[dict] = []
        for seed_path, entry in sorted(originals.items()):
            if entry.get("old") is None:
                continue
            try:
                text, _encoding = read_set_with_encoding(Path(seed_path))
            except OSError as exc:
                errors.append(f"[comparando] {Path(seed_path).name}: {exc}")
                continue
            diff = param_changes(entry["old"], set_param_values(text))
            if diff:
                changes.append({
                    "seed_path": seed_path,
                    "source_path": entry.get("source", ""),
                    "changes": diff,
                })
        return changes

    def _store_ubs_seed_import_changes(self, changes: list[dict]) -> str:
        """Guarda las reescrituras en la memoria; devuelve el error si falla."""
        import sqlite3
        from datetime import datetime

        from ubs.db import connect_memory
        from ubs.path_utils import resolve_workspace_path
        from ubs.seed_import_changes import hold_rewritten_evaluations, record_import_changes

        if not changes:
            return ""
        try:
            memory_path = self._ubs_memory_path()
            memory_path.parent.mkdir(parents=True, exist_ok=True)
            conn = connect_memory(memory_path)
            try:
                record_import_changes(
                    conn, changes, datetime.now().isoformat(timespec="seconds"),
                )
                hold_rewritten_evaluations(conn, changes, resolve_workspace_path)
                conn.commit()
            finally:
                conn.close()
        except (sqlite3.Error, OSError) as exc:
            return str(exc)
        return ""

    def _report_ubs_seed_import(
        self,
        output_dir: Path,
        counts: dict[str, int],
        changes: list[dict],
        without_symbol: list[str],
        skipped_general: list[str],
        errors: list[str],
    ) -> None:
        """Resumen de la importacion y refresco del panel."""
        store_error = self._store_ubs_seed_import_changes(changes)
        summary = (
            f"Importación completada\n\n"
            f"  Seeds nuevas:                    {counts.get('copied', 0)}\n"
            f"  Seeds reescritas con cambios:    {len(changes)}\n"
            f"  Seeds idénticas (no se tocan):   {counts.get('unchanged', 0)}\n"
            f"  Destino: {output_dir}"
        )
        internal = counts.get("replaced", 0) - len(changes)
        if internal > 0:
            summary += (
                f"\n\n  {internal} sobrescritura(s) entre sets del mismo lote con la misma\n"
                f"  identidad V6: se conserva el último procesado."
            )
        if changes:
            summary += (
                f"\n\n  Las reescritas conservan su evaluación y aparecen con «si» en la\n"
                f"  columna REESCRITA. Clic derecho → «Ver cambios de importación»\n"
                f"  para ver los campos originales y nuevos y decidir si se reevalúan."
            )
        if store_error:
            summary += f"\n\n  ⚠ No se pudo guardar el detalle de cambios: {store_error}"
        if skipped_general:
            shown = "\n    ".join(skipped_general[:10])
            summary += (
                f"\n\n  No importados (generales/optimización): {len(skipped_general)}\n"
                f"    {shown}"
            )
            if len(skipped_general) > 10:
                summary += f"\n    ... y {len(skipped_general) - 10} más"
        if without_symbol:
            shown = "\n    ".join(without_symbol[:5])
            summary += (
                f"\n\n  ⚠ {len(without_symbol)} sin símbolo/TF resoluble → carpeta UNKNOWN\\.\n"
                f"    Quedan como 'invalid_seed' y no se evalúan hasta que les\n"
                f"    asignes símbolo con «Guardar Symbol/TF».\n"
                f"    {shown}"
            )
            if len(without_symbol) > 5:
                summary += f"\n    ... y {len(without_symbol) - 5} más"
        if errors:
            summary += f"\n\n  Errores: {len(errors)}\n  " + "\n  ".join(errors[:5])
        messagebox.showinfo("Importar seeds — completado", summary)
        self._refresh_ubs_seeds_panel()

    def _import_ubs_seeds(self) -> None:
        """Importa una carpeta de .set, normaliza lote fijo, detecta duplicados y muestra progreso."""
        source_str = filedialog.askdirectory(title="Carpeta origen con los .set a importar")
        if not source_str:
            return

        source_dir = Path(source_str)
        try:
            output_dir = self._ubs_generator_source_dir()
        except Exception:
            output_dir = self._ubs_default_source_dir()

        set_files = sorted(path for path in source_dir.rglob("*.set") if path.is_file())
        total = len(set_files)
        if total == 0:
            messagebox.showinfo("Importar seeds", f"No se encontraron archivos .set en:\n{source_dir}")
            return

        if not messagebox.askyesno(
            "Importar seeds",
            f"Importar {total} .set desde:\n{source_dir}\n\n"
            f"CUENTA DESTINO: {self._ubs_broker()} / {self._ubs_account_type()}\n"
            f"Destino: {output_dir}\n\n"
            "Se eliminarán las keys ajenas al contrato UBS V6, se normalizará\n"
            "el lotaje (lote fijo 0.01) y cada seed nueva sustituirá la versión\n"
            "anterior si coincide su destino o su identidad V6 y sus parámetros\n"
            "cambian; las idénticas no se reescriben. No se crearán\n"
            "copias con sufijos _2, _3, etc. Los sets generales OneChart y las\n"
            "plantillas de optimización se listarán, pero no se importarán.\n\n"
            "¿Continuar?",
        ):
            return

        q: queue.Queue = queue.Queue()

        def _finish(payload) -> None:
            self._report_ubs_seed_import(output_dir, *payload)

        dlg, poll = self._ubs_seed_progress_dialog(
            "Importando seeds...",
            "Importando y normalizando seeds",
            str(source_dir),
            total,
            q,
            _finish,
        )
        threading.Thread(
            target=lambda: self._run_ubs_seed_import(q, set_files, source_dir, output_dir),
            daemon=True,
        ).start()
        dlg.after(40, poll)

    def _ubs_seed_progress_widgets(self, title: str, heading: str, subtitle: str, total: int):
        """Construye el popup modal y devuelve sus controles de progreso."""
        dlg = tk.Toplevel(self)
        dlg.title(title)
        dlg.transient(self)
        dlg.grab_set()
        dlg.resizable(False, False)
        dlg.configure(bg=self.colors["panel"])
        dlg.protocol("WM_DELETE_WINDOW", lambda: None)

        body = tk.Frame(dlg, bg=self.colors["panel"], padx=28, pady=22)
        body.pack()
        tk.Label(body, text=heading,
                 bg=self.colors["panel"], fg=self.colors["text"],
                 font=("Segoe UI", 12, "bold")).pack(anchor="w")
        tk.Label(body, text=subtitle,
                 bg=self.colors["panel"], fg=self.colors["muted"],
                 font=("Segoe UI", 9), wraplength=440).pack(anchor="w", pady=(2, 16))

        bar = _ttk.Progressbar(body, mode="determinate", maximum=100,
                               style="Horizontal.TProgressbar", length=440)
        bar.pack(fill="x")
        count_var = tk.StringVar(value=f"0 / {total}")
        status_var = tk.StringVar(value="Iniciando...")
        tk.Label(body, textvariable=count_var,
                 bg=self.colors["panel"], fg=self.colors["muted"],
                 font=("Segoe UI", 9)).pack(anchor="e", pady=(4, 0))
        tk.Label(body, textvariable=status_var,
                 bg=self.colors["panel"], fg=self.colors["muted"],
                 font=("Segoe UI", 9), wraplength=440, anchor="w").pack(fill="x", pady=(3, 0))

        dlg.update_idletasks()
        x = self.winfo_rootx() + max(0, (self.winfo_width() - dlg.winfo_width()) // 2)
        y = self.winfo_rooty() + max(0, (self.winfo_height() - dlg.winfo_height()) // 2)
        dlg.geometry(f"+{x}+{y}")
        return dlg, bar, count_var, status_var

    def _ubs_seed_progress_dialog(
        self,
        title: str,
        heading: str,
        subtitle: str,
        total: int,
        q: "queue.Queue",
        on_done,
    ):
        """Popup modal de progreso + su `poll`. Devuelve `(dialogo, poll)`.

        El worker publica en `q`: `("progress"|"index", idx, total, nombre)`,
        `("done", *payload)` o `("failed", mensaje)`. Al terminar cierra el
        dialogo y llama a `on_done(payload)`.
        """
        dlg, bar, count_var, status_var = self._ubs_seed_progress_widgets(
            title, heading, subtitle, total,
        )

        def _close() -> None:
            dlg.grab_release()
            dlg.destroy()

        def _poll() -> None:
            try:
                while True:
                    msg = q.get_nowait()
                    if msg[0] in ("index", "progress"):
                        _, idx, tot, name = msg
                        bar["value"] = int((idx + 1) / max(tot, 1) * 100)
                        count_var.set(f"{idx + 1} / {tot}")
                        label = name[:55] + "..." if len(name) > 55 else name
                        prefix = "Indexando seeds existentes" if msg[0] == "index" else "Procesando"
                        status_var.set(f"{prefix}: {label}")
                    elif msg[0] == "failed":
                        _close()
                        self._show_error(title, msg[1])
                        return
                    elif msg[0] == "done":
                        payload = tuple(msg[1:])
                        bar["value"] = 100
                        status_var.set("Completado.")

                        def _finish_now() -> None:
                            _close()
                            on_done(payload)

                        dlg.after(400, _finish_now)
                        return
            except queue.Empty:
                pass
            dlg.after(40, _poll)

        return dlg, _poll
