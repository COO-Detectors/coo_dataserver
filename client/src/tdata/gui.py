"""Small Tkinter window over tdata.core. Runs actions; no repo browsing."""

import os
import queue
import sys
import threading
from pathlib import Path

from . import __version__
from .core import Runner, Tdata, TdataError


def gui():
    try:
        import tkinter as tk
        from tkinter import (filedialog, messagebox, scrolledtext,
                             simpledialog, ttk)
    except ImportError:
        raise TdataError("this Python has no Tkinter; install it "
                         "(e.g. python3-tk) or use the command line")

    root = tk.Tk()
    root.title(f"tdata {__version__}")
    root.minsize(640, 480)
    msgs = queue.Queue()
    td = Tdata(Runner(out=msgs.put, batch=True))

    frm = ttk.Frame(root, padding=10)
    frm.pack(fill="both", expand=True)
    frm.columnconfigure(1, weight=1)

    server = tk.StringVar(value=td.r.config("tdata.server", scope="--global"))
    name = tk.StringVar()
    folder = tk.StringVar(value=os.getcwd())
    message = tk.StringVar()
    with_data = tk.BooleanVar(value=True)

    def row(r, label, var, button=None):
        ttk.Label(frm, text=label).grid(row=r, column=0, sticky="w", pady=2)
        ttk.Entry(frm, textvariable=var).grid(row=r, column=1, sticky="ew",
                                              padx=4)
        if button:
            ttk.Button(frm, text=button[0], command=button[1]).grid(
                row=r, column=2, sticky="ew")

    def browse():
        p = filedialog.askdirectory(initialdir=folder.get() or os.getcwd())
        if p:
            folder.set(p)

    row(0, "Server", server, ("Save", lambda: start(
        "Save server", lambda: td.set_server(server.get()))))
    row(1, "Dataset name", name, ("List", lambda: start("List", td.list)))
    row(2, "Folder", folder, ("Browse...", browse))
    row(3, "Update message", message)
    ttk.Checkbutton(frm, text="Download all data on checkout",
                    variable=with_data).grid(row=4, column=1, sticky="w")

    bar = ttk.Frame(frm)
    bar.grid(row=5, column=0, columnspan=3, sticky="ew", pady=8)
    log = scrolledtext.ScrolledText(frm, height=18, state="disabled",
                                    font=("TkFixedFont", 9))
    log.grid(row=6, column=0, columnspan=3, sticky="nsew")
    frm.rowconfigure(6, weight=1)
    status = ttk.Label(frm, text="ready")
    status.grid(row=7, column=0, columnspan=3, sticky="w")

    buttons = []

    def need_name():
        if not name.get().strip():
            raise TdataError("enter a dataset name")
        return name.get().strip()

    def do_checkout():
        # Folder is where the dataset goes: an existing parent gets a
        # subfolder named after the dataset.
        n = need_name()
        f = Path(folder.get())
        if f.exists() and any(f.iterdir()):
            f = f / Path(n).name
        d = td.checkout(n, f, data=with_data.get())
        root.after(0, folder.set, str(d))

    actions = [
        ("Create", lambda: td.create(need_name(), folder.get(),
                                     message.get() or None)),
        ("Checkout", do_checkout),
        ("Pull", lambda: td.pull(folder.get())),
        ("Update", lambda: td.update(folder.get(), message.get() or None)),
        ("Status", lambda: td.status(folder.get())),
    ]

    def web_password():
        p1 = simpledialog.askstring("Web password", "New web password:",
                                    show="*", parent=root)
        if not p1:
            return
        p2 = simpledialog.askstring("Web password", "Repeat it:",
                                    show="*", parent=root)
        if p1 != p2:
            messagebox.showerror("Web password", "Passwords do not match")
            return
        start("Web password", lambda: td.web_password(p1))

    def start(title, fn):
        for b in buttons:
            b.state(["disabled"])
        status.config(text=f"{title}: running...")
        msgs.put(f"=== {title} ===")

        def work():
            try:
                fn()
                msgs.put(("done", title, None))
            except TdataError as e:
                msgs.put(("done", title, str(e)))
            except Exception as e:  # show anything unexpected, keep GUI up
                msgs.put(("done", title, f"{type(e).__name__}: {e}"))
        threading.Thread(target=work, daemon=True).start()

    for i, (title, fn) in enumerate(actions):
        b = ttk.Button(bar, text=title,
                       command=lambda t=title, f=fn: start(t, f))
        b.grid(row=0, column=i, padx=2)
        buttons.append(b)
    b = ttk.Button(bar, text="Web password...", command=web_password)
    b.grid(row=0, column=len(actions), padx=(16, 2))
    buttons.append(b)

    def append(text):
        log.config(state="normal")
        log.insert("end", text + "\n")
        log.see("end")
        log.config(state="disabled")

    def poll():
        try:
            while True:
                m = msgs.get_nowait()
                if isinstance(m, tuple):
                    _, title, err = m
                    for b in buttons:
                        b.state(["!disabled"])
                    if err:
                        append("ERROR: " + err)
                        status.config(text=f"{title}: failed")
                        messagebox.showerror(f"{title} failed", err)
                    else:
                        status.config(text=f"{title}: done")
                else:
                    append(m)
        except queue.Empty:
            pass
        root.after(100, poll)

    poll()
    root.mainloop()


def main():
    """Entry point for the tdata-gui command."""
    try:
        gui()
    except TdataError as e:
        print(f"tdata: {e}", file=sys.stderr)
        return 1
    return 0
