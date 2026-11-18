"""API キーを入れる小さな窓（`ttl setup`）。Python 標準の tkinter だけで作る。

本番の GUI（Tauri）ができたら、そっちの設定画面に置き換える。
"""

from __future__ import annotations

from pathlib import Path

from . import keys


def run(user_data: Path) -> int:
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.title("Tusk_ToxicLove — API キー")
    root.resizable(False, False)
    frame = ttk.Frame(root, padding=16)
    frame.grid()

    ttk.Label(frame, text="API キーを貼って「保存」。空のままなら今の値を変えない。").grid(
        row=0, column=0, columnspan=3, sticky="w", pady=(0, 10)
    )
    entries: dict[str, tk.StringVar] = {}
    status: dict[str, ttk.Label] = {}
    for i, (name, label) in enumerate(keys.KEYS, start=1):
        ttk.Label(frame, text=label).grid(row=i, column=0, sticky="w", padx=(0, 8), pady=4)
        var = tk.StringVar()
        ttk.Entry(frame, textvariable=var, show="•", width=48).grid(row=i, column=1, pady=4)
        st = ttk.Label(frame, text=keys.mask(keys.stored(name, user_data)), width=18)
        st.grid(row=i, column=2, sticky="w", padx=(8, 0))
        entries[name], status[name] = var, st

    def refresh() -> None:
        for name, _ in keys.KEYS:
            status[name].configure(text=keys.mask(keys.stored(name, user_data)))
            entries[name].set("")

    def on_save() -> None:
        changed = 0
        for name, var in entries.items():
            if var.get().strip():
                keys.save(name, var.get(), user_data)
                changed += 1
        refresh()
        if changed:
            messagebox.showinfo("保存した", f"{changed} 個保存した（保存先：{keys.where(user_data)}）。\n"
                                            "ttl を起動し直すと使われる。")

    def on_clear() -> None:
        if messagebox.askyesno("消す", "保存してあるキーを全部消す？"):
            for name, _ in keys.KEYS:
                keys.save(name, None, user_data)
            refresh()

    buttons = ttk.Frame(frame)
    buttons.grid(row=len(keys.KEYS) + 1, column=0, columnspan=3, sticky="e", pady=(12, 0))
    ttk.Button(buttons, text="全部消す", command=on_clear).grid(row=0, column=0, padx=4)
    ttk.Button(buttons, text="保存", command=on_save).grid(row=0, column=1, padx=4)
    ttk.Button(buttons, text="閉じる", command=root.destroy).grid(row=0, column=2, padx=4)
    ttk.Label(frame, text=f"保存先：{keys.where(user_data)}", foreground="#666").grid(
        row=len(keys.KEYS) + 2, column=0, columnspan=3, sticky="w", pady=(10, 0)
    )
    root.mainloop()
    return 0
