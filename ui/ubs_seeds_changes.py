from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import messagebox
from tkinter import ttk as _ttk

from ubs.db import connect_memory
from ubs.path_utils import resolve_workspace_path
from ubs.seed_import_changes import (
    REVIEW_KEPT,
    REVIEW_PENDING,
    REVIEW_REQUEUED,
    display_value,
    ensure_schema,
    keep_seed_evaluation,
    requeue_seed_evaluation,
)

_REVIEW_TEXT = {
    REVIEW_PENDING: "Sin decidir: la seed conserva su evaluación y no se reevalúa "
                    "hasta que pulses «Reevaluar seed».",
    REVIEW_KEPT: "Decidido: se mantiene la evaluación anterior.",
    REVIEW_REQUEUED: "Decidido: queda pendiente para la próxima «Evaluar semillas».",
}


class UBSSeedsChangesMixin:
    """Menu contextual de la tabla Seeds y detalle de las seeds reescritas."""

    def _on_ubs_seed_tree_right_click(self, event: tk.Event):
        tree = self.ubs_seeds_tree
        item = tree.identify_row(event.y)
        if not item:
            return None
        if item not in tree.selection():
            tree.selection_set(item)
            tree.focus(item)
            self._on_ubs_seed_select()
        record = self._selected_ubs_seed_import_change()
        menu = tk.Menu(tree, tearoff=False)
        menu.add_command(
            label="Ver cambios de importación…",
            command=self._show_ubs_seed_import_changes,
            state="normal" if record else "disabled",
        )
        menu.add_separator()
        menu.add_command(label="Abrir .set", command=self._open_selected_ubs_seed)
        menu.add_command(label="Abrir reporte", command=self._open_selected_ubs_seed_report)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _selected_ubs_seed_import_change(self) -> dict | None:
        info = self._selected_ubs_seed_info()
        seed_path = info.get("seed_path", "")
        if not seed_path:
            return None
        changes = getattr(self, "ubs_seed_import_changes", {}) or {}
        return changes.get(str(resolve_workspace_path(seed_path)))

    def _show_ubs_seed_import_changes(self) -> None:
        info = self._selected_ubs_seed_info()
        record = self._selected_ubs_seed_import_change()
        if not info or not record:
            messagebox.showinfo(
                "Cambios de importación",
                "Esta seed no fue reescrita por ninguna importación.",
            )
            return
        item = self.ubs_seeds_tree.selection()[0]
        values = self.ubs_seeds_tree.item(item, "values")
        win = self._ubs_seed_changes_window(info, record, values)
        self._ubs_seed_changes_table(win, record)
        self._ubs_seed_changes_footer(win, info, record)

    def _ubs_seed_changes_window(self, info: dict, record: dict, values) -> tk.Toplevel:
        win = tk.Toplevel(self)
        win.title("Cambios de importación")
        win.transient(self)
        win.configure(bg=self.colors["panel"])
        win.geometry("900x520")
        win.minsize(720, 380)
        win.columnconfigure(0, weight=1)
        win.rowconfigure(1, weight=1)
        win.grab_set()

        status = values[1] if len(values) > 1 else "-"
        score = values[7] if len(values) > 7 else "-"
        header = tk.Frame(win, bg=self.colors["panel"], padx=16, pady=12)
        header.grid(row=0, column=0, sticky="ew")
        tk.Label(
            header, text=Path(info.get("seed_path", "")).name,
            bg=self.colors["panel"], fg=self.colors["text"],
            font=("Segoe UI", 12, "bold"), wraplength=860, justify="left",
        ).pack(anchor="w")
        details = [
            f"Reescrita el {record.get('imported_at') or '-'} · "
            f"{len(record.get('changes') or [])} campo(s) distintos",
            f"Origen: {record.get('source_path') or '-'}",
            f"Evaluación actual: {status} · score {score or '-'}",
        ]
        tk.Label(
            header, text="\n".join(details),
            bg=self.colors["panel"], fg=self.colors["muted"],
            font=("Segoe UI", 9), wraplength=860, justify="left",
        ).pack(anchor="w", pady=(4, 0))
        return win

    def _ubs_seed_changes_table(self, win: tk.Toplevel, record: dict) -> None:
        frame = tk.Frame(win, bg=self.colors["panel"])
        frame.grid(row=1, column=0, sticky="nsew", padx=16)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        tree = _ttk.Treeview(
            frame, columns=("key", "old", "new"), show="headings", selectmode="browse", height=12,
        )
        for key, title, width in (
            ("key", "Parámetro", 260),
            ("old", "Original", 280),
            ("new", "Nuevo", 280),
        ):
            tree.heading(key, text=title)
            tree.column(key, width=width, minwidth=80, anchor="w", stretch=True)
        for change in record.get("changes") or []:
            tree.insert("", "end", values=(
                change.get("key", ""),
                display_value(change.get("old")),
                display_value(change.get("new")),
            ))
        self._attach_tree_scrollbars(frame, tree, 0, vertical=True, horizontal=True)

    def _ubs_seed_changes_footer(self, win: tk.Toplevel, info: dict, record: dict) -> None:
        footer = tk.Frame(win, bg=self.colors["panel_alt"], padx=16, pady=8)
        footer.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        footer.columnconfigure(0, weight=1)
        tk.Label(
            footer,
            text=_REVIEW_TEXT.get(record.get("review_status"), _REVIEW_TEXT[REVIEW_PENDING]),
            bg=self.colors["panel_alt"], fg=self.colors["muted"],
            font=("Segoe UI", 9), wraplength=440, justify="left",
        ).grid(row=0, column=0, sticky="w", padx=(4, 12), pady=6)
        tk.Button(
            footer, text="Mantener evaluación", bg=self.colors["panel"], fg=self.colors["text"],
            relief="solid", borderwidth=1, padx=10, pady=5,
            font=("Segoe UI", 9), cursor="hand2",
            command=lambda: self._decide_ubs_seed_import_change(win, info, record, REVIEW_KEPT),
        ).grid(row=0, column=1, padx=(0, 6), pady=6)
        tk.Button(
            footer, text="Reevaluar seed", bg=self.colors["danger"], fg="#ffffff",
            relief="flat", borderwidth=0, padx=12, pady=5,
            font=("Segoe UI", 9, "bold"), cursor="hand2",
            command=lambda: self._decide_ubs_seed_import_change(win, info, record, REVIEW_REQUEUED),
        ).grid(row=0, column=2, padx=(0, 6), pady=6)
        tk.Button(
            footer, text="Cerrar", bg=self.colors["panel"], fg=self.colors["muted"],
            relief="solid", borderwidth=1, padx=10, pady=5,
            font=("Segoe UI", 9), cursor="hand2", command=win.destroy,
        ).grid(row=0, column=3, pady=6)

    def _decide_ubs_seed_import_change(
        self, win: tk.Toplevel, info: dict, record: dict, decision: str,
    ) -> None:
        """Mantiene el veredicto previo o deja la seed pendiente de reevaluar."""
        score_path = info.get("seed_path", "")
        change_path = record.get("seed_path", "")
        now = datetime.now().isoformat(timespec="seconds")
        try:
            conn = connect_memory(self._ubs_memory_path())
            try:
                ensure_schema(conn)
                if decision == REVIEW_KEPT:
                    stat = resolve_workspace_path(score_path).stat()
                    keep_seed_evaluation(conn, change_path, score_path, stat, now)
                else:
                    requeue_seed_evaluation(conn, change_path, score_path, now)
                conn.commit()
            finally:
                conn.close()
        except (sqlite3.Error, OSError) as exc:
            self._show_error("No se pudo guardar la decisión", str(exc))
            return
        win.grab_release()
        win.destroy()
        name = Path(score_path).name
        if decision == REVIEW_KEPT:
            self.status_text.set(f"Evaluación mantenida: {name}")
        else:
            self.status_text.set(f"Seed pendiente de reevaluar: {name}")
        self._refresh_ubs_seeds_panel()
