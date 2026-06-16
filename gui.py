"""
Desktop GUI for the search tool, built with tkinter (ships with Python, no
extra installs needed beyond the python3-tk system package on some distros).

Indexing runs on a background thread so the UI stays responsive on large
folders; progress is relayed back to the main thread via a thread-safe
queue and polled with root.after(), since tkinter widgets must only be
touched from the main thread.
"""

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import db
import indexer

SEARCH_DEBOUNCE_MS = 250
PROGRESS_POLL_MS = 100


class SearchApp:
    def __init__(self, root, conn):
        self.root = root
        self.conn = conn
        self.progress_queue = queue.Queue()
        self.indexing_thread = None
        self.cancel_flag = False
        self._search_after_id = None

        root.title("Linux file search")
        root.geometry("900x600")
        root.minsize(600, 400)

        self._build_widgets()
        self._refresh_status()
        self.root.after(PROGRESS_POLL_MS, self._poll_progress)

    # ---------- UI construction ----------

    def _build_widgets(self):
        top = ttk.Frame(self.root, padding=10)
        top.pack(side=tk.TOP, fill=tk.X)

        ttk.Label(top, text="Folder to index:").pack(side=tk.LEFT)
        self.folder_var = tk.StringVar(value=os.path.expanduser("~"))
        ttk.Entry(top, textvariable=self.folder_var, width=50).pack(
            side=tk.LEFT, padx=6, fill=tk.X, expand=True
        )
        ttk.Button(top, text="Browse...", command=self._browse_folder).pack(side=tk.LEFT, padx=2)
        self.index_button = ttk.Button(top, text="Index", command=self._start_indexing)
        self.index_button.pack(side=tk.LEFT, padx=2)

        progress_frame = ttk.Frame(self.root, padding=(10, 0, 10, 10))
        progress_frame.pack(side=tk.TOP, fill=tk.X)
        self.progress_bar = ttk.Progressbar(progress_frame, mode="indeterminate")
        self.progress_label = ttk.Label(progress_frame, text="", width=40)
        self.progress_label.pack(side=tk.LEFT)

        search_frame = ttk.Frame(self.root, padding=(10, 0, 10, 10))
        search_frame.pack(side=tk.TOP, fill=tk.X)
        ttk.Label(search_frame, text="Search:").pack(side=tk.LEFT)
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(search_frame, textvariable=self.search_var)
        self.search_entry.pack(side=tk.LEFT, padx=6, fill=tk.X, expand=True)
        self.search_var.trace_add("write", self._on_search_changed)
        self.search_entry.focus_set()

        columns = ("path", "snippet")
        self.tree = ttk.Treeview(self.root, columns=columns, show="headings")
        self.tree.heading("path", text="File")
        self.tree.heading("snippet", text="Match")
        self.tree.column("path", width=320, anchor="w")
        self.tree.column("snippet", width=520, anchor="w")
        self.tree.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))
        self.tree.bind("<Double-1>", self._on_result_double_click)

        self.status_var = tk.StringVar()
        ttk.Label(self.root, textvariable=self.status_var, anchor="w", padding=(10, 4)).pack(
            side=tk.BOTTOM, fill=tk.X
        )

    # ---------- folder picking / indexing ----------

    def _browse_folder(self):
        chosen = filedialog.askdirectory(initialdir=self.folder_var.get() or os.path.expanduser("~"))
        if chosen:
            self.folder_var.set(chosen)

    def _start_indexing(self):
        if self.indexing_thread and self.indexing_thread.is_alive():
            return
        folder = self.folder_var.get().strip()
        if not folder or not os.path.isdir(folder):
            messagebox.showerror("Invalid folder", f"'{folder}' is not a valid directory.")
            return

        self.cancel_flag = False
        self.index_button.config(text="Indexing...", state=tk.DISABLED)
        self.progress_bar.pack(side=tk.LEFT, padx=8)
        self.progress_bar.start(12)
        self.progress_label.pack(side=tk.LEFT)

        self.indexing_thread = threading.Thread(
            target=self._index_worker, args=(folder,), daemon=True
        )
        self.indexing_thread.start()

    def _index_worker(self, folder):
        def progress_callback(scanned, indexed_count, current_path):
            self.progress_queue.put(("progress", scanned, indexed_count, current_path))

        def should_cancel():
            return self.cancel_flag

        result = indexer.index_paths(
            self.conn, [folder], progress_callback=progress_callback, should_cancel=should_cancel
        )
        removed = indexer.prune_missing(self.conn, [folder])
        self.progress_queue.put(("done", result["scanned"], result["indexed"], removed))

    def _poll_progress(self):
        try:
            while True:
                msg = self.progress_queue.get_nowait()
                if msg[0] == "progress":
                    _, scanned, indexed_count, current_path = msg
                    label = f"Scanned {scanned}, indexed {indexed_count}"
                    if current_path:
                        label += f" — {os.path.basename(current_path)}"
                    self.progress_label.config(text=label)
                elif msg[0] == "done":
                    _, scanned, indexed_count, removed = msg
                    self.progress_bar.stop()
                    self.progress_bar.pack_forget()
                    self.progress_label.config(
                        text=f"Done: scanned {scanned}, updated {indexed_count}, removed {removed} stale"
                    )
                    self.index_button.config(text="Index", state=tk.NORMAL)
                    self._refresh_status()
        except queue.Empty:
            pass
        self.root.after(PROGRESS_POLL_MS, self._poll_progress)

    # ---------- search ----------

    def _on_search_changed(self, *_args):
        if self._search_after_id is not None:
            self.root.after_cancel(self._search_after_id)
        self._search_after_id = self.root.after(SEARCH_DEBOUNCE_MS, self._run_search)

    def _run_search(self):
        query = self.search_var.get().strip()
        for row in self.tree.get_children():
            self.tree.delete(row)
        if not query:
            self._refresh_status()
            return
        results = db.search(self.conn, _to_fts_query(query))
        for r in results:
            snippet = r["snippet"].replace("\n", " ")
            self.tree.insert("", tk.END, values=(r["path"], snippet))
        self.status_var.set(f"{len(results)} result(s) for '{query}'")

    def _on_result_double_click(self, _event):
        selection = self.tree.selection()
        if not selection:
            return
        path = self.tree.item(selection[0], "values")[0]
        self._open_path(path)

    def _open_path(self, path):
        try:
            if sys.platform.startswith("linux"):
                subprocess.Popen(["xdg-open", path])
            else:
                subprocess.Popen(["open", path])
        except OSError as exc:
            messagebox.showerror("Couldn't open file", str(exc))

    def _refresh_status(self):
        count = db.file_count(self.conn)
        self.status_var.set(f"{count} file(s) indexed")


def _to_fts_query(raw_query: str) -> str:
    """
    Turn free-typed user input into a forgiving FTS5 query: each word becomes
    a prefix match (so typing 'wid' finds 'widget') and words are AND-ed
    together. Quoted phrases are passed through untouched.
    """
    raw_query = raw_query.strip()
    if '"' in raw_query:
        return raw_query
    words = raw_query.split()
    safe_words = ["".join(ch for ch in w if ch.isalnum()) for w in words]
    safe_words = [w for w in safe_words if w]
    if not safe_words:
        return raw_query
    return " AND ".join(f"{w}*" for w in safe_words)


def main():
    conn = db.get_connection()
    root = tk.Tk()
    SearchApp(root, conn)
    root.mainloop()


if __name__ == "__main__":
    main()